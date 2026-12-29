"""Tests for the switch-over migration (#530, spec §9.1 step 3, `c7e1a5d9b3f2`) on a database with old-language
scripts built here (no production data): converted sources or override files, the old source, name and stores kept,
`PERMISSION` as the permission setting, store values, renames with what refers to the scripts, the trigger "called by
scripts", disabled scripts that don't compile, review notes, the bot running the result, and the downgrade."""

import asyncio
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Final
from typing import Optional

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE
from chatbot2k.database.engine import Database
from chatbot2k.script_versions import recompile_v3_scripts
from chatbot2k.scripting.migration.switch_over import OVERRIDES_ENV_VARIABLE
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from test.scripting.test_language_version import _AppState  # pyright: ignore[reportPrivateUsage]
from test.scripting.test_language_version import _send  # pyright: ignore[reportPrivateUsage]

_BEFORE: Final = "b4f8d2a6c0e3"
_REVISION: Final = "c7e1a5d9b3f2"
_MIGRATIONS: Final = Path(__file__).resolve().parents[2] / "migrations"

_COUNTER: Final = "PERMISSION moderator;\nSTORE count = 0;\ncount = count + 1;\nPRINT 'Count: ' + #count;"
_FOLLOW: Final = "LET who = event_user();\nchat.send('Welcome, ' + who + '!');"
_HELPER: Final = "PARAMS x;\nPRINT 'Hi ' + x;"
_CALLER: Final = "PERMISSION broadcaster;\nPRINT '!helper'('you');"
_LABEL: Final = "STORE label = 'x';\nPRINT label;"
_BROKEN: Final = "PRINT ;"
_NUMBER: Final = '{"kind": "number", "value": 5.0}'


@pytest.fixture
def database_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path: Final = tmp_path / "database.sqlite"
    monkeypatch.setenv(DATABASE_FILE_ENV_VARIABLE, str(path))
    monkeypatch.delenv(OVERRIDES_ENV_VARIABLE, raising=False)
    return path


@pytest.fixture
def config() -> Config:
    # Without an ini file: the migrations' env.py would reconfigure the logging otherwise.
    config: Final = Config()
    config.set_main_option("script_location", str(_MIGRATIONS))
    return config


@pytest.fixture
def connection(database_file: Path, config: Config) -> Iterator[sqlite3.Connection]:
    command.upgrade(config, _BEFORE)
    connection = sqlite3.connect(database_file, isolation_level=None)
    yield connection
    connection.close()


def _add_script(
    connection: sqlite3.Connection,
    name: str,
    source: str,
    triggers: list[tuple[str, Optional[str]]],
    *,
    language_version: int = 2,
    stores: Optional[dict[str, str]] = None,
) -> None:
    connection.execute(
        "INSERT INTO script (name, source_code, script_json, language_version) VALUES (?, ?, '{}', ?)",
        (name, source, language_version),
    )
    for index, (kind, argument) in enumerate(triggers):
        connection.execute(
            "INSERT INTO scripttrigger (id, script_name, kind, argument) VALUES (?, ?, ?, ?)",
            (f"{name}-{index}", name, kind, argument),
        )
    for store, value in (stores or {}).items():
        connection.execute(
            "INSERT INTO scriptstore (script_name, store_name, store_json, value_json) VALUES (?, ?, '{}', ?)",
            (name, store, value),
        )


def _old_scripts(connection: sqlite3.Connection) -> None:
    _add_script(connection, "counter", _COUNTER, [("command", "counter")], stores={"count": _NUMBER})
    _add_script(connection, "follow-alert", _FOLLOW, [("event", "follow")])
    _add_script(connection, "helper", _HELPER, [])
    _add_script(connection, "caller", _CALLER, [("command", "caller")])
    _add_script(connection, "a-b", _LABEL, [("command", "ab")], stores={"label": _NUMBER})
    _add_script(connection, "a_b", "PRINT 'second';", [("command", "ab2")])
    _add_script(connection, "broken", _BROKEN, [("command", "broken")])
    # Written in the new language already: stays as it is, and its name is taken.
    _add_script(
        connection,
        "follow_alert",
        'function main() { chat.send("Hi!"); }',
        [("event", "raid")],
        language_version=3,
    )
    connection.execute(
        "INSERT INTO twitcheventrecord (message_id, kind, occurred_at, raw_payload) "
        + "VALUES ('m1', 'follow', '2026-12-29 12:00:00', '{}')"
    )
    connection.execute(
        "INSERT INTO twitcheventscriptrun (message_id, script_name, started_at) "
        + "VALUES ('m1', 'follow-alert', '2026-12-29 12:00:00')"
    )


def _script(connection: sqlite3.Connection, name: str) -> dict[str, object]:
    cursor: Final = connection.execute("SELECT * FROM script WHERE name = ?", (name,))
    row: Final = cursor.fetchone()
    assert row is not None, name
    return dict(zip([column[0] for column in cursor.description], row, strict=True))


def _names(connection: sqlite3.Connection) -> list[str]:
    return [row[0] for row in connection.execute("SELECT name FROM script ORDER BY name")]


def _triggers(connection: sqlite3.Connection, name: str) -> list[tuple[str, Optional[str]]]:
    return connection.execute(
        "SELECT kind, argument FROM scripttrigger WHERE script_name = ? ORDER BY kind, argument", (name,)
    ).fetchall()


def _stores(connection: sqlite3.Connection, name: str) -> list[tuple[str, str]]:
    return connection.execute(
        "SELECT store_name, value_json FROM scriptstore WHERE script_name = ? ORDER BY store_name", (name,)
    ).fetchall()


def _notes(connection: sqlite3.Connection, name: str) -> list[str]:
    notes: Final = _script(connection, name)["migration_notes"]
    assert isinstance(notes, str)
    return json.loads(notes)


def _moderators_role_id(connection: sqlite3.Connection) -> int:
    return connection.execute("SELECT id FROM role WHERE key = 'Moderators'").fetchone()[0]


def test_there_is_one_head_and_it_comes_after_this_migration(config: Config) -> None:
    scripts: Final = ScriptDirectory.from_config(config)
    heads: Final = scripts.get_heads()
    assert len(heads) == 1
    assert _REVISION in {revision.revision for revision in scripts.walk_revisions(_REVISION, heads[0])}


def test_a_database_without_old_scripts_only_gets_the_columns(connection: sqlite3.Connection, config: Config) -> None:
    command.upgrade(config, _REVISION)
    columns: Final = {row[1] for row in connection.execute("PRAGMA table_info(script)")}
    assert {"legacy_source", "legacy_name", "legacy_stores", "migration_notes"} <= columns
    assert _names(connection) == []


def test_the_upgrade_converts_every_old_script(connection: sqlite3.Connection, config: Config) -> None:
    _old_scripts(connection)
    command.upgrade(config, _REVISION)
    assert _names(connection) == [
        "a_b",
        "a_b_2",
        "broken",
        "caller",
        "counter",
        "follow_alert",
        "follow_alert_2",
        "helper",
    ]
    counter: Final = _script(connection, "counter")
    assert counter["language_version"] == 3
    assert counter["source_code"] == (
        'store count: Int = 0;\n\nfunction main() {\n    count = count + 1;\n    chat.reply("Count: {count}");\n}\n'
    )
    assert counter["legacy_source"] == _COUNTER
    assert counter["legacy_name"] == "counter"
    assert json.loads(str(counter["legacy_stores"])) == [["count", "{}", _NUMBER]]
    assert counter["script_json"] == ""
    assert counter["compile_error"] is None
    # `PERMISSION moderator;`: the Moderators role, by its ID (#505 R9).
    assert counter["permission"] == f"role:{_moderators_role_id(connection)}"
    assert _stores(connection, "counter") == [("count", '{"type":"Int","value":5}')]
    assert "The store `count` holds numbers, which are all whole: its type is `Int`." in _notes(connection, "counter")
    assert _script(connection, "caller")["permission"] == "broadcaster"
    assert _script(connection, "follow_alert_2")["permission"] == "none"


def test_names_that_aren_t_snake_case_are_renamed_with_what_refers_to_them(
    connection: sqlite3.Connection, config: Config
) -> None:
    _old_scripts(connection)
    command.upgrade(config, _REVISION)
    # `follow-alert` → `follow_alert` is taken by a new-language script; `a-b` → `a_b` was the name of another one.
    follow: Final = _script(connection, "follow_alert_2")
    assert follow["legacy_name"] == "follow-alert"
    assert _triggers(connection, "follow_alert_2") == [("event", "follow")]
    assert connection.execute("SELECT script_name FROM twitcheventscriptrun").fetchall() == [("follow_alert_2",)]
    assert _script(connection, "follow_alert")["legacy_source"] is None  # The new-language script stays.
    assert _script(connection, "follow_alert")["language_version"] == 3
    assert _script(connection, "a_b")["legacy_name"] == "a-b"
    assert _triggers(connection, "a_b") == [("command", "ab")]
    assert _script(connection, "a_b_2")["legacy_name"] == "a_b"
    assert _triggers(connection, "a_b_2") == [("command", "ab2")]


def test_called_scripts_get_the_trigger_and_their_callers_call_them_by_their_new_name(
    connection: sqlite3.Connection, config: Config
) -> None:
    _old_scripts(connection)
    command.upgrade(config, _REVISION)
    assert _triggers(connection, "helper") == [("called", None)]
    assert 'scripts.helper("you")' in str(_script(connection, "caller")["source_code"])


def test_a_store_value_that_doesn_t_fit_starts_anew_and_its_note_keeps_it(
    connection: sqlite3.Connection, config: Config
) -> None:
    _old_scripts(connection)
    command.upgrade(config, _REVISION)
    assert _stores(connection, "a_b") == []
    notes: Final = _notes(connection, "a_b")
    assert "The value of the store `label` doesn't fit its type `String`: it starts with its initial value." in notes
    assert "The old value of the store `label` was 5.0." in notes


def test_a_script_that_doesn_t_convert_is_disabled_with_its_old_code_as_a_comment(
    connection: sqlite3.Connection, config: Config
) -> None:
    _old_scripts(connection)
    command.upgrade(config, _REVISION)
    broken: Final = _script(connection, "broken")
    assert broken["language_version"] == 3
    assert broken["legacy_source"] == _BROKEN
    assert isinstance(broken["compile_error"], str) and broken["compile_error"]
    source: Final = str(broken["source_code"])
    assert source.startswith("// This script couldn't be converted to the new scripting language: rewrite it.\n")
    assert source.endswith("// The old code:\n// PRINT ;\n")
    assert _notes(connection, "broken")[0].startswith("The old script doesn't parse:")


def test_an_override_file_replaces_the_converted_code(
    connection: sqlite3.Connection, config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _old_scripts(connection)
    overrides: Final = tmp_path / "overrides"
    overrides.mkdir()
    fixed: Final = 'function main() {\n    chat.reply("Fixed!");\n}\n'
    (overrides / "broken.v3").write_text(fixed, encoding="utf-8")
    monkeypatch.setenv(OVERRIDES_ENV_VARIABLE, str(overrides))
    command.upgrade(config, _REVISION)
    broken: Final = _script(connection, "broken")
    assert broken["source_code"] == fixed
    assert broken["compile_error"] is None
    assert broken["legacy_source"] == _BROKEN
    assert _notes(connection, "broken")[0] == "The migration took the override file instead of the converted code."


def test_an_override_with_another_store_type_starts_the_store_anew(
    connection: sqlite3.Connection, config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _old_scripts(connection)
    overrides: Final = tmp_path / "overrides"
    overrides.mkdir()
    (overrides / "counter.v3").write_text(
        'store count: Float = 0.0;\nfunction main() { count += 1.0; chat.reply("{count}"); }\n', encoding="utf-8"
    )
    monkeypatch.setenv(OVERRIDES_ENV_VARIABLE, str(overrides))
    command.upgrade(config, _REVISION)
    assert _stores(connection, "counter") == []
    notes: Final = _notes(connection, "counter")
    assert "The store `count` doesn't have the type `Int` in the code: it starts with its initial value." in notes
    assert "The old value of the store `count` was 5.0." in notes


def test_without_the_moderators_role_moderator_scripts_are_broadcaster_only(
    connection: sqlite3.Connection, config: Config
) -> None:
    _old_scripts(connection)
    connection.execute("DELETE FROM commandaudience WHERE role_id = ?", (_moderators_role_id(connection),))
    connection.execute("DELETE FROM permissiongrant WHERE role_id = ?", (_moderators_role_id(connection),))
    connection.execute("DELETE FROM role WHERE key = 'Moderators'")
    command.upgrade(config, _REVISION)
    assert _script(connection, "counter")["permission"] == "broadcaster"


def test_a_script_whose_code_came_from_a_url_is_converted_from_the_cached_code(
    connection: sqlite3.Connection, config: Config
) -> None:
    url: Final = "https://example.com/hello.txt"
    _add_script(connection, "hello", url, [("command", "hello")])
    _add_script(connection, "missing", "https://example.com/missing.txt", [("command", "missing")])
    connection.execute("INSERT INTO cachedsourcecode (url, source_code) VALUES (?, ?)", (url, "PRINT 'Hello!';"))
    command.upgrade(config, _REVISION)
    hello: Final = _script(connection, "hello")
    assert hello["source_code"] == 'function main() {\n    chat.reply("Hello!");\n}\n'
    assert hello["legacy_source"] == url
    missing: Final = _script(connection, "missing")
    assert missing["compile_error"] is not None
    assert _notes(connection, "missing")[0] == "Its code comes from a URL, which the migration doesn't fetch."


def test_the_bot_runs_the_converted_scripts(
    connection: sqlite3.Connection, config: Config, database_file: Path
) -> None:
    _old_scripts(connection)
    command.upgrade(config, _REVISION)
    database: Final = Database(database_file)
    database.store_configuration_setting(ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT, "5")
    app_state: Final = _AppState(database)
    summary: Final = asyncio.run(recompile_v3_scripts(app_state))
    assert sorted(summary.disabled) == ["broken"]
    app_state.reload_command_handlers()
    # The converted store value counts on (5 → 6); the broadcaster passes the Moderators role.
    chat: Final = asyncio.run(_send(app_state, "!counter", level="Broadcaster"))
    assert chat.sent == [("Count: 6", True)]
    assert app_state.lookup_command("broken") is None
    # Saving a script clears its review notes.
    assert database.get_script("counter") is not None
    database.save_v3_script(
        "counter",
        source_code=str(_script(connection, "counter")["source_code"]),
        permission="none",
        may_control_obs=False,
    )
    assert _script(connection, "counter")["migration_notes"] is None


def test_the_downgrade_brings_the_old_scripts_back(connection: sqlite3.Connection, config: Config) -> None:
    _old_scripts(connection)

    def snapshot() -> tuple[object, ...]:
        return (
            connection.execute("SELECT name, source_code, language_version FROM script ORDER BY name").fetchall(),
            connection.execute(
                "SELECT script_name, kind, argument FROM scripttrigger ORDER BY script_name, kind"
            ).fetchall(),
            connection.execute(
                "SELECT script_name, store_name, store_json, value_json FROM scriptstore ORDER BY script_name"
            ).fetchall(),
            connection.execute("SELECT script_name FROM twitcheventscriptrun").fetchall(),
        )

    before: Final = snapshot()
    command.upgrade(config, _REVISION)
    assert snapshot() != before
    command.downgrade(config, _BEFORE)
    assert snapshot() == before
    columns: Final = {row[1] for row in connection.execute("PRAGMA table_info(script)")}
    assert not {"legacy_source", "legacy_name", "legacy_stores", "migration_notes"} & columns
