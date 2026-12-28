import logging
import re
from typing import Final
from typing import Optional
from typing import final
from typing import override

from chatbot2k.app_state import AppState
from chatbot2k.builtins import get_timezone_and_locale
from chatbot2k.command_handlers.command_handler import CommandHandler
from chatbot2k.moderator_activity import Moderator
from chatbot2k.quotes import MAX_QUOTE_LENGTH
from chatbot2k.quotes import DecisionOutcome
from chatbot2k.quotes import QuoteDisplayState
from chatbot2k.quotes import QuotedPerson
from chatbot2k.quotes import QuoteStatus
from chatbot2k.quotes import QuoteSubmitters
from chatbot2k.quotes import create_quote
from chatbot2k.quotes import decide_quote
from chatbot2k.quotes import format_quote
from chatbot2k.quotes import may_create_quotes
from chatbot2k.quotes import parse_quote_id
from chatbot2k.quotes import quote_cooldown_seconds
from chatbot2k.quotes import quote_submitters
from chatbot2k.roles.audiences import BuiltinCommand
from chatbot2k.roles.permissions import Permission
from chatbot2k.types.chat_command import ChatCommand
from chatbot2k.types.chat_command import command_text_of
from chatbot2k.types.chat_message import ChatMessage
from chatbot2k.types.chat_platform import ChatPlatform
from chatbot2k.types.chat_response import ChatResponse

logger: Final = logging.getLogger(__name__)

# The text after "!quote add", as it was written (the command's arguments lose quotes and spaces).
_ADD_TEXT: Final = re.compile(r"^\S+\s+add(?:\s+(?P<text>.*))?$", re.IGNORECASE | re.DOTALL)


@final
class QuoteHandler(CommandHandler):
    """`!quote` (#282, see `chatbot2k.quotes`): shows, adds, approves and rejects quotes."""

    COMMAND_NAME = "quote"
    _ADD = "add"
    _APPROVE = "approve"
    _REJECT = "reject"

    def __init__(self, app_state: AppState, *, display_state: Optional[QuoteDisplayState] = None) -> None:
        super().__init__(app_state, name=QuoteHandler.COMMAND_NAME)
        # Kept by the app across reloads of the command handlers.
        self._display_state: Final = display_state or QuoteDisplayState()

    @override
    async def handle_command(self, chat_command: ChatCommand) -> Optional[list[ChatResponse]]:
        arguments: Final = chat_command.arguments
        message: Final = chat_command.source_message
        if not arguments:
            return await self._show_random(message)
        subcommand: Final = arguments[0].lower()
        if subcommand == QuoteHandler._ADD:
            return await self._add(message)
        if subcommand in (QuoteHandler._APPROVE, QuoteHandler._REJECT):
            if not await self._app_state.roles.holds_for_message(Permission.QUOTES_REVIEW, message):
                return self._answer(message, "Only moderators can approve or reject quotes.")
            quote_id = parse_quote_id(arguments[1]) if len(arguments) == 2 else None
            if quote_id is None:
                return None
            return self._decide(message, quote_id, approve=subcommand == QuoteHandler._APPROVE)
        if len(arguments) == 1:
            quote_id = parse_quote_id(arguments[0])
            if quote_id is not None:
                return await self._show(message, quote_id)
        return None

    @property
    @override
    def audience_key(self) -> Optional[str]:
        return BuiltinCommand.QUOTE.value

    @property
    @override
    def usages(self) -> list[str]:
        name: Final = QuoteHandler.COMMAND_NAME
        return [
            f"!{name}",
            f"!{name} <id>",
            f"!{name} add (as a reply to a chat message)",
            f"!{name} add [@user] <text>",
            f"!{name} [approve|reject] <id>",
        ]

    @property
    @override
    def description(self) -> str:
        name: Final = QuoteHandler.COMMAND_NAME
        return (
            f"`!{name}` shows a random quote, `!{name} <id>` a particular one. To quote a chat message, reply to it "
            + f"with `!{name} add`; for something said on stream, type `!{name} add <text>` (with `@user` in front "
            + "of the text if it wasn't the broadcaster). Quotes wait until a moderator approves them with "
            + f"`!{name} approve <id>` (or rejects them with `!{name} reject <id>`); quotes added by moderators are "
            + "approved right away."
        )

    def _answer(self, message: ChatMessage, text: str) -> list[ChatResponse]:
        return [ChatResponse(text=text, chat_message=message, attachment=None)]

    def _platform(self, message: ChatMessage) -> ChatPlatform:
        return message.sender_chat.platform

    async def _is_cooling_down(self, message: ChatMessage) -> bool:
        """Viewers wait a while between quotes (holders of `quotes.no_cooldown`, the moderators, don't)."""
        if await self._app_state.roles.holds_for_message(Permission.QUOTES_NO_COOLDOWN, message):
            return False
        cooldown: Final = quote_cooldown_seconds(self._app_state.database)
        return self._display_state.is_cooling_down(self._platform(message), cooldown)

    async def _show_random(self, message: ChatMessage) -> list[ChatResponse]:
        if await self._is_cooling_down(message):
            return []
        quote_id: Final = self._display_state.pick_random(self._app_state.database.get_shown_quote_ids())
        if quote_id is None:
            return self._answer(message, "There are no quotes yet.")
        return await self._show(message, quote_id)

    async def _show(self, message: ChatMessage, quote_id: int) -> list[ChatResponse]:
        if await self._is_cooling_down(message):
            return []
        quote: Final = self._app_state.database.get_quote(id_=quote_id)
        if quote is None or quote.status == QuoteStatus.REJECTED.value:
            return self._answer(message, f"There is no quote #{quote_id}.")
        if quote.status == QuoteStatus.PENDING.value:
            return self._answer(message, f"Quote #{quote_id} has to be approved by a moderator first.")
        if quote.is_hidden_while_banned:
            return self._answer(message, f"Quote #{quote_id} isn't available.")
        timezone, _ = get_timezone_and_locale(self._app_state)
        self._display_state.record_shown(self._platform(message))
        return self._answer(message, format_quote(quote, timezone=timezone, platform=self._platform(message)))

    async def _add(self, message: ChatMessage) -> list[ChatResponse]:
        database: Final = self._app_state.database
        submitters: Final = quote_submitters(database)
        if not await may_create_quotes(self._app_state.roles, message, submitters):
            return self._answer(
                message,
                "Only moderators can add quotes."
                if submitters == QuoteSubmitters.MODERATORS or self._platform(message) != ChatPlatform.TWITCH
                else "Only subscribers and moderators can add quotes.",
            )
        match_: Final = _ADD_TEXT.fullmatch(command_text_of(message))
        typed_text: Final = "" if match_ is None or match_.group("text") is None else match_.group("text").strip()
        replied_to: Final = message.replied_to

        if not typed_text:
            if replied_to is None:
                return self._answer(
                    message,
                    f"Reply to a chat message with !{QuoteHandler.COMMAND_NAME} add to quote it, or type "
                    + f"!{QuoteHandler.COMMAND_NAME} add <text>.",
                )
            existing = database.get_quote_by_message_id(message_id=replied_to.message_id)
            if existing is not None:
                return self._answer(message, f"That message already is quote #{existing.id}.")
            if not replied_to.text.strip():
                return self._answer(message, "That message has no text to quote.")
            quoted = QuotedPerson.of(replied_to.author)
            text = replied_to.text
            message_id: Optional[str] = replied_to.message_id
        else:
            first, _, rest = typed_text.partition(" ")
            if first.startswith(("@", "<@")) and rest.strip():
                found = await self._find_person(message, first)
                if found is None:
                    return self._answer(message, f"I can't find {first}.")
                quoted = found
                text = rest.strip()
            else:
                quoted = await self._broadcaster(message)
                text = typed_text
            if len(text) > MAX_QUOTE_LENGTH:
                return self._answer(message, f"A quote can have at most {MAX_QUOTE_LENGTH} characters.")
            message_id = None

        stream: Final = await message.sender_chat.current_stream()
        quote: Final = create_quote(
            database,
            chat_message=message,
            quoted=quoted,
            text=text,
            message_id=message_id,
            stream=stream,
            approved=await self._app_state.roles.holds_for_message(Permission.QUOTES_REVIEW, message),
        )
        logger.info(f"{message.sender_name} added the quote #{quote.id} ({quote.status}).")
        if quote.status == QuoteStatus.APPROVED.value:
            return self._answer(message, f"Quote #{quote.id} added.")
        return self._answer(message, f"Quote #{quote.id} saved, waiting for approval by a moderator.")

    async def _find_person(self, message: ChatMessage, name: str) -> Optional[QuotedPerson]:
        if name.removeprefix("@").lower() == self._app_state.config.twitch_channel.lower():
            return await self._broadcaster(message)
        user: Final = await message.sender_chat.find_user(name, message)
        return None if user is None else QuotedPerson.of(user)

    async def _broadcaster(self, message: ChatMessage) -> QuotedPerson:
        """The broadcaster (on Twitch), as well as it can be found out."""
        channel: Final = self._app_state.config.twitch_channel
        if self._platform(message) == ChatPlatform.TWITCH:
            user = await message.sender_chat.find_user(channel, message)
            if user is not None:
                return QuotedPerson.of(user)
        connection: Final = self._app_state.database.get_twitch_channel_connection()
        if connection is not None:
            return QuotedPerson(
                platform="twitch",
                user_id=connection.twitch_user_id,
                login=connection.twitch_login,
                display_name=channel if channel.lower() == connection.twitch_login.lower() else connection.twitch_login,
            )
        return QuotedPerson(platform="twitch", user_id=None, login=channel.lower(), display_name=channel)

    def _decide(self, message: ChatMessage, quote_id: int, *, approve: bool) -> list[ChatResponse]:
        outcome: Final = decide_quote(
            self._app_state.database,
            quote_id,
            approve=approve,
            moderator=Moderator.in_chat(message.sender_name),
        )
        verb: Final = "approved" if approve else "rejected"
        match outcome:
            case DecisionOutcome.NOT_FOUND:
                return self._answer(message, f"There is no quote #{quote_id}.")
            case DecisionOutcome.UNCHANGED:
                return self._answer(message, f"Quote #{quote_id} is already {verb}.")
            case DecisionOutcome.DONE:
                return self._answer(message, f"Quote #{quote_id} {verb}.")
