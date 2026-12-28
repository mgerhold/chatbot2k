"""Quotes (#282): anyone in chat can be quoted, and nothing is shown before a moderator approved it.

- **Creating:** reply to a chat message with `!quote add` (Twitch's reply feature, Discord's replies): the replied-to
  message is quoted as it was written, with its author and message ID. Or `!quote add [@user] <text>` for something
  said on stream (the broadcaster if no `@user`). Who may create quotes is a setting (`QuoteSubmitters`).
- **Approval:** quotes of those who review quotes (the permission `quotes.review`: moderators) and of the broadcaster
  are approved right away; the others wait (`QuoteStatus`) until a reviewer approves or rejects them, in chat
  (`!quote approve <id>`, `!quote reject <id>`) or on the web.
- **Showing:** `!quote` shows a random approved quote, `!quote <id>` a particular one. IDs are never used again (see
  `Quote`), so `!quote 12` always means the same quote.
- **Personal data:** the quoted person's and the creator's IDs and names, and the text (see
  `chatbot2k.personal_data`). Quotes are always escaped where they are shown (`escape_for_chat`, and the templates).
"""

import json
import logging
import random
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from datetime import UTC
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING
from typing import Final
from typing import Optional
from typing import final
from zoneinfo import ZoneInfo

import discord.utils

from chatbot2k.database.engine import Database
from chatbot2k.database.tables import Quote
from chatbot2k.moderator_activity import Moderator
from chatbot2k.moderator_activity import record_moderator_activity
from chatbot2k.roles.audiences import BROADCASTER_ONLY
from chatbot2k.roles.audiences import NO_RESTRICTION
from chatbot2k.roles.audiences import Audience
from chatbot2k.roles.audiences import BuiltinRole
from chatbot2k.roles.permissions import Permission
from chatbot2k.types.chat_message import ChatMessage
from chatbot2k.types.chat_message import ChatUser
from chatbot2k.types.chat_platform import ChatPlatform
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from chatbot2k.types.stream_context import StreamContext

if TYPE_CHECKING:
    from chatbot2k.roles.service import RoleService

logger: Final = logging.getLogger(__name__)

DEFAULT_QUOTE_COOLDOWN_SECONDS: Final = 30
# The longest text of a quote typed in with `!quote add <text>` (a Twitch chat message has at most 500 characters).
MAX_QUOTE_LENGTH: Final = 500


@final
class QuoteStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


@final
class QuoteSubmitters(StrEnum):
    """Who may create quotes (an audience, see `submitters_audience`). Those who review quotes (moderators) and the
    broadcaster always may."""

    EVERYONE = "everyone"
    # The Subscribers role. On Discord, only users who linked a subscribed Twitch account are subscribers.
    SUBSCRIBERS = "subscribers"
    MODERATORS = "moderators"

    @property
    def label(self) -> str:
        match self:
            case QuoteSubmitters.EVERYONE:
                return "Everyone"
            case QuoteSubmitters.SUBSCRIBERS:
                return "Subscribers and moderators"
            case QuoteSubmitters.MODERATORS:
                return "Moderators only"


def platform_name(platform: ChatPlatform) -> str:
    """How a platform is stored with a quote, e.g. "twitch"."""
    return platform.name.lower()


def quote_submitters(database: Database) -> QuoteSubmitters:
    stored: Final = database.retrieve_configuration_setting(ConfigurationSettingKind.QUOTE_SUBMITTERS)
    try:
        return QuoteSubmitters(stored) if stored is not None else QuoteSubmitters.EVERYONE
    except ValueError:
        return QuoteSubmitters.EVERYONE


def quote_cooldown_seconds(database: Database) -> int:
    stored: Final = database.retrieve_configuration_setting(ConfigurationSettingKind.QUOTE_COOLDOWN_SECONDS)
    try:
        return max(0, int(stored)) if stored is not None else DEFAULT_QUOTE_COOLDOWN_SECONDS
    except ValueError:
        return DEFAULT_QUOTE_COOLDOWN_SECONDS


def submitters_audience(roles: "RoleService", submitters: QuoteSubmitters) -> Audience:
    """The audience of the quote submitters setting (#505): everyone → no restriction, subscribers → the Subscribers
    role, moderators → nobody but the broadcaster. Holders of `quotes.review` may always add quotes (see
    `may_create_quotes`)."""
    match submitters:
        case QuoteSubmitters.EVERYONE:
            return NO_RESTRICTION
        case QuoteSubmitters.SUBSCRIBERS:
            return roles.builtin_role_audience(BuiltinRole.SUBSCRIBERS)
        case QuoteSubmitters.MODERATORS:
            return BROADCASTER_ONLY


async def may_create_quotes(roles: "RoleService", chat_message: ChatMessage, submitters: QuoteSubmitters) -> bool:
    """Whether the sender may add quotes: they are among the submitters, or they review quotes (moderators)."""
    audience: Final = submitters_audience(roles, submitters)
    if audience.is_unrestricted:
        return True
    return await roles.holds_for_message(Permission.QUOTES_REVIEW, chat_message) or await roles.permits_message(
        audience, chat_message
    )


def shown_text(quote: Quote) -> str:
    """The text that is shown: the moderator's correction, if any."""
    return quote.edited_text if quote.edited_text is not None else quote.original_text


# The characters CommonMark gives a meaning (it lets a backslash escape any ASCII punctuation): the bot turns its
# answers into plain text for Twitch with a CommonMark parser.
_COMMONMARK_CHARACTERS: Final = re.compile(r"([\\`*_~|<>\[\]()#+\-.!:{}&])")


def escape_for_chat(text: str, platform: ChatPlatform) -> str:
    """A text that someone else wrote (on one line), escaped so that the chat shows it as it is: no formatting, and
    no pings on Discord."""
    one_line: Final = " ".join(text.split())
    match platform:
        case ChatPlatform.TWITCH:
            return _COMMONMARK_CHARACTERS.sub(r"\\\1", one_line)
        case ChatPlatform.DISCORD:
            return discord.utils.escape_mentions(discord.utils.escape_markdown(one_line))
        case ChatPlatform.MOCK:
            return one_line


def format_quote(quote: Quote, *, timezone: ZoneInfo, platform: ChatPlatform) -> str:
    """E.g. `#42 "that's not a bug, that's a feature" — someuser, 2026-12-15`, escaped for the chat."""
    created_at: Final = as_utc(quote.created_at).astimezone(timezone)
    text: Final = escape_for_chat(shown_text(quote), platform)
    name: Final = escape_for_chat(quote.quoted_display_name, platform)
    return f"#{quote.id} “{text}” — {name}, {created_at.date().isoformat()}"


def as_utc(timestamp: datetime) -> datetime:
    """SQLite returns the stored UTC timestamps without a time zone."""
    return timestamp.replace(tzinfo=UTC) if timestamp.tzinfo is None else timestamp


def parse_quote_id(argument: str) -> Optional[int]:
    """The ID in "12" or "#12", `None` if it isn't one."""
    digits: Final = argument.strip().removeprefix("#")
    return int(digits) if digits.isascii() and digits.isdigit() and len(digits) < 10 else None


@final
@dataclass(frozen=True, kw_only=True)
class QuotedPerson:
    """Who said what is quoted. `user_id` is `None` if it isn't known (the broadcaster, without a way to ask Twitch)."""

    platform: str
    user_id: Optional[str]
    login: str
    display_name: str

    @staticmethod
    def of(user: ChatUser) -> "QuotedPerson":
        return QuotedPerson(
            platform=platform_name(user.platform),
            user_id=user.user_id,
            login=user.login,
            display_name=user.display_name,
        )


def create_quote(
    database: Database,
    *,
    chat_message: ChatMessage,
    quoted: QuotedPerson,
    text: str,
    message_id: Optional[str],
    stream: Optional[StreamContext],
    approved: bool,
    now: Optional[datetime] = None,
) -> Quote:
    """Stores a new quote: approved right away if `approved` (its creator reviews quotes: a moderator or the
    broadcaster), pending otherwise."""
    created_at: Final = now or datetime.now(UTC)
    creator: Final = chat_message.sender
    return database.add_quote(
        Quote(
            status=(QuoteStatus.APPROVED if approved else QuoteStatus.PENDING).value,
            chat_platform=platform_name(chat_message.sender_chat.platform),
            quoted_platform=quoted.platform,
            quoted_user_id=quoted.user_id,
            quoted_login=quoted.login,
            quoted_display_name=quoted.display_name,
            creator_platform=None if creator is None else platform_name(creator.platform),
            creator_user_id=None if creator is None else creator.user_id,
            creator_login=None if creator is None else creator.login,
            creator_display_name=None if creator is None else creator.display_name,
            original_text=text,
            message_id=message_id,
            created_at=created_at,
            stream_offset_seconds=(
                None if stream is None else max(0, int((created_at - as_utc(stream.started_at)).total_seconds()))
            ),
            stream_title=None if stream is None else stream.title or None,
            stream_game=None if stream is None else stream.game or None,
            stream_tags=None if stream is None or not stream.tags else json.dumps(list(stream.tags)),
            decided_by=chat_message.sender_name if approved else None,
            decided_at=created_at if approved else None,
        )
    )


@final
class DecisionOutcome(StrEnum):
    DONE = "done"
    UNCHANGED = "unchanged"
    NOT_FOUND = "not_found"


def decide_quote(
    database: Database,
    quote_id: int,
    *,
    approve: bool,
    moderator: Moderator,
    now: Optional[datetime] = None,
) -> DecisionOutcome:
    """Approves or rejects a quote (also one that was decided before, to undo a mistake), and records it in the
    moderators' activity."""
    quote: Final = database.get_quote(id_=quote_id)
    if quote is None:
        return DecisionOutcome.NOT_FOUND
    status: Final = QuoteStatus.APPROVED if approve else QuoteStatus.REJECTED
    if quote.status == status.value:
        return DecisionOutcome.UNCHANGED
    database.decide_quote(
        id_=quote_id, status=status.value, decided_by=moderator.name, decided_at=now or datetime.now(UTC)
    )
    record_moderator_activity(database, moderator, f"{'approved' if approve else 'rejected'} the quote #{quote_id}")
    return DecisionOutcome.DONE


@final
@dataclass
class QuoteDisplayState:
    """What `!quote` remembers between commands: the last quote it showed at random (not to show it twice in a row) and
    when it last showed one in each chat (for the cooldown)."""

    last_random_id: Optional[int] = None
    last_shown_at: dict[ChatPlatform, float] = field(default_factory=dict[ChatPlatform, float])

    def pick_random(self, ids: Sequence[int], *, rng: Optional[random.Random] = None) -> Optional[int]:
        """A random ID, not the last one picked unless it's the only one."""
        candidates: Final = [id_ for id_ in ids if id_ != self.last_random_id] or list(ids)
        if not candidates:
            return None
        picked: Final = (rng or random.Random()).choice(candidates)  # noqa: S311 (not for security)
        self.last_random_id = picked
        return picked

    def is_cooling_down(self, platform: ChatPlatform, cooldown_seconds: int, *, now: Optional[float] = None) -> bool:
        last: Final = self.last_shown_at.get(platform)
        return last is not None and (now if now is not None else time.monotonic()) - last < cooldown_seconds

    def record_shown(self, platform: ChatPlatform, *, now: Optional[float] = None) -> None:
        self.last_shown_at[platform] = now if now is not None else time.monotonic()


def correct_quote(database: Database, quote_id: int, text: str, *, moderator: Moderator) -> bool:
    """Sets the text that is shown (a moderator fixes a typo): the original stays. An empty text, or the original,
    shows the original again. Returns whether the quote exists."""
    quote: Final = database.get_quote(id_=quote_id)
    if quote is None:
        return False
    corrected: Final = text.strip()
    edited_text: Final = None if not corrected or corrected == quote.original_text else corrected
    if edited_text == quote.edited_text:
        return True
    database.update_quote_text(id_=quote_id, edited_text=edited_text)
    record_moderator_activity(
        database,
        moderator,
        f"corrected the quote #{quote_id}"
        if edited_text is not None
        else f"restored the original text of quote #{quote_id}",
    )
    return True


def delete_quote(database: Database, quote_id: int, *, moderator: Moderator) -> bool:
    """Deletes a quote for good (its ID isn't used again). Returns whether it existed."""
    if not database.delete_quote(id_=quote_id):
        return False
    record_moderator_activity(database, moderator, f"deleted the quote #{quote_id}")
    return True
