"""Roles for tests (#505, R4): the built-in roles, audiences and grants of the migration `a3e7c1f5b9d2` (for databases
made with `create_all`), a `RoleService` with fake Helix and Discord sources, and the facts of chat messages. Never the
real Twitch or Discord."""

from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from typing import Final
from typing import Optional

from sqlmodel import Session

from chatbot2k.chat_activity import ChatActivity
from chatbot2k.database.engine import Database
from chatbot2k.database.tables import CommandAudience
from chatbot2k.database.tables import PermissionGrant
from chatbot2k.database.tables import Role
from chatbot2k.roles.service import RoleService
from chatbot2k.types.sender_facts import DiscordMemberFacts
from chatbot2k.types.sender_facts import TwitchBadgeFacts
from chatbot2k.user_attributes.attributes import UserAttributes
from test.user_attributes_fakes import FakeDiscordMembers
from test.user_attributes_fakes import FakeHelix

# As the migration creates them: (ID, key, name, description, rule).
BUILTIN_ROLES: Final = (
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
MODERATORS_ID: Final = 4
SUBSCRIBERS_ID: Final = 2
COMMAND_AUDIENCES: Final = (
    ("builtin.command", "role", MODERATORS_ID),
    ("builtin.dict", "role", MODERATORS_ID),
    ("builtin.tts", "role", MODERATORS_ID),
    ("builtin.giveaway", "broadcaster", None),
    ("builtin.soundboard", "broadcaster", None),
    ("builtin.giveaway_enter", "none", None),
    ("builtin.quote", "none", None),
)
# Added at startup on a new installation (`chatbot2k.roles.setup.apply_quote_submitters_setting`, R7).
STARTUP_AUDIENCES: Final = (("builtin.quote_add", "none", None),)
GRANTS: Final = (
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

CHANNEL: Final = "streamer"
BROADCASTER_TWITCH_ID: Final = "1"


def seed_builtin_roles(database: Database) -> None:
    """What the migration inserts, and the startup steps on a new installation."""
    now: Final = datetime(2026, 12, 28, 18, tzinfo=UTC)
    with Session(database._engine) as session:  # type: ignore[reportPrivateUsage]
        for id_, key, name, description, rule in BUILTIN_ROLES:
            session.add(
                Role(
                    id=id_,
                    key=key,
                    name=name,
                    description=description,
                    rule_source=rule,
                    created_at=now,
                    updated_at=now,
                )
            )
        session.commit()
        for key, kind, role_id in (*COMMAND_AUDIENCES, *STARTUP_AUDIENCES):
            session.add(CommandAudience(command_key=key, kind=kind, role_id=role_id))
        for key in GRANTS:
            session.add(PermissionGrant(permission_key=key, role_id=MODERATORS_ID))
        session.commit()


def drop_command_audience(database: Database, command_key: str) -> None:
    """Deletes an audience (as if a startup step hadn't added it yet)."""
    with Session(database._engine) as session:  # type: ignore[reportPrivateUsage]
        row: Final = session.get(CommandAudience, command_key)
        if row is not None:
            session.delete(row)
            session.commit()


@dataclass
class FakeRoles:
    """A `RoleService` on fake sources."""

    roles: RoleService
    helix: FakeHelix
    discord_members: FakeDiscordMembers
    attributes: UserAttributes


def fake_roles(
    database: Database,
    *,
    channel: str = CHANNEL,
    now: Optional[datetime] = None,
) -> FakeRoles:
    """The roles of `database` (seed them first, see `seed_builtin_roles`), with fake Helix and Discord sources."""
    helix: Final = FakeHelix()
    discord_members: Final = FakeDiscordMembers()
    clock: Final = (lambda: now) if now is not None else (lambda: datetime.now(UTC))
    attributes: Final = UserAttributes(
        database=database,
        chat_activity=ChatActivity(database=database, now=clock),
        helix=helix,
        discord_members=discord_members,
        now=clock,
    )
    roles: Final = RoleService(database=database, attributes=attributes, channel=channel, now=clock)
    return FakeRoles(roles=roles, helix=helix, discord_members=discord_members, attributes=attributes)


def twitch_badges(
    *, broadcaster: bool = False, moderator: bool = False, vip: bool = False, subscriber: bool = False
) -> TwitchBadgeFacts:
    """The badges of a Twitch chat message."""
    return TwitchBadgeFacts(
        is_broadcaster=broadcaster,
        is_moderator=moderator,
        is_vip=vip,
        is_subscriber=subscriber,
        sub_tier=1 if subscriber else None,
        sub_months=3 if subscriber else None,
        is_founder=False,
    )


def discord_member(*, role_ids: frozenset[str] = frozenset(), administrator: bool = False) -> DiscordMemberFacts:
    """The member a Discord chat message comes from."""
    return DiscordMemberFacts(role_ids=role_ids, is_administrator=administrator, member_since=None, is_booster=False)
