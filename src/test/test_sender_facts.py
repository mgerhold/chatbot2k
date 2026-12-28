"""Tests for `chatbot2k.types.sender_facts` and the Discord member facts (#505, R2): what a chat message tells about
its sender, and that the permission levels are derived from it exactly as before."""

from datetime import UTC
from datetime import datetime
from typing import Final
from unittest.mock import MagicMock

import discord
import pytest

from chatbot2k.chats.discord_chat import combined_member_facts
from chatbot2k.chats.discord_chat import discord_member_facts_of
from chatbot2k.types.permission_level import PermissionLevel
from chatbot2k.types.sender_facts import DiscordMemberFacts
from chatbot2k.types.sender_facts import TwitchBadgeFacts
from chatbot2k.types.sender_facts import discord_permission_level
from chatbot2k.types.sender_facts import twitch_badge_facts_of
from chatbot2k.types.sender_facts import twitch_permission_level

_CHANNEL: Final = "the_channel"


def _twitch(
    *,
    login: str = "viewer_a",
    is_moderator: bool = False,
    is_vip: bool = False,
    is_subscriber: bool = False,
    badges: dict[str, str] | None = None,
    badge_info: dict[str, str] | None = None,
) -> TwitchBadgeFacts:
    return twitch_badge_facts_of(
        login=login,
        channel=_CHANNEL,
        is_moderator=is_moderator,
        is_vip=is_vip,
        is_subscriber=is_subscriber,
        badges=badges,
        badge_info=badge_info,
    )


def test_a_viewer_without_badges() -> None:
    assert _twitch() == TwitchBadgeFacts(
        is_broadcaster=False,
        is_moderator=False,
        is_vip=False,
        is_subscriber=False,
        sub_tier=None,
        sub_months=None,
        is_founder=False,
    )


@pytest.mark.parametrize(
    ("version", "tier"),
    [("0", 1), ("12", 1), ("2000", 2), ("2024", 2), ("3000", 3), ("3012", 3), ("odd", 1)],
)
def test_the_subscriber_badge_tells_the_tier(version: str, tier: int) -> None:
    facts: Final = _twitch(is_subscriber=True, badges={"subscriber": version}, badge_info={"subscriber": "14"})

    assert (facts.is_subscriber, facts.sub_tier, facts.sub_months) == (True, tier, 14)


def test_a_founder_subscribes_with_the_months_of_the_founder_badge() -> None:
    facts: Final = _twitch(badges={"founder": "0"}, badge_info={"founder": "20"})

    assert (facts.is_founder, facts.is_subscriber, facts.sub_tier, facts.sub_months) == (True, True, 1, 20)


def test_months_without_a_subscription_dont_count() -> None:
    # Twitch keeps the badge-info of a former subscriber in some cases.
    facts: Final = _twitch(badge_info={"subscriber": "5"})

    assert (facts.is_subscriber, facts.sub_months) == (False, None)


def test_the_twitch_permission_level_is_derived_as_before() -> None:
    assert twitch_permission_level(_twitch(login=_CHANNEL)) == PermissionLevel.ADMIN
    assert twitch_permission_level(_twitch(is_moderator=True)) == PermissionLevel.MODERATOR
    assert twitch_permission_level(_twitch(is_vip=True, is_subscriber=True)) == PermissionLevel.VIEWER
    # The broadcaster is the channel's login, also with the moderator flag.
    facts: Final = _twitch(login=_CHANNEL, is_moderator=True)
    assert facts.is_broadcaster and twitch_permission_level(facts) == PermissionLevel.ADMIN


def _member_facts(*, roles: frozenset[str] = frozenset(), is_administrator: bool = False) -> DiscordMemberFacts:
    return DiscordMemberFacts(role_ids=roles, is_administrator=is_administrator, member_since=None, is_booster=False)


def test_the_discord_permission_level_is_derived_as_before() -> None:
    assert discord_permission_level(None, moderator_role_id=5) == PermissionLevel.VIEWER
    assert discord_permission_level(_member_facts(is_administrator=True), moderator_role_id=5) == PermissionLevel.ADMIN
    assert (
        discord_permission_level(_member_facts(roles=frozenset({"5"})), moderator_role_id=5)
        == PermissionLevel.MODERATOR
    )
    assert discord_permission_level(_member_facts(roles=frozenset({"5"})), moderator_role_id=None) == (
        PermissionLevel.VIEWER
    )
    assert discord_permission_level(_member_facts(roles=frozenset({"6"})), moderator_role_id=5) == (
        PermissionLevel.VIEWER
    )


def _role(role_id: int, *, is_default: bool = False) -> MagicMock:
    role: Final = MagicMock(spec=discord.Role)
    role.id = role_id
    role.is_default.return_value = is_default
    return role


def test_the_member_facts_of_a_discord_member() -> None:
    member: Final = MagicMock(spec=discord.Member)
    member.roles = [_role(1, is_default=True), _role(20), _role(30)]
    member.guild_permissions = discord.Permissions(administrator=False)
    member.joined_at = datetime(2025, 3, 1, 12, tzinfo=UTC)
    member.premium_since = datetime(2026, 1, 1, tzinfo=UTC)

    assert discord_member_facts_of(member) == DiscordMemberFacts(
        role_ids=frozenset({"20", "30"}),
        is_administrator=False,
        member_since=datetime(2025, 3, 1, 12, tzinfo=UTC),
        is_booster=True,
    )


def test_member_facts_of_several_servers_are_combined() -> None:
    first: Final = DiscordMemberFacts(
        role_ids=frozenset({"1"}),
        is_administrator=False,
        member_since=datetime(2026, 1, 1, tzinfo=UTC),
        is_booster=True,
    )
    second: Final = DiscordMemberFacts(
        role_ids=frozenset({"2"}),
        is_administrator=True,
        member_since=datetime(2025, 1, 1, tzinfo=UTC),
        is_booster=False,
    )

    assert combined_member_facts([first, second]) == DiscordMemberFacts(
        role_ids=frozenset({"1", "2"}),
        is_administrator=True,
        member_since=datetime(2025, 1, 1, tzinfo=UTC),
        is_booster=True,
    )
    assert combined_member_facts([first]) == first
    assert combined_member_facts([]) is None
