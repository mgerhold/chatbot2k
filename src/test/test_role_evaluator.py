"""Tests for `chatbot2k.roles.evaluator` (#505, R3): evaluating role rules with the user attributes of R2 (fake Helix
and Discord sources), other roles, hand-picked members, the budget and the abort on the first unavailable value."""

import asyncio
from collections.abc import Iterator
from collections.abc import Mapping
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from typing import Final
from typing import Optional

import pytest
from sqlmodel import SQLModel
from twitchAPI.type import AuthScope

from chatbot2k.chat_activity import ChatActivity
from chatbot2k.chat_activity import Chatter
from chatbot2k.database.engine import Database
from chatbot2k.roles.evaluator import RuleEvaluator
from chatbot2k.roles.evaluator import RuleOutcome
from chatbot2k.roles.evaluator import RuleResult
from chatbot2k.roles.evaluator import user_of
from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.builtins.users import user_value
from chatbot2k.scripting.rules import CompiledRule
from chatbot2k.scripting.rules import RoleKey
from chatbot2k.scripting.rules import check_rule
from chatbot2k.scripting.rules import compile_rule
from chatbot2k.scripting.rules import role_enum
from chatbot2k.twitch_events.models import StreamOnlineEvent
from chatbot2k.twitch_events.models import TwitchUser
from chatbot2k.types.chat_platform import ChatPlatform
from chatbot2k.types.sender_facts import DiscordMemberFacts
from chatbot2k.types.sender_facts import TwitchBadgeFacts
from chatbot2k.user_attributes.attributes import Account
from chatbot2k.user_attributes.attributes import Subject
from chatbot2k.user_attributes.attributes import UserAttributes
from test.user_attributes_fakes import FakeDiscordMembers
from test.user_attributes_fakes import FakeHelix

_NOW: Final = datetime(2026, 12, 28, 18, tzinfo=UTC)
_TWITCH_ID: Final = "100"
_DISCORD_ID: Final = "200000000000000001"
_TWITCH: Final = Account(ChatPlatform.TWITCH, _TWITCH_ID)
_DISCORD: Final = Account(ChatPlatform.DISCORD, _DISCORD_ID)
_BROADCASTER: Final = Account(ChatPlatform.TWITCH, "1")

_EVERYONE: Final = 1
_SUBSCRIBERS: Final = 2
_REGULARS: Final = 3
_HELPERS: Final = 4
_TESTED: Final = 10  # The role whose rule a test sets.
_ROLES: Final = role_enum(
    [
        RoleKey(_EVERYONE, "Everyone"),
        RoleKey(_SUBSCRIBERS, "Subscribers"),
        RoleKey(_REGULARS, "Regulars"),
        RoleKey(_HELPERS, "Helpers"),
        RoleKey(_TESTED, "Tested"),
    ]
)

_BADGES: Final = TwitchBadgeFacts(
    is_broadcaster=False,
    is_moderator=False,
    is_vip=False,
    is_subscriber=True,
    sub_tier=2,
    sub_months=7,
    is_founder=True,
)
_MEMBER: Final = DiscordMemberFacts(
    role_ids=frozenset({"300"}),
    is_administrator=False,
    member_since=_NOW - timedelta(days=40),
    is_booster=True,
)


def _compiled(source: str) -> CompiledRule:
    checked: Final = check_rule(source, _ROLES)
    assert checked.diagnostics == (), checked.diagnostics
    return compile_rule(checked, _ROLES)


class _Roles:
    """A `RoleSource` from rule sources; the broadcaster is `_BROADCASTER`."""

    def __init__(self, rules: Mapping[int, str]) -> None:
        self.rules: dict[int, CompiledRule] = {role_id: _compiled(source) for role_id, source in rules.items()}
        self.members: dict[int, set[Account]] = {}

    def rule(self, role_id: int) -> Optional[CompiledRule]:
        return self.rules.get(role_id)

    def is_hand_picked(self, role_id: int, subject: Subject) -> bool:
        members: Final = self.members.get(role_id, set())
        return subject.account in members or (subject.linked is not None and subject.linked in members)

    def is_broadcaster(self, subject: Subject) -> bool:
        return subject.account == _BROADCASTER


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


@pytest.fixture
def chat_activity(database: Database) -> ChatActivity:
    return ChatActivity(database=database, now=lambda: _NOW)


@pytest.fixture
def helix() -> FakeHelix:
    return FakeHelix()


@pytest.fixture
def discord_members() -> FakeDiscordMembers:
    return FakeDiscordMembers()


@pytest.fixture
def attributes(
    database: Database, chat_activity: ChatActivity, helix: FakeHelix, discord_members: FakeDiscordMembers
) -> UserAttributes:
    return UserAttributes(
        database=database,
        chat_activity=chat_activity,
        helix=helix,
        discord_members=discord_members,
        now=lambda: _NOW,
    )


@pytest.fixture
def roles() -> _Roles:
    return _Roles(
        {
            _EVERYONE: "true",
            _SUBSCRIBERS: "users.is_subscriber(user)",
            _REGULARS: "user.has_role(Role::Subscribers) or users.chat_messages(user) >= 2",
            _HELPERS: "users.hand_picked(user)",
        }
    )


@pytest.fixture
def evaluator(attributes: UserAttributes, roles: _Roles) -> RuleEvaluator:
    return RuleEvaluator(attributes=attributes, roles=roles, now=lambda: _NOW)


async def _evaluate(
    evaluator: RuleEvaluator, roles: _Roles, source: str, subject: Optional[Subject] = None
) -> RuleResult:
    roles.rules[_TESTED] = _compiled(source)
    return await evaluator.evaluate(_TESTED, subject or Subject(account=_TWITCH))


async def _outcome(
    evaluator: RuleEvaluator, roles: _Roles, source: str, subject: Optional[Subject] = None
) -> RuleOutcome:
    return (await _evaluate(evaluator, roles, source, subject)).outcome


G: Final = RuleOutcome.GRANTED
N: Final = RuleOutcome.NOT_GRANTED
U: Final = RuleOutcome.UNKNOWN


# Twitch attributes.


@pytest.mark.asyncio
async def test_twitch_attributes_from_the_chat_message_s_badges(evaluator: RuleEvaluator, roles: _Roles) -> None:
    subject: Final = Subject(account=_TWITCH, facts=_BADGES)
    for source, expected in [
        ("users.is_subscriber(user) and users.sub_tier(user) == 2 and users.sub_months(user) == 7", G),
        ("users.is_founder(user)", G),
        ("users.is_twitch_moderator(user) or users.is_vip(user)", N),
        ("(users.sub_months(user) ?? 0) >= 12", N),
    ]:
        assert await _outcome(evaluator, roles, source, subject) is expected, source


@pytest.mark.asyncio
async def test_twitch_attributes_from_helix(evaluator: RuleEvaluator, roles: _Roles, helix: FakeHelix) -> None:
    helix.moderators.add(_TWITCH_ID)
    helix.tiers[_TWITCH_ID] = 3
    helix.follows[_TWITCH_ID] = _NOW - timedelta(days=100)
    helix.created[_TWITCH_ID] = _NOW - timedelta(days=10)
    for source, expected in [
        ("users.is_twitch_moderator(user)", G),
        ("users.is_vip(user)", N),
        ("users.is_subscriber(user) and users.sub_tier(user) == 3", G),
        ("(users.follow_age(user) ?? 0s) >= 2160h", G),
        ("(users.follow_age(user) ?? 0s) >= 3000h", N),
        ("users.account_age(user).unwrap() < 720h", G),
    ]:
        assert await _outcome(evaluator, roles, source) is expected, source


@pytest.mark.asyncio
async def test_known_absent_values_are_the_no_answers(evaluator: RuleEvaluator, roles: _Roles) -> None:
    for source in [
        "users.follow_age(user) == none",
        "users.sub_tier(user) == none and not users.is_subscriber(user)",
        "users.account_age(user) == none",
        "users.chat_messages(user) == 0 and users.streams_chatted(user) == 0",
        'not users.has_discord_role(user, "300") and users.discord_member_since(user) == none',
        "not users.is_discord_admin(user) and not users.is_booster(user) and not users.is_linked(user)",
    ]:
        assert await _outcome(evaluator, roles, source) is G, source


@pytest.mark.asyncio
async def test_the_chat_totals(evaluator: RuleEvaluator, roles: _Roles, chat_activity: ChatActivity) -> None:
    await chat_activity.stream_started(
        StreamOnlineEvent(
            message_id="online-1",
            timestamp=_NOW,
            broadcaster=TwitchUser(user_id="1", login="broadcaster", display_name="Broadcaster"),
            stream_id="stream-1",
            stream_type="live",
            started_at=_NOW,
        )
    )
    for _ in range(3):
        chat_activity.count_message(Chatter(user_id=_TWITCH_ID, login="viewer_a", display_name="Viewer_A"))
    assert await _outcome(evaluator, roles, "users.chat_messages(user) == 3 and users.streams_chatted(user) == 1") is G
    assert await evaluator.evaluate(_REGULARS, Subject(account=_TWITCH)) == RuleResult(outcome=G)


# Discord attributes and linked accounts.


@pytest.mark.asyncio
async def test_discord_attributes_by_role_id(
    evaluator: RuleEvaluator, roles: _Roles, discord_members: FakeDiscordMembers
) -> None:
    from_message: Final = Subject(account=_DISCORD, facts=_MEMBER)
    assert await _outcome(evaluator, roles, 'users.has_discord_role(user, "300")', from_message) is G
    assert await _outcome(evaluator, roles, 'users.has_discord_role(user, "301")', from_message) is N
    assert (
        await _outcome(evaluator, roles, "users.is_booster(user) and not users.is_discord_admin(user)", from_message)
        is G
    )
    since: Final = "users.discord_member_since(user).unwrap() >= 720h"
    assert await _outcome(evaluator, roles, since, from_message) is G
    discord_members.members[_DISCORD_ID] = DiscordMemberFacts(
        role_ids=frozenset(), is_administrator=True, member_since=None, is_booster=False
    )
    fetched: Final = Subject(account=_DISCORD)
    assert await _outcome(evaluator, roles, "users.is_discord_admin(user)", fetched) is G
    assert await _outcome(evaluator, roles, since, fetched) is U  # Discord didn't tell when.


@pytest.mark.asyncio
async def test_linked_accounts_share_attributes(evaluator: RuleEvaluator, roles: _Roles, helix: FakeHelix) -> None:
    helix.vips.add(_TWITCH_ID)
    linked: Final = Subject(account=_DISCORD, linked=_TWITCH, facts=_MEMBER)
    assert await _outcome(evaluator, roles, 'users.is_vip(user) and users.has_discord_role(user, "300")', linked) is G
    assert await _outcome(evaluator, roles, "users.is_linked(user)", linked) is G
    assert await _outcome(evaluator, roles, "user.platform == Platform::Discord", linked) is G


# Roles, the broadcaster and hand-picked members.


@pytest.mark.asyncio
async def test_a_rule_can_use_other_roles(evaluator: RuleEvaluator, roles: _Roles, helix: FakeHelix) -> None:
    assert await evaluator.evaluate(_REGULARS, Subject(account=_TWITCH)) == RuleResult(outcome=N)
    assert helix.calls == [("subscriptions", _TWITCH_ID)]
    subscriber: Final = Subject(account=_TWITCH, facts=_BADGES)
    assert await evaluator.evaluate(_REGULARS, subscriber) == RuleResult(outcome=G)
    both: Final = "user.has_role(Role::Regulars) and user.has_role(Role::Everyone)"
    assert await _outcome(evaluator, roles, both, subscriber) is G
    assert await _outcome(evaluator, roles, both) is N


@pytest.mark.asyncio
async def test_the_broadcaster_is_hard_coded(evaluator: RuleEvaluator, roles: _Roles) -> None:
    broadcaster: Final = Subject(account=_BROADCASTER)
    assert await _outcome(evaluator, roles, "user.is_broadcaster()", broadcaster) is G
    assert await _outcome(evaluator, roles, "user.has_role(Role::Broadcaster)", broadcaster) is G
    assert await _outcome(evaluator, roles, "user.is_broadcaster() or user.has_role(Role::Broadcaster)") is N


@pytest.mark.asyncio
async def test_hand_picked_members_of_the_role_whose_rule_runs(evaluator: RuleEvaluator, roles: _Roles) -> None:
    roles.members[_HELPERS] = {_DISCORD}
    assert await evaluator.evaluate(_HELPERS, Subject(account=_DISCORD)) == RuleResult(outcome=G)
    assert await evaluator.evaluate(_HELPERS, Subject(account=_TWITCH, linked=_DISCORD)) == RuleResult(outcome=G)
    assert await evaluator.evaluate(_HELPERS, Subject(account=_TWITCH)) == RuleResult(outcome=N)
    # Another role's rule asks its own list: the tested role has no members.
    tested: Final = Subject(account=_DISCORD)
    assert await _outcome(evaluator, roles, "users.hand_picked(user)", tested) is N
    assert await _outcome(evaluator, roles, "user.has_role(Role::Helpers)", tested) is G


@pytest.mark.asyncio
async def test_the_user_value_carries_login_and_name_if_known(evaluator: RuleEvaluator, roles: _Roles) -> None:
    roles.rules[_TESTED] = _compiled('user.login == "viewer_a" and user.key == "twitch:100"')
    subject: Final = Subject(account=_TWITCH)
    assert (await evaluator.evaluate(_TESTED, subject)).outcome is N
    user: Final = user_value(Platform.TWITCH, _TWITCH_ID, "viewer_a", "Viewer_A")
    assert (await evaluator.evaluate(_TESTED, subject, user=user)).outcome is G
    assert user_of(subject) == user  # `User` compares by key.


# Failing closed.


@pytest.mark.asyncio
async def test_the_first_unavailable_value_aborts_the_rule(
    evaluator: RuleEvaluator, roles: _Roles, helix: FakeHelix
) -> None:
    helix.is_down = True
    for source in [
        "users.is_vip(user)",
        "not users.is_vip(user)",
        "users.is_vip(user) or true",
        "(users.follow_age(user) ?? 0s) < 1h",
        "match users.sub_tier(user) { Option::Some(_) => false, Option::None => true }",
    ]:
        result = await _evaluate(evaluator, roles, source)
        assert result.outcome is U, source
        assert result.reason is not None
        assert "Twitch" in result.reason or "failed" in result.reason
    # Short-circuiting: what isn't asked for can't be missing.
    assert await _outcome(evaluator, roles, "true or users.is_vip(user)") is G
    assert await _outcome(evaluator, roles, "users.chat_messages(user) > 0 and users.is_vip(user)") is N


@pytest.mark.asyncio
async def test_a_missing_scope_makes_the_attribute_unavailable(
    evaluator: RuleEvaluator, roles: _Roles, helix: FakeHelix
) -> None:
    helix.granted_scopes.discard(AuthScope.CHANNEL_READ_VIPS)
    result: Final = await _evaluate(evaluator, roles, "not users.is_vip(user)")
    assert result.outcome is U
    assert result.reason == "VIP: the scope channel:read:vips is missing"


@pytest.mark.asyncio
async def test_the_last_known_value_is_used_while_twitch_is_down(
    evaluator: RuleEvaluator, roles: _Roles, helix: FakeHelix
) -> None:
    helix.vips.add(_TWITCH_ID)
    assert await _outcome(evaluator, roles, "users.is_vip(user)") is G
    helix.is_down = True
    assert await _outcome(evaluator, roles, "users.is_vip(user)") is G


@pytest.mark.asyncio
async def test_sub_months_outside_the_chat_need_a_recent_message(evaluator: RuleEvaluator, roles: _Roles) -> None:
    result: Final = await _evaluate(evaluator, roles, "(users.sub_months(user) ?? 0) >= 1")
    assert result.outcome is U
    assert result.reason == "sub months: only known from a Twitch chat message (last 24 h)"


@pytest.mark.asyncio
async def test_an_unknown_inner_role_makes_the_rule_unknown(
    evaluator: RuleEvaluator, roles: _Roles, helix: FakeHelix
) -> None:
    helix.is_down = True
    assert await _outcome(evaluator, roles, "not user.has_role(Role::Subscribers)") is U
    assert (await evaluator.evaluate(_REGULARS, Subject(account=_TWITCH))).outcome is U


@pytest.mark.asyncio
async def test_a_cycle_or_a_missing_role_is_unknown(evaluator: RuleEvaluator, roles: _Roles) -> None:
    roles.rules[_EVERYONE] = _compiled("user.has_role(Role::Tested)")  # As if the database were edited by hand.
    result: Final = await _evaluate(evaluator, roles, "user.has_role(Role::Everyone)")
    assert result == RuleResult(outcome=U, reason="the roles depend on each other in a circle")
    del roles.rules[_EVERYONE]
    assert await _outcome(evaluator, roles, "user.has_role(Role::Everyone)") is U
    assert (await evaluator.evaluate(99, Subject(account=_TWITCH))) == RuleResult(
        outcome=U, reason="there is no role 99"
    )


@pytest.mark.asyncio
async def test_a_runtime_error_is_unknown(evaluator: RuleEvaluator, roles: _Roles) -> None:
    result: Final = await _evaluate(evaluator, roles, "users.sub_tier(user).unwrap() >= 1")
    assert result.outcome is U
    assert result.reason is not None
    assert result.reason.startswith("the rule failed")


@pytest.mark.asyncio
async def test_the_step_budget_is_shared_by_the_roles_a_rule_uses(attributes: UserAttributes, roles: _Roles) -> None:
    evaluator: Final = RuleEvaluator(attributes=attributes, roles=roles, max_steps=100, now=lambda: _NOW)
    long: Final = "(1..=30).to_list().all(|n| n > 0)"
    roles.rules[_HELPERS] = _compiled(long)
    assert await _outcome(evaluator, roles, long) is G
    result: Final = await _evaluate(evaluator, roles, f"user.has_role(Role::Helpers) and {long}")
    assert result.outcome is U
    roles.rules[_REGULARS] = _compiled(long)
    last: Final = await _evaluate(evaluator, roles, "user.has_role(Role::Helpers) and user.has_role(Role::Regulars)")
    assert last == RuleResult(outcome=U, reason="the rules took more than 100 steps")


@pytest.mark.asyncio
async def test_the_time_budget(attributes: UserAttributes, roles: _Roles, helix: FakeHelix) -> None:
    class _SlowHelix(FakeHelix):
        async def is_vip(self, user_id: str) -> bool:
            await asyncio.sleep(10)
            return False

    slow: Final = UserAttributes(
        database=attributes._database,  # type: ignore[reportPrivateUsage]
        chat_activity=attributes._chat_activity,  # type: ignore[reportPrivateUsage]
        helix=_SlowHelix(),
        discord_members=FakeDiscordMembers(),
        now=lambda: _NOW,
    )
    evaluator: Final = RuleEvaluator(attributes=slow, roles=roles, timeout=timedelta(milliseconds=20), now=lambda: _NOW)
    result: Final = await _evaluate(evaluator, roles, "users.is_vip(user)")
    assert result == RuleResult(outcome=U, reason="it took longer than 0.02 s")
