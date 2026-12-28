"""Add roles and audiences (#505, R4): the tables `role`, `rolemember`, `commandaudience` and `permissiongrant`, with
the built-in roles (Everyone, Subscribers, VIPs, Moderators, made as if the broadcaster had made them by hand), the
audiences of the built-in chat commands equal to their old permission levels, and the default grants of the named
permissions (to the Moderators role).

The Discord moderator role (`DISCORD_MODERATOR_ROLE_ID`) isn't read here: migrations don't read the environment. The
bot adds it to the Moderators rule once at startup (`chatbot2k.roles.setup`).

Revision ID: a3e7c1f5b9d2
Revises: f9c5a1b7d3e6
Create Date: 2026-12-28 18:00:00.000000

"""

from collections.abc import Sequence
from datetime import UTC
from datetime import datetime
from typing import Final

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a3e7c1f5b9d2"
down_revision: str | Sequence[str] | None = "f9c5a1b7d3e6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# (ID, key, name, description, rule). Kept here as they were at this revision (not imported from the bot).
_ROLES: Final = (
    (1, "Everyone", "Everyone", "Everyone in the chat.", "true"),
    (2, "Subscribers", "Subscribers", "Subscribers of the Twitch channel.", "users.is_subscriber(user)"),
    (3, "VIPs", "VIPs", "VIPs of the Twitch channel.", "users.is_vip(user)"),
    (
        4,
        "Moderators",
        "Moderators",
        "Moderators of the Twitch channel and administrators of the Discord server.",
        "users.is_twitch_moderator(user) or users.is_discord_admin(user)",
    ),
)
_MODERATORS: Final = 4

# The old permission levels of the built-in chat commands: viewer → no restriction, moderator → the Moderators role,
# admin → the broadcaster.
_COMMAND_AUDIENCES: Final = (
    ("builtin.command", "role", _MODERATORS),
    ("builtin.dict", "role", _MODERATORS),
    ("builtin.tts", "role", _MODERATORS),
    ("builtin.giveaway", "broadcaster", None),
    ("builtin.soundboard", "broadcaster", None),
    ("builtin.giveaway_enter", "none", None),
    ("builtin.quote", "none", None),
)

# What moderators can do today.
_GRANTS: Final = (
    "moderation.dashboard",
    "redemptions.view",
    "quotes.review",
    "quotes.no_cooldown",
    "clips.review",
    "tts.control",
    "lanes.control",
    "soundboard.toggle_web",
    "sessions.reset",
    "stores.edit",
)


def upgrade() -> None:
    """Upgrade schema."""
    role: Final = op.create_table(
        "role",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=False),
        sa.Column("rule_source", sa.String(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("key"),
    )
    op.create_table(
        "rolemember",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("role_id", sa.Integer(), nullable=False),
        sa.Column("platform", sa.String(), nullable=False),
        sa.Column("user_id", sa.String(), nullable=False),
        sa.Column("user_name", sa.String(), nullable=False),
        sa.Column("added_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["role_id"], ["role.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("role_id", "platform", "user_id"),
    )
    op.create_index(op.f("ix_rolemember_role_id"), "rolemember", ["role_id"], unique=False)
    command_audience: Final = op.create_table(
        "commandaudience",
        sa.Column("command_key", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("role_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["role_id"], ["role.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("command_key"),
    )
    permission_grant: Final = op.create_table(
        "permissiongrant",
        sa.Column("permission_key", sa.String(), nullable=False),
        sa.Column("role_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["role_id"], ["role.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("permission_key"),
    )

    now: Final = datetime.now(UTC).replace(tzinfo=None)
    op.bulk_insert(
        role,
        [
            {
                "id": id_,
                "key": key,
                "name": name,
                "description": description,
                "rule_source": rule,
                "revision": 1,
                "created_at": now,
                "updated_at": now,
            }
            for id_, key, name, description, rule in _ROLES
        ],
    )
    op.bulk_insert(
        command_audience,
        [{"command_key": key, "kind": kind, "role_id": role_id} for key, kind, role_id in _COMMAND_AUDIENCES],
    )
    op.bulk_insert(permission_grant, [{"permission_key": key, "role_id": _MODERATORS} for key in _GRANTS])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("permissiongrant")
    op.drop_table("commandaudience")
    op.drop_index(op.f("ix_rolemember_role_id"), table_name="rolemember")
    op.drop_table("rolemember")
    op.drop_table("role")
