"""One model for scripts with triggers (#337): command scripts and reward scripts become scripts with a chat command
or a channel point reward trigger

Before, command scripts (`script`, `scriptstore`) and reward scripts (`rewardscript`, `rewardscriptstore`) were stored
separately. Afterwards, every script is a row of `script` (named like its AST, `Script.name` in `script_json`, which is
also the name its stores are keyed by at runtime), with its stores in `scriptstore` and its triggers in
`scripttrigger`. A reward trigger's reward settings are in `rewardtrigger`.

- A command script becomes a script with a chat command trigger (the command, as before without "!"). Its code is
  public (as before: all command scripts were viewer scripts).
- A reward script becomes a script (named `reward-<id>`) with a reward trigger whose ID is the reward script's ID, so
  that redemptions (`rewardredemption.reward_script_id`) keep pointing to it.
- Stores move along with their script; their keys (script name, store name) don't change. Stores of no script at all
  can't be read by any script and are dropped.

The downgrade turns every chat command trigger into a command script and every reward trigger into a reward script.

Revision ID: 5d2c8e1f7a93
Revises: b6e1f4a2c9d3
Create Date: 2026-12-20 18:00:00.000000

"""

import json
from collections.abc import Sequence
from typing import Any
from typing import Final
from uuid import uuid4

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "5d2c8e1f7a93"
down_revision: str | Sequence[str] | None = "b6e1f4a2c9d3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The settings of a reward (the columns `rewardscript` and `rewardtrigger` have in common, besides the IDs).
_REWARD_COLUMNS: Final = (
    "title",
    "cost",
    "prompt",
    "background_color",
    "is_user_input_required",
    "global_cooldown_seconds",
    "max_per_stream",
    "max_per_user_per_stream",
    "is_enabled",
    "is_paused",
    "twitch_reward_id",
    "created_at",
    "max_input_length",
    "check_terms",
    "remove_links",
    "remove_noise",
    "is_paused_for_tts",
)


def _reward_columns() -> list[sa.Column[Any]]:
    return [
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("cost", sa.Integer(), nullable=False),
        sa.Column("prompt", sa.String(), nullable=False),
        sa.Column("background_color", sa.String(), nullable=False),
        sa.Column("is_user_input_required", sa.Boolean(), nullable=False),
        sa.Column("global_cooldown_seconds", sa.Integer(), nullable=True),
        sa.Column("max_per_stream", sa.Integer(), nullable=True),
        sa.Column("max_per_user_per_stream", sa.Integer(), nullable=True),
        sa.Column("is_enabled", sa.Boolean(), nullable=False),
        sa.Column("is_paused", sa.Boolean(), nullable=False),
        sa.Column("twitch_reward_id", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("max_input_length", sa.Integer(), nullable=True),
        sa.Column("check_terms", sa.Boolean(), server_default=sa.text("1"), nullable=False),
        sa.Column("remove_links", sa.Boolean(), server_default=sa.text("1"), nullable=False),
        sa.Column("remove_noise", sa.Boolean(), server_default=sa.text("1"), nullable=False),
        sa.Column("is_paused_for_tts", sa.Boolean(), server_default=sa.text("0"), nullable=False),
    ]


def _ast_name(script_json: str) -> str | None:
    """The name in the saved AST: the name the script's stores are keyed by at runtime."""
    try:
        name: Final = json.loads(script_json).get("name")
    except (ValueError, AttributeError):
        return None
    return name if isinstance(name, str) and name else None


def _rows(connection: sa.Connection, query: str, **parameters: object) -> list[sa.RowMapping]:
    return list(connection.execute(sa.text(query), parameters).mappings().all())


def _insert(connection: sa.Connection, table: str, row: dict[str, object]) -> None:
    columns: Final = ", ".join(row)
    values: Final = ", ".join(f":{column}" for column in row)
    connection.execute(sa.text(f"INSERT INTO {table} ({columns}) VALUES ({values})"), row)  # noqa: S608


def _create_new_tables() -> None:
    op.create_table(
        "script",
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("source_code", sa.String(), nullable=False),
        sa.Column("script_json", sa.String(), nullable=False),
        sa.Column("is_code_public", sa.Boolean(), server_default=sa.text("1"), nullable=False),
        sa.PrimaryKeyConstraint("name", name=op.f("pk_script")),
    )
    op.create_table(
        "scriptstore",
        sa.Column("script_name", sa.String(), nullable=False),
        sa.Column("store_name", sa.String(), nullable=False),
        sa.Column("store_json", sa.String(), nullable=False),
        sa.Column("value_json", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(
            ["script_name"], ["script.name"], name=op.f("fk_scriptstore_script_name_script"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("script_name", "store_name", name=op.f("pk_scriptstore")),
    )
    op.create_table(
        "scripttrigger",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("script_name", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("argument", sa.String(), nullable=True),
        sa.ForeignKeyConstraint(
            ["script_name"], ["script.name"], name=op.f("fk_scripttrigger_script_name_script"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_scripttrigger")),
    )
    op.create_index(op.f("ix_scripttrigger_script_name"), "scripttrigger", ["script_name"], unique=False)
    op.create_table(
        "rewardtrigger",
        sa.Column("trigger_id", sa.String(), nullable=False),
        *_reward_columns(),
        sa.ForeignKeyConstraint(
            ["trigger_id"],
            ["scripttrigger.id"],
            name=op.f("fk_rewardtrigger_trigger_id_scripttrigger"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("trigger_id", name=op.f("pk_rewardtrigger")),
    )


def _create_old_tables() -> None:
    op.create_table(
        "script",
        sa.Column("command", sa.String(), nullable=False),
        sa.Column("source_code", sa.String(), nullable=False),
        sa.Column("script_json", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("command", name=op.f("pk_script")),
    )
    op.create_table(
        "scriptstore",
        sa.Column("script_command", sa.String(), nullable=False),
        sa.Column("store_name", sa.String(), nullable=False),
        sa.Column("store_json", sa.String(), nullable=False),
        sa.Column("value_json", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(
            ["script_command"],
            ["script.command"],
            name=op.f("fk_scriptstore_script_command_script"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("script_command", "store_name", name=op.f("pk_scriptstore")),
    )
    reward_columns: Final = _reward_columns()
    op.create_table(
        "rewardscript",
        sa.Column("id", sa.String(), nullable=False),
        *reward_columns[:10],
        sa.Column("source_code", sa.String(), nullable=False),
        sa.Column("script_json", sa.String(), nullable=False),
        *reward_columns[10:],
        sa.PrimaryKeyConstraint("id", name=op.f("pk_rewardscript")),
    )
    op.create_table(
        "rewardscriptstore",
        sa.Column("reward_script_id", sa.String(), nullable=False),
        sa.Column("store_name", sa.String(), nullable=False),
        sa.Column("store_json", sa.String(), nullable=False),
        sa.Column("value_json", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(
            ["reward_script_id"],
            ["rewardscript.id"],
            name=op.f("fk_rewardscriptstore_reward_script_id_rewardscript"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("reward_script_id", "store_name", name=op.f("pk_rewardscriptstore")),
    )


def upgrade() -> None:
    """Upgrade schema."""
    op.rename_table("scriptstore", "_old_scriptstore")
    op.rename_table("script", "_old_script")
    _create_new_tables()
    connection: Final = op.get_bind()

    names: Final[set[str]] = set()

    def add_script(preferred_name: str | None, fallback_name: str, source_code: str, script_json: str) -> str:
        # Two scripts with the same AST name shared their stores before; the second one keeps its own name then, and
        # still reads the shared stores (by its AST name).
        name = preferred_name if preferred_name is not None and preferred_name not in names else fallback_name
        if name in names:
            msg = f"Two scripts would be named '{name}'. Rename one of them before upgrading."
            raise RuntimeError(msg)
        names.add(name)
        _insert(
            connection,
            "script",
            {"name": name, "source_code": source_code, "script_json": script_json, "is_code_public": True},
        )
        return name

    for row in _rows(connection, "SELECT command, source_code, script_json FROM _old_script ORDER BY command"):
        name = add_script(_ast_name(row["script_json"]), row["command"], row["source_code"], row["script_json"])
        _insert(
            connection,
            "scripttrigger",
            {"id": uuid4().hex, "script_name": name, "kind": "command", "argument": row["command"]},
        )

    reward_scripts: Final = _rows(connection, "SELECT * FROM rewardscript ORDER BY created_at")
    reward_script_names: Final[dict[str, str]] = {}
    for row in reward_scripts:
        name = add_script(_ast_name(row["script_json"]), f"reward-{row['id']}", row["source_code"], row["script_json"])
        reward_script_names[row["id"]] = name
        # Reward scripts' code was never public.
        connection.execute(sa.text("UPDATE script SET is_code_public = 0 WHERE name = :name"), {"name": name})
        _insert(connection, "scripttrigger", {"id": row["id"], "script_name": name, "kind": "reward", "argument": None})
        _insert(
            connection,
            "rewardtrigger",
            {"trigger_id": row["id"], **{column: row[column] for column in _REWARD_COLUMNS}},
        )

    # Command scripts' stores were (and are) keyed by the AST name.
    connection.execute(
        sa.text(
            """
                INSERT INTO scriptstore (script_name, store_name, store_json, value_json) SELECT script_command,
                store_name, store_json, value_json FROM _old_scriptstore WHERE script_command IN (SELECT name FROM
                script)
            """
        )
    )
    for row in _rows(connection, "SELECT * FROM rewardscriptstore"):
        _insert(
            connection,
            "scriptstore",
            {
                "script_name": reward_script_names[row["reward_script_id"]],
                "store_name": row["store_name"],
                "store_json": row["store_json"],
                "value_json": row["value_json"],
            },
        )

    op.drop_table("rewardscriptstore")
    op.drop_table("rewardscript")
    op.drop_table("_old_scriptstore")
    op.drop_table("_old_script")


def downgrade() -> None:
    """Downgrade schema."""
    op.rename_table("rewardtrigger", "_new_rewardtrigger")
    op.drop_index(op.f("ix_scripttrigger_script_name"), table_name="scripttrigger")
    op.rename_table("scripttrigger", "_new_scripttrigger")
    op.rename_table("scriptstore", "_new_scriptstore")
    op.rename_table("script", "_new_script")
    _create_old_tables()
    connection: Final = op.get_bind()

    commands: Final = _rows(
        connection,
        """
            SELECT t.argument AS command, s.name AS name, s.source_code, s.script_json FROM _new_scripttrigger t
            JOIN _new_script s ON s.name = t.script_name WHERE t.kind = 'command' ORDER BY t.argument
        """,
    )
    command_script_names: Final[set[str]] = set()
    for row in commands:
        _insert(
            connection,
            "script",
            {"command": row["command"], "source_code": row["source_code"], "script_json": row["script_json"]},
        )
        command_script_names.add(row["name"])
    # The stores of command scripts are keyed by the script's (AST) name, as before.
    for script_name in sorted(command_script_names):
        connection.execute(
            sa.text(
                """
                    INSERT INTO scriptstore (script_command, store_name, store_json, value_json) SELECT script_name,
                    store_name, store_json, value_json FROM _new_scriptstore WHERE script_name = :script_name
                """
            ),
            {"script_name": script_name},
        )

    rewards: Final = _rows(
        connection,
        """
            SELECT t.id AS id, s.name AS name, s.source_code, s.script_json, r.* FROM _new_scripttrigger t JOIN
            _new_script s ON s.name = t.script_name JOIN _new_rewardtrigger r ON r.trigger_id = t.id WHERE
            t.kind = 'reward'
        """,
    )
    for row in rewards:
        _insert(
            connection,
            "rewardscript",
            {
                "id": row["id"],
                "source_code": row["source_code"],
                "script_json": row["script_json"],
                **{column: row[column] for column in _REWARD_COLUMNS},
            },
        )
        connection.execute(
            sa.text(
                """
                    INSERT INTO rewardscriptstore (reward_script_id, store_name, store_json, value_json) SELECT :id,
                    store_name, store_json, value_json FROM _new_scriptstore WHERE script_name = :name
                """
            ),
            {"id": row["id"], "name": row["name"]},
        )

    op.drop_table("_new_rewardtrigger")
    op.drop_table("_new_scripttrigger")
    op.drop_table("_new_scriptstore")
    op.drop_table("_new_script")
