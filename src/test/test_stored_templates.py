"""Tests for stored templates (#578): the service API (create, change, rename, delete; a stored name never shadows a
built-in one), the lookups that find them next to the built-in ones (`find_template`, `template_names`, the v3 bot host,
elements of scripts, the v3 checker's name check), the Assets page's usage detection, and the migration."""

import sqlite3
from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Final

import pytest
from alembic import command
from alembic.config import Config
from sqlmodel import SQLModel

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE
from chatbot2k.database.engine import Database
from chatbot2k.routes.admin_assets import asset_users
from chatbot2k.routes.admin_stage import template_rows
from chatbot2k.script_runs.preview_effects import PreviewEffects
from chatbot2k.scripting.builtins.host import Origin
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.diagnostics import DiagnosticCode
from chatbot2k.scripting.runtime.bot_host import BotHost
from chatbot2k.stage.animations import AnimationPreset
from chatbot2k.stage.script_effects import element_request
from chatbot2k.stage.stored_templates import StoredTemplateError
from chatbot2k.stage.stored_templates import create_stored_template
from chatbot2k.stage.stored_templates import delete_stored_template
from chatbot2k.stage.stored_templates import get_stored_template
from chatbot2k.stage.stored_templates import list_stored_templates
from chatbot2k.stage.stored_templates import update_stored_template
from chatbot2k.stage.templates import GifNode
from chatbot2k.stage.templates import GroupNode
from chatbot2k.stage.templates import MotionClip
from chatbot2k.stage.templates import NodeMotion
from chatbot2k.stage.templates import RectNode
from chatbot2k.stage.templates import SoundCue
from chatbot2k.stage.templates import StageTemplate
from chatbot2k.stage.templates import TemplateError
from chatbot2k.stage.templates import TextNode
from chatbot2k.stage.templates import find_template
from chatbot2k.stage.templates import require_template
from chatbot2k.stage.templates import template_names
from test.mock_app_state import _MockAppState  # pyright: ignore[reportPrivateUsage]
from test.scripting.checker_helpers import SCRIPT
from test.scripting.test_checker_expressions import errors

_CREATED: Final = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
_CHANGED: Final = datetime(2026, 12, 28, 9, 30, tzinfo=UTC)


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


def _template(name: str = "sub-alert", text: str = "{text}") -> StageTemplate:
    return StageTemplate(
        name=name,
        description="A sub alert",
        duration_ms=4_000,
        root=GroupNode(
            x=960,
            y=200,
            motion=NodeMotion(enter=MotionClip(preset=AnimationPreset.POP, duration_ms=300)),
            children=[
                RectNode(width=400, height=100, fill="#123456"),
                GifNode(asset="confetti", width=64),
                TextNode(text=text, font="comic", slot="title"),
            ],
        ),
        sounds=[SoundCue(asset="fanfare", at_ms=200)],
    )


# --- The service API --------------------------------------------------------------------------------------------------


def test_creating_and_reading_a_stored_template(database: Database) -> None:
    template: Final = _template()
    create_stored_template(database, template, now=_CREATED)
    assert get_stored_template(database, " Sub-Alert ") == template
    assert list_stored_templates(database) == [template]
    row: Final = database.get_stored_template("sub-alert")
    assert row is not None
    assert (row.created_at, row.updated_at) == (_CREATED, _CREATED)
    assert StageTemplate.model_validate_json(row.data) == template  # The timeline (#577) is part of the data.
    assert get_stored_template(database, "nope") is None


def test_a_stored_name_may_not_shadow_a_built_in_or_another_stored_template(database: Database) -> None:
    with pytest.raises(StoredTemplateError, match="'alert' is the name of a built-in template"):
        create_stored_template(database, _template("alert"))
    create_stored_template(database, _template())
    with pytest.raises(StoredTemplateError, match="There already is a template named 'sub-alert'"):
        create_stored_template(database, _template())
    create_stored_template(database, _template("other"))
    with pytest.raises(StoredTemplateError, match="'toast' is the name of a built-in template"):
        update_stored_template(database, "sub-alert", _template("toast"))
    with pytest.raises(StoredTemplateError, match="There already is a template named 'other'"):
        update_stored_template(database, "sub-alert", _template("other"))
    assert [template.name for template in list_stored_templates(database)] == ["other", "sub-alert"]
    assert get_stored_template(database, "alert") is None  # Built-ins aren't stored templates.


def test_changing_and_renaming_a_stored_template(database: Database) -> None:
    create_stored_template(database, _template(), now=_CREATED)
    changed: Final = _template(text="Thanks, {text}!")
    update_stored_template(database, "sub-alert", changed, now=_CHANGED)
    assert get_stored_template(database, "sub-alert") == changed
    row = database.get_stored_template("sub-alert")
    assert row is not None
    assert (row.created_at, row.updated_at) == (_CREATED, _CHANGED)

    renamed: Final = _template("resub-alert")
    update_stored_template(database, "Sub-Alert", renamed, now=_CHANGED)
    assert get_stored_template(database, "sub-alert") is None
    assert get_stored_template(database, "resub-alert") == renamed
    row = database.get_stored_template("resub-alert")
    assert row is not None
    assert row.created_at == _CREATED
    with pytest.raises(StoredTemplateError, match="There is no stored template named 'sub-alert'"):
        update_stored_template(database, "sub-alert", _template())


def test_deleting_a_stored_template(database: Database) -> None:
    create_stored_template(database, _template())
    delete_stored_template(database, "sub-alert")
    assert list_stored_templates(database) == []
    with pytest.raises(StoredTemplateError, match="There is no stored template named 'sub-alert'"):
        delete_stored_template(database, "sub-alert")
    with pytest.raises(StoredTemplateError, match="There is no stored template named 'alert'"):
        delete_stored_template(database, "alert")


def test_the_urls_the_server_fills_in_arent_stored(database: Database) -> None:
    template: Final = StageTemplate(
        name="with-urls",
        root=GroupNode(
            children=[
                GifNode(asset="confetti", src="https://example.com/x.gif"),
                TextNode(text="{text}", font="comic", font_src="https://example.com/x.woff2"),
            ]
        ),
        sounds=[SoundCue(asset="fanfare", src="https://example.com/x.wav")],
    )
    create_stored_template(database, template)
    stored: Final = get_stored_template(database, "with-urls")
    assert stored is not None
    assert isinstance(stored.root, GroupNode)
    gif, text = stored.root.children
    assert isinstance(gif, GifNode) and gif.src is None
    assert isinstance(text, TextNode) and text.font_src is None
    assert stored.sounds == [SoundCue(asset="fanfare")]


# --- Lookups ----------------------------------------------------------------------------------------------------------


def test_the_lookups_find_stored_templates_next_to_the_built_in_ones(database: Database) -> None:
    create_stored_template(database, _template())
    assert find_template(" SUB-ALERT ", database) == _template()
    assert find_template("sub-alert") is None  # Without a database: only the built-in ones.
    assert find_template("alert", database) is not None
    assert find_template("", database) is None
    assert template_names(database) == ["alert", "banner", "big-text", "sub-alert", "toast"]
    assert template_names() == ["alert", "banner", "big-text", "toast"]
    assert require_template("sub-alert", database).name == "sub-alert"
    with pytest.raises(TemplateError, match="Use one of: alert, banner, big-text, sub-alert, toast"):
        require_template("nope", database)


def test_a_built_in_wins_and_invalid_rows_are_skipped(database: Database) -> None:
    # Rows written past the service API: a later version could add a built-in of the same name, or change the model.
    database.add_stored_template(name="toast", data=_template("toast").model_dump_json(), now=_CREATED)
    database.add_stored_template(name="broken", data='{"name": "broken"}', now=_CREATED)
    database.add_stored_template(name="renamed", data=_template("old-name").model_dump_json(), now=_CREATED)
    toast: Final = find_template("toast", database)
    assert toast is not None and toast.description != "A sub alert"
    assert find_template("broken", database) is None
    assert list_stored_templates(database) == [_template("renamed")]  # The row's name counts.
    assert template_names(database) == ["alert", "banner", "big-text", "renamed", "toast"]


def test_the_v3_bot_host_and_script_elements_find_stored_templates() -> None:
    app_state: Final = _MockAppState()
    create_stored_template(app_state.database, _template())
    bot_host: Final = BotHost(app_state, PreviewEffects(), origin=Origin.LIVE)  # type: ignore[arg-type]
    assert bot_host.resolve_name("Template", "sub-alert") == "sub-alert"
    assert bot_host.resolve_name("Template", "nope") is None
    request, warnings = bot_host.element_request("sub-alert", "Ann", None, None)
    assert request.template == _template()
    assert request.entered_ms == 400  # The template's own timeline (pop: 300 ms; the element's fade: 400 ms).
    assert warnings == [
        "The asset 'confetti' doesn't exist: the overlay skips it.",
        "The font 'comic' doesn't exist: the text uses the default font.",
        "The asset 'fanfare' doesn't exist, so no sound plays.",
    ]
    old_engine_request, _ = element_request(app_state, "Sub-Alert", "Ann", None, None)  # type: ignore[arg-type]
    assert old_engine_request.template == _template()


def test_the_v3_checker_accepts_stored_template_names(database: Database) -> None:
    create_stored_template(database, _template())
    context: Final = CheckContext(
        trigger=SCRIPT.trigger,
        managed_names={"Template": frozenset(template_names(database)), "Asset": frozenset()},
    )
    assert errors('let _ = overlay.show("sub-alert", "hi"); let _ = overlay.show("toast");', context) == []
    assert errors('let _ = overlay.show("sub-alerts");', context) == [
        (DiagnosticCode.UNKNOWN_MANAGED_NAME, "there is no template named `sub-alerts`: did you mean `sub-alert`?")
    ]


def test_the_stage_pages_test_form_offers_stored_templates(database: Database) -> None:
    create_stored_template(database, _template())
    rows: Final = template_rows(SimpleNamespace(database=database))  # type: ignore[arg-type]
    assert [row.name for row in rows] == ["alert", "banner", "toast", "big-text", "sub-alert"]


# --- Asset usage ------------------------------------------------------------------------------------------------------


def test_the_assets_page_counts_assets_that_stored_templates_use(database: Database) -> None:
    create_stored_template(database, _template())
    app_state: Final = SimpleNamespace(database=database)
    # The template refers to them by these IDs (#704).
    for asset_id in ("confetti", "comic", "fanfare"):  # A GIF, a font and a sound cue.
        asset = SimpleNamespace(id=asset_id, name=f"{asset_id}-name")
        assert asset_users(app_state, asset) == ["the template 'sub-alert'"]  # type: ignore[arg-type]
    sparkle: Final = SimpleNamespace(id="as_sparkle", name="sparkle")
    assert asset_users(app_state, sparkle) == ["the template 'alert'"]  # type: ignore[arg-type]
    unused: Final = SimpleNamespace(id="as_unused", name="unused")
    assert asset_users(app_state, unused) == []  # type: ignore[arg-type]


# --- The migration ----------------------------------------------------------------------------------------------------

_BEFORE: Final = "b5e1c7a3d9f2"
_MIGRATIONS: Final = Path(__file__).resolve().parents[2] / "migrations"


@pytest.fixture
def migration_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    monkeypatch.setenv(DATABASE_FILE_ENV_VARIABLE, str(tmp_path / "migrated.sqlite"))
    # Without an ini file: the migrations' env.py would reconfigure the logging otherwise.
    config: Final = Config()
    config.set_main_option("script_location", str(_MIGRATIONS))
    return config


def _tables(path: Path) -> set[str]:
    connection: Final = sqlite3.connect(path)
    try:
        return {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    finally:
        connection.close()


def test_the_migration_adds_the_table_and_the_downgrade_drops_it(migration_config: Config, tmp_path: Path) -> None:
    path: Final = tmp_path / "migrated.sqlite"
    command.upgrade(migration_config, _BEFORE)
    assert "stage_template" not in _tables(path)

    # At the head: the models are those of the newest schema (#580 adds a column).
    command.upgrade(migration_config, "head")
    database: Final = Database(path)
    create_stored_template(database, _template(), now=datetime(2026, 12, 27, tzinfo=UTC))
    assert list_stored_templates(database) == [_template()]
    database._engine.dispose()  # type: ignore[reportPrivateUsage]

    command.downgrade(migration_config, _BEFORE)
    assert "stage_template" not in _tables(path)
