"""Tests for #493: a viewer's entrance sound and automatic shoutout play once per session, right when their first
message arrives, even when their commands wait in a lane (#342) for a long time."""

import asyncio
from collections.abc import Mapping
from typing import Final
from typing import Optional
from typing import cast
from unittest.mock import AsyncMock
from unittest.mock import MagicMock

import pytest

from chatbot2k.app_state import AppState
from chatbot2k.automatic_shoutouts import AutomaticShoutoutHandler
from chatbot2k.chats.chat import Chat
from chatbot2k.command_handlers.clip_handler import ClipHandler
from chatbot2k.core import _process_chat_message  # type: ignore[reportPrivateUsage]
from chatbot2k.database.tables import AutomaticShoutout
from chatbot2k.entrance_sounds import EntranceSoundHandler
from chatbot2k.lanes import LaneDroppedError
from chatbot2k.lanes import LaneManager
from chatbot2k.lanes import RunMode
from chatbot2k.lanes import RunOrigin
from chatbot2k.lanes import RunSettings
from chatbot2k.types.chat_command import ChatCommand
from chatbot2k.types.chat_response import ChatResponse
from chatbot2k.types.permission_level import PermissionLevel
from test.test_entrance_sounds import _make_app_state  # type: ignore[reportPrivateUsage]
from test.test_entrance_sounds import _make_chat_message  # type: ignore[reportPrivateUsage]
from test.test_entrance_sounds import _make_twitch_message  # type: ignore[reportPrivateUsage]


class _LaneCommand:
    """A command whose runs go through a lane and wait there until the test lets them finish, like a command script
    with the run mode "queue" or "drop if busy"."""

    def __init__(self, lanes: LaneManager, mode: RunMode, release: asyncio.Event, log: list[str]) -> None:
        self._lanes: Final = lanes
        self._settings: Final = RunSettings(mode=mode, lane="sounds")
        self._release: Final = release
        self._log: Final = log
        self.min_required_permission_level: Final = PermissionLevel.VIEWER
        self.usages: Final[list[str]] = []

    async def handle_command(self, chat_command: ChatCommand) -> Optional[list[ChatResponse]]:
        async def run() -> list[ChatResponse]:
            await self._release.wait()
            self._log.append(f"end {chat_command.name}")
            return []

        try:
            return await self._lanes.run(self._settings, RunOrigin(script_name=chat_command.name, trigger="!"), run)
        except LaneDroppedError:
            self._log.append(f"dropped {chat_command.name}")
            return []


def _make_app_state_with_commands(commands: Mapping[str, object]) -> MagicMock:
    app_state: Final = _make_app_state()
    app_state.lookup_command.side_effect = lambda name: commands.get(name)  # type: ignore[reportUnknownLambdaType]
    app_state.dictionary.get_explanations.return_value = None
    app_state.database.get_automatic_shoutout_by_twitch_user_id.side_effect = (
        lambda *, twitch_user_id: AutomaticShoutout(twitch_user_id=twitch_user_id)  # type: ignore[reportUnknownLambdaType]
    )
    return app_state


async def _settle() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


async def _callback(responses: list[ChatResponse], chat: Chat) -> None:
    pass


@pytest.fixture
def broadcaster_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    async def get_twitch_user_by_login(login: str, app_state: AppState) -> MagicMock:
        user: Final = MagicMock()
        user.id = "broadcaster-id"
        return user

    monkeypatch.setattr("chatbot2k.automatic_shoutouts.get_twitch_user_by_login", get_twitch_user_by_login)


async def _start(
    texts: list[str],
    app_state: MagicMock,
    chat: MagicMock,
    entrance_sounds: EntranceSoundHandler,
    shoutouts: AutomaticShoutoutHandler,
) -> list["asyncio.Task[None]"]:
    """Handles the messages like the main loop does: claims the entrance sound and the shoutout when each message
    arrives, then processes it in a task of its own. Returns the tasks, which may still be waiting in a lane."""
    tasks: Final[list[asyncio.Task[None]]] = []
    for text in texts:
        message = _make_chat_message(_make_twitch_message(text))
        entrance_sound = await entrance_sounds.get_entrance_sound(message)
        shoutout = await shoutouts.get_shoutout_to_give(message, cast(Chat, chat))
        tasks.append(
            asyncio.create_task(
                _process_chat_message(
                    message,
                    cast(AppState, app_state),
                    _callback,
                    cast(Chat, chat),
                    entrance_sound_to_play=entrance_sound,
                    shoutout_to_give=shoutout,
                )
            )
        )
        await _settle()
    return tasks


@pytest.mark.asyncio
@pytest.mark.usefixtures("broadcaster_lookup")
async def test_queued_commands_of_one_viewer_greet_once_and_without_waiting_for_the_runs() -> None:
    lanes: Final = LaneManager()
    release: Final = asyncio.Event()
    log: Final[list[str]] = []
    commands: Final = {
        "lanea": _LaneCommand(lanes, RunMode.QUEUE, release, log),
        "laneb": _LaneCommand(lanes, RunMode.QUEUE, release, log),
        "lanedrop": _LaneCommand(lanes, RunMode.DROP_IF_BUSY, release, log),
    }
    app_state: Final = _make_app_state_with_commands(commands)
    chat: Final = MagicMock()
    chat.shoutout = AsyncMock()
    entrance_sounds: Final = EntranceSoundHandler(cast(AppState, app_state))
    shoutouts: Final = AutomaticShoutoutHandler(cast(AppState, app_state))

    tasks: Final = await _start(["!lanea", "!laneb", "!lanedrop"], app_state, chat, entrance_sounds, shoutouts)

    # A runs, B waits in the lane, the drop-if-busy one was dropped. The greeting has already happened, once.
    assert log == ["dropped lanedrop"]
    app_state.enqueue_soundboard_clip_url.assert_awaited_once()
    chat.shoutout.assert_awaited_once()

    release.set()
    await asyncio.gather(*tasks)

    assert log == ["dropped lanedrop", "end lanea", "end laneb"]
    app_state.enqueue_soundboard_clip_url.assert_awaited_once()
    chat.shoutout.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.usefixtures("broadcaster_lookup")
async def test_each_claimed_greeting_plays_at_most_once_per_session() -> None:
    app_state: Final = _make_app_state_with_commands({})
    chat: Final = MagicMock()
    chat.shoutout = AsyncMock()
    entrance_sounds: Final = EntranceSoundHandler(cast(AppState, app_state))
    shoutouts: Final = AutomaticShoutoutHandler(cast(AppState, app_state))

    # Both messages arrive before either greeting played, so both claim one.
    first, second = (_make_chat_message(_make_twitch_message(text)) for text in ("hi", "hello"))
    claimed_sounds: Final = [await entrance_sounds.get_entrance_sound(m) for m in (first, second)]
    claimed_shoutouts: Final = [await shoutouts.get_shoutout_to_give(m, cast(Chat, chat)) for m in (first, second)]
    for sound, shoutout in zip(claimed_sounds, claimed_shoutouts, strict=True):
        assert sound is not None and shoutout is not None
        await sound.trigger()
        await shoutout.trigger()

    app_state.enqueue_soundboard_clip_url.assert_awaited_once()
    chat.shoutout.assert_awaited_once()

    entrance_sounds.reset_entrance_sounds_session()
    shoutouts.reset_automatic_shoutouts_session()
    for sound, shoutout in zip(claimed_sounds, claimed_shoutouts, strict=True):
        assert sound is not None and shoutout is not None
        await sound.trigger()
        await shoutout.trigger()
    assert app_state.enqueue_soundboard_clip_url.await_count == 2
    assert chat.shoutout.await_count == 2


@pytest.mark.asyncio
@pytest.mark.usefixtures("broadcaster_lookup")
async def test_soundboard_command_first_still_leaves_the_entrance_sound_for_the_next_message() -> None:
    clip_command: Final = MagicMock(spec=ClipHandler)
    clip_command.min_required_permission_level = PermissionLevel.VIEWER
    clip_command.handle_command = AsyncMock(return_value=[])
    app_state: Final = _make_app_state_with_commands({"clip": clip_command})
    chat: Final = MagicMock()
    chat.shoutout = AsyncMock()
    entrance_sounds: Final = EntranceSoundHandler(cast(AppState, app_state))
    shoutouts: Final = AutomaticShoutoutHandler(cast(AppState, app_state))

    await asyncio.gather(*await _start(["!clip", "hello"], app_state, chat, entrance_sounds, shoutouts))

    # The soundboard command doesn't play the entrance sound on top of its clip; the next message plays it.
    app_state.enqueue_soundboard_clip_url.assert_awaited_once()
    chat.shoutout.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_failing_shoutout_does_not_keep_the_command_from_running() -> None:
    release: Final = asyncio.Event()
    release.set()
    log: Final[list[str]] = []
    command: Final = _LaneCommand(LaneManager(), RunMode.QUEUE, release, log)
    app_state: Final = _make_app_state_with_commands({"lanea": command})
    shoutout: Final = AsyncMock()
    shoutout.trigger.side_effect = RuntimeError("Twitch is down")
    chat: Final = MagicMock()

    await _process_chat_message(
        _make_chat_message(_make_twitch_message("!lanea")),
        cast(AppState, app_state),
        _callback,
        cast(Chat, chat),
        entrance_sound_to_play=None,
        shoutout_to_give=shoutout,
    )

    shoutout.trigger.assert_awaited_once()
    assert log == ["end lanea"]
