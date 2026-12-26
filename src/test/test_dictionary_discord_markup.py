"""Tests that the dictionary ignores words in spoilers and code on Discord, but not on Twitch (#503)."""

import asyncio
from typing import Final
from unittest.mock import AsyncMock
from unittest.mock import MagicMock

import pytest

from chatbot2k.chats.chat import Chat
from chatbot2k.chats.discord_chat import DiscordChat
from chatbot2k.chats.twitch_chat import TwitchChat
from chatbot2k.database.tables import DictionaryEntry as DbDictionaryEntry
from chatbot2k.dictionary import Dictionary
from chatbot2k.models.discord_chat_message_metadata import DiscordChatMessageMetadata
from chatbot2k.types.chat_message import ChatMessage
from chatbot2k.types.permission_level import PermissionLevel


def _make_dictionary() -> Dictionary:
    database: Final = MagicMock()
    database.get_dictionary_entries.return_value = [
        DbDictionaryEntry(word="FOO", explanation="explanation for FOO"),
        DbDictionaryEntry(word="BAR", explanation="explanation for BAR"),
    ]
    return Dictionary(database)


def _make_app_state() -> MagicMock:
    app_state: Final = MagicMock()
    # No cooldown in the way: Discord counts messages, Twitch counts seconds.
    app_state.database.retrieve_configuration_setting_or_default.return_value = "0"
    return app_state


def _make_discord_chat() -> DiscordChat:
    client: Final = MagicMock()
    client.start = AsyncMock()
    return DiscordChat(client, asyncio.Queue(), "token", _make_app_state(), DiscordChat._Passkey())  # type: ignore[reportPrivateUsage]


def _make_twitch_chat() -> TwitchChat:
    return TwitchChat(MagicMock(), channel="somechannel", bot_user=MagicMock(), app_state=_make_app_state())


def _make_message(text: str, chat: Chat) -> ChatMessage:
    meta_data: Final = DiscordChatMessageMetadata(message=MagicMock()) if isinstance(chat, DiscordChat) else None
    return ChatMessage(
        text=text,
        sender_name="some_user",
        sender_chat=chat,
        sender_permission_level=PermissionLevel.VIEWER,
        meta_data=meta_data,
    )


def _explained_words(text: str, chat: Chat) -> list[str]:
    responses: Final = _make_dictionary().get_explanations(_make_message(text, chat))
    return [] if responses is None else [response.text.split(":")[0] for response in responses]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("what is FOO?", ["FOO"]),
        ("||FOO|| is a spoiler", []),
        ("try `FOO` here", []),
        ("try ``FOO`` here", []),
        ("```\nFOO\n```", []),
        ("```python\nFOO = 1\n```", []),
        ("||spoiler with `FOO`||", []),
        # Text outside the markup is still explained.
        ("||FOO|| but BAR", ["BAR"]),
        ("`FOO` and BAR", ["BAR"]),
        # Unclosed and escaped markers are literal text.
        ("a || FOO", ["FOO"]),
        ("a `FOO", ["FOO"]),
        ("\\|\\|FOO\\|\\|", ["FOO"]),
        ("\\`FOO\\`", ["FOO"]),
        # A word that spans a marker isn't put together.
        ("FO||x||O", []),
    ],
)
async def test_discord_ignores_spoilers_and_code(text: str, expected: list[str]) -> None:
    assert _explained_words(text, _make_discord_chat()) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    ["||FOO|| is a spoiler", "try `FOO` here", "```\nFOO\n```"],
)
async def test_twitch_has_no_markup_and_explains_everything(text: str) -> None:
    assert _explained_words(text, _make_twitch_chat()) == ["FOO"]
