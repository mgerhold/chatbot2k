"""User attributes for the permission system (#505, R2): what a role rule (R3) can ask about a user.

**Subjects.** A `Subject` is the user a check is about: their account (Twitch or Discord), the linked account of the
other platform if they linked them (`AccountLink`; linked accounts share attributes, decision 10), and the facts of
the chat message being handled, if any (`ChatMessage.sender_facts`).

**Attributes and their sources** (each value is known, known absent or unavailable, see
`chatbot2k.user_attributes.facts`):

- Twitch moderator: the message's badge, else Helix moderators (fresh for 60 s).
- VIP: the badge, else Helix VIPs (optional scope `channel:read:vips`; 10 min).
- Subscriber and tier: the badge, else Helix subscriptions (10 min).
- Sub months and founder: the message's badge-info and badges, else those of the user's last Twitch message up to 24 h
  old (Helix doesn't tell).
- Follow date: Helix followers (1 h), updated by follow events.
- Account creation date: Helix users (30 days).
- Chat totals: `ChatActivity.chatter_total` (#593), always current.
- Discord member (roles, administrator, member since, booster): the message's member, else `guild.fetch_member`
  (10 min).
- Linked: `AccountLink`, always current.

Known-absent answers are kept as long as known ones. When a source is unavailable, the last known value up to 24 hours
old is used. A Twitch attribute of a user without a Twitch account (a Discord user who didn't link one) is known
absent (`False` for the yes/no ones), and so are the Discord ones of a user without a Discord account.

**Scopes.** `scope_statuses` tells which Helix sources need which scope of the broadcaster's channel connection and
whether it is granted: without it the source's attributes are unavailable (the roles page warns about it, R6).

**Privacy.** Everything is kept in memory only; `forget_user` drops a user's entries (the privacy page). The role rules
of the permission system (`chatbot2k.roles`) use these attributes.
"""

from collections.abc import Awaitable
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from enum import StrEnum
from typing import TYPE_CHECKING
from typing import Final
from typing import Optional
from typing import final

from twitchAPI.type import AuthScope

from chatbot2k.chat_activity import ChatterTotal
from chatbot2k.database.engine import Database
from chatbot2k.twitch_events.dispatcher import TwitchEventDispatcher
from chatbot2k.twitch_events.models import FollowEvent
from chatbot2k.types.chat_message import ChatMessage
from chatbot2k.types.chat_platform import ChatPlatform
from chatbot2k.types.sender_facts import DiscordMemberFacts
from chatbot2k.types.sender_facts import SenderFacts
from chatbot2k.types.sender_facts import TwitchBadgeFacts
from chatbot2k.types.user_info import LoginPlatform
from chatbot2k.types.user_info import Viewer
from chatbot2k.user_attributes.facts import Fact
from chatbot2k.user_attributes.facts import FactCache
from chatbot2k.user_attributes.facts import FactState
from chatbot2k.user_attributes.facts import absent
from chatbot2k.user_attributes.facts import known
from chatbot2k.user_attributes.facts import of_optional
from chatbot2k.user_attributes.facts import unavailable
from chatbot2k.user_attributes.sources import DiscordMemberSource
from chatbot2k.user_attributes.sources import HelixSource

if TYPE_CHECKING:
    from chatbot2k.chat_activity import ChatActivity

MODERATORS_FRESHNESS: Final = timedelta(seconds=60)
VIPS_FRESHNESS: Final = timedelta(minutes=10)
SUBSCRIPTIONS_FRESHNESS: Final = timedelta(minutes=10)
FOLLOWERS_FRESHNESS: Final = timedelta(hours=1)
ACCOUNTS_FRESHNESS: Final = timedelta(days=30)
DISCORD_MEMBERS_FRESHNESS: Final = timedelta(minutes=10)
# The badges of a user's last Twitch message are used outside the chat for this long (for sub months and founder,
# which Helix doesn't tell). Like any last known value.
BADGES_FRESHNESS: Final = timedelta(0)


@final
@dataclass(frozen=True)
class Account:
    """A user's account on a chat platform (Twitch or Discord)."""

    platform: ChatPlatform
    user_id: str


@final
@dataclass(frozen=True, kw_only=True)
class Subject:
    """The user a check is about (see the module's description)."""

    account: Account
    # The account of the other platform, if the user linked them.
    linked: Optional[Account] = None
    # The facts of the chat message being handled (of `account`), if any.
    facts: Optional[SenderFacts] = None

    def account_on(self, platform: ChatPlatform) -> Optional[Account]:
        """The user's account on the platform, their own or the linked one."""
        for account in (self.account, self.linked):
            if account is not None and account.platform == platform:
                return account
        return None

    @property
    def twitch_badges(self) -> Optional[TwitchBadgeFacts]:
        return self.facts if isinstance(self.facts, TwitchBadgeFacts) else None

    @property
    def discord_member(self) -> Optional[DiscordMemberFacts]:
        return self.facts if isinstance(self.facts, DiscordMemberFacts) else None


@final
class AttributeSource(StrEnum):
    """Where attributes come from (for the scope warnings of the roles page)."""

    TWITCH_MODERATORS = "twitch_moderators"
    TWITCH_VIPS = "twitch_vips"
    TWITCH_SUBSCRIPTIONS = "twitch_subscriptions"
    TWITCH_FOLLOWERS = "twitch_followers"
    TWITCH_USERS = "twitch_users"
    DISCORD_MEMBERS = "discord_members"
    CHAT_TOTALS = "chat_totals"
    ACCOUNT_LINKS = "account_links"


# The scope of the broadcaster's channel connection each Helix source needs. The others need none.
REQUIRED_SCOPES: Final[dict[AttributeSource, AuthScope]] = {
    AttributeSource.TWITCH_MODERATORS: AuthScope.MODERATION_READ,
    AttributeSource.TWITCH_VIPS: AuthScope.CHANNEL_READ_VIPS,
    AttributeSource.TWITCH_SUBSCRIPTIONS: AuthScope.CHANNEL_READ_SUBSCRIPTIONS,
    AttributeSource.TWITCH_FOLLOWERS: AuthScope.MODERATOR_READ_FOLLOWERS,
}


@final
@dataclass(frozen=True, kw_only=True)
class ScopeStatus:
    """Whether a source has the scope it needs."""

    source: AttributeSource
    # E.g. "channel:read:vips".
    scope: str
    is_granted: bool


@final
class UserAttributes:
    """The attributes of subjects, with their sources and caches (see the module's description)."""

    def __init__(
        self,
        *,
        database: Database,
        chat_activity: "ChatActivity",
        helix: HelixSource,
        discord_members: DiscordMemberSource,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._database: Final = database
        self._chat_activity: Final = chat_activity
        self._helix: Final = helix
        self._discord_members: Final = discord_members
        self._moderators: Final = FactCache[str, bool](name="moderators", freshness=MODERATORS_FRESHNESS, now=now)
        self._vips: Final = FactCache[str, bool](name="VIPs", freshness=VIPS_FRESHNESS, now=now)
        self._subscriptions: Final = FactCache[str, int](
            name="subscriptions", freshness=SUBSCRIPTIONS_FRESHNESS, now=now
        )
        self._followers: Final = FactCache[str, datetime](name="followers", freshness=FOLLOWERS_FRESHNESS, now=now)
        self._accounts: Final = FactCache[str, datetime](name="accounts", freshness=ACCOUNTS_FRESHNESS, now=now)
        self._badges: Final = FactCache[str, TwitchBadgeFacts](name="badges", freshness=BADGES_FRESHNESS, now=now)
        self._members: Final = FactCache[str, DiscordMemberFacts](
            name="Discord members", freshness=DISCORD_MEMBERS_FRESHNESS, now=now
        )

    # Subjects.

    def subject_of_account(self, account: Account, *, facts: Optional[SenderFacts] = None) -> Subject:
        """The subject of an account, with the linked account."""
        return Subject(account=account, linked=self._linked_account(account), facts=facts)

    def subject_of_message(self, chat_message: ChatMessage) -> Optional[Subject]:
        """The sender of a chat message, with its facts. `None` if the chat doesn't tell who sent it (or isn't Twitch
        or Discord)."""
        sender: Final = chat_message.sender
        if sender is None or sender.platform not in (ChatPlatform.TWITCH, ChatPlatform.DISCORD):
            return None
        return self.subject_of_account(Account(sender.platform, sender.user_id), facts=chat_message.sender_facts)

    @staticmethod
    def subject_of_viewer(viewer: Viewer) -> Subject:
        """Whoever is logged in to the web interface (`Viewer` already has the linked account)."""
        twitch: Final = None if viewer.twitch is None else Account(ChatPlatform.TWITCH, viewer.twitch.id)
        discord: Final = None if viewer.discord is None else Account(ChatPlatform.DISCORD, viewer.discord.id)
        accounts: Final = [account for account in (twitch, discord) if account is not None]
        logged_in: Final = (
            discord if viewer.logged_in_with == LoginPlatform.DISCORD and discord is not None else accounts[0]
        )
        other: Final = next((account for account in accounts if account != logged_in), None)
        return Subject(account=logged_in, linked=other)

    # Keeping the caches up to date.

    def record_chat_message(self, chat_message: ChatMessage) -> None:
        """Keeps what a chat message tells about its sender: the Twitch badges (also for sub months and founder
        outside the chat, as last known values) and the Discord member."""
        sender: Final = chat_message.sender
        facts: Final = chat_message.sender_facts
        if sender is None or facts is None:
            return
        if sender.platform == ChatPlatform.TWITCH and isinstance(facts, TwitchBadgeFacts):
            self._badges.put(sender.user_id, known(facts))
            self._moderators.put(sender.user_id, known(facts.is_moderator or facts.is_broadcaster))
            self._vips.put(sender.user_id, known(facts.is_vip))
            self._subscriptions.put(sender.user_id, of_optional(facts.sub_tier if facts.is_subscriber else None))
        elif sender.platform == ChatPlatform.DISCORD and isinstance(facts, DiscordMemberFacts):
            self._members.put(sender.user_id, known(facts))

    def subscribe(self, dispatcher: TwitchEventDispatcher) -> Callable[[], None]:
        """Follow events update the follow dates. Returns a function that ends the subscription."""
        return dispatcher.subscribe(FollowEvent, self._on_follow)

    async def _on_follow(self, event: FollowEvent) -> None:
        if event.user is not None:
            self._followers.put(event.user.user_id, known(event.followed_at))

    def forget_user(self, account: Account) -> None:
        """Drops everything kept in memory about an account (the privacy page)."""
        if account.platform == ChatPlatform.TWITCH:
            for cache in (self._moderators, self._vips, self._subscriptions, self._followers, self._accounts):
                cache.forget(account.user_id)
            self._badges.forget(account.user_id)
        elif account.platform == ChatPlatform.DISCORD:
            self._members.forget(account.user_id)

    # Scopes.

    def scope_statuses(self) -> list[ScopeStatus]:
        """Which scope each Helix source needs, and whether the broadcaster's channel connection has it."""
        return [
            ScopeStatus(source=source, scope=scope.value, is_granted=self._helix.is_scope_granted(scope))
            for source, scope in REQUIRED_SCOPES.items()
        ]

    def required_scope(self, source: AttributeSource) -> Optional[str]:
        """The scope a source needs (`None` if it needs none)."""
        scope: Final = REQUIRED_SCOPES.get(source)
        return None if scope is None else scope.value

    # Twitch.

    def is_broadcaster(self, subject: Subject) -> Fact[bool]:
        """Whether the subject is the broadcaster, as the Twitch chat message tells (its login is the channel's
        name). Unavailable without a Twitch message: the web interface knows it otherwise (R4/R5 decide how roles
        use it)."""
        badges: Final = subject.twitch_badges
        if badges is not None:
            return known(badges.is_broadcaster)
        if subject.account_on(ChatPlatform.TWITCH) is None:
            return known(False)
        return unavailable("only known from a Twitch chat message")

    async def is_twitch_moderator(self, subject: Subject) -> Fact[bool]:
        """Whether the subject moderates the Twitch channel (the broadcaster does, implicitly)."""
        badges: Final = subject.twitch_badges
        if badges is not None:
            return known(badges.is_moderator or badges.is_broadcaster)
        user_id: Final = self._twitch_id(subject)
        if user_id is None:
            return known(False)
        return await self._moderators.get(user_id, lambda: _ask(self._helix.is_moderator(user_id)))

    async def is_vip(self, subject: Subject) -> Fact[bool]:
        badges: Final = subject.twitch_badges
        if badges is not None:
            return known(badges.is_vip)
        user_id: Final = self._twitch_id(subject)
        if user_id is None:
            return known(False)
        return await self._vips.get(user_id, lambda: _ask(self._helix.is_vip(user_id)))

    async def sub_tier(self, subject: Subject) -> Fact[int]:
        """1, 2 or 3; known absent if the subject doesn't subscribe."""
        badges: Final = subject.twitch_badges
        if badges is not None:
            return of_optional(badges.sub_tier if badges.is_subscriber else None)
        user_id: Final = self._twitch_id(subject)
        if user_id is None:
            return absent()
        return await self._subscriptions.get(user_id, lambda: _ask_optional(self._helix.subscription_tier(user_id)))

    async def is_subscriber(self, subject: Subject) -> Fact[bool]:
        return _is_present(await self.sub_tier(subject))

    def sub_months(self, subject: Subject) -> Fact[int]:
        """How many months the subject has subscribed: from the message's badge-info, or from the badges of their last
        Twitch message up to 24 h old (Helix doesn't tell). Known absent if they don't subscribe."""
        badges: Final = self._badges_of(subject)
        if not badges.is_available or badges.value is None:
            return unavailable(badges.reason or "only known from a Twitch chat message")
        if not badges.value.is_subscriber:
            return absent()
        return _with_last_known(of_optional(badges.value.sub_months), badges.last_known_at)

    def is_founder(self, subject: Subject) -> Fact[bool]:
        """Whether the subject is one of the channel's founders (badge; outside the chat like `sub_months`)."""
        badges: Final = self._badges_of(subject)
        if not badges.is_available or badges.value is None:
            return unavailable(badges.reason or "only known from a Twitch chat message")
        return _with_last_known(known(badges.value.is_founder), badges.last_known_at)

    async def followed_at(self, subject: Subject) -> Fact[datetime]:
        """When the subject followed the channel; known absent if they don't follow it."""
        user_id: Final = self._twitch_id(subject)
        if user_id is None:
            return absent()
        return await self._followers.get(user_id, lambda: _ask_optional(self._helix.followed_at(user_id)))

    async def account_created_at(self, subject: Subject) -> Fact[datetime]:
        """When the subject's Twitch account was created; known absent without one."""
        user_id: Final = self._twitch_id(subject)
        if user_id is None:
            return absent()
        return await self._accounts.get(user_id, lambda: _ask_optional(self._helix.account_created_at(user_id)))

    def chat_total(self, subject: Subject) -> Fact[ChatterTotal]:
        """The subject's chat messages of all time and the streams they chatted in (Twitch only, #593); known absent
        without any."""
        user_id: Final = self._twitch_id(subject)
        if user_id is None:
            return absent()
        return of_optional(self._chat_activity.chatter_total(ChatPlatform.TWITCH, user_id))

    # Discord.

    async def discord_member(self, subject: Subject) -> Fact[DiscordMemberFacts]:
        """The subject as a member of the bot's Discord server(s): roles, administrator, member since, booster. Known
        absent if they aren't a member (or have no Discord account)."""
        member: Final = subject.discord_member
        if member is not None:
            return known(member)
        account: Final = subject.account_on(ChatPlatform.DISCORD)
        if account is None:
            return absent()
        user_id: Final = account.user_id
        return await self._members.get(user_id, lambda: _ask_optional(self._discord_members.member_facts(user_id)))

    # Accounts.

    @staticmethod
    def is_linked(subject: Subject) -> bool:
        """Whether the subject linked a Twitch and a Discord account."""
        return subject.linked is not None

    # Internals.

    def _linked_account(self, account: Account) -> Optional[Account]:
        if account.platform == ChatPlatform.TWITCH:
            link = self._database.get_account_link(twitch_user_id=account.user_id)
            return None if link is None else Account(ChatPlatform.DISCORD, link.discord_user_id)
        if account.platform == ChatPlatform.DISCORD:
            link = self._database.get_account_link(discord_user_id=account.user_id)
            return None if link is None else Account(ChatPlatform.TWITCH, link.twitch_user_id)
        return None

    @staticmethod
    def _twitch_id(subject: Subject) -> Optional[str]:
        account: Final = subject.account_on(ChatPlatform.TWITCH)
        return None if account is None else account.user_id

    def _badges_of(self, subject: Subject) -> Fact[TwitchBadgeFacts]:
        badges: Final = subject.twitch_badges
        if badges is not None:
            return known(badges)
        user_id: Final = self._twitch_id(subject)
        if user_id is None:
            return known(_NO_BADGES)
        return self._badges.last_known(user_id) or unavailable("only known from a Twitch chat message (last 24 h)")


# The badges of a user without a Twitch account.
_NO_BADGES: Final = TwitchBadgeFacts(
    is_broadcaster=False,
    is_moderator=False,
    is_vip=False,
    is_subscriber=False,
    sub_tier=None,
    sub_months=None,
    is_founder=False,
)


async def _ask[V](answer: Awaitable[V]) -> Fact[V]:
    return known(await answer)


async def _ask_optional[V](answer: Awaitable[Optional[V]]) -> Fact[V]:
    return of_optional(await answer)


def _is_present[V](fact: Fact[V]) -> Fact[bool]:
    if fact.state == FactState.UNAVAILABLE:
        return unavailable(fact.reason or "unavailable")
    return Fact[bool](state=FactState.KNOWN, value=fact.state == FactState.KNOWN, last_known_at=fact.last_known_at)


def _with_last_known[V](fact: Fact[V], last_known_at: Optional[datetime]) -> Fact[V]:
    """`fact`, derived from a last known value (fetched at `last_known_at`), marked as last known like it."""
    if last_known_at is None:
        return fact
    return Fact[V](state=fact.state, value=fact.value, last_known_at=last_known_at)
