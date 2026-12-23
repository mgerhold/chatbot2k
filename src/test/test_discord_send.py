"""Tests for posting to Discord from scripts with 'discord_send' (#367): the outcomes, the shared message limit, the
previews and timelines, the static checks, the Discord connection, and an event script for `stream_offline`."""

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
from chatbot2k.fake_events import make_fake_event
from chatbot2k.fake_events import run_fake_event
from chatbot2k.fake_redeems import EntryKind
from chatbot2k.fake_redeems import RecordingEffects
from chatbot2k.fake_redeems import Tone
from chatbot2k.fake_redeems import effect_entry
from chatbot2k.fake_redeems import live_effect_entry
from chatbot2k.scripting_engine.analysis import check_script
from chatbot2k.scripting_engine.compiler import CompileError
from chatbot2k.scripting_engine.compiler import compile_script
from chatbot2k.scripting_engine.effects import ChatMessageEffect
from chatbot2k.scripting_engine.effects import DiscordMessageEffect
from chatbot2k.scripting_engine.effects import LiveEffects
from chatbot2k.scripting_engine.effects import PreviewEffects
from chatbot2k.scripting_engine.environment import MAX_DISCORD_MESSAGE_LENGTH
from chatbot2k.scripting_engine.environment import DiscordMessage
from chatbot2k.scripting_engine.environment import DiscordSendOutcome
from chatbot2k.scripting_engine.environment import Effects
from chatbot2k.scripting_engine.environment import ExecutionBudget
from chatbot2k.scripting_engine.environment import ExecutionEnvironment
from chatbot2k.scripting_engine.environment import UnavailableEffects
from chatbot2k.scripting_engine.event_data import EventContext
from chatbot2k.scripting_engine.lexer import Lexer
from chatbot2k.scripting_engine.parser import BuiltinArgumentTypeError
from chatbot2k.scripting_engine.parser import Parser
from chatbot2k.scripting_engine.runner import run_script
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.scripting_engine.types.ast import Script
from chatbot2k.scripting_engine.types.builtin_signatures import BUILTIN_NAMESPACES
from chatbot2k.scripting_engine.types.builtin_signatures import BUILTIN_SIGNATURES
from chatbot2k.scripting_engine.types.builtin_signatures import NAMESPACED_BUILTINS
from chatbot2k.scripting_engine.types.data_types import StringType
from chatbot2k.scripting_engine.types.execution_error import ExecutionError
from chatbot2k.twitch_events.models import TwitchEventKind
from chatbot2k.types.commands import RetrieveDiscordChatCommand
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from test.mock_store import MockStore
from test.test_execution import _app_state  # type: ignore[reportPrivateUsage]
from test.tts_fakes import RecordingPlayer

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


async def _run(source: str, effects: Effects, database: Database, *, in_event_script: bool = True) -> Optional[str]:
    """Runs the code as an event script (for a follow), or without an event or redemption (e.g. a chat command)."""
    event: Final = (
        EventContext(make_fake_event(TwitchEventKind.FOLLOW, {}, broadcaster_login="Streamer"))
        if in_event_script
        else None
    )
    return await run_script(
        Parser("script", Lexer(source).tokenize()).parse(),
        arguments=[],
        environment=ExecutionEnvironment(
            persistent_store=MockStore(), effects=effects, budget=ExecutionBudget(), event=event
        ),
        call_script=AsyncMock(),
        app_state=_app_state(database),
        timeout_seconds=5.0,
    )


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

    output: Final = await _run("PRINT 'discord_send'(' Announcements ', 'Thanks for watching!');", effects, database)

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

    assert await _run("PRINT 'discord_send'('elsewhere', 'hi');", _live(sender), database) == "unknown_channel"
    assert await _run("PRINT 'discord_send'('', 'hi');", _live(sender), database) == "unknown_channel"
    preview: Final = PreviewEffects()
    assert await _run("PRINT 'discord_send'('elsewhere', 'hi');", preview, database) == "unknown_channel"

    assert sender.sent == []
    assert [effect.outcome for effect in preview.recorded if isinstance(effect, DiscordMessageEffect)] == [
        DiscordSendOutcome.UNKNOWN_CHANNEL
    ]


@pytest.mark.asyncio
async def test_live_effects_post_to_the_configured_channel(database: Database) -> None:
    sender: Final = _Sender()

    output: Final = await _run("PRINT 'discord_send'('announcements', 'Bye!');", _live(sender), database)

    assert output == "sent"
    assert sender.sent == [(_ANNOUNCEMENTS_ID, "Bye!")]


@pytest.mark.asyncio
async def test_pings_follow_the_channels_setting(database: Database) -> None:
    sender: Final = _Sender()
    await _run("PRINT 'discord_send'('announcements', '@everyone hi');", _live(sender), database)
    await _run("PRINT 'discord_send'('pings', '@everyone we are live');", _live(sender), database)
    assert sender.allow_pings == [False, True]

    preview: Final = PreviewEffects()
    await _run("PRINT 'discord_send'('pings', '@everyone we are live');", preview, database)
    (effect,) = preview.recorded
    assert isinstance(effect, DiscordMessageEffect)
    assert effect.message.allow_pings is True
    assert "role mentions ping in this channel" in (effect_entry(effect).detail or "")


@pytest.mark.asyncio
async def test_posting_fails_without_discord(database: Database) -> None:
    # Not connected: the connection says it didn't work.
    assert await _run("PRINT 'discord_send'('announcements', 'Bye!');", _live(_Sender(False)), database) == "failed"
    # No Discord at all.
    assert await _run("PRINT 'discord_send'('announcements', 'Bye!');", _live(None), database) == "failed"


@pytest.mark.asyncio
async def test_an_empty_text_fails_without_posting(database: Database) -> None:
    sender: Final = _Sender()
    assert await _run("PRINT 'discord_send'('announcements', '  ');", _live(sender), database) == "failed"
    assert sender.sent == []
    assert await _run("PRINT 'discord_send'('announcements', '');", PreviewEffects(), database) == "failed"


@pytest.mark.asyncio
async def test_long_texts_are_cut_to_discords_limit(database: Database) -> None:
    sender: Final = _Sender()

    long_text: Final = "fold 1..=2500 as '', text, i with text + 'x'"
    await _run(f"PRINT 'discord_send'('announcements', {long_text});", _live(sender), database)

    ((_, text),) = sender.sent
    assert len(text) == MAX_DISCORD_MESSAGE_LENGTH
    assert text.endswith("x…")
    assert DiscordMessage.of("a", 1, "y" * MAX_DISCORD_MESSAGE_LENGTH).is_truncated is False


@pytest.mark.asyncio
async def test_discord_send_is_unavailable_without_effects() -> None:
    with pytest.raises(ExecutionError, match="Posting to Discord is not available here."):
        await UnavailableEffects().send_discord_message(DiscordMessage.of("a", 1, "hi"))


# --- The limit ---


@pytest.mark.asyncio
async def test_discord_messages_are_limited(database: Database) -> None:
    effects: Final = PreviewEffects()
    with pytest.raises(ExecutionError, match="at most 5 chat messages"):
        await _run("PRINT join(for 1..=6 as i yeet 'discord_send'('announcements', #i));", effects, database)
    assert len(effects.recorded) == 5


@pytest.mark.parametrize("effects_kind", ["preview", "live"])
@pytest.mark.asyncio
async def test_chat_and_discord_messages_share_the_limit(database: Database, effects_kind: str) -> None:
    sender: Final = _Sender()
    effects: Final = PreviewEffects() if effects_kind == "preview" else _live(sender)
    source: Final = (
        "PRINT join(for 1..=3 as i yeet 'chat_send'(#i)); "
        + "PRINT join(for 1..=3 as i yeet 'discord_send'('unknown', #i));"
    )

    with pytest.raises(ExecutionError, match="'chat_send' and 'discord_send' together"):
        await _run(source, effects, database)

    if isinstance(effects, PreviewEffects):
        assert [type(effect) for effect in effects.recorded] == [ChatMessageEffect] * 3 + [DiscordMessageEffect] * 2


# --- The static checks ---


def _parse(source: str) -> Script:
    return Parser("script", Lexer(source).tokenize()).parse()


def test_event_and_reward_scripts_may_post_to_discord() -> None:
    post: Final = "PRINT 'discord_send'('announcements', 'hi');"
    assert check_script(_parse(post), TriggerKind.EVENT) == []
    assert check_script(_parse(post + " PRINT 'redeem_fulfill'();"), TriggerKind.REWARD) == []


def test_chat_command_scripts_may_not_post_to_discord() -> None:
    """Viewers can't post to Discord with a chat command (like 'tts_say')."""
    post: Final = "PRINT 'discord_send'('announcements', 'hi');"
    assert check_script(_parse(post), TriggerKind.COMMAND) == [
        "'discord_send' can only be used in event scripts and reward scripts."
    ]
    assert check_script(_parse(post), [TriggerKind.EVENT, TriggerKind.COMMAND]) == [
        "'discord_send' can only be used in event scripts and reward scripts, and this script also has other "
        + "triggers (command)."
    ]


@pytest.mark.asyncio
async def test_discord_send_fails_without_an_event_or_redemption(database: Database) -> None:
    """E.g. a library script called by a chat command script, or a computed name, which the static checks miss."""
    sender: Final = _Sender()
    with pytest.raises(ExecutionError, match="'discord_send' is only available in reward scripts and event scripts."):
        await _run(
            "LET f = 'discord_' + 'send'; PRINT f('announcements', 'hi');",
            _live(sender),
            database,
            in_event_script=False,
        )
    assert sender.sent == []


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


# --- An event script for stream_offline ---

_OFFLINE: Final = (
    "LET result = 'discord_send'('announcements', 'The stream is over. Thanks for watching!'); PRINT result;"
)


@pytest.mark.parametrize("on_stream", [False, True])
@pytest.mark.asyncio
async def test_a_stream_offline_script_posts_to_a_configured_channel(database: Database, on_stream: bool) -> None:
    app_state: Final = _app_state(database, RecordingPlayer().player)
    compiled: Final = await compile_script("offline", _OFFLINE, TriggerKind.EVENT, app_state)
    assert not isinstance(compiled, CompileError), compiled
    sender: Final = _Sender()
    event: Final = make_fake_event(TwitchEventKind.STREAM_OFFLINE, {}, broadcaster_login="Streamer")

    timeline: Final = await run_fake_event(
        app_state, compiled=compiled, stores=[], event=event, live_effects=_live(sender) if on_stream else None
    )

    (entry,) = [entry for entry in timeline if entry.kind == EntryKind.DISCORD_MESSAGE]
    assert entry.text == "The stream is over. Thanks for watching!"
    (output,) = [entry for entry in timeline if entry.kind == EntryKind.OUTPUT]
    assert output.text == "sent"
    if on_stream:
        assert entry.title == "Posted to Discord #announcements"
        assert sender.sent == [(_ANNOUNCEMENTS_ID, "The stream is over. Thanks for watching!")]
    else:
        assert entry.title == "Would post to Discord #announcements"
        assert sender.sent == []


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


# --- The call forms (#329) ---


@pytest.mark.parametrize(
    "call",
    [
        "discord_send('announcements', 'Bye!')",
        "discord.send('announcements', 'Bye!')",
        "'discord_send'('announcements', 'Bye!')",
    ],
)
@pytest.mark.asyncio
async def test_every_call_form_posts(database: Database, call: str) -> None:
    sender: Final = _Sender()
    assert await _run(f"LET result = {call}; PRINT result;", _live(sender), database) == "sent"
    assert sender.sent == [(_ANNOUNCEMENTS_ID, "Bye!")]


@pytest.mark.asyncio
async def test_the_typed_call_returns_a_string(database: Database) -> None:
    source: Final = "LET result = discord.send('nowhere', 'hi'); PRINT result == 'unknown_channel';"
    assert await _run(source, PreviewEffects(), database) == "true"


@pytest.mark.parametrize("call", ["discord.send('announcements', 'hi')", "discord_send('announcements', 'hi')"])
def test_chat_command_scripts_may_not_post_to_discord_in_any_form(call: str) -> None:
    assert check_script(_parse(f"LET r = {call}; PRINT r;"), TriggerKind.COMMAND) == [
        "'discord_send' can only be used in event scripts and reward scripts."
    ]
    assert check_script(_parse(f"LET r = {call}; PRINT r;"), TriggerKind.EVENT) == []


@pytest.mark.parametrize(
    ("source", "message"),
    [
        (
            "PRINT discord.send('announcements');",
            r"'discord\.send' takes \(channel: string, text: string\), but got \(string\)",
        ),
        (
            "PRINT discord_send('announcements', 1);",
            r"'discord_send' takes \(channel: string, text: string\), but got \(string, number\)",
        ),
    ],
)
def test_the_arguments_are_checked_when_saving(source: str, message: str) -> None:
    with pytest.raises(BuiltinArgumentTypeError, match=message):
        _parse(source)


def test_discord_send_has_a_signature_and_a_namespaced_name() -> None:
    assert BUILTIN_SIGNATURES["discord_send"].result == StringType()
    assert NAMESPACED_BUILTINS["discord.send"] == "discord_send"
    assert "discord" in BUILTIN_NAMESPACES
