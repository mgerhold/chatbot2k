"""Tests for posting to Discord from scripts with 'discord_send' (#367): the outcomes, the previews and timelines, and
the Discord connection. The built-in itself is tested in `test/scripting/test_builtins_effects.py`."""

import asyncio
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Final
from typing import Optional
from unittest.mock import AsyncMock
from unittest.mock import MagicMock

import discord
import pytest
from sqlmodel import SQLModel

from chatbot2k import discord_messages
from chatbot2k.chats.discord_chat import DiscordChat
from chatbot2k.database.engine import Database
from chatbot2k.fake_redeems import EntryKind
from chatbot2k.fake_redeems import RecordingEffects
from chatbot2k.fake_redeems import Tone
from chatbot2k.fake_redeems import effect_entry
from chatbot2k.fake_redeems import live_effect_entry
from chatbot2k.script_runs.effects import MAX_DISCORD_MESSAGE_LENGTH
from chatbot2k.script_runs.effects import DiscordMessage
from chatbot2k.script_runs.effects import DiscordSendOutcome
from chatbot2k.script_runs.effects import Effects
from chatbot2k.script_runs.effects import UnavailableEffects
from chatbot2k.script_runs.errors import ExecutionError
from chatbot2k.script_runs.live_effects import LiveEffects
from chatbot2k.script_runs.preview_effects import DiscordMessageEffect
from chatbot2k.script_runs.preview_effects import PreviewEffects
from chatbot2k.types.commands import RetrieveDiscordChatCommand
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from test.mock_app_state import _app_state  # type: ignore[reportPrivateUsage]

_ANNOUNCEMENTS_ID: Final = 123456789012345678
_PINGS_ID: Final = 223456789012345678


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    database.store_configuration_setting(ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT, "5")
    database.add_discord_script_channel(
        name="announcements", discord_channel_id=_ANNOUNCEMENTS_ID, discord_channel_name="stream-news"
    )
    database.add_discord_script_channel(
        name="pings", discord_channel_id=_PINGS_ID, discord_channel_name="live", allow_pings=True
    )
    yield database


async def _send(effects: Effects, database: Database, channel: str, text: str) -> DiscordSendOutcome:
    """Posts as 'discord_send'(channel, text) does."""
    return await effects.send_discord_message(DiscordMessage.for_channel(database, channel, text))


class _Sender:
    """Records what `LiveEffects` posts, and answers with `result`."""

    def __init__(self, result: bool = True) -> None:
        self.result = result
        self.sent: list[tuple[int, str]] = []
        self.allow_pings: list[bool] = []

    async def __call__(self, channel_id: int, text: str, allow_pings: bool) -> bool:
        self.sent.append((channel_id, text))
        self.allow_pings.append(allow_pings)
        return self.result


def _live(sender: Optional[_Sender]) -> LiveEffects:
    return LiveEffects(send_chat_message=AsyncMock(), tts_player=MagicMock(), send_discord_message=sender)


# --- The outcomes ---


@pytest.mark.asyncio
async def test_a_preview_records_the_message_and_returns_sent(database: Database) -> None:
    effects: Final = PreviewEffects()

    output: Final = await _send(effects, database, " Announcements ", "Thanks for watching!")

    assert output == "sent"
    assert effects.recorded == [
        DiscordMessageEffect(
            message=DiscordMessage(channel="announcements", channel_id=_ANNOUNCEMENTS_ID, text="Thanks for watching!"),
            outcome=DiscordSendOutcome.SENT,
        )
    ]


@pytest.mark.asyncio
async def test_an_unknown_channel_returns_unknown_channel(database: Database) -> None:
    sender: Final = _Sender()

    assert await _send(_live(sender), database, "elsewhere", "hi") == "unknown_channel"
    assert await _send(_live(sender), database, "", "hi") == "unknown_channel"
    preview: Final = PreviewEffects()
    assert await _send(preview, database, "elsewhere", "hi") == "unknown_channel"

    assert sender.sent == []
    assert [effect.outcome for effect in preview.recorded if isinstance(effect, DiscordMessageEffect)] == [
        DiscordSendOutcome.UNKNOWN_CHANNEL
    ]


@pytest.mark.asyncio
async def test_live_effects_post_to_the_configured_channel(database: Database) -> None:
    sender: Final = _Sender()

    output: Final = await _send(_live(sender), database, "announcements", "Bye!")

    assert output == "sent"
    assert sender.sent == [(_ANNOUNCEMENTS_ID, "Bye!")]


@pytest.mark.asyncio
async def test_pings_follow_the_channels_setting(database: Database) -> None:
    sender: Final = _Sender()
    await _send(_live(sender), database, "announcements", "@everyone hi")
    await _send(_live(sender), database, "pings", "@everyone we are live")
    assert sender.allow_pings == [False, True]

    preview: Final = PreviewEffects()
    await _send(preview, database, "pings", "@everyone we are live")
    (effect,) = preview.recorded
    assert isinstance(effect, DiscordMessageEffect)
    assert effect.message.allow_pings is True
    assert "role mentions ping in this channel" in (effect_entry(effect).detail or "")


@pytest.mark.asyncio
async def test_posting_fails_without_discord(database: Database) -> None:
    # Not connected: the connection says it didn't work.
    assert await _send(_live(_Sender(False)), database, "announcements", "Bye!") == "failed"
    # No Discord at all.
    assert await _send(_live(None), database, "announcements", "Bye!") == "failed"


@pytest.mark.asyncio
async def test_an_empty_text_fails_without_posting(database: Database) -> None:
    sender: Final = _Sender()
    assert await _send(_live(sender), database, "announcements", "  ") == "failed"
    assert sender.sent == []
    assert await _send(PreviewEffects(), database, "announcements", "") == "failed"


@pytest.mark.asyncio
async def test_long_texts_are_cut_to_discords_limit(database: Database) -> None:
    sender: Final = _Sender()

    await _send(_live(sender), database, "announcements", "x" * 2500)

    ((_, text),) = sender.sent
    assert len(text) == MAX_DISCORD_MESSAGE_LENGTH
    assert text.endswith("x…")
    assert DiscordMessage.of("a", 1, "y" * MAX_DISCORD_MESSAGE_LENGTH).is_truncated is False


@pytest.mark.asyncio
async def test_discord_send_is_unavailable_without_effects() -> None:
    with pytest.raises(ExecutionError, match="Posting to Discord is not available here."):
        await UnavailableEffects().send_discord_message(DiscordMessage.of("a", 1, "hi"))


# --- The timelines ---


def _effect(outcome: DiscordSendOutcome, text: str = "Bye!", channel_id: Optional[int] = 1) -> DiscordMessageEffect:
    return DiscordMessageEffect(message=DiscordMessage.of("announcements", channel_id, text), outcome=outcome)


def test_a_preview_says_what_would_be_posted() -> None:
    entry: Final = effect_entry(_effect(DiscordSendOutcome.SENT))
    assert entry.kind == EntryKind.DISCORD_MESSAGE
    assert entry.title == "Would post to Discord #announcements"
    assert entry.text == "Bye!"
    assert "nothing is posted" in (entry.detail or "")

    cut: Final = effect_entry(_effect(DiscordSendOutcome.SENT, text="x" * 3000))
    assert "cut to 2,000 characters" in (cut.detail or "")

    unknown: Final = effect_entry(_effect(DiscordSendOutcome.UNKNOWN_CHANNEL, channel_id=None))
    assert unknown.title == "Not posted to Discord: no channel named 'announcements'"
    assert unknown.tone == Tone.WARNING

    empty: Final = effect_entry(_effect(DiscordSendOutcome.FAILED, text=""))
    assert "The text is empty." in (empty.detail or "")


def test_on_stream_the_timeline_says_what_was_posted() -> None:
    assert live_effect_entry(_effect(DiscordSendOutcome.SENT)).title == "Posted to Discord #announcements"
    failed: Final = live_effect_entry(_effect(DiscordSendOutcome.FAILED))
    assert failed.title == "Not posted to Discord #announcements"
    assert "Discord isn't connected" in (failed.detail or "")
    assert "returned 'failed'" in (failed.detail or "")


@pytest.mark.asyncio
async def test_recording_effects_record_what_was_posted() -> None:
    effects: Final = RecordingEffects(_live(_Sender(False)))
    assert await effects.send_discord_message(DiscordMessage.of("a", 1, "hi")) == DiscordSendOutcome.FAILED
    assert effects.recorded == [
        DiscordMessageEffect(message=DiscordMessage.of("a", 1, "hi"), outcome=DiscordSendOutcome.FAILED)
    ]


# --- The Discord connection ---


class _FakeClient:
    """The part of Discord's client that `DiscordChat.send_to_channel` uses."""

    def __init__(self, *, ready: bool, channel: object) -> None:
        self._ready = ready
        self._channel = channel

    def is_ready(self) -> bool:
        return self._ready

    def get_channel(self, channel_id: int) -> object:
        return self._channel


def _discord_chat(client: object) -> DiscordChat:
    return DiscordChat(
        client,  # type: ignore[arg-type]
        asyncio.Queue(),
        "token",
        _app_state(),
        DiscordChat._Passkey(),  # type: ignore[reportPrivateUsage]
    )


@pytest.mark.asyncio
async def test_the_discord_chat_posts_without_pinging_anyone() -> None:
    channel: Final = MagicMock(spec=discord.TextChannel)
    channel.send = AsyncMock()
    client: Final = _FakeClient(ready=True, channel=channel)

    assert await _discord_chat(client).send_to_channel(_ANNOUNCEMENTS_ID, "@everyone hi") is True

    channel.send.assert_awaited_once()
    assert channel.send.await_args is not None
    assert channel.send.await_args.args == ("@everyone hi",)
    mentions: Final = channel.send.await_args.kwargs["allowed_mentions"]
    assert (mentions.everyone, mentions.users, mentions.roles) == (False, False, False)


@pytest.mark.asyncio
async def test_the_discord_chat_pings_everyone_and_roles_if_the_channel_allows_it() -> None:
    channel: Final = MagicMock(spec=discord.TextChannel)
    channel.send = AsyncMock()
    client: Final = _FakeClient(ready=True, channel=channel)

    assert await _discord_chat(client).send_to_channel(_PINGS_ID, "@everyone live!", allow_pings=True) is True

    assert channel.send.await_args is not None
    mentions: Final = channel.send.await_args.kwargs["allowed_mentions"]
    assert (mentions.everyone, mentions.roles, mentions.users) == (True, True, False)


@pytest.mark.asyncio
async def test_the_discord_chat_reports_failures() -> None:
    not_ready: Final = _FakeClient(ready=False, channel=None)
    assert await _discord_chat(not_ready).send_to_channel(1, "hi") is False

    no_channel: Final = _FakeClient(ready=True, channel=None)
    assert await _discord_chat(no_channel).send_to_channel(1, "hi") is False

    forbidden: Final = MagicMock(spec=discord.TextChannel)
    forbidden.name = "news"
    forbidden.send = AsyncMock(side_effect=discord.DiscordException("Missing Permissions"))
    client: Final = _FakeClient(ready=True, channel=forbidden)
    assert await _discord_chat(client).send_to_channel(1, "hi") is False


@pytest.mark.asyncio
async def test_sending_goes_through_the_main_loops_discord_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    queue: Final[asyncio.Queue[object]] = asyncio.Queue()
    app_state: Final = SimpleNamespace(command_queue=queue)
    chat: Final = SimpleNamespace(send_to_channel=AsyncMock(return_value=True))

    async def main_loop() -> None:
        command = await queue.get()
        assert isinstance(command, RetrieveDiscordChatCommand)
        await command.execute(chat)  # type: ignore[arg-type]

    task: Final = asyncio.create_task(main_loop())
    sent: Final = await discord_messages.discord_sender(app_state)(_ANNOUNCEMENTS_ID, "hi", True)  # type: ignore[arg-type]
    await task

    assert sent is True
    chat.send_to_channel.assert_awaited_once_with(_ANNOUNCEMENTS_ID, "hi", allow_pings=True)


@pytest.mark.asyncio
async def test_sending_fails_when_the_bot_doesnt_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(discord_messages, "_DISCORD_CHAT_TIMEOUT_SECONDS", 0.01)
    app_state: Final = SimpleNamespace(command_queue=asyncio.Queue())

    assert await discord_messages.send_discord_message(app_state, 1, "hi") is False  # type: ignore[arg-type]


def test_channel_names_and_ids_are_validated() -> None:
    assert discord_messages.channel_name_error("announcements") is None
    assert discord_messages.channel_name_error("stream-summary_2") is None
    assert discord_messages.channel_name_error("") == "Enter a name."
    for name in ("two words", "-dash", "x" * 51, "Großbuchstaben"):
        assert discord_messages.channel_name_error(name) is not None, name
    assert discord_messages.parse_channel_id(" 123456789012345678 ") == 123456789012345678
    for text in ("", "1234", "12345678901234567x", "123456789012345678901"):
        assert discord_messages.parse_channel_id(text) is None, text
