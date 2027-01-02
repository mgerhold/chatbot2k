"""Tests for the migration that gives assets fixed IDs (#704, `b3d9f5a1c7e4`), on a database built like a real one:
assets (the bundled ones and uploads), an alert with a draft, a published version and undo/redo history, a stored
template, soundboard clips and scripts with asset names in code, comments and other strings. Every reference to an
existing asset becomes its ID; what can't be converted stays and is logged; the downgrade brings the names back."""

import json
import logging
import re
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Final
from typing import cast

import pytest
from alembic import command
from alembic.config import Config

from chatbot2k import constants
from chatbot2k.alerts.document import AlertDocument
from chatbot2k.alerts.document import AlertElement
from chatbot2k.alerts.document import AlertSound
from chatbot2k.alerts.document import AlertSpeech
from chatbot2k.alerts.document import EventTrigger
from chatbot2k.alerts.document import Scene
from chatbot2k.alerts.document import Variant
from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE
from chatbot2k.stage.asset_id_migration import convert_references
from chatbot2k.stage.asset_id_migration import restore_script
from chatbot2k.stage.asset_id_migration import rewrite_script
from chatbot2k.stage.templates import GifNode
from chatbot2k.stage.templates import GroupNode
from chatbot2k.stage.templates import ImageNode
from chatbot2k.stage.templates import SoundCue
from chatbot2k.stage.templates import StageTemplate
from chatbot2k.stage.templates import TextNode
from chatbot2k.twitch_events.models import TwitchEventKind

_BEFORE: Final = "a7d3e9f1c5b2"
_REVISION: Final = "b3d9f5a1c7e4"
_MIGRATIONS: Final = Path(__file__).resolve().parents[2] / "migrations"
_NOW: Final = "2027-01-02 12:00:00"
_ID: Final = re.compile(r"^as_[0-9a-f]{6}$")

# The uploads next to the bundled assets (sparkle, chime, pop) that the migration of #348 seeded.
_UPLOADS: Final = (("fanfare", "sound"), ("comic", "font"), ("party", "gif"), ("logo", "image"))


def _document(*, draft: bool) -> AlertDocument:
    """A cheer alert that uses assets as a GIF, an image in a group, a text's font and a sound; the draft also uses
    an asset that doesn't exist."""
    elements: Final = [
        AlertElement(id="el_gif", name="Party", node=GifNode(asset="party"), repeat=2),
        AlertElement(id="el_group", name="Group", node=GroupNode()),
        AlertElement(id="el_text", name="Title", node=TextNode(text="{user}", font="comic")),
        AlertElement(id="el_plain", name="Plain", node=TextNode(text="hi", font="sans")),
    ]
    grouped: Final = elements[1].model_copy(
        update={"children": [AlertElement(id="el_logo", name="Logo", node=ImageNode(asset="Logo"))]}
    )
    audio: Final[list[AlertSound | AlertSpeech]] = [
        AlertSound(id="sn_fanfare", name="Fanfare", asset="fanfare"),
        AlertSpeech(id="sn_speech", name="Read", text="{user} cheered"),
    ]
    if draft:
        audio.append(AlertSound(id="sn_gone", name="Gone", asset="gone"))
    return AlertDocument(
        id="al_cheers",
        name="Cheers",
        trigger=EventTrigger(event=TwitchEventKind.CHEER),
        variants=[
            Variant(
                id="va_otherwise",
                label="Otherwise",
                scene=Scene(elements=[elements[0], grouped, *elements[2:]]),
                audio=audio,
            )
        ],
    )


_TEMPLATE: Final = StageTemplate(
    name="sub-card",
    root=GroupNode(children=[GifNode(asset="sparkle"), TextNode(text="{text}", font="comic")]),
    sounds=[SoundCue(asset="chime", at_ms=200)],
)

_SCRIPTS: Final = {
    # Names in calls that take an asset, in a comment, in a chat message and in a `match`.
    "follow_alert": """\
// Plays "chime" for every follow.
function main(trigger: Trigger) {
    sound.play("chime");
    let party = overlay.asset_length("Party") ?? 0s;
    chat.send("chime time! {party}");
    sound.play("missing");
    sound.play("pop");
}
""",
    "by_name": """\
function main(trigger: Trigger) {
    let found = parse<Asset>("fanfare");
    if found != none { sound.play(found ?? "pop"); }
}
""",
    "broken": "function main( {",
    "no_assets": 'function main() { chat.send("hi"); }\n',
}


@pytest.fixture
def database_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path: Final = tmp_path / "database.sqlite"
    monkeypatch.setenv(DATABASE_FILE_ENV_VARIABLE, str(path))
    # The migration of #348 copies the bundled assets' files.
    monkeypatch.setattr(constants, "STAGE_ASSETS_DIRECTORY", tmp_path / "stage-assets")
    return path


@pytest.fixture
def config() -> Config:
    # Without an ini file: the migrations' env.py would reconfigure the logging otherwise.
    config: Final = Config()
    config.set_main_option("script_location", str(_MIGRATIONS))
    return config


def _revision(connection: sqlite3.Connection, number: int, parent: int | None, published: bool, data: str) -> None:
    connection.execute(
        """INSERT INTO stage_alert_revision (alert_id, revision, parent_revision, document_json, operation_json,
        author, is_published, created_at) VALUES ('al_cheers', ?, ?, ?, '{"op": "add_sound"}', 'ui', ?, ?)""",
        (number, parent, data, published, _NOW),
    )


@pytest.fixture
def connection(database_file: Path, config: Config) -> Iterator[sqlite3.Connection]:
    command.upgrade(config, _BEFORE)
    connection = sqlite3.connect(database_file)
    for name, kind in _UPLOADS:
        connection.execute(
            """INSERT INTO stageasset (name, kind, filename, size_bytes, description, uploaded_at, length_ms,
            length_measured, sha256) VALUES (?, ?, ?, 10, '', ?, 1500, 1, ?)""",
            (name, kind, f"{name}.bin", _NOW, f"hash-{name}"),
        )
    published: Final = _document(draft=False).model_dump_json()
    draft: Final = _document(draft=True).model_dump_json()
    connection.execute(
        """INSERT INTO stage_alert (id, name, event_kind, draft_json, draft_revision, published_json,
        published_revision, created_at, updated_at) VALUES ('al_cheers', 'Cheers', 'cheer', ?, 4, ?, 2, ?, ?)""",
        (draft, published, _NOW, _NOW),
    )
    _revision(connection, 1, None, False, published)  # Undo history, never published.
    _revision(connection, 2, 1, True, published)  # Published.
    _revision(connection, 3, 2, False, draft)  # Undo history.
    _revision(connection, 4, 3, False, draft)  # The draft is here.
    _revision(connection, 5, 4, False, draft)  # Redo history.
    connection.execute(
        "INSERT INTO stage_template (name, data, created_at, updated_at) VALUES ('sub-card', ?, ?, ?)",
        (_TEMPLATE.model_dump_json(), _NOW, _NOW),
    )
    connection.execute("INSERT INTO soundboardcommand (name, filename, volume) VALUES ('chime', 'clip.mp3', 1.0)")
    for name, source in _SCRIPTS.items():
        connection.execute(
            "INSERT INTO script (name, source_code, is_code_public, language_version) VALUES (?, ?, 1, 3)",
            (name, source),
        )
    connection.execute("UPDATE script SET legacy_source = ? WHERE name = 'follow_alert'", ("sound_play('chime')",))
    connection.commit()
    yield connection
    connection.close()


def _ids(connection: sqlite3.Connection) -> dict[str, str]:
    return {name: asset_id for asset_id, name in connection.execute("SELECT id, name FROM stageasset")}


def _source(connection: sqlite3.Connection, name: str) -> str:
    return cast(str, connection.execute("SELECT source_code FROM script WHERE name = ?", (name,)).fetchone()[0])


def _references(data: str) -> list[str]:
    found: list[str] = []
    convert_references(json.loads(data), lambda _: None, found)
    return found


def test_assets_get_ids_and_every_stored_reference_uses_them(
    connection: sqlite3.Connection, config: Config, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        command.upgrade(config, _REVISION)

    ids: Final = _ids(connection)
    assert set(ids) == {"sparkle", "chime", "pop", "fanfare", "comic", "party", "logo"}
    assert (ids["sparkle"], ids["chime"], ids["pop"]) == ("as_sparkle", "as_chime", "as_pop")
    assert all(_ID.match(ids[name]) for name, _ in _UPLOADS)
    assert len(set(ids.values())) == len(ids)
    # The rest of each asset is kept; the name stays unique.
    assert connection.execute(
        "SELECT kind, filename, length_ms, sha256 FROM stageasset WHERE name = 'party'"
    ).fetchone() == (
        "gif",
        "party.bin",
        1500,
        "hash-party",
    )
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "INSERT INTO stageasset (id, name, kind, filename, size_bytes, description, uploaded_at) "
            + "VALUES ('as_other', 'party', 'gif', 'x', 1, '', ?)",
            (_NOW,),
        )

    # Alerts: the draft, the published version and the revisions kept are converted; nothing else changes.
    draft_json, published_json = connection.execute(
        "SELECT draft_json, published_json FROM stage_alert WHERE id = 'al_cheers'"
    ).fetchone()
    expected_published: Final = [ids["party"], ids["logo"], ids["comic"], ids["fanfare"]]
    assert _references(published_json) == expected_published
    assert _references(draft_json) == [*expected_published, "gone"]  # No asset is named "gone".
    draft: Final = AlertDocument.model_validate_json(draft_json)
    assert draft.model_dump(exclude={"variants"}) == _document(draft=True).model_dump(exclude={"variants"})
    assert draft.variants[0].scene.elements[3].node == TextNode(text="hi", font="sans")
    assert draft.variants[0].audio[1] == _document(draft=True).variants[0].audio[1]

    # The undo/redo history that was never published is gone (the draft's own revision stays).
    revisions: Final = connection.execute(
        "SELECT revision, parent_revision, is_published, document_json FROM stage_alert_revision ORDER BY revision"
    ).fetchall()
    assert [(number, parent, published) for number, parent, published, _ in revisions] == [(2, None, 1), (4, None, 0)]
    assert _references(revisions[0][3]) == expected_published
    assert revisions[1][3] == draft_json

    # The stored template.
    (template,) = connection.execute("SELECT data FROM stage_template").fetchone()
    assert StageTemplate.model_validate_json(template) == StageTemplate(
        name="sub-card",
        root=GroupNode(children=[GifNode(asset="as_sparkle"), TextNode(text="{text}", font=ids["comic"])]),
        sounds=[SoundCue(asset="as_chime", at_ms=200)],
    )

    # Scripts: names where an asset is expected become IDs with the name as a comment; nothing else changes.
    assert (
        _source(connection, "follow_alert")
        == f"""\
// Plays "chime" for every follow.
function main(trigger: Trigger) {{
    sound.play("as_chime" /* chime */);
    let party = overlay.asset_length("{ids["party"]}" /* party */) ?? 0s;
    chat.send("chime time! {{party}}");
    sound.play("missing");
    sound.play("as_pop" /* pop */);
}}
"""
    )
    assert _source(connection, "by_name") == _SCRIPTS["by_name"].replace('"pop"', '"as_pop" /* pop */')
    assert _source(connection, "broken") == _SCRIPTS["broken"]
    assert _source(connection, "no_assets") == _SCRIPTS["no_assets"]
    legacy: Final = connection.execute("SELECT legacy_source FROM script WHERE name = 'follow_alert'").fetchone()
    assert legacy == ("sound_play('chime')",)
    # The soundboard has no asset references.
    assert connection.execute("SELECT name, filename FROM soundboardcommand").fetchall() == [("chime", "clip.mp3")]

    # What couldn't be converted is logged once, without code.
    messages: Final = [record.getMessage() for record in caplog.records]
    for expected in (
        "Alert 'Cheers' (draft): no asset is 'gone', so the reference stays as it is.",
        'Script follow_alert: line 6: no asset is named "missing".',
        'Script by_name: line 2: "fanfare" is an asset\'s name, but not where an asset is expected.',
        "Script broken: it doesn't parse, so its asset names weren't looked for.",
        "Deleted 3 unpublished undo/redo revision(s) of alerts.",
    ):
        assert expected in messages, messages
    assert messages.count("Alert 'Cheers' (draft): no asset is 'gone', so the reference stays as it is.") == 1


def test_the_downgrade_brings_the_names_back(connection: sqlite3.Connection, config: Config) -> None:
    before: Final = dict(connection.execute("SELECT name, source_code FROM script").fetchall())
    command.upgrade(config, _REVISION)
    connection.execute("UPDATE stageasset SET name = 'party-time' WHERE name = 'party'")  # Renamed meanwhile.
    connection.commit()

    command.downgrade(config, _BEFORE)

    assert {row[1] for row in connection.execute("PRAGMA table_info(stageasset)")} == {
        "name",
        "kind",
        "filename",
        "size_bytes",
        "description",
        "uploaded_at",
        "length_ms",
        "length_measured",
        "sha256",
    }
    (draft_json,) = connection.execute("SELECT draft_json FROM stage_alert").fetchone()
    assert _references(draft_json) == ["party-time", "logo", "comic", "fanfare", "gone"]
    (template,) = connection.execute("SELECT data FROM stage_template").fetchone()
    assert _references(template) == ["sparkle", "comic", "chime"]
    after: Final = dict(connection.execute("SELECT name, source_code FROM script").fetchall())
    assert after["follow_alert"] == before["follow_alert"].replace('"Party"', '"party-time"')
    assert after["by_name"] == before["by_name"]
    # The deleted history doesn't come back.
    assert [row[0] for row in connection.execute("SELECT revision FROM stage_alert_revision")] == [2, 4]


def test_rewriting_a_script_only_touches_literals_where_an_asset_is_expected() -> None:
    ids: Final = {"chime": "as_111111", "pop": "as_222222"}
    rewritten: Final = rewrite_script('function main() { sound.play("Chime"); chat.send("pop"); }', ids)
    assert rewritten.source == 'function main() { sound.play("as_111111" /* chime */); chat.send("pop"); }'
    assert rewritten.rewritten == ("chime",)
    assert rewritten.problems == ('line 1: "pop" is an asset\'s name, but not where an asset is expected',)
    # IDs stay; a `match` pattern that is a name is reported.
    assert rewrite_script('function main() { sound.play("as_222222"); }', ids).source == (
        'function main() { sound.play("as_222222"); }'
    )
    matched: Final = rewrite_script('function f(s: String) { match s { "pop" => {} _ => {} } }', ids)
    assert matched.problems == ('line 1: the pattern "pop" is an asset\'s name',)
    # The downgrade turns IDs of existing assets back into names.
    assert restore_script(rewritten.source, {"as_111111": "chime"}) == (
        'function main() { sound.play("chime"); chat.send("pop"); }'
    )
    assert restore_script('sound.play("as_999999");', {}) == 'sound.play("as_999999");'
