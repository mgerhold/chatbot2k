"""`BotHost`, the host of new-language runs in the bot (PR 13), with the bot's lookups on a test database and the shared
effects; and the parts of the shared effects that PR 13 added (`chat.reply`, soundboard clips on the overlay)."""

import asyncio
from datetime import UTC
from datetime import datetime
from typing import Final

import pytest

from chatbot2k.database.tables import ModerationTerm
from chatbot2k.moderation.checks import Verdict
from chatbot2k.script_runs.effects import MAX_CHAT_MESSAGES_PER_RUN
from chatbot2k.script_runs.effects import ChatMessageLimitError
from chatbot2k.script_runs.live_effects import LiveEffects
from chatbot2k.script_runs.preview_effects import PreviewEffects
from chatbot2k.scripting.builtins.chat import chat_message_value
from chatbot2k.scripting.builtins.host import Host
from chatbot2k.scripting.builtins.host import Origin
from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.builtins.users import user_value
from chatbot2k.scripting.runtime.bot_host import BotHost
from chatbot2k.scripting.runtime.values import UserValue
from chatbot2k.stage.script_effects import RecordingStageEffects
from chatbot2k.stage.script_effects import SoundEffect
from chatbot2k.stage.script_effects import StageEffect
from chatbot2k.types.chat_message import ChatMessage
from chatbot2k.types.chat_message import ChatUser
from chatbot2k.types.chat_platform import ChatPlatform
from chatbot2k.types.permission_level import PermissionLevel
from test.test_execution import _MockAppState  # pyright: ignore[reportPrivateUsage]

ANN: Final = user_value(Platform.TWITCH, "1", "ann", "Ann")


def host(origin: Origin = Origin.LIVE, **kwargs: object) -> tuple[BotHost, _MockAppState, PreviewEffects]:
    app_state: Final = _MockAppState()
    effects: Final = PreviewEffects()
    return BotHost(app_state, effects, origin=origin, **kwargs), app_state, effects  # type: ignore[arg-type]


def test_bot_host_is_a_host() -> None:
    bot_host, _, _ = host()
    as_host: Final[Host] = bot_host
    assert as_host.origin is Origin.LIVE
    assert as_host.platform is Platform.TWITCH
    assert as_host.caller is None
    assert not as_host.may_control_obs


@pytest.mark.asyncio
async def test_preview_runs_dont_wait_and_note_it() -> None:
    bot_host, _, _ = host(Origin.TEST_PREVIEW)
    await bot_host.wait(60_000)
    assert await bot_host.wait_for_chat(lambda _m: True, 30_000, collect=False, description="`chat.wait`") == []
    assert bot_host.notes == [
        "`time.wait` for 1m: not waited in this test.",
        "`chat.wait`: not waited in this test; no message arrives.",
    ]


@pytest.mark.asyncio
async def test_live_runs_wait_for_chat_through_the_bots_chat_waits() -> None:
    bot_host, app_state, _ = host()
    waiting: Final = asyncio.create_task(bot_host.wait_for_chat(lambda _m: True, 1000, collect=False, description=""))
    await asyncio.sleep(0)
    chat_message: Final = ChatMessage(
        text="hello",
        sender_name="ann",
        sender_chat=None,  # type: ignore[arg-type]
        sender_permission_level=PermissionLevel.MODERATOR,
        meta_data=None,
        sender=ChatUser(platform=ChatPlatform.TWITCH, user_id="1", login="ann", display_name="Ann"),
    )
    found = chat_message_value(chat_message, 1000)
    assert found is not None
    app_state.chat_waits.deliver(found)
    messages: Final = await waiting
    assert len(messages) == 1
    user: Final = messages[0][0]
    assert isinstance(user, UserValue)
    assert user == ANN
    assert tuple(user)[2:5] == ("1", "ann", "Ann")
    assert str(user[5]) != ""
    assert messages[0][1] == "hello"


def test_chat_messages_without_a_known_sender_dont_count() -> None:
    chat_message: Final = ChatMessage(
        text="x",
        sender_name="x",
        sender_chat=None,  # type: ignore[arg-type]
        sender_permission_level=PermissionLevel.VIEWER,
        meta_data=None,
    )
    assert chat_message_value(chat_message, 0) is None
    mock: Final = chat_message._replace(sender=ChatUser(ChatPlatform.MOCK, "1", "x", "x"))
    assert chat_message_value(mock, 0) is None


@pytest.mark.asyncio
async def test_time_wait_sleeps_in_live_runs() -> None:
    slept: Final[list[float]] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    bot_host, _, _ = host(sleep=sleep)
    await bot_host.wait(1500)
    assert slept == [1.5]
    assert bot_host.notes == []


def test_lookups_in_the_database() -> None:
    bot_host, app_state, _ = host()
    app_state.database.add_discord_script_channel(
        name="news", discord_channel_id=42, discord_channel_name="news", allow_pings=True
    )
    app_state.database.add_soundboard_command(
        name="airhorn",
        filename="airhorn.mp3",
        uploader_twitch_id=None,
        uploader_twitch_login=None,
        uploader_twitch_display_name=None,
    )
    message: Final = bot_host.discord_message(" News ", "hi")
    assert (message.channel, message.channel_id, message.allow_pings) == ("news", 42, True)
    assert bot_host.discord_message("other", "hi").channel_id is None
    assert bot_host.find_clip("AirHorn") == ("/static/soundboard/airhorn.mp3", 1.0)
    assert bot_host.find_clip("nope") is None
    assert bot_host.name_exists("Clip", "airhorn")
    assert bot_host.name_exists("Template", "toast")
    assert not bot_host.name_exists("Template", "nope")
    assert not bot_host.name_exists("Asset", "nope")
    assert not bot_host.name_exists("Layer", "nope")
    assert not bot_host.stream_live()
    assert not bot_host.lane_busy("alerts")
    request, warnings = bot_host.element_request("toast", "hi", None, None)
    assert (request.template.name, request.text, request.layer_id, warnings) == ("toast", "hi", None, [])


def test_texts_a_moderator_allowed_pass_the_moderation() -> None:
    bot_host, app_state, _ = host()
    app_state.database.add_moderation_terms(
        [ModerationTerm(term="frobnicate", match="word", action="review", created_at=datetime.now(UTC))]
    )
    assert bot_host.check_text("please frobnicate") is Verdict.UNCERTAIN
    assert bot_host.moderate("please frobnicate").describe() != ""
    bot_host.approve_text("please frobnicate")
    assert bot_host.check_text("please frobnicate") is Verdict.ALLOWED


@pytest.mark.asyncio
async def test_users() -> None:
    async def lookup(login: str) -> UserValue | None:
        return ANN if login == "ann" else None

    def known(name: str, platform: Platform) -> UserValue | None:
        return ANN if (name, platform) == ("Ann", Platform.TWITCH) else None

    bot_host, _, _ = host(twitch_lookup=lookup, known_users=known)
    assert await bot_host.twitch_user("ann") == ANN
    assert await bot_host.twitch_user("bob") is None
    assert bot_host.known_user("Ann", Platform.TWITCH) == ANN
    assert bot_host.known_user("Ann", Platform.DISCORD) is None
    nobody, _, _ = host()
    assert nobody.known_user("Ann", Platform.TWITCH) is None


@pytest.mark.asyncio
async def test_live_effects_reply_and_share_the_chat_limit() -> None:
    sent: Final[list[str]] = []
    replied: Final[list[str]] = []

    async def send(text: str) -> None:
        sent.append(text)

    async def reply(text: str) -> None:
        replied.append(text)

    effects: Final = LiveEffects(send_chat_message=send, send_chat_reply=reply, tts_player=None)  # type: ignore[arg-type]
    for i in range(MAX_CHAT_MESSAGES_PER_RUN):
        await (effects.send_chat_reply if i % 2 else effects.send_chat_message)(str(i))
    assert (sent, replied) == (["0", "2", "4"], ["1", "3"])
    try:
        await effects.send_chat_reply("too many")
    except ChatMessageLimitError:
        pass
    else:
        raise AssertionError("the limit didn't apply")


@pytest.mark.asyncio
async def test_live_effects_without_a_reply_send_a_chat_message() -> None:
    sent: Final[list[str]] = []

    async def send(text: str) -> None:
        sent.append(text)

    effects: Final = LiveEffects(send_chat_message=send, tts_player=None)  # type: ignore[arg-type]
    await effects.send_chat_reply("hi")
    assert sent == ["hi"]


@pytest.mark.asyncio
async def test_recorded_soundboard_clips() -> None:
    recorded: Final[list[StageEffect]] = []
    preview: Final = PreviewEffects()
    stage: Final = RecordingStageEffects(preview.stage, recorded.append)
    await stage.play_clip("airhorn", "/static/soundboard/airhorn.mp3", 0.5)
    assert recorded == [SoundEffect(asset="airhorn", url="/static/soundboard/airhorn.mp3")]
    assert preview.recorded == [SoundEffect(asset="airhorn", url="/static/soundboard/airhorn.mp3")]
