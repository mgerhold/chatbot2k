"""Tests for the alert service (#580, #349): permissions, the revision check, creating and copying alerts, drafts and
publishing, the history (undo and redo as a pointer, branches, restore, discard), the snapshot cap (the last 100 plus
every published revision), queries, and the migration that adds the tables."""

import sqlite3
from collections.abc import Iterator
from collections.abc import Set as AbstractSet
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.config import Config
from sqlmodel import SQLModel

from chatbot2k.alerts.operations import OPERATIONS
from chatbot2k.alerts.operations import Actor
from chatbot2k.alerts.operations import AlertPermission
from chatbot2k.alerts.operations import Author
from chatbot2k.alerts.operations import EditContext
from chatbot2k.alerts.operations import OperationError
from chatbot2k.alerts.operations import permits
from chatbot2k.alerts.service import MAX_REVISIONS
from chatbot2k.alerts.service import AlertService
from chatbot2k.alerts.service import OperationRequest
from chatbot2k.alerts.service import OperationResult
from chatbot2k.alerts.service import PermissionDenied
from chatbot2k.alerts.service import RevisionConflict
from chatbot2k.alerts.service import UnknownAlert
from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE
from chatbot2k.database.engine import Database
from chatbot2k.stage.stored_templates import create_stored_template
from chatbot2k.stage.stored_templates import update_stored_template
from chatbot2k.stage.templates import GroupNode
from chatbot2k.stage.templates import StageTemplate
from chatbot2k.stage.templates import TextNode

_NOW: Final = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
BROADCASTER: Final = Actor(user_id="1", is_broadcaster=True)
MODERATOR: Final = Actor(user_id="2", is_broadcaster=False)


def counting_ids() -> EditContext:
    """IDs `al_1`, `va_2`, … (unique per service, like the random ones)."""
    counter = iter(range(1, 1_000_000))

    def new_id(prefix: str, taken: AbstractSet[str]) -> str:
        while True:
            candidate = f"{prefix}_{next(counter)}"
            if candidate not in taken:
                return candidate

    return EditContext(new_id=new_id)


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


@pytest.fixture
def service(database: Database) -> AlertService:
    context: Final = counting_ids()
    return AlertService(database, context=lambda: context, now=lambda: _NOW)


def run(
    service: AlertService,
    op: str,
    alert: str | None = None,
    base_revision: int | None = None,
    actor: Actor = BROADCASTER,
    **args: object,
) -> OperationResult:
    return service.execute(actor, OperationRequest(op=op, alert=alert, base_revision=base_revision, args=args))


def create(service: AlertService, name: str = "Cheers", event: str = "cheer") -> str:
    result: Final = run(service, "create_alert", name=name, event=event)
    assert result.alert is not None
    return result.alert


def edit(service: AlertService, alert: str, op: str, **args: object) -> OperationResult:
    """Runs an operation from the draft's current revision."""
    _, revision = service.draft(alert)
    return service.execute(BROADCASTER, OperationRequest(op=op, alert=alert, base_revision=revision, args=args))


def otherwise(service: AlertService, alert: str) -> str:
    return service.draft(alert)[0].otherwise.id


# --- Permissions ---


def test_every_permission_is_the_broadcasters_only_for_now() -> None:
    for permission in AlertPermission:
        assert permits(permission, BROADCASTER)
        assert not permits(permission, MODERATOR)
        assert permits(permission, Actor(user_id="1", is_broadcaster=True, author=Author.MCP))


def test_the_permission_keys_are_the_named_ones() -> None:
    assert {permission.value for permission in AlertPermission} == {
        "alerts.view",
        "alerts.edit",
        "alerts.preview",
        "alerts.publish",
        "alerts.test_on_stream",
        "alerts.convert",
    }


@pytest.mark.parametrize("op", sorted(OPERATIONS))
def test_every_operation_is_refused_without_its_permission(service: AlertService, op: str) -> None:
    with pytest.raises(PermissionDenied, match=OPERATIONS[op].permission.value):
        run(service, op, "al_1", 1, actor=MODERATOR)


def test_publishing_and_deleting_need_alerts_publish() -> None:
    assert OPERATIONS["publish"].permission == AlertPermission.PUBLISH
    assert OPERATIONS["delete_alert"].permission == AlertPermission.PUBLISH
    assert OPERATIONS["get_alert"].permission == AlertPermission.VIEW
    assert OPERATIONS["set_text"].permission == AlertPermission.EDIT
    assert OPERATIONS["undo"].permission == AlertPermission.EDIT


# --- The envelope ---


def test_an_unknown_operation_is_refused(service: AlertService) -> None:
    with pytest.raises(OperationError, match="no operation 'explode'"):
        run(service, "explode")


def test_the_envelope_is_checked(service: AlertService) -> None:
    alert: Final = create(service)
    with pytest.raises(OperationError, match="needs the alert's ID"):
        run(service, "rename_alert", None, 1, name="X")
    with pytest.raises(OperationError, match="needs the revision"):
        run(service, "rename_alert", alert, None, name="X")
    with pytest.raises(OperationError, match="takes no alert"):
        run(service, "create_alert", alert, name="X", event="follow")
    with pytest.raises(UnknownAlert):
        run(service, "rename_alert", "al_404", 1, name="X")
    with pytest.raises(OperationError, match="name"):
        run(service, "rename_alert", alert, 1, name="")
    with pytest.raises(OperationError, match="Extra inputs"):
        run(service, "rename_alert", alert, 1, name="X", colour="red")


# --- Creating and copying ---


def test_a_new_alert_has_one_otherwise_variant(service: AlertService, database: Database) -> None:
    result: Final = run(service, "create_alert", name="Cheers", event="cheer")
    assert result.revision == 1
    assert result.created == result.alert
    assert result.alert is not None
    document, revision = service.draft(result.alert)
    assert revision == 1
    assert document.name == "Cheers"
    assert document.event.value == "cheer"
    assert [variant.label for variant in document.variants] == ["Otherwise"]
    assert document.lane.name == "alerts"
    assert document.lane.run_mode.value == "queue"
    row: Final = database.get_stage_alert(result.alert)
    assert row is not None
    assert row.event_kind == "cheer"
    assert row.published_json is None


def test_alert_names_are_unique_case_ignored(service: AlertService) -> None:
    alert: Final = create(service, "Cheers")
    with pytest.raises(OperationError, match="already is an alert named"):
        create(service, "cheers")
    other: Final = create(service, "Follows", "follow")
    with pytest.raises(OperationError, match="already is an alert named"):
        edit(service, other, "rename_alert", name="CHEERS")
    edit(service, alert, "rename_alert", name="Big cheers")
    assert service.draft(alert)[0].name == "Big cheers"


def test_duplicating_copies_the_draft_under_new_ids(service: AlertService) -> None:
    alert: Final = create(service)
    edit(service, alert, "add_variant", label="Big")
    big: Final = service.draft(alert)[0].variants[0].id
    edit(service, alert, "set_conditions", variant=big, when=[{"field": "bits", "op": ">=", "value": 100}])
    edit(service, alert, "add_element", variant=big, kind="text", props={"text": "{user}: {bits} bits"})
    result: Final = run(service, "duplicate_alert", alert, name="Cheers 2")
    assert result.alert is not None
    copy, revision = service.draft(result.alert)
    original, _ = service.draft(alert)
    assert revision == 1
    assert copy.id != original.id
    assert [variant.id for variant in copy.variants] != [variant.id for variant in original.variants]
    assert copy.variants[0].scene == original.variants[0].scene
    assert copy.variants[0].when == original.variants[0].when


def test_duplicating_to_another_event_drops_what_doesnt_fit(service: AlertService) -> None:
    alert: Final = create(service)
    edit(service, alert, "add_variant", label="Big")
    document = service.draft(alert)[0]
    big: Final = document.variants[0].id
    edit(service, alert, "set_conditions", variant=big, when=[{"field": "bits", "op": ">=", "value": 100}])
    edit(service, alert, "add_element", variant=big, kind="text", props={"text": "{user} cheered {bits} {{bits}}!"})
    edit(service, alert, "add_speech", variant=big, text="{message}", only_with_message=True)
    edit(service, alert, "set_chat_message", variant=big, text="Thanks {user}!")
    result: Final = run(service, "duplicate_alert", alert, name="Raids", event="raid")
    assert result.alert is not None
    copy: Final = service.draft(result.alert)[0]
    assert copy.event.value == "raid"
    variant: Final = copy.variants[0]
    assert variant.when == []
    text: Final = variant.scene.elements[0].node
    assert isinstance(text, TextNode)
    assert text.text == "{user} cheered  {{bits}}!"
    # The TTS only read the message, which raids don't have: it's gone.
    assert variant.audio == []
    assert variant.chat == "Thanks {user}!"
    assert any("conditions" in warning for warning in result.warnings)
    assert any("placeholders" in warning for warning in result.warnings)
    assert any("no conditions" in warning for warning in result.warnings)


# --- The revision check ---


def test_every_change_needs_the_current_revision(service: AlertService) -> None:
    alert: Final = create(service)
    assert run(service, "rename_alert", alert, 1, name="A").revision == 2
    with pytest.raises(RevisionConflict) as conflict:
        run(service, "rename_alert", alert, 1, name="B")
    assert conflict.value.current_revision == 2
    assert service.draft(alert)[0].name == "A"
    with pytest.raises(RevisionConflict):
        run(service, "undo", alert, 1)
    with pytest.raises(RevisionConflict):
        run(service, "publish", alert, 3)
    with pytest.raises(RevisionConflict):
        run(service, "delete_alert", alert, 1)


def test_two_editors_working_on_the_same_revision(service: AlertService) -> None:
    alert: Final = create(service)
    variant: Final = otherwise(service, alert)
    # Both tabs loaded revision 1; the first one's change wins, the second one has to reload.
    run(service, "add_element", alert, 1, variant=variant, kind="rect")
    with pytest.raises(RevisionConflict, match="revision 2"):
        run(service, "add_element", alert, 1, variant=variant, kind="text")
    assert len(service.draft(alert)[0].otherwise.scene.elements) == 1


def test_a_refused_operation_changes_nothing(service: AlertService) -> None:
    alert: Final = create(service)
    with pytest.raises(OperationError, match="no placeholder"):
        edit(service, alert, "set_chat_message", variant=otherwise(service, alert), text="{viewers}")
    assert service.draft(alert)[1] == 1


# --- History ---


def test_undo_and_redo_move_the_pointer(service: AlertService, database: Database) -> None:
    alert: Final = create(service, "A")
    edit(service, alert, "rename_alert", name="B")
    edit(service, alert, "rename_alert", name="C")
    assert run(service, "undo", alert, 3).revision == 2
    assert service.draft(alert)[0].name == "B"
    assert run(service, "undo", alert, 2).revision == 1
    assert service.draft(alert)[0].name == "A"
    with pytest.raises(OperationError, match="nothing to undo"):
        run(service, "undo", alert, 1)
    assert run(service, "redo", alert, 1).revision == 2
    assert run(service, "redo", alert, 2).revision == 3
    assert service.draft(alert)[0].name == "C"
    with pytest.raises(OperationError, match="nothing to redo"):
        run(service, "redo", alert, 3)
    # Undo and redo store no revisions of their own.
    assert len(database.get_stage_alert_revisions(alert)) == 3


def test_a_new_change_after_undo_loses_the_redo(service: AlertService) -> None:
    alert: Final = create(service, "A")
    edit(service, alert, "rename_alert", name="B")
    run(service, "undo", alert, 2)
    result: Final = run(service, "rename_alert", alert, 1, name="C")
    assert result.revision == 3
    with pytest.raises(OperationError, match="nothing to redo"):
        run(service, "redo", alert, 3)
    run(service, "undo", alert, 3)
    # Redo goes to the newest branch.
    assert run(service, "redo", alert, 1).revision == 3
    assert service.draft(alert)[0].name == "C"


def test_restore_revision_stores_an_old_draft_as_a_new_revision(service: AlertService) -> None:
    alert: Final = create(service, "A")
    edit(service, alert, "rename_alert", name="B")
    edit(service, alert, "rename_alert", name="C")
    result: Final = run(service, "restore_revision", alert, 3, revision=1)
    assert result.revision == 4
    assert service.draft(alert)[0].name == "A"
    assert run(service, "undo", alert, 4).revision == 3
    with pytest.raises(OperationError, match="isn't stored"):
        edit(service, alert, "restore_revision", revision=99)


def test_undo_refuses_to_take_a_name_another_alert_has_now(service: AlertService) -> None:
    alert: Final = create(service, "A")
    edit(service, alert, "rename_alert", name="B")
    create(service, "A", "follow")
    with pytest.raises(OperationError, match="Another alert is named 'A'"):
        run(service, "undo", alert, 2)
    assert service.draft(alert) == (service.draft(alert)[0], 2)


def test_publish_and_discard_the_draft(service: AlertService, database: Database) -> None:
    alert: Final = create(service, "A")
    with pytest.raises(OperationError, match="never been published"):
        edit(service, alert, "discard_draft")
    assert service.published(alert) is None
    result: Final = edit(service, alert, "publish")
    assert result.revision == 1
    assert result.warnings == ()
    published = service.published(alert)
    assert published is not None
    assert published.name == "A"
    assert "already published" in edit(service, alert, "publish").warnings[0]
    with pytest.raises(OperationError, match="no unpublished changes"):
        edit(service, alert, "discard_draft")
    edit(service, alert, "rename_alert", name="B")
    # The published version stays as it was while the draft changes.
    published = service.published(alert)
    assert published is not None
    assert published.name == "A"
    assert edit(service, alert, "discard_draft").revision == 3
    assert service.draft(alert)[0].name == "A"
    row: Final = database.get_stage_alert(alert)
    assert row is not None
    assert row.published_revision == 1


def test_the_history_keeps_the_last_100_and_every_published_revision(service: AlertService, database: Database) -> None:
    alert: Final = create(service, "Name 0")
    edit(service, alert, "publish")
    for index in range(1, 60):
        edit(service, alert, "rename_alert", name=f"Name {index}")
    edit(service, alert, "publish")  # Revision 60.
    for index in range(60, 150):
        edit(service, alert, "rename_alert", name=f"Name {index}")
    revisions: Final = [row.revision for row in database.get_stage_alert_revisions(alert)]
    assert revisions[0] == 150
    assert len(revisions) == MAX_REVISIONS + 1
    assert revisions[:MAX_REVISIONS] == list(range(150, 50, -1))
    assert revisions[-1] == 1  # Published.
    published: Final = {row.revision for row in database.get_stage_alert_revisions(alert) if row.is_published}
    assert published == {1, 60}
    # Undo stops where the history was cut.
    _, revision = service.draft(alert)
    for _ in range(MAX_REVISIONS - 1):
        revision = run(service, "undo", alert, revision).revision or 0
    assert revision == 51
    with pytest.raises(OperationError, match="nothing to undo"):
        run(service, "undo", alert, revision)
    # A pruned revision can't be restored, a published one can.
    with pytest.raises(OperationError, match="isn't stored"):
        run(service, "restore_revision", alert, revision, revision=30)
    assert run(service, "restore_revision", alert, revision, revision=1).revision == 151


def test_deleting_an_alert_deletes_its_history_and_templates(service: AlertService, database: Database) -> None:
    alert: Final = create(service)
    edit(service, alert, "rename_alert", name="B")
    template: Final = StageTemplate(name="alert-b", root=GroupNode())
    create_stored_template(database, template, now=_NOW)
    create_stored_template(database, StageTemplate(name="by-hand", root=GroupNode()), now=_NOW)
    with database._session() as session:  # type: ignore[reportPrivateUsage]
        row = session.get(type(database.get_stored_templates()[0]), "alert-b")
        assert row is not None
        row.managed_by_alert_id = alert
        session.add(row)
        session.commit()
    # A rename keeps the mark.
    update_stored_template(database, "alert-b", template.model_copy(update={"name": "alert-c"}), now=_NOW)
    stored = database.get_stored_template("alert-c")
    assert stored is not None
    assert stored.managed_by_alert_id == alert
    result: Final = edit(service, alert, "delete_alert")
    assert result.summary == "Deleted the alert 'B'"
    assert database.get_stage_alert(alert) is None
    assert database.get_stage_alert_revisions(alert) == []
    assert [row.name for row in database.get_stored_templates()] == ["by-hand"]


# --- Queries ---


def test_queries(service: AlertService) -> None:
    alert: Final = create(service, "Cheers")
    create(service, "Follows", "follow")
    edit(service, alert, "rename_alert", name="Big cheers")
    listed: Final = run(service, "list_alerts").data
    assert [(item["name"], item["event"], item["revision"]) for item in listed] == [
        ("Big cheers", "cheer", 2),
        ("Follows", "follow", 1),
    ]
    got: Final = run(service, "get_alert", alert).data
    assert got["document"]["name"] == "Big cheers"
    assert got["has_unpublished_changes"] is True
    old: Final = run(service, "get_alert", alert, revision=1).data
    assert old["document"]["name"] == "Cheers"
    history: Final = run(service, "list_revisions", alert).data
    assert [(item["revision"], item["op"], item["is_current"]) for item in history] == [
        (2, "rename_alert", True),
        (1, "create_alert", False),
    ]
    assert history[0]["summary"] == "Renamed the alert to 'Big cheers'"
    assert history[0]["author"] == "ui"
    names: Final = [item["name"] for item in run(service, "list_placeholders", event="cheer").data]
    assert names == ["user", "bits", "message"]
    fields: Final = run(service, "list_condition_fields", event="cheer").data
    assert [(item["name"], item["kind"]) for item in fields] == [
        ("is_anonymous", "flag"),
        ("bits", "number"),
        ("has_message", "flag"),
    ]
    assert fields[1]["operators"] == ["==", "!=", "<", "<=", ">", ">="]


def test_the_author_is_stored(service: AlertService) -> None:
    alert: Final = create(service)
    service.execute(
        Actor(user_id="1", is_broadcaster=True, author=Author.ASSISTANT),
        OperationRequest(op="rename_alert", alert=alert, base_revision=1, args={"name": "B"}),
    )
    authors: Final = [item["author"] for item in run(service, "list_revisions", alert).data]
    assert authors == ["assistant", "ui"]


# --- The migration ---

_BEFORE: Final = "d7a3e9c5f1b4"
_REVISION: Final = "e8b4f0a6c2d5"
_MIGRATIONS: Final = Path(__file__).resolve().parents[2] / "migrations"


def test_the_migration_adds_the_tables_and_keeps_stored_templates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path: Final = tmp_path / "database.sqlite"
    monkeypatch.setenv(DATABASE_FILE_ENV_VARIABLE, str(path))
    config: Final = Config()
    config.set_main_option("script_location", str(_MIGRATIONS))
    command.upgrade(config, _BEFORE)
    with sqlite3.connect(path) as connection:
        connection.execute(
            "INSERT INTO stage_template (name, data, created_at, updated_at) VALUES (?, ?, ?, ?)",
            ("mine", "{}", "2026-12-28", "2026-12-28"),
        )
    command.upgrade(config, _REVISION)
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT name, managed_by_alert_id FROM stage_template").fetchall() == [("mine", None)]
    # The models are those of the newest schema.
    command.upgrade(config, "head")
    database: Final = Database(path)
    service: Final = AlertService(database, context=counting_ids, now=lambda: _NOW)
    alert: Final = create(service)
    edit(service, alert, "rename_alert", name="B")
    assert service.draft(alert)[1] == 2
    command.downgrade(config, _BEFORE)
    with sqlite3.connect(path) as connection:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert "stage_alert" not in tables
        assert "stage_alert_revision" not in tables
        columns = [row[1] for row in connection.execute("PRAGMA table_info(stage_template)")]
        assert "managed_by_alert_id" not in columns
        assert connection.execute("SELECT name FROM stage_template").fetchall() == [("mine",)]
