"""Fakes of the sources of user attributes (#505): Helix and the bot's Discord connection. Never the real ones."""

from datetime import datetime
from typing import Final
from typing import Optional

from twitchAPI.type import AuthScope

from chatbot2k.types.sender_facts import DiscordMemberFacts
from chatbot2k.user_attributes.facts import ScopeMissingError
from chatbot2k.user_attributes.facts import SourceUnavailableError


class FakeHelix:
    """Answers from dictionaries; `is_down` makes every call fail, a missing scope makes its calls raise
    `ScopeMissingError` (like the live source). Counts the calls."""

    def __init__(self) -> None:
        self.granted_scopes: set[AuthScope] = {
            AuthScope.MODERATION_READ,
            AuthScope.CHANNEL_READ_VIPS,
            AuthScope.CHANNEL_READ_SUBSCRIPTIONS,
            AuthScope.MODERATOR_READ_FOLLOWERS,
        }
        self.is_down = False
        self.moderators: set[str] = set()
        self.vips: set[str] = set()
        self.tiers: dict[str, int] = {}
        self.follows: dict[str, datetime] = {}
        self.created: dict[str, datetime] = {}
        self.calls: list[tuple[str, str]] = []

    def is_scope_granted(self, scope: AuthScope) -> bool:
        return scope in self.granted_scopes

    async def is_moderator(self, user_id: str) -> bool:
        self._call("moderators", user_id, AuthScope.MODERATION_READ)
        return user_id in self.moderators

    async def is_vip(self, user_id: str) -> bool:
        self._call("vips", user_id, AuthScope.CHANNEL_READ_VIPS)
        return user_id in self.vips

    async def subscription_tier(self, user_id: str) -> Optional[int]:
        self._call("subscriptions", user_id, AuthScope.CHANNEL_READ_SUBSCRIPTIONS)
        return self.tiers.get(user_id)

    async def followed_at(self, user_id: str) -> Optional[datetime]:
        self._call("followers", user_id, AuthScope.MODERATOR_READ_FOLLOWERS)
        return self.follows.get(user_id)

    async def account_created_at(self, user_id: str) -> Optional[datetime]:
        self._call("users", user_id, None)
        return self.created.get(user_id)

    def _call(self, name: str, user_id: str, scope: Optional[AuthScope]) -> None:
        self.calls.append((name, user_id))
        if self.is_down:
            raise ConnectionError("Twitch is down")
        if scope is not None and scope not in self.granted_scopes:
            raise ScopeMissingError(scope.value)


class FakeDiscordMembers:
    """Members from a dictionary; `is_down` makes every call fail as if the bot weren't connected."""

    def __init__(self) -> None:
        self.members: dict[str, DiscordMemberFacts] = {}
        self.is_down = False
        self.calls: Final[list[str]] = []

    async def member_facts(self, user_id: str) -> Optional[DiscordMemberFacts]:
        self.calls.append(user_id)
        if self.is_down:
            raise SourceUnavailableError("the bot isn't connected to Discord")
        return self.members.get(user_id)
