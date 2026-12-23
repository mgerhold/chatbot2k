"""Tests for EntranceSoundHandler: the text input of a channel point redemption also arrives as a chat message
(tagged with `custom-reward-id`), and it must neither play the entrance sound nor count as the viewer having
entered (#455)."""

from typing import Any
from typing import Final
from typing import Optional
from typing import cast
from unittest.mock import AsyncMock
from unittest.mock import MagicMock

import pytest
from twitchAPI.chat import ChatMessage as TwitchChatMessage

from chatbot2k.app_state import AppState
from chatbot2k.chats.chat import Chat
from chatbot2k.database.tables import EntranceSound
from chatbot2k.entrance_sounds import EntranceSoundHandler
from chatbot2k.models.twitch_chat_message_metadata import TwitchChatMessageMetadata
from chatbot2k.models.twitch_chat_message_metadata import custom_reward_id_of
from chatbot2k.types.chat_message import ChatMessage
from chatbot2k.types.permission_level import PermissionLevel

_USER_ID: Final = "123"
_REWARD_ID: Final = "0b9e7a4c-1111-2222-3333-444455556666"


def _make_twitch_message(text: str, *, custom_reward_id: Optional[str] = None) -> TwitchChatMessage:
    """A real twitchAPI chat message, built from the parsed IRC data its parser produces for a PRIVMSG."""
    tags: dict[str, Any] = {
        "display-name": "SomeViewer",
        "id": "message-id",
        "mod": "0",
        "tmi-sent-ts": "1766000000000",
        "user-id": _USER_ID,
    }
    if custom_reward_id is not None:
        tags["custom-reward-id"] = custom_reward_id
    parsed: Final = {
        "tags": tags,
        "source": {"nick": "someviewer", "host": "someviewer@someviewer.tmi.twitch.tv"},
        "command": {"command": "PRIVMSG", "channel": "#some_broadcaster"},
        "parameters": text,
    }
    return TwitchChatMessage(MagicMock(), parsed)


def _make_chat_message(twitch_message: TwitchChatMessage) -> ChatMessage:
    return ChatMessage(
        text=twitch_message.text,
        sender_name=twitch_message.user.name,
        sender_chat=cast(Chat, MagicMock()),
        sender_permission_level=PermissionLevel.VIEWER,
        meta_data=TwitchChatMessageMetadata(message=twitch_message),
    )


def _make_app_state() -> MagicMock:
    def _get_entrance_sound_by_twitch_user_id(*, twitch_user_id: str) -> Optional[EntranceSound]:
        return (
            EntranceSound(twitch_user_id=twitch_user_id, filename="entrance.mp3")
            if twitch_user_id == _USER_ID
            else None
        )

    app_state: Final = MagicMock()
    app_state.database.get_entrance_sound_by_twitch_user_id.side_effect = _get_entrance_sound_by_twitch_user_id
    app_state.enqueue_soundboard_clip_url = AsyncMock()
    return app_state


def test_custom_reward_id_is_read_from_the_irc_tags() -> None:
    assert custom_reward_id_of(_make_twitch_message("hello", custom_reward_id=_REWARD_ID)) == _REWARD_ID
    assert custom_reward_id_of(_make_twitch_message("hello")) is None
    assert TwitchChatMessageMetadata(message=_make_twitch_message("hi", custom_reward_id=_REWARD_ID)).is_redemption
    assert not TwitchChatMessageMetadata(message=_make_twitch_message("hi")).is_redemption


@pytest.mark.asyncio
async def test_regular_chat_message_plays_the_entrance_sound_once() -> None:
    app_state: Final = _make_app_state()
    handler: Final = EntranceSoundHandler(cast(AppState, app_state))

    command = await handler.get_entrance_sound(_make_chat_message(_make_twitch_message("hello")))
    assert command is not None
    await command.trigger()
    app_state.enqueue_soundboard_clip_url.assert_awaited_once()

    assert await handler.get_entrance_sound(_make_chat_message(_make_twitch_message("hello again"))) is None


@pytest.mark.asyncio
async def test_redemption_message_does_not_play_the_entrance_sound() -> None:
    app_state: Final = _make_app_state()
    handler: Final = EntranceSoundHandler(cast(AppState, app_state))
    redemption: Final = _make_chat_message(_make_twitch_message("say something", custom_reward_id=_REWARD_ID))

    assert await handler.get_entrance_sound(redemption) is None
    app_state.database.get_entrance_sound_by_twitch_user_id.assert_not_called()


@pytest.mark.asyncio
async def test_redemption_message_does_not_count_as_having_entered() -> None:
    app_state: Final = _make_app_state()
    handler: Final = EntranceSoundHandler(cast(AppState, app_state))

    redemption: Final = _make_chat_message(_make_twitch_message("say something", custom_reward_id=_REWARD_ID))
    assert await handler.get_entrance_sound(redemption) is None
    assert await handler.get_entrance_sound(redemption) is None

    command: Final = await handler.get_entrance_sound(_make_chat_message(_make_twitch_message("hello")))
    assert command is not None
    await command.trigger()
    app_state.enqueue_soundboard_clip_url.assert_awaited_once()
