"""Tests for roles and audiences (#505, R4): `RoleService.permits` and `holds`, the broadcaster, the cache, failing
closed, the startup step for `DISCORD_MODERATOR_ROLE_ID`, and that the audiences of every command kind decide exactly
like the old permission levels did, for each kind of sender (except for Discord administrators, who lost the
broadcaster's level). Fake Twitch and Discord sources only."""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from enum import IntEnum
from pathlib import Path
from types import SimpleNamespace
from typing import Final
from typing import Optional
from typing import cast
from unittest.mock import MagicMock

import pytest
from sqlmodel import SQLModel
from sqlmodel import delete

from chatbot2k.app_state import AppState
from chatbot2k.command_handlers.clip_handler import ClipHandler
from chatbot2k.command_handlers.command_handler import CommandHandler
from chatbot2k.command_handlers.command_management_command import CommandManagementCommand
from chatbot2k.command_handlers.dictionary_handler import DictionaryHandler
from chatbot2k.command_handlers.giveaway_enter_handler import GiveawayEnterCommand
from chatbot2k.command_handlers.giveaway_handler import GiveawayCommand
from chatbot2k.command_handlers.parameterized_response_command import ParameterizedResponseCommand
from chatbot2k.command_handlers.quote_handler import QuoteHandler
from chatbot2k.command_handlers.script_command_handler import ScriptCommandHandler
from chatbot2k.command_handlers.soundboard_handlers import SoundboardHandler
from chatbot2k.command_handlers.static_response_command import StaticResponseCommand
from chatbot2k.command_handlers.tts_handler import TtsHandler
from chatbot2k.core import _may_use  # type: ignore[reportPrivateUsage]
from chatbot2k.database.engine import Database
from chatbot2k.database.tables import AccountLink
from chatbot2k.database.tables import PermissionGrant
from chatbot2k.database.tables import Role
from chatbot2k.database.tables import TwitchChannelConnection
from chatbot2k.quotes import may_create_quotes
from chatbot2k.roles.audiences import BROADCASTER_ONLY
from chatbot2k.roles.audiences import NO_RESTRICTION
from chatbot2k.roles.audiences import BuiltinCommand
from chatbot2k.roles.audiences import BuiltinRole
from chatbot2k.roles.audiences import audience_text
from chatbot2k.roles.audiences import parse_audience
from chatbot2k.roles.audiences import role_audience
from chatbot2k.roles.permissions import Permission
from chatbot2k.roles.service import ROLE_RESULT_TTL
from chatbot2k.roles.setup import DEFAULT_MODERATORS_RULE
from chatbot2k.roles.setup import apply_discord_moderator_role
from chatbot2k.roles.setup import apply_quote_submitters_setting
from chatbot2k.roles.setup import discord_role_rule
from chatbot2k.scripting_engine.lexer import Lexer
from chatbot2k.scripting_engine.parser import Parser
from chatbot2k.types.chat_message import ChatMessage
from chatbot2k.types.chat_message import ChatUser
from chatbot2k.types.chat_platform import ChatPlatform
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from chatbot2k.types.sender_facts import SenderFacts
from chatbot2k.user_attributes.attributes import Account
from chatbot2k.user_attributes.attributes import Subject
from test.roles_fakes import BROADCASTER_TWITCH_ID
from test.roles_fakes import CHANNEL
from test.roles_fakes import MODERATORS_ID
from test.roles_fakes import SUBSCRIBERS_ID
from test.roles_fakes import FakeRoles
from test.roles_fakes import discord_member
from test.roles_fakes import drop_command_audience
from test.roles_fakes import fake_roles
from test.roles_fakes import seed_builtin_roles
from test.roles_fakes import twitch_badges

_NOW: Final = datetime(2026, 12, 28, 18, tzinfo=UTC)
_DISCORD_MODERATOR_ROLE: Final = 1234


class _Level(IntEnum):
    """The old permission levels (`PermissionLevel`, removed by #505 R4)."""

    VIEWER = 0
    MODERATOR = 1
    ADMIN = 2


@dataclass(frozen=True)
class _Sender:
    name: str
    platform: ChatPlatform
    user_id: str
    facts: Optional[SenderFacts]
    # What the old chats made of the sender (`twitch_permission_level`, `discord_permission_level`).
    old_level: _Level
    is_subscriber: bool = False  # The old `ChatMessage.sender_is_subscriber`.


_SENDERS: Final = (
    _Sender("Twitch viewer", ChatPlatform.TWITCH, "10", twitch_badges(), _Level.VIEWER),
    _Sender("Twitch subscriber", ChatPlatform.TWITCH, "11", twitch_badges(subscriber=True), _Level.VIEWER, True),
    _Sender("Twitch VIP", ChatPlatform.TWITCH, "12", twitch_badges(vip=True), _Level.VIEWER),
    _Sender("Twitch moderator", ChatPlatform.TWITCH, "13", twitch_badges(moderator=True), _Level.MODERATOR),
    _Sender(
        "Twitch broadcaster",
        ChatPlatform.TWITCH,
        BROADCASTER_TWITCH_ID,
        twitch_badges(broadcaster=True, moderator=True),
        _Level.ADMIN,
    ),
    _Sender("Discord member", ChatPlatform.DISCORD, "20", discord_member(), _Level.VIEWER),
    _Sender(
        "Discord moderator",
        ChatPlatform.DISCORD,
        "21",
        discord_member(role_ids=frozenset({str(_DISCORD_MODERATOR_ROLE)})),
        _Level.MODERATOR,
    ),
    _Sender("Discord administrator", ChatPlatform.DISCORD, "22", discord_member(administrator=True), _Level.ADMIN),
    _Sender("Discord direct message", ChatPlatform.DISCORD, "23", None, _Level.VIEWER),
    _Sender("mock chat", ChatPlatform.MOCK, "", None, _Level.VIEWER),
)


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    seed_builtin_roles(database)
    yield database


@pytest.fixture
def fake(database: Database) -> FakeRoles:
    apply_discord_moderator_role(database, _DISCORD_MODERATOR_ROLE, now=lambda: _NOW)
    return fake_roles(database, now=_NOW)


def _app_state(database: Database, fake: FakeRoles) -> AppState:
    return cast(
        AppState,
        SimpleNamespace(database=database, roles=fake.roles, config=SimpleNamespace(twitch_channel=CHANNEL)),
    )


def _message(sender: _Sender, text: str = "!command") -> ChatMessage:
    return ChatMessage(
        text=text,
        sender_name=sender.name,
        sender_chat=MagicMock(),
        meta_data=None,
        sender=None if sender.platform == ChatPlatform.MOCK else ChatUser(sender.platform, sender.user_id, "x", "X"),
        sender_facts=sender.facts,
    )


def _old_script(level: str) -> str:
    return Parser("test", Lexer(f"PERMISSION {level}; PRINT 1;").tokenize()).parse().model_dump_json()


async def _never_called(script_name: str, *args: str, environment: object) -> str:
    raise AssertionError


def _handlers(app_state: AppState) -> list[tuple[str, CommandHandler, _Level]]:
    """Every kind of command handler, with the level it needed before #505."""
    return [
        ("static", StaticResponseCommand(app_state, name="hello", response="Hi"), _Level.VIEWER),
        (
            "parameterized",
            ParameterizedResponseCommand(app_state=app_state, name="hug", parameters=["who"], format_string="{who}"),
            _Level.VIEWER,
        ),
        ("soundboard clip", ClipHandler(app_state, name="bonk", filename="bonk.mp3", volume=1.0), _Level.VIEWER),
        ("!quote", QuoteHandler(app_state), _Level.VIEWER),
        ("giveaway entry", GiveawayEnterCommand(app_state), _Level.VIEWER),
        ("!tts", TtsHandler(app_state, rewards_api=MagicMock()), _Level.MODERATOR),
        ("!dict", DictionaryHandler(app_state), _Level.MODERATOR),
        ("!command", CommandManagementCommand(app_state), _Level.MODERATOR),
        ("!soundboard", SoundboardHandler(app_state), _Level.ADMIN),
        ("!giveaway", GiveawayCommand(app_state), _Level.ADMIN),
        *(
            (
                f"old-language script ({level.name.lower()})",
                ScriptCommandHandler(
                    app_state,
                    name=f"script_{permission}",
                    script_json=_old_script(permission),
                    call_script=_never_called,  # type: ignore[arg-type]
                ),
                level,
            )
            for permission, level in (
                ("viewer", _Level.VIEWER),
                ("moderator", _Level.MODERATOR),
                ("broadcaster", _Level.ADMIN),
            )
        ),
    ]


# Equivalence with the old levels.


@pytest.mark.asyncio
@pytest.mark.parametrize("sender", _SENDERS, ids=lambda sender: sender.name)
async def test_every_command_kind_admits_the_same_senders_as_its_old_level(
    database: Database, fake: FakeRoles, sender: _Sender
) -> None:
    app_state: Final = _app_state(database, fake)
    for name, handler, required in _handlers(app_state):
        old = sender.old_level >= required
        new = await _may_use(app_state, handler, _message(sender))
        if sender.name == "Discord administrator" and required == _Level.ADMIN:
            # The one decided change (#505): Discord administrators are moderators, not the broadcaster.
            assert old and not new, name
        else:
            assert new == old, f"{name}: {sender.name}"
    # Nobody asked Twitch: the badges and the message's member tell everything.
    assert fake.helix.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("sender", _SENDERS, ids=lambda sender: sender.name)
@pytest.mark.parametrize("submitters", ["everyone", "subscribers", "moderators"])
async def test_the_quote_checks_decide_like_the_old_moderator_checks(
    database: Database, fake: FakeRoles, sender: _Sender, submitters: str
) -> None:
    # The old setting, moved to the audience of `!quote add` at startup (R7).
    drop_command_audience(database, BuiltinCommand.QUOTE_ADD.value)
    database.store_configuration_setting(ConfigurationSettingKind.QUOTE_SUBMITTERS, submitters)
    apply_quote_submitters_setting(database)
    fake.roles.reload()
    message: Final = _message(sender, "!quote add hello")
    is_moderator: Final = sender.old_level >= _Level.MODERATOR
    old_may_create: Final = {
        "everyone": True,
        "subscribers": is_moderator or sender.is_subscriber,
        "moderators": is_moderator,
    }[submitters]

    assert await may_create_quotes(fake.roles, message) == old_may_create
    for permission in (Permission.QUOTES_REVIEW, Permission.QUOTES_NO_COOLDOWN):
        assert await fake.roles.holds_for_message(permission, message) == is_moderator, permission


# `permits` and `holds`.


def _twitch(user_id: str = "10", **badges: bool) -> Subject:
    return Subject(account=Account(ChatPlatform.TWITCH, user_id), facts=twitch_badges(**badges))


@pytest.mark.asyncio
async def test_no_restriction_admits_everyone_even_unknown_senders(fake: FakeRoles) -> None:
    assert await fake.roles.permits(NO_RESTRICTION, None)
    assert not await fake.roles.permits(role_audience(1), None)
    assert not await fake.roles.holds(Permission.QUOTES_REVIEW, None)


@pytest.mark.asyncio
async def test_the_broadcaster_passes_every_audience_and_holds_every_permission(fake: FakeRoles) -> None:
    broadcaster: Final = _twitch(BROADCASTER_TWITCH_ID, broadcaster=True)
    assert await fake.roles.permits(BROADCASTER_ONLY, broadcaster)
    assert await fake.roles.permits(role_audience(SUBSCRIBERS_ID), broadcaster)  # Not a subscriber.
    assert await fake.roles.holds(Permission.STORES_EDIT, broadcaster)
    assert not await fake.roles.permits(BROADCASTER_ONLY, _twitch(moderator=True))


@pytest.mark.asyncio
async def test_the_broadcaster_s_linked_discord_account_is_the_broadcaster(database: Database, fake: FakeRoles) -> None:
    _link(database, BROADCASTER_TWITCH_ID, "30")
    discord: Final = fake.attributes.subject_of_account(Account(ChatPlatform.DISCORD, "30"), facts=discord_member())
    # Unknown until the broadcaster's Twitch account is known: from the connected channel, or from a chat message.
    assert not await fake.roles.permits(BROADCASTER_ONLY, discord)
    _connect(database, BROADCASTER_TWITCH_ID, CHANNEL)
    assert await fake.roles.permits(BROADCASTER_ONLY, discord)


@pytest.mark.asyncio
async def test_a_connected_channel_of_another_account_doesn_t_make_anyone_the_broadcaster(
    database: Database, fake: FakeRoles
) -> None:
    _connect(database, "99", "someone_else")
    assert not await fake.roles.permits(BROADCASTER_ONLY, Subject(account=Account(ChatPlatform.TWITCH, "99")))


@pytest.mark.asyncio
async def test_the_broadcaster_is_remembered_from_their_chat_message(database: Database, fake: FakeRoles) -> None:
    _link(database, BROADCASTER_TWITCH_ID, "30")
    assert await fake.roles.permits(BROADCASTER_ONLY, _twitch(BROADCASTER_TWITCH_ID, broadcaster=True))
    discord: Final = fake.attributes.subject_of_account(Account(ChatPlatform.DISCORD, "30"))
    assert await fake.roles.permits(BROADCASTER_ONLY, discord)


@pytest.mark.asyncio
async def test_linked_accounts_share_their_roles(database: Database, fake: FakeRoles) -> None:
    _link(database, "40", "41")
    fake.helix.moderators.add("40")
    discord: Final = fake.attributes.subject_of_account(Account(ChatPlatform.DISCORD, "41"), facts=discord_member())
    assert await fake.roles.permits(role_audience(MODERATORS_ID), discord)
    assert fake.helix.calls == [("moderators", "40")]


@pytest.mark.asyncio
async def test_unknown_is_not_granted_and_isn_t_cached(database: Database, fake: FakeRoles) -> None:
    _link(database, "40", "41")
    fake.helix.is_down = True
    discord: Final = fake.attributes.subject_of_account(Account(ChatPlatform.DISCORD, "41"), facts=discord_member())
    moderators: Final = role_audience(MODERATORS_ID)
    assert not await fake.roles.permits(moderators, discord)
    fake.helix.is_down = False
    fake.helix.moderators.add("40")
    assert await fake.roles.permits(moderators, discord)


@pytest.mark.asyncio
async def test_role_results_are_cached_for_a_minute(database: Database) -> None:
    clock: list[datetime] = [_NOW]
    fake: Final = fake_roles(database)
    fake.roles._now = lambda: clock[0]  # type: ignore[reportPrivateUsage]
    subject: Final = Subject(account=Account(ChatPlatform.TWITCH, "50"))
    moderators: Final = role_audience(MODERATORS_ID)
    assert not await fake.roles.permits(moderators, subject)
    fake.helix.moderators.add("50")
    fake.attributes._moderators.forget("50")  # type: ignore[reportPrivateUsage]
    assert not await fake.roles.permits(moderators, subject)  # Still the cached result.
    clock[0] = _NOW + ROLE_RESULT_TTL + timedelta(seconds=1)
    assert await fake.roles.permits(moderators, subject)
    fake.roles.reload()  # A change of the roles forgets the results.
    fake.helix.moderators.discard("50")
    fake.attributes._moderators.forget("50")  # type: ignore[reportPrivateUsage]
    assert not await fake.roles.permits(moderators, subject)


@pytest.mark.asyncio
async def test_a_permission_without_a_grant_is_the_broadcaster_s_only(database: Database) -> None:
    with database._session() as session:  # type: ignore[reportPrivateUsage]
        session.exec(delete(PermissionGrant))
        session.commit()
    fake: Final = fake_roles(database)
    assert not await fake.roles.holds(Permission.QUOTES_REVIEW, _twitch(moderator=True))


# Failing closed.


def _set_rule(database: Database, role_id: int, rule: str) -> None:
    database.update_role_rule(role_id=role_id, rule_source=rule, now=_NOW)


@pytest.mark.asyncio
async def test_a_rule_with_errors_grants_nobody(database: Database) -> None:
    _set_rule(database, MODERATORS_ID, "users.is_twitch_moderator(user) and")
    fake: Final = fake_roles(database)
    assert not await fake.roles.permits(role_audience(MODERATORS_ID), _twitch(moderator=True))
    assert fake.roles.rule(MODERATORS_ID) is None


@pytest.mark.asyncio
async def test_a_command_without_an_audience_is_the_broadcaster_s_only(database: Database, fake: FakeRoles) -> None:
    assert fake.roles.command_audience("builtin.unknown") == BROADCASTER_ONLY
    assert fake.roles.command_audience(BuiltinCommand.TTS) == role_audience(MODERATORS_ID)


def test_a_deleted_built_in_role_makes_its_uses_broadcaster_only(database: Database) -> None:
    with database._session() as session:  # type: ignore[reportPrivateUsage]
        role = session.get(Role, SUBSCRIBERS_ID)
        assert role is not None
        role.key = "Supporters"
        session.add(role)
        session.commit()
    fake: Final = fake_roles(database)
    assert fake.roles.level_audience("moderator") == role_audience(MODERATORS_ID)
    assert fake.roles.builtin_role_audience(BuiltinRole.SUBSCRIBERS) == BROADCASTER_ONLY
    assert fake.roles.level_audience("viewer") == NO_RESTRICTION
    assert fake.roles.level_audience("admin") == BROADCASTER_ONLY


@pytest.mark.asyncio
async def test_a_failing_check_refuses_the_command(database: Database, fake: FakeRoles) -> None:
    app_state: Final = _app_state(database, fake)
    assert not await _may_use(app_state, cast(CommandHandler, _BrokenHandler()), _message(_SENDERS[0]))


class _BrokenHandler:
    @property
    def audience(self) -> object:
        raise RuntimeError("broken")


# Audiences as text (a new-language script's permission setting, R9).


def test_audiences_as_text() -> None:
    for audience, text in ((NO_RESTRICTION, "none"), (BROADCASTER_ONLY, "broadcaster"), (role_audience(7), "role:7")):
        assert audience_text(audience) == text
        assert parse_audience(text) == audience
    for text in ("", "viewer", "moderator", "role:", "role:x", "role:-1", "role:٣", "Role:4", " role:4"):
        assert parse_audience(text) is None, text


def test_a_stored_setting_is_read_as_text_or_as_an_old_level(fake: FakeRoles) -> None:
    roles: Final = fake.roles
    assert roles.setting_audience("role:3") == role_audience(3)
    assert roles.setting_audience("none") == roles.setting_audience("viewer") == NO_RESTRICTION
    assert roles.setting_audience("moderator") == role_audience(MODERATORS_ID)
    assert roles.setting_audience("broadcaster") == BROADCASTER_ONLY
    assert roles.setting_audience("regulars") == BROADCASTER_ONLY  # Fail closed.
    assert roles.role_choices() == [(1, "Everyone"), (2, "Subscribers"), (3, "VIPs"), (4, "Moderators")]
    assert roles.audience_label(role_audience(MODERATORS_ID)) == "Moderators"
    assert roles.audience_label(BROADCASTER_ONLY) == "the broadcaster"
    assert roles.audience_label(NO_RESTRICTION) == "everyone"


# The startup step.


def _moderators_rule(database: Database) -> str:
    return next(role.rule_source for role in database.get_roles() if role.id == MODERATORS_ID)


def test_the_discord_moderator_role_is_added_to_the_moderators_rule_once(database: Database) -> None:
    apply_discord_moderator_role(database, 5, now=lambda: _NOW)
    assert _moderators_rule(database) == f'{DEFAULT_MODERATORS_RULE} or users.has_discord_role(user, "5")'
    assert database.retrieve_configuration_setting(ConfigurationSettingKind.DISCORD_MODERATOR_ROLE_APPLIED) == "5"
    apply_discord_moderator_role(database, 6, now=lambda: _NOW)
    assert _moderators_rule(database) == f'{DEFAULT_MODERATORS_RULE} or users.has_discord_role(user, "5")'


def test_without_the_variable_the_rule_stays_and_a_later_value_still_counts(database: Database) -> None:
    apply_discord_moderator_role(database, None)
    assert _moderators_rule(database) == DEFAULT_MODERATORS_RULE
    assert database.retrieve_configuration_setting(ConfigurationSettingKind.DISCORD_MODERATOR_ROLE_APPLIED) is None
    apply_discord_moderator_role(database, 7, now=lambda: _NOW)
    assert _moderators_rule(database).endswith('users.has_discord_role(user, "7")')


def test_a_changed_rule_is_kept_in_parentheses() -> None:
    assert discord_role_rule("users.is_vip(user) ?? false", 8) == (
        '(users.is_vip(user) ?? false) or users.has_discord_role(user, "8")'
    )


# Helpers.


def _link(database: Database, twitch_user_id: str, discord_user_id: str) -> None:
    with database._session() as session:  # type: ignore[reportPrivateUsage]
        session.add(
            AccountLink(
                twitch_user_id=twitch_user_id,
                twitch_login=f"user{twitch_user_id}",
                twitch_display_name=f"User{twitch_user_id}",
                discord_user_id=discord_user_id,
                discord_username=f"user{discord_user_id}",
                discord_display_name=f"User{discord_user_id}",
                linked_at=_NOW,
            )
        )
        session.commit()


def _connect(database: Database, twitch_user_id: str, login: str) -> None:
    with database._session() as session:  # type: ignore[reportPrivateUsage]
        session.add(
            TwitchChannelConnection(
                twitch_user_id=twitch_user_id,
                twitch_login=login,
                access_token="a",  # noqa: S106 (not a real token)
                refresh_token="r",  # noqa: S106 (not a real token)
                scopes="",
                connected_at=_NOW,
                last_validated_at=_NOW,
                last_refreshed_at=_NOW,
                error=None,
            )
        )
        session.commit()
