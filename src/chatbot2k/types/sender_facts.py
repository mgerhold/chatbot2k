"""What a chat message tells about its sender, for the permission system (#505, R2): the raw facts a role rule can use.

- **Twitch:** the badges of the message (`badges` and `badge-info` IRC tags).
- **Discord:** the member the message comes from (roles, administrator, member since, booster), in the server of the
  message.

The bot's permission levels (`PermissionLevel`) are derived from these facts, exactly as before
(`twitch_permission_level`, `discord_permission_level`).
"""

from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.types.permission_level import PermissionLevel

# Twitch's subscriber badge versions: tier 1 badges are numbered by months (0, 3, 6, ...), tier 2 badges from 2000 on,
# tier 3 badges from 3000 on.
_TIER_2_BADGE_VERSION: Final = 2000
_TIER_3_BADGE_VERSION: Final = 3000


@final
@dataclass(frozen=True, kw_only=True)
class TwitchBadgeFacts:
    """The badges of a Twitch chat message's sender."""

    # The sender is the channel's broadcaster (their login is the channel's name).
    is_broadcaster: bool
    is_moderator: bool
    is_vip: bool
    is_subscriber: bool
    # 1, 2 or 3; `None` if not subscribed (or Twitch doesn't tell).
    sub_tier: Optional[int]
    # How many months the sender has subscribed (`badge-info`); `None` if not subscribed (or Twitch doesn't tell).
    sub_months: Optional[int]
    # One of the channel's first subscribers (the founder badge replaces the subscriber badge).
    is_founder: bool


@final
@dataclass(frozen=True, kw_only=True)
class DiscordMemberFacts:
    """A Discord user as a member of the bot's server (of the message's server, for a message)."""

    # The IDs of the member's roles (without the @everyone role).
    role_ids: frozenset[str]
    is_administrator: bool
    # When the user joined the server (`None` if Discord doesn't tell).
    member_since: Optional[datetime]
    # Whether the member boosts the server.
    is_booster: bool


type SenderFacts = TwitchBadgeFacts | DiscordMemberFacts


def twitch_badge_facts_of(
    *,
    login: str,
    channel: str,
    is_moderator: bool,
    is_vip: bool,
    is_subscriber: bool,
    badges: Optional[dict[str, str]],
    badge_info: Optional[dict[str, str]],
) -> TwitchBadgeFacts:
    """The facts of a Twitch chat message (the parsed tags of twitchAPI's `ChatUser`)."""
    badges_: Final = badges or {}
    badge_info_: Final = badge_info or {}
    is_founder: Final = "founder" in badges_
    tier: Optional[int] = None
    if is_subscriber or is_founder:
        tier = _tier_of(badges_.get("subscriber"))
    months: Final = _int_or_none(badge_info_.get("subscriber") or badge_info_.get("founder"))
    return TwitchBadgeFacts(
        is_broadcaster=login == channel,
        is_moderator=is_moderator,
        is_vip=is_vip,
        is_subscriber=is_subscriber or is_founder,
        sub_tier=tier,
        sub_months=months if is_subscriber or is_founder else None,
        is_founder=is_founder,
    )


def twitch_permission_level(facts: TwitchBadgeFacts) -> PermissionLevel:
    """The bot's permission level of a Twitch chat message's sender (unchanged by #505 R2)."""
    if facts.is_broadcaster:
        return PermissionLevel.ADMIN
    return PermissionLevel.MODERATOR if facts.is_moderator else PermissionLevel.VIEWER


def discord_permission_level(
    facts: Optional[DiscordMemberFacts], *, moderator_role_id: Optional[int]
) -> PermissionLevel:
    """The bot's permission level of a Discord message's sender (unchanged by #505 R2): server administrators are
    broadcasters, members with the moderator role (`DISCORD_MODERATOR_ROLE_ID`) moderators. Without a member (e.g. a
    direct message), a viewer."""
    if facts is None:
        return PermissionLevel.VIEWER
    if facts.is_administrator:
        return PermissionLevel.ADMIN
    if moderator_role_id is not None and str(moderator_role_id) in facts.role_ids:
        return PermissionLevel.MODERATOR
    return PermissionLevel.VIEWER


def as_utc(timestamp: Optional[datetime]) -> Optional[datetime]:
    """Discord's times have a time zone; a naive one is taken as UTC."""
    if timestamp is None:
        return None
    return timestamp.replace(tzinfo=UTC) if timestamp.tzinfo is None else timestamp.astimezone(UTC)


def _tier_of(version: Optional[str]) -> int:
    number: Final = _int_or_none(version)
    if number is None:
        return 1
    if number >= _TIER_3_BADGE_VERSION:
        return 3
    if number >= _TIER_2_BADGE_VERSION:
        return 2
    return 1


def _int_or_none(text: Optional[str]) -> Optional[int]:
    if text is None:
        return None
    try:
        return int(text)
    except ValueError:
        return None
