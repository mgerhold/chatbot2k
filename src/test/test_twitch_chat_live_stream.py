"""Tests for `TwitchChat.get_live_stream`: the channel's live stream as Twitch reports it, for the chat activity's
check at startup (#366). Twitch's API is a fake."""

from collections.abc import AsyncGenerator
from datetime import UTC
from datetime import datetime
from types import SimpleNamespace
from typing import Final
from unittest.mock import MagicMock

import pytest

from chatbot2k.chat_activity import LiveStream
from chatbot2k.chats.twitch_chat import TwitchChat


def _make_chat(streams: list[SimpleNamespace], requested_logins: list[list[str]]) -> TwitchChat:
    async def get_streams(*, user_login: list[str]) -> AsyncGenerator[SimpleNamespace]:
        requested_logins.append(user_login)
        for stream in streams:
            yield stream

    client: Final = MagicMock()
    client.twitch.get_streams = get_streams
    return TwitchChat(client, channel="SomeChannel", bot_user=MagicMock(), app_state=MagicMock())


@pytest.mark.asyncio
async def test_the_live_stream_has_twitchs_id_and_start() -> None:
    started_at: Final = datetime(2026, 12, 26, 18, 0, tzinfo=UTC)
    requested: Final[list[list[str]]] = []
    chat: Final = _make_chat([SimpleNamespace(id="stream-1", started_at=started_at)], requested)

    assert await chat.get_live_stream() == LiveStream(stream_id="stream-1", started_at=started_at)
    assert requested == [["somechannel"]]


@pytest.mark.asyncio
async def test_an_offline_channel_has_no_live_stream() -> None:
    chat: Final = _make_chat([], [])

    assert await chat.get_live_stream() is None
