"""Tests for publishing alerts (#609, #349): publish writes the generated v3 event script and the templates (checked
first; a check error or a missing developer flag writes nothing), enable/disable switches the script, delete removes
script and templates, "convert to script" makes them ordinary, the editors refuse to save or delete a script an alert
manages, and the migration that adds `script.managed_by_alert_id`."""

import asyncio
import sqlite3
from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import Final
from typing import cast
from unittest.mock import ANY

import pytest
from alembic import command
from alembic.config import Config
from sqlmodel import SQLModel

from chatbot2k import event_script_editing
from chatbot2k.alerts.operations import OperationError
from chatbot2k.alerts.publish import ALERTS_FLAG_NEEDED
from chatbot2k.alerts.publish import AlertPublisher
from chatbot2k.alerts.publish import PublishError
from chatbot2k.alerts.service import AlertService
from chatbot2k.config import ALERTS_ENV_VARIABLE
from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE
from chatbot2k.config import SCRIPTING_V3_ENV_VARIABLE
from chatbot2k.config import is_alerts_enabled
from chatbot2k.database.engine import Database
from chatbot2k.event_script_editing import EventScriptError
from chatbot2k.event_script_editing import EventScriptForm
from chatbot2k.script_versions import V3SaveError
from chatbot2k.script_versions import check_v3_script
from chatbot2k.script_versions import compiled_v3_script
from chatbot2k.script_versions import managed_by_alert_message
from chatbot2k.scripting.catalogue.triggers import TriggerKind as V3TriggerKind
from chatbot2k.scripting.runtime.runs import V3Script
from chatbot2k.stage.stored_templates import create_stored_template
from chatbot2k.stage.templates import GroupNode
from chatbot2k.stage.templates import StageTemplate
from chatbot2k.stage.templates import find_template
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from test.scripting.test_language_version import _AppState  # pyright: ignore[reportPrivateUsage]
from test.test_alerts_service import counting_ids
from test.test_alerts_service import create
from test.test_alerts_service import edit
from test.test_alerts_service import otherwise
from test.test_alerts_service import run

_NOW: Final = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    database.store_configuration_setting(ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT, "5")
    yield database


@pytest.fixture
def app_state(database: Database) -> _AppState:
    return _AppState(database)


@pytest.fixture(autouse=True)
def flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """The developer flags are on unless a test turns one off."""
    monkeypatch.setenv(SCRIPTING_V3_ENV_VARIABLE, "1")
    monkeypatch.setenv(ALERTS_ENV_VARIABLE, "1")


@pytest.fixture
def service(database: Database, app_state: _AppState) -> AlertService:
    context: Final = counting_ids()
    return AlertService(database, context=lambda: context, now=lambda: _NOW, publisher=AlertPublisher(app_state))


def _cheers(service: AlertService) -> str:
    """The alert "Cheers": a "100+ bits" variant and the "Otherwise" one, each with a text."""
    alert: Final = create(service)
    fallback: Final = otherwise(service, alert)
    edit(service, alert, "add_element", variant=fallback, kind="text", props={"text": "{user} cheered {bits} bits"})
    big: Final = edit(service, alert, "add_variant", copy_from=fallback, label="Big").created
    assert big is not None
    edit(service, alert, "set_conditions", variant=big, when=[{"field": "bits", "op": ">=", "value": 100}])
    return alert


def _publish(service: AlertService, alert: str) -> str:
    result: Final = edit(service, alert, "publish")
    assert result.data == {"script": ANY}
    script: Final[object] = cast(dict[str, object], result.data)["script"]
    assert isinstance(script, str)
    return script


def _managed_templates(database: Database, alert: str) -> list[str]:
    return [template.name for template in database.get_stored_templates() if template.managed_by_alert_id == alert]


# --- Publish ---


def test_publish_writes_the_checked_script_and_the_templates(
    service: AlertService, database: Database, app_state: _AppState
) -> None:
    alert: Final = _cheers(service)
    name: Final = _publish(service, alert)
    assert name == "alert_cheers"
    script: Final = database.get_script(name)
    assert script is not None
    assert script.language_version == 3
    assert script.managed_by_alert_id == alert
    assert not script.is_code_public
    assert (script.run_mode, script.lane) == ("queue", "alerts")
    assert script.source_code.startswith('// Generated from the alert "Cheers".')
    assert 'overlay.show_texts("alert-cheers-big"' in script.source_code
    triggers: Final = database.get_script_triggers(name)
    assert [(trigger.kind, trigger.argument) for trigger in triggers] == [("event", "cheer")]
    assert sorted(_managed_templates(database, alert)) == ["alert-cheers-big", "alert-cheers-otherwise"]
    template: Final = find_template("alert-cheers-big", database)
    assert template is not None and template.enter == "none"
    assert isinstance(compiled_v3_script(app_state, script), V3Script)
    row: Final = database.get_stage_alert(alert)
    assert row is not None and row.script_name == name and row.published_revision == row.draft_revision


def test_publishing_again_replaces_code_and_templates_and_keeps_name_and_switch(
    service: AlertService, database: Database
) -> None:
    alert: Final = _cheers(service)
    name: Final = _publish(service, alert)
    edit(service, alert, "set_enabled", enabled=False)
    big: Final = service.draft(alert)[0].variants[0].id
    edit(service, alert, "remove_variant", variant=big)
    edit(service, alert, "rename_alert", name="Bits")
    edit(service, alert, "set_lane", lane="other", run_mode="parallel")
    assert _publish(service, alert) == name
    script: Final = database.get_script(name)
    assert script is not None
    assert script.is_switched_off
    assert (script.run_mode, script.lane) == ("parallel", None)
    assert "alert-cheers-big" not in script.source_code
    assert _managed_templates(database, alert) == ["alert-bits-otherwise"]
    assert find_template("alert-cheers-big", database) is None


def test_names_taken_by_other_scripts_and_templates_are_avoided(service: AlertService, database: Database) -> None:
    database.add_event_script(name="alert_cheers", source_code="", script_json="", stores=[], event_kinds=["follow"])
    create_stored_template(database, StageTemplate(name="alert-cheers-otherwise", root=GroupNode()))
    alert: Final = _cheers(service)
    assert _publish(service, alert) == "alert_cheers_2"
    assert sorted(_managed_templates(database, alert)) == ["alert-cheers-big", "alert-cheers-otherwise-2"]
    mine: Final = database.get_stored_template("alert-cheers-otherwise")
    assert mine is not None and mine.managed_by_alert_id is None


def test_a_check_error_blocks_publishing_and_nothing_is_written(service: AlertService, database: Database) -> None:
    alert: Final = _cheers(service)
    edit(service, alert, "set_layer", layer="Gone")  # No such layer: the checker refuses the name.
    with pytest.raises(PublishError, match="can't be published") as raised:
        edit(service, alert, "publish")
    assert raised.value.diagnostics
    assert database.get_scripts() == []
    assert database.get_stored_templates() == []
    row: Final = database.get_stage_alert(alert)
    assert row is not None and row.published_json is None and row.script_name is None


def test_publishing_needs_the_developer_flag(
    service: AlertService, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    alert: Final = _cheers(service)
    monkeypatch.delenv(ALERTS_ENV_VARIABLE)
    with pytest.raises(OperationError, match=ALERTS_FLAG_NEEDED):
        edit(service, alert, "publish")
    assert database.get_scripts() == []
    assert database.get_stored_templates() == []


def test_converting_needs_the_developer_flag(
    service: AlertService, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    alert: Final = _cheers(service)
    name: Final = _publish(service, alert)
    monkeypatch.delenv(ALERTS_ENV_VARIABLE)
    with pytest.raises(OperationError, match=ALERTS_FLAG_NEEDED):
        edit(service, alert, "convert_to_script")
    assert database.get_stage_alert(alert) is not None
    script: Final = database.get_script(name)
    assert script is not None and script.managed_by_alert_id == alert


@pytest.mark.parametrize(
    ("value", "enabled"), [("1", True), ("true", True), ("TRUE ", True), ("0", False), ("", False)]
)
def test_the_developer_flag_is_read_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, value: str, enabled: bool
) -> None:
    monkeypatch.setenv(ALERTS_ENV_VARIABLE, value)
    assert is_alerts_enabled() is enabled


# --- Enable, delete ---


def test_enabling_switches_the_script(service: AlertService, database: Database) -> None:
    alert: Final = _cheers(service)
    with pytest.raises(OperationError, match="publish it first"):
        edit(service, alert, "set_enabled", enabled=False)
    assert run(service, "list_alerts").data[0]["is_enabled"] is None
    name: Final = _publish(service, alert)
    edit(service, alert, "set_enabled", enabled=False)
    script = database.get_script(name)
    assert script is not None and script.is_switched_off
    summary: Final = run(service, "list_alerts").data[0]
    assert (summary["script"], summary["is_enabled"]) == (name, False)
    edit(service, alert, "set_enabled", enabled=True)
    script = database.get_script(name)
    assert script is not None and not script.is_switched_off


def test_deleting_an_alert_deletes_its_script_and_templates(
    service: AlertService, database: Database, app_state: _AppState
) -> None:
    create_stored_template(database, StageTemplate(name="mine", root=GroupNode()))
    alert: Final = _cheers(service)
    name: Final = _publish(service, alert)
    assert app_state.v3_scripts.cached(name) is not None
    edit(service, alert, "delete_alert")
    assert database.get_stage_alert(alert) is None
    assert database.get_script(name) is None
    assert database.get_script_triggers(name) == []
    assert [template.name for template in database.get_stored_templates()] == ["mine"]
    assert app_state.v3_scripts.cached(name) is None


# --- Convert ---


def test_converting_makes_the_script_and_templates_ordinary(
    service: AlertService, database: Database, app_state: _AppState
) -> None:
    alert: Final = _cheers(service)
    with pytest.raises(OperationError, match="never been published"):
        edit(service, alert, "convert_to_script")
    name: Final = _publish(service, alert)
    edit(service, alert, "rename_alert", name="Unpublished")
    result: Final = edit(service, alert, "convert_to_script")
    assert result.data == {"script": name}
    assert result.warnings == ("The draft's unpublished changes were dropped.",)
    assert database.get_stage_alert(alert) is None
    assert database.get_stage_alert_revisions(alert) == []
    script: Final = database.get_script(name)
    assert script is not None and script.managed_by_alert_id is None
    assert script.source_code.startswith('// Converted from the alert "Cheers".')
    assert all(template.managed_by_alert_id is None for template in database.get_stored_templates())
    assert len(database.get_stored_templates()) == 2
    # Now an ordinary script: the editor saves it.
    form: Final = EventScriptForm(
        name=name, event_kinds=("cheer",), source_code="function main() {}\n", run_mode="parallel", new_language=True
    )
    asyncio.run(event_script_editing.update(app_state, name, form))
    saved: Final = database.get_script(name)
    assert saved is not None and saved.source_code == "function main() {}\n"


# --- Read-only in the editors ---


def test_the_editors_refuse_to_save_or_delete_a_managed_script(
    service: AlertService, database: Database, app_state: _AppState
) -> None:
    alert: Final = _cheers(service)
    name: Final = _publish(service, alert)
    source: Final = database.get_script(name)
    assert source is not None
    form: Final = EventScriptForm(
        name=name, event_kinds=("cheer",), source_code="function main() {}\n", run_mode="parallel", new_language=True
    )
    with pytest.raises(EventScriptError) as raised:
        asyncio.run(event_script_editing.update(app_state, name, form))
    assert raised.value.errors["source"] == managed_by_alert_message(name)
    with pytest.raises(EventScriptError, match="read-only"):
        event_script_editing.delete(app_state, name)
    with pytest.raises(V3SaveError, match="read-only"):
        check_v3_script(app_state, name, "function main() {}\n", [V3TriggerKind.CHEER])
    unchanged: Final = database.get_script(name)
    assert unchanged is not None and unchanged.source_code == source.source_code
    assert unchanged.run_mode == "queue"
    assert [trigger.argument for trigger in database.get_script_triggers(name)] == ["cheer"]


# --- The migration ---

_BEFORE: Final = "a3e7c1f5b9d2"
_REVISION: Final = "b4f8d2a6c0e3"
_MIGRATIONS: Final = Path(__file__).resolve().parents[2] / "migrations"


def test_the_migration_adds_the_column_and_keeps_the_scripts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path: Final = tmp_path / "database.sqlite"
    monkeypatch.setenv(DATABASE_FILE_ENV_VARIABLE, str(path))
    config: Final = Config()
    config.set_main_option("script_location", str(_MIGRATIONS))
    command.upgrade(config, _BEFORE)
    with sqlite3.connect(path) as connection:
        connection.execute("INSERT INTO script (name, source_code, script_json) VALUES ('mine', 'code', '{}')")
        connection.execute(
            "INSERT INTO scripttrigger (id, script_name, kind, argument) VALUES ('t1', 'mine', 'event', 'follow')"
        )
    command.upgrade(config, _REVISION)
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT name, managed_by_alert_id FROM script").fetchall() == [("mine", None)]
        assert connection.execute("SELECT id FROM scripttrigger").fetchall() == [("t1",)]
    command.downgrade(config, _BEFORE)
    with sqlite3.connect(path) as connection:
        columns = [row[1] for row in connection.execute("PRAGMA table_info(script)")]
        assert "managed_by_alert_id" not in columns
        assert connection.execute("SELECT name, source_code FROM script").fetchall() == [("mine", "code")]
        assert connection.execute("SELECT id FROM scripttrigger").fetchall() == [("t1",)]
