"""Tests for quotes (#282): `!quote` in chat (adding by reply and by hand, approving, rejecting, showing), with a fake
chat and a real database."""

from collections.abc import AsyncGenerator
from collections.abc import Iterator
from collections.abc import Sequence
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Final
from typing import Optional
from typing import cast
from typing import override

import pytest
from sqlmodel import SQLModel

from chatbot2k.app_state import AppState
from chatbot2k.chats.chat import Chat
from chatbot2k.command_handlers.quote_handler import QuoteHandler
from chatbot2k.database.engine import Database
from chatbot2k.database.tables import Quote
from chatbot2k.quotes import QuoteDisplayState
from chatbot2k.quotes import QuoteStatus
from chatbot2k.quotes import escape_for_chat
from chatbot2k.quotes import format_quote
from chatbot2k.quotes import parse_quote_id
from chatbot2k.roles.audiences import BuiltinCommand
from chatbot2k.types.broadcast_message import BroadcastMessage
from chatbot2k.types.chat_command import ChatCommand
from chatbot2k.types.chat_message import ChatMessage
from chatbot2k.types.chat_message import ChatUser
from chatbot2k.types.chat_message import RepliedToMessage
from chatbot2k.types.chat_platform import ChatPlatform
from chatbot2k.types.chat_response import ChatResponse
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from chatbot2k.types.live_notification import LiveNotification
from chatbot2k.types.shoutout_command import ShoutoutCommand
from chatbot2k.types.stream_context import StreamContext
from test.roles_fakes import MODERATORS_ID
from test.roles_fakes import SUBSCRIBERS_ID
from test.roles_fakes import fake_roles
from test.roles_fakes import seed_builtin_roles
from test.roles_fakes import twitch_badges

_BROADCASTER: Final = ChatUser(platform=ChatPlatform.TWITCH, user_id="1", login="streamer", display_name="Streamer")
_VIEWER: Final = ChatUser(platform=ChatPlatform.TWITCH, user_id="7", login="viewer", display_name="Viewer")
_MOD: Final = ChatUser(platform=ChatPlatform.TWITCH, user_id="8", login="moddy", display_name="Moddy")
_QUOTED: Final = ChatUser(platform=ChatPlatform.TWITCH, user_id="9", login="funny", display_name="FunnyPerson")


class _FakeChat(Chat):
    """A chat that knows a few users and maybe a live stream."""

    def __init__(
        self,
        platform: ChatPlatform = ChatPlatform.TWITCH,
        *,
        users: Sequence[ChatUser] = (_BROADCASTER, _VIEWER, _MOD, _QUOTED),
        stream: Optional[StreamContext] = None,
    ) -> None:
        self._platform: Final = platform
        self._users: Final = list(users)
        self._stream: Final = stream

    async def get_message_stream(self) -> AsyncGenerator[ChatMessage]:
        return
        yield  # pragma: no cover

    async def send_responses(self, responses: Sequence[ChatResponse]) -> None:
        raise NotImplementedError

    async def send_broadcast(self, message: BroadcastMessage) -> None:
        raise NotImplementedError

    async def post_live_notification(self, notification: LiveNotification) -> None:
        raise NotImplementedError

    async def react_to_raid(self, message: BroadcastMessage) -> None:
        raise NotImplementedError

    async def shoutout(self, command: ShoutoutCommand) -> None:
        raise NotImplementedError

    @property
    def platform(self) -> ChatPlatform:
        return self._platform

    def should_show_dictionary_explanation(self, word: str, chat_message: ChatMessage) -> bool:
        return False

    def record_dictionary_explanation_shown(self, word: str, chat_message: ChatMessage) -> None:
        pass

    @override
    async def find_user(self, name: str, chat_message: ChatMessage) -> Optional[ChatUser]:
        login: Final = name.removeprefix("@").lower()
        return next((user for user in self._users if user.login == login), None)

    @override
    async def current_stream(self) -> Optional[StreamContext]:
        return self._stream


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    seed_builtin_roles(database)
    yield database


def _handler(database: Database, *, display_state: Optional[QuoteDisplayState] = None) -> QuoteHandler:
    app_state: Final = SimpleNamespace(
        database=database,
        config=SimpleNamespace(twitch_channel="Streamer"),
        roles=fake_roles(database, channel="streamer").roles,
    )
    return QuoteHandler(cast(AppState, app_state), display_state=display_state)


def _message(
    text: str,
    *,
    chat: Optional[Chat] = None,
    sender: ChatUser = _VIEWER,
    moderator: bool = False,
    replied_to: Optional[RepliedToMessage] = None,
    subscriber: bool = False,
) -> ChatMessage:
    return ChatMessage(
        text=text,
        sender_name=sender.login,
        sender_chat=chat or _FakeChat(),
        meta_data=None,
        sender=sender,
        replied_to=replied_to,
        sender_facts=twitch_badges(broadcaster=sender == _BROADCASTER, moderator=moderator, subscriber=subscriber),
    )


def _mod_message(text: str) -> ChatMessage:
    return _message(text, sender=_MOD, moderator=True)


def _reply(text: str = "that's not a bug, that's a feature", *, message_id: str = "msg-1") -> RepliedToMessage:
    return RepliedToMessage(message_id=message_id, author=_QUOTED, text=text)


async def _run(handler: QuoteHandler, message: ChatMessage) -> Optional[list[str]]:
    command: Final = ChatCommand.from_chat_message(message)
    assert command is not None
    responses: Final = await handler.handle_command(command)
    return None if responses is None else [response.text for response in responses]


async def _say(handler: QuoteHandler, message: ChatMessage) -> str:
    texts: Final = await _run(handler, message)
    assert texts is not None and len(texts) == 1
    return texts[0]


@pytest.mark.asyncio
async def test_a_viewers_reply_quote_waits_for_approval(database: Database) -> None:
    handler: Final = _handler(database)

    answer: Final = await _say(handler, _message("!quote add", replied_to=_reply()))

    assert answer == "Quote #1 saved, waiting for approval by a moderator."
    quote: Final = database.get_quote(id_=1)
    assert quote is not None
    assert quote.status == QuoteStatus.PENDING.value
    assert (quote.quoted_platform, quote.quoted_user_id, quote.quoted_login, quote.quoted_display_name) == (
        "twitch",
        "9",
        "funny",
        "FunnyPerson",
    )
    assert (quote.creator_platform, quote.creator_user_id, quote.creator_login) == ("twitch", "7", "viewer")
    assert quote.original_text == "that's not a bug, that's a feature"
    assert quote.message_id == "msg-1"
    assert quote.chat_platform == "twitch"
    assert quote.decided_by is None
    assert await _say(handler, _message("!quote 1")) == "Quote #1 has to be approved by a moderator first."


@pytest.mark.asyncio
async def test_twitchs_reply_mention_in_front_of_the_command_is_ignored(database: Database) -> None:
    handler: Final = _handler(database)

    answer: Final = await _say(handler, _message("@FunnyPerson !quote add", replied_to=_reply()))

    assert answer.startswith("Quote #1 saved")


@pytest.mark.asyncio
async def test_a_moderator_approves_in_chat_and_then_everyone_sees_the_quote(database: Database) -> None:
    handler: Final = _handler(database)
    await _say(handler, _message("!quote add", replied_to=_reply()))

    approved: Final = await _say(handler, _message("!quote approve 1", sender=_MOD, moderator=True))

    assert approved == "Quote #1 approved."
    quote: Final = database.get_quote(id_=1)
    assert quote is not None
    assert (quote.status, quote.decided_by) == (QuoteStatus.APPROVED.value, "moddy")
    shown: Final = await _say(handler, _message("!quote #1"))
    assert shown.startswith("#1 “that's not a bug, that's a feature” — FunnyPerson, ")
    activities: Final = database.get_recent_moderator_activities(limit=5)
    assert [(activity.moderator_name, activity.description) for activity in activities] == [
        ("moddy", "approved the quote #1")
    ]


@pytest.mark.asyncio
async def test_viewers_cant_approve_or_reject(database: Database) -> None:
    handler: Final = _handler(database)
    await _say(handler, _message("!quote add", replied_to=_reply()))

    assert await _say(handler, _message("!quote approve 1")) == "Only moderators can approve or reject quotes."
    quote: Final = database.get_quote(id_=1)
    assert quote is not None and quote.status == QuoteStatus.PENDING.value


@pytest.mark.asyncio
async def test_a_rejected_quote_is_gone(database: Database) -> None:
    handler: Final = _handler(database)
    await _say(handler, _message("!quote add", replied_to=_reply()))

    assert await _say(handler, _mod_message("!quote reject 1")) == "Quote #1 rejected."
    assert await _say(handler, _mod_message("!quote reject 1")) == "Quote #1 is already rejected."
    assert await _say(handler, _message("!quote 1")) == "There is no quote #1."
    assert await _say(handler, _message("!quote")) == "There are no quotes yet."
    assert await _say(handler, _mod_message("!quote approve 5")) == "There is no quote #5."


@pytest.mark.asyncio
async def test_a_moderators_quote_is_approved_right_away(database: Database) -> None:
    handler: Final = _handler(database)

    answer: Final = await _say(handler, _message("!quote add", sender=_MOD, moderator=True, replied_to=_reply()))

    assert answer == "Quote #1 added."
    quote: Final = database.get_quote(id_=1)
    assert quote is not None
    assert (quote.status, quote.decided_by) == (QuoteStatus.APPROVED.value, "moddy")
    assert quote.decided_at is not None


@pytest.mark.asyncio
async def test_a_message_is_only_quoted_once(database: Database) -> None:
    handler: Final = _handler(database)
    await _say(handler, _message("!quote add", replied_to=_reply()))

    assert await _say(handler, _message("!quote add", replied_to=_reply())) == "That message already is quote #1."


@pytest.mark.asyncio
async def test_a_typed_quote_is_of_the_broadcaster_with_the_text_as_written(database: Database) -> None:
    handler: Final = _handler(database)

    await _say(handler, _message('!quote add  I said "never"  again'))

    quote: Final = database.get_quote(id_=1)
    assert quote is not None
    assert quote.original_text == 'I said "never"  again'
    assert (quote.quoted_user_id, quote.quoted_login, quote.quoted_display_name) == ("1", "streamer", "Streamer")
    assert quote.message_id is None


@pytest.mark.asyncio
async def test_a_typed_quote_names_who_said_it(database: Database) -> None:
    handler: Final = _handler(database)

    await _say(handler, _message("!quote add @Funny chat is never wrong"))

    quote: Final = database.get_quote(id_=1)
    assert quote is not None
    assert (quote.quoted_user_id, quote.quoted_display_name, quote.original_text) == (
        "9",
        "FunnyPerson",
        "chat is never wrong",
    )
    assert await _say(handler, _message("!quote add @nobody hello")) == "I can't find @nobody."


@pytest.mark.asyncio
async def test_the_broadcaster_comes_from_the_channel_connection_without_twitch(database: Database) -> None:
    handler: Final = _handler(database)
    chat: Final = _FakeChat(ChatPlatform.DISCORD, users=[])

    await _say(handler, _message("!quote add something", chat=chat))

    quote: Final = database.get_quote(id_=1)
    assert quote is not None
    # Without a connected channel, the broadcaster's ID isn't known.
    assert (quote.quoted_platform, quote.quoted_user_id, quote.quoted_login) == ("twitch", None, "streamer")
    assert quote.chat_platform == "discord"


@pytest.mark.asyncio
async def test_add_without_reply_or_text_explains_itself(database: Database) -> None:
    handler: Final = _handler(database)

    answer: Final = await _say(handler, _message("!quote add"))

    assert answer.startswith("Reply to a chat message with !quote add")
    assert database.get_quote(id_=1) is None


@pytest.mark.asyncio
async def test_the_stream_is_stored_with_a_twitch_quote(database: Database) -> None:
    started_at: Final = datetime.now(UTC) - timedelta(minutes=90)
    chat: Final = _FakeChat(stream=StreamContext(started_at=started_at, title="Coding", game="Software", tags=("en",)))
    handler: Final = _handler(database)

    await _say(handler, _message("!quote add", chat=chat, replied_to=_reply()))

    quote: Final = database.get_quote(id_=1)
    assert quote is not None
    assert quote.stream_offset_seconds is not None and 90 * 60 - 5 < quote.stream_offset_seconds < 90 * 60 + 5
    assert (quote.stream_title, quote.stream_game, quote.stream_tags) == ("Coding", "Software", '["en"]')


@pytest.mark.parametrize(
    ("submitters", "subscriber", "allowed"),
    [
        (("none", None), False, True),
        (("role", SUBSCRIBERS_ID), False, False),
        (("role", SUBSCRIBERS_ID), True, True),
        (("role", MODERATORS_ID), True, False),
        (("broadcaster", None), True, False),
    ],
)
@pytest.mark.asyncio
async def test_who_may_add_quotes_is_the_audience_of_quote_add(
    database: Database, submitters: tuple[str, Optional[int]], subscriber: bool, allowed: bool
) -> None:
    database.set_command_audiences({BuiltinCommand.QUOTE_ADD.value: submitters})
    handler: Final = _handler(database)

    answer: Final = await _say(handler, _message("!quote add", replied_to=_reply(), subscriber=subscriber))

    assert (database.get_quote(id_=1) is not None) == allowed
    if not allowed:
        assert answer.startswith("Only ")
    # Moderators always may.
    assert (
        await _say(
            handler,
            _message(
                "!quote add",
                sender=_MOD,
                moderator=True,
                replied_to=_reply(message_id="msg-2"),
            ),
        )
    ).endswith("added.")


@pytest.mark.asyncio
async def test_ids_are_never_used_again(database: Database) -> None:
    handler: Final = _handler(database)
    await _say(handler, _message("!quote add one"))
    await _say(handler, _message("!quote add two"))

    assert database.delete_quote(id_=2)
    await _say(handler, _message("!quote add three"))

    assert database.get_quote(id_=2) is None
    quote: Final = database.get_quote(id_=3)
    assert quote is not None and quote.original_text == "three"


def _approved(database: Database, text: str) -> int:
    quote: Final = database.add_quote(
        Quote(
            status=QuoteStatus.APPROVED.value,
            chat_platform="twitch",
            quoted_platform="twitch",
            quoted_user_id="9",
            quoted_login="funny",
            quoted_display_name="FunnyPerson",
            original_text=text,
            created_at=datetime(2026, 12, 15, 20, 0, tzinfo=UTC),
        )
    )
    assert quote.id is not None
    return quote.id


@pytest.mark.asyncio
async def test_random_quotes_dont_repeat_right_away(database: Database) -> None:
    _approved(database, "one")
    _approved(database, "two")
    database.store_configuration_setting(ConfigurationSettingKind.QUOTE_COOLDOWN_SECONDS, "0")
    handler: Final = _handler(database)

    shown: Final = [await _say(handler, _message("!quote")) for _ in range(10)]

    assert all(first != second for first, second in zip(shown, shown[1:], strict=False))


@pytest.mark.asyncio
async def test_viewers_wait_for_the_cooldown_but_moderators_dont(database: Database) -> None:
    _approved(database, "one")
    handler: Final = _handler(database)

    assert (await _say(handler, _message("!quote"))).startswith("#1")
    assert await _run(handler, _message("!quote 1")) == []
    assert (await _say(handler, _message("!quote", sender=_MOD, moderator=True))).startswith("#1")


@pytest.mark.asyncio
async def test_the_cooldown_is_per_chat(database: Database) -> None:
    _approved(database, "one")
    handler: Final = _handler(database)

    await _say(handler, _message("!quote"))

    assert (await _say(handler, _message("!quote", chat=_FakeChat(ChatPlatform.DISCORD)))).startswith("#1")


@pytest.mark.asyncio
async def test_hidden_quotes_arent_shown(database: Database) -> None:
    quote_id: Final = _approved(database, "one")
    with database._session() as session:  # type: ignore[reportPrivateUsage]
        quote = session.get(Quote, quote_id)
        assert quote is not None
        quote.is_hidden_while_banned = True
        session.add(quote)
        session.commit()
    handler: Final = _handler(database)

    assert await _say(handler, _message("!quote")) == "There are no quotes yet."
    assert await _say(handler, _message("!quote 1")) == "Quote #1 isn't available."


@pytest.mark.asyncio
async def test_unknown_subcommands_show_the_usage(database: Database) -> None:
    handler: Final = _handler(database)

    assert await _run(handler, _message("!quote frobnicate")) is None
    assert await _run(handler, _message("!quote approve", sender=_MOD, moderator=True)) is None


def test_quote_ids() -> None:
    assert parse_quote_id("12") == 12
    assert parse_quote_id("#12") == 12
    assert parse_quote_id("twelve") is None
    assert parse_quote_id("１２") is None  # Full-width digits.


def test_quotes_are_escaped_for_each_chat() -> None:
    text: Final = "*not bold* [link](https://example.com) &amp; @everyone"

    assert escape_for_chat(text, ChatPlatform.TWITCH) == (
        r"\*not bold\* \[link\]\(https\://example\.com\) \&amp; @everyone"
    )
    discord: Final = escape_for_chat(text, ChatPlatform.DISCORD)
    assert "@\u200beveryone" in discord
    assert r"\*not bold\*" in discord


def test_the_twitch_chat_shows_an_escaped_quote_as_it_was_written() -> None:
    from chatbot2k.utils.markdown import markdown_to_text

    quote: Final = Quote(
        id=4,
        status="approved",
        chat_platform="twitch",
        quoted_platform="twitch",
        quoted_login="x",
        quoted_display_name="Some_Body",
        original_text="*wow* <b>so</b> 1. good &amp; https://example.com",
        created_at=datetime(2026, 12, 15, 23, 30, tzinfo=UTC),
    )
    from zoneinfo import ZoneInfo

    formatted: Final = format_quote(quote, timezone=ZoneInfo("Europe/Berlin"), platform=ChatPlatform.TWITCH)

    assert markdown_to_text(formatted) == (
        "#4 “*wow* <b>so</b> 1. good &amp; https://example.com” — Some_Body, 2026-12-16"
    )
