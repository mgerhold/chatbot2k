"""Tests for the typed replied-to message and sender of chat messages (#282): Twitch fills them from the IRC tags,
Discord from the message's reference. Both platforms are fakes."""

from types import SimpleNamespace
from typing import Final
from typing import cast
from unittest.mock import AsyncMock
from unittest.mock import MagicMock

import discord
import pytest
from discord import Message
from twitchAPI.chat import ChatMessage as TwitchChatMessage

from chatbot2k.chats.discord_chat import replied_to_of as discord_replied_to_of
from chatbot2k.models.twitch_chat_message_metadata import replied_to_of as twitch_replied_to_of
from chatbot2k.models.twitch_chat_message_metadata import unescape_irc_tag_value
from chatbot2k.types.chat_message import ChatUser
from chatbot2k.types.chat_message import RepliedToMessage
from chatbot2k.types.chat_platform import ChatPlatform


def test_irc_tag_values_are_unescaped() -> None:
    assert unescape_irc_tag_value(r"that's\snot\sa\sbug\:\sfeature\\") == "that's not a bug; feature\\"
    assert unescape_irc_tag_value("trailing\\") == "trailing"
    assert unescape_irc_tag_value(r"a\qb") == "aqb"


def _twitch_message(**tags: str) -> TwitchChatMessage:
    return cast(
        TwitchChatMessage,
        SimpleNamespace(
            reply_parent_msg_id=tags.get("msg_id"),
            reply_parent_user_id=tags.get("user_id"),
            reply_parent_user_login=tags.get("login"),
            reply_parent_display_name=tags.get("display_name"),
            reply_parent_msg_body=tags.get("body"),
        ),
    )


def test_a_twitch_reply_knows_the_replied_to_message() -> None:
    message: Final = _twitch_message(
        msg_id="abc", user_id="9", login="funny", display_name="FunnyPerson", body=r"hello\sthere"
    )

    assert twitch_replied_to_of(message) == RepliedToMessage(
        message_id="abc",
        author=ChatUser(platform=ChatPlatform.TWITCH, user_id="9", login="funny", display_name="FunnyPerson"),
        text="hello there",
    )


def test_a_twitch_message_that_isnt_a_reply_has_none() -> None:
    assert twitch_replied_to_of(_twitch_message()) is None


def _discord_user(user_id: int, name: str, display_name: str) -> discord.User:
    return cast(discord.User, SimpleNamespace(id=user_id, name=name, display_name=display_name))


def _discord_parent() -> Message:
    parent: Final = MagicMock(spec=Message)
    parent.id = 555
    parent.author = _discord_user(9, "funny", "Funny Person")
    parent.clean_content = "hi @someone"
    return parent


def _discord_reply(*, resolved: object, cached: object = None) -> Message:
    message: Final = MagicMock()
    message.reference = SimpleNamespace(message_id=555, resolved=resolved, cached_message=cached)
    message.channel.fetch_message = AsyncMock(return_value=_discord_parent())
    return cast(Message, message)


_EXPECTED_DISCORD: Final = RepliedToMessage(
    message_id="555",
    author=ChatUser(platform=ChatPlatform.DISCORD, user_id="9", login="funny", display_name="Funny Person"),
    text="hi @someone",
)


@pytest.mark.asyncio
async def test_a_discord_reply_uses_the_message_discord_sent_along() -> None:
    message: Final = _discord_reply(resolved=_discord_parent())

    assert await discord_replied_to_of(message) == _EXPECTED_DISCORD
    message.channel.fetch_message.assert_not_called()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_a_discord_reply_fetches_the_message_otherwise() -> None:
    message: Final = _discord_reply(resolved=None)

    assert await discord_replied_to_of(message) == _EXPECTED_DISCORD


@pytest.mark.asyncio
async def test_a_discord_message_that_isnt_a_reply_has_none() -> None:
    message: Final = MagicMock()
    message.reference = None

    assert await discord_replied_to_of(cast(Message, message)) is None
