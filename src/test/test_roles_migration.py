"""Tests for the migration that adds roles and audiences (#505, R4, `a3e7c1f5b9d2`): the built-in roles, the
audiences of the built-in commands and the default grants (the same as `test.roles_fakes` seeds), rules that check,
and the downgrade."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE
from chatbot2k.database.engine import Database
from chatbot2k.roles.audiences import BuiltinCommand
from chatbot2k.roles.audiences import BuiltinRole
from chatbot2k.roles.permissions import PERMISSIONS
from chatbot2k.roles.permissions import Permission
from chatbot2k.scripting.rules import RoleKey
from chatbot2k.scripting.rules import check_rule
from chatbot2k.scripting.rules import role_enum
from test.roles_fakes import BUILTIN_ROLES
from test.roles_fakes import COMMAND_AUDIENCES
from test.roles_fakes import GRANTS
from test.roles_fakes import STARTUP_AUDIENCES
from test.roles_fakes import fake_roles

_BEFORE: Final = "f9c5a1b7d3e6"
_REVISION: Final = "a3e7c1f5b9d2"
_MIGRATIONS: Final = Path(__file__).resolve().parents[2] / "migrations"
_TABLES: Final = {"role", "rolemember", "commandaudience", "permissiongrant"}


@pytest.fixture
def database_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path: Final = tmp_path / "database.sqlite"
    monkeypatch.setenv(DATABASE_FILE_ENV_VARIABLE, str(path))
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
    connection = sqlite3.connect(database_file)
    yield connection
    connection.close()


def _tables(connection: sqlite3.Connection) -> set[str]:
    return {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def test_there_is_one_head_and_it_comes_after_this_migration(config: Config) -> None:
    scripts: Final = ScriptDirectory.from_config(config)
    heads: Final = scripts.get_heads()
    assert len(heads) == 1
    assert _REVISION in {revision.revision for revision in scripts.walk_revisions(_REVISION, heads[0])}


def test_the_upgrade_creates_the_built_in_roles_audiences_and_grants(
    connection: sqlite3.Connection, config: Config
) -> None:
    command.upgrade(config, _REVISION)

    roles: Final = connection.execute(
        "SELECT id, key, name, description, rule_source, revision FROM role ORDER BY id"
    ).fetchall()
    assert roles == [(*role, 1) for role in BUILTIN_ROLES]
    assert {role[1] for role in roles} == {role.value for role in BuiltinRole}
    audiences: Final = connection.execute("SELECT command_key, kind, role_id FROM commandaudience").fetchall()
    assert sorted(audiences) == sorted(COMMAND_AUDIENCES)
    # `!quote add` gets its audience at startup, from the old quote submitters setting (R7).
    assert {audience[0] for audience in audiences} | {audience[0] for audience in STARTUP_AUDIENCES} == {
        command.value for command in BuiltinCommand
    }
    grants: Final = connection.execute("SELECT permission_key, role_id FROM permissiongrant").fetchall()
    assert sorted(grants) == sorted((key, 4) for key in GRANTS)
    # The registry's default grants (#505, R5); the others are the broadcaster's only.
    assert {grant[0] for grant in grants} == {
        permission.value for permission, info in PERMISSIONS.items() if info.default_role is BuiltinRole.MODERATORS
    }
    assert set(PERMISSIONS) == set(Permission)
    assert connection.execute("SELECT COUNT(*) FROM rolemember").fetchone() == (0,)


def test_the_built_in_rules_check_and_the_moderators_are_trusted(
    connection: sqlite3.Connection, config: Config, database_file: Path
) -> None:
    command.upgrade(config, _REVISION)
    enum: Final = role_enum([RoleKey(id_, key) for id_, key, _, _, _ in BUILTIN_ROLES])
    for _, key, _, _, rule in BUILTIN_ROLES:
        checked = check_rule(rule, enum)
        assert checked.is_valid, (key, checked.diagnostics)
        # Web permissions may only go to trusted roles (decision 16); the grants go to the Moderators.
        assert (checked.untrusted == ()) == (key != BuiltinRole.SUBSCRIBERS), key
    roles: Final = fake_roles(Database(database_file)).roles
    assert all(roles.rule(id_) is not None for id_, _, _, _, _ in BUILTIN_ROLES)


def test_a_role_in_use_can_t_be_deleted(connection: sqlite3.Connection, config: Config) -> None:
    command.upgrade(config, _REVISION)
    connection.execute("PRAGMA foreign_keys = ON")
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute("DELETE FROM role WHERE key = 'Moderators'")
    connection.execute("DELETE FROM role WHERE key = 'VIPs'")  # Not used by anything.


def test_the_downgrade_drops_the_tables(connection: sqlite3.Connection, config: Config) -> None:
    command.upgrade(config, _REVISION)
    assert _TABLES <= _tables(connection)

    command.downgrade(config, _BEFORE)

    assert not _TABLES & _tables(connection)
