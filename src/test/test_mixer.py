"""Tests for the audio mixer (#318): saving the channels, the routes of the mixer card and the overlay events."""

import asyncio
import json
import re
from collections.abc import Iterator
from collections.abc import Mapping
from pathlib import Path
from typing import Final
from typing import override
from unittest.mock import MagicMock
from uuid import UUID
from uuid import uuid4

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlmodel import SQLModel

from chatbot2k.channel_connection import ChannelConnectionManager
from chatbot2k.database.engine import Database
from chatbot2k.database.tables import LimiterSetting
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.entrance_sounds import EntranceSoundHandler
from chatbot2k.mixer import MAX_VOLUME
from chatbot2k.mixer import LimiterSettings
from chatbot2k.mixer import MixerChannel
from chatbot2k.mixer import MixerChannelState
from chatbot2k.mixer import MixerEvent
from chatbot2k.mixer import MixerState
from chatbot2k.mixer import MixerTestEvent
from chatbot2k.mixer import SoundKind
from chatbot2k.mixer import channel_icon
from chatbot2k.mixer import desk_channels
from chatbot2k.mixer import load_mixer_state
from chatbot2k.mixer import update_mixer_channel
from chatbot2k.models.overlay_event import OverlayEvent
from chatbot2k.models.soundboard_event import SoundboardEvent
from chatbot2k.models.tts_event import TtsEvent
from chatbot2k.overlay_version import OverlayVersionEvent
from chatbot2k.overlay_version import overlay_version
from chatbot2k.routes import admin
from chatbot2k.routes import commands as commands_routes
from chatbot2k.routes import moderation
from chatbot2k.routes import overlay
from chatbot2k.routes import viewer
from chatbot2k.routes.admin_mixer import TTS_TEST_SENTENCES
from chatbot2k.stage.hub import StageHub
from chatbot2k.stage.overlay_key import get_overlay_key
from chatbot2k.tts.audio_store import TtsAudioStore
from chatbot2k.tts.engine import TtsEngine
from chatbot2k.tts.engine import encode_wav
from chatbot2k.tts.language_detection import LanguageDetector
from chatbot2k.tts.player import TtsPlayer
from chatbot2k.tts.types import SynthesizedAudio
from chatbot2k.tts.types import TtsLanguage
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from chatbot2k.utils.sse import sse_encode
from test.html_helpers import find_all_by_test_id

_BROADCASTER: Final = UserInfo(id="1", login="streamer", display_name="Streamer")
_HTMX: Final = {"HX-Request": "true"}


class _TtsEngine(TtsEngine):
    def __init__(self) -> None:
        self.synthesized: list[tuple[str, TtsLanguage]] = []
        self.fails = False

    @override
    async def synthesize(self, text: str, language: TtsLanguage) -> SynthesizedAudio:
        if self.fails:
            raise RuntimeError("The engine is broken.")
        self.synthesized.append((text, language))
        return SynthesizedAudio(wav=encode_wav(np.zeros(160, dtype=np.float32), 16_000), duration_seconds=0.01)


class _EnglishDetector(LanguageDetector):
    @override
    def detect(self, text: str) -> TtsLanguage:
        return TtsLanguage.ENGLISH


class _AppState:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.is_soundboard_enabled = True
        self.overlay_event_queues: dict[UUID, asyncio.Queue[OverlayEvent]] = {}
        self.is_shutting_down = asyncio.Event()
        self.tts_engine = _TtsEngine()
        self.tts_player = TtsPlayer(
            engine=self.tts_engine,
            language_detector=_EnglishDetector(),
            audio_store=TtsAudioStore(),
            publish=self.publish_overlay_event,
        )
        # For the rest of the admin overview.
        self.entrance_sound_handler = MagicMock()
        self.automatic_shoutout_handler = MagicMock()
        self.channel_connection = ChannelConnectionManager(
            database=database, oauth=None, channel="streamer", client_id="id", client_secret="secret"
        )
        self.stage = StageHub()

    async def publish_overlay_event(self, event: OverlayEvent) -> None:
        for queue in self.overlay_event_queues.values():
            await queue.put(event)

    def connect_overlay(self) -> asyncio.Queue[OverlayEvent]:
        queue: Final = asyncio.Queue[OverlayEvent]()
        self.overlay_event_queues[uuid4()] = queue
        return queue


@pytest.fixture
def app_state(tmp_path: Path) -> Iterator[_AppState]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield _AppState(database)


def _make_client(app_state: _AppState) -> TestClient:
    app = FastAPI()
    app.include_router(admin.router)
    app.include_router(overlay.router)
    # For the links of the admin pages.
    app.include_router(moderation.router)
    app.include_router(viewer.router)
    app.include_router(commands_routes.router)
    app.dependency_overrides[get_app_state] = lambda: app_state
    app.dependency_overrides[get_broadcaster_user] = lambda: _BROADCASTER
    app.dependency_overrides[get_common_context] = lambda: CommonContext(
        bot_name="TestBot",
        author_name="Tester",
        copyright_year=2026,
        current_user=_BROADCASTER,
        profile_image_url=None,
        is_broadcaster=True,
        pending_clips_count=0,
        unread_notifications_count=0,
        total_notifications_count=0,
    )
    return TestClient(app, follow_redirects=False)


def _drain(queue: asyncio.Queue[OverlayEvent]) -> list[OverlayEvent]:
    events: Final[list[OverlayEvent]] = []
    while not queue.empty():
        events.append(queue.get_nowait())
    return events


# --- Saving ---------------------------------------------------------------------------------------------------------


def test_channels_that_were_never_changed_are_at_0_db_with_their_effects_bypassed(app_state: _AppState) -> None:
    state: Final = load_mixer_state(app_state.database)

    assert set(state.channels) == set(MixerChannel)
    for channel in MixerChannel:
        assert state.channel(channel) == MixerChannelState(
            input_gain_db=0.0, volume=1.0, is_muted=False, is_soloed=False, effects=(LimiterSettings(),)
        )
        assert state.channel(channel).limiter.is_bypassed


def test_a_saved_channel_is_loaded_again(app_state: _AppState) -> None:
    app_state.database.store_mixer_channel_setting(channel="tts", volume=0.4, is_muted=True)
    app_state.database.store_mixer_channel_setting(
        channel="tts", volume=1.5, is_muted=True, input_gain_db=-3.0, is_soloed=True
    )

    state: Final = load_mixer_state(app_state.database)

    assert state.channel(MixerChannel.TTS) == MixerChannelState(
        input_gain_db=-3.0, volume=1.5, is_muted=True, is_soloed=True
    )
    assert state.channel(MixerChannel.SOUNDBOARD) == MixerChannelState()
    assert state.channel(MixerChannel.MASTER) == MixerChannelState()


def test_changing_the_volume_keeps_the_other_settings_and_tells_the_overlays(app_state: _AppState) -> None:
    queue: Final = app_state.connect_overlay()

    async def _change() -> None:
        await update_mixer_channel(app_state, MixerChannel.TTS, {"is_muted": True, "input_gain_db": 6.0})  # type: ignore[arg-type]
        await update_mixer_channel(app_state, MixerChannel.TTS, {"volume": 0.5})  # type: ignore[arg-type]

    asyncio.run(_change())

    state: Final = load_mixer_state(app_state.database)
    assert state.channel(MixerChannel.TTS) == MixerChannelState(input_gain_db=6.0, volume=0.5, is_muted=True)
    events: Final = _drain(queue)
    assert len(events) == 2
    assert events[-1] == MixerEvent(mixer=state)


def test_the_fader_goes_up_to_6_db() -> None:
    assert MixerChannelState(volume=MAX_VOLUME).volume == pytest.approx(10 ** (6 / 20))  # pyright: ignore[reportUnknownMemberType]
    with pytest.raises(ValidationError):
        MixerChannelState(volume=MAX_VOLUME + 0.01)


def test_the_effects_must_fill_the_slots() -> None:
    with pytest.raises(ValidationError, match="slots"):
        MixerChannelState(effects=())


@pytest.mark.parametrize("changes", [{"input_gain_db": 3.0}, {"is_soloed": True}])
def test_the_master_has_no_input_gain_and_no_solo(app_state: _AppState, changes: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="no input gain and no solo"):
        asyncio.run(update_mixer_channel(app_state, MixerChannel.MASTER, changes))  # type: ignore[arg-type]


def test_solo_silences_the_other_channels_but_not_the_master() -> None:
    state: Final = MixerState(
        channels={
            MixerChannel.MASTER: MixerChannelState(),
            MixerChannel.SOUNDBOARD: MixerChannelState(is_soloed=True),
            MixerChannel.ENTRANCE_SOUND: MixerChannelState(),
            MixerChannel.TTS: MixerChannelState(is_soloed=True, is_muted=True),
        }
    )

    assert state.is_any_soloed
    assert not state.is_silenced(MixerChannel.MASTER)
    assert not state.is_silenced(MixerChannel.SOUNDBOARD)
    assert state.is_silenced(MixerChannel.ENTRANCE_SOUND)
    # Mute wins over solo.
    assert state.is_silenced(MixerChannel.TTS)


def test_a_muted_master_silences_everything() -> None:
    state: Final = MixerState(channels={MixerChannel.MASTER: MixerChannelState(is_muted=True)})

    assert all(state.is_silenced(channel) for channel in MixerChannel)
    assert not MixerState().is_any_soloed


# --- Overlay events -------------------------------------------------------------------------------------------------


def test_the_mixer_event_is_what_the_overlay_reads() -> None:
    state: Final = MixerState(
        channels={
            MixerChannel.MASTER: MixerChannelState(volume=0.8),
            MixerChannel.TTS: MixerChannelState(input_gain_db=-6.0, volume=0.25, is_muted=True, is_soloed=True),
        }
    )
    data: Final = json.loads(MixerEvent(mixer=state).model_dump_json())

    limiter: Final = {
        "type": "limiter",
        "is_bypassed": True,
        "ceiling_db": -1.0,
        "output_gain_db": 0.0,
        "release_ms": 100.0,
        "lookahead_ms": 5.0,
    }
    assert data == {
        "mixer": {
            "channels": {
                "master": {
                    "input_gain_db": 0.0,
                    "volume": 0.8,
                    "is_muted": False,
                    "is_soloed": False,
                    "effects": [limiter],
                },
                "tts": {
                    "input_gain_db": -6.0,
                    "volume": 0.25,
                    "is_muted": True,
                    "is_soloed": True,
                    "effects": [limiter],
                },
            }
        }
    }
    assert json.loads(MixerTestEvent(mixer_test=MixerChannel.TTS).model_dump_json()) == {"mixer_test": "tts"}


def test_soundboard_clips_and_entrance_sounds_play_through_their_own_channels() -> None:
    assert json.loads(SoundboardEvent(clip_url="/a.mp3", volume=0.5).model_dump_json())["sound_kind"] == "soundboard"

    published: Final[list[OverlayEvent]] = []

    class _Recorder:
        is_soundboard_enabled = True

        async def enqueue_soundboard_clip_url(self, clip_url: str, volume: float, sound_kind: SoundKind) -> None:
            published.append(SoundboardEvent(clip_url=clip_url, volume=volume, sound_kind=sound_kind))

    handler: Final = EntranceSoundHandler(_Recorder())  # type: ignore[arg-type]
    command: Final = EntranceSoundHandler.EntranceSoundCommand(
        handler,
        sender_twitch_user_id="42",
        clip_url="/static/soundboard/hello.mp3",
        _passkey=EntranceSoundHandler._Passkey(),  # type: ignore[reportPrivateUsage]
    )
    asyncio.run(command.trigger())

    assert published == [
        SoundboardEvent(clip_url="/static/soundboard/hello.mp3", volume=1.0, sound_kind=SoundKind.ENTRANCE_SOUND)
    ]


def test_an_overlay_that_connects_gets_the_version_and_then_the_current_mixer_state(app_state: _AppState) -> None:
    app_state.database.store_mixer_channel_setting(channel="soundboard", volume=0.6, is_muted=False)
    # The stream ends after the first event (as when the bot shuts down), so the test can read it completely.
    app_state.is_shutting_down.set()

    response: Final = _make_client(app_state).get(f"/overlay/events?key={get_overlay_key(app_state.database)}")

    assert response.status_code == 200
    # Between them the ID of the connection; after them the layers (see `test_overlay_key`).
    events: Final = [event + "\r\n\r\n" for event in response.text.split("\r\n\r\n")[:-1]]
    assert events[0] == sse_encode(OverlayVersionEvent(overlay_version=overlay_version()))
    assert events[2] == sse_encode(MixerEvent(mixer=load_mixer_state(app_state.database)))
    assert app_state.overlay_event_queues == {}


# --- Routes of the mixer card ---------------------------------------------------------------------------------------


def test_setting_a_volume_saves_it_and_tells_the_overlays(app_state: _AppState) -> None:
    queue: Final = app_state.connect_overlay()

    response: Final = _make_client(app_state).post("/admin/mixer/tts", json={"volume": 1.5})

    assert response.status_code == 200
    state: Final = load_mixer_state(app_state.database)
    assert state.channel(MixerChannel.TTS) == MixerChannelState(volume=1.5)
    assert _drain(queue) == [MixerEvent(mixer=state)]


def test_changing_a_channel_saves_it_and_tells_the_overlays(app_state: _AppState) -> None:
    queue: Final = app_state.connect_overlay()
    client: Final = _make_client(app_state)

    assert client.post("/admin/mixer/master", json={"volume": 0.7}).status_code == 200
    assert client.post("/admin/mixer/master", json={"is_muted": True}).status_code == 200
    assert client.post("/admin/mixer/tts", json={"input_gain_db": -4.5, "is_soloed": True}).status_code == 200

    state: Final = load_mixer_state(app_state.database)
    assert state.channel(MixerChannel.MASTER) == MixerChannelState(volume=0.7, is_muted=True)
    assert state.channel(MixerChannel.TTS) == MixerChannelState(input_gain_db=-4.5, is_soloed=True)
    assert _drain(queue)[-1] == MixerEvent(mixer=state)


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/admin/mixer/tts", {"volume": 2.0}),
        ("/admin/mixer/tts", {"volume": -0.1}),
        ("/admin/mixer/alerts", {"volume": 0.5}),
        ("/admin/mixer/tts", {"is_muted": "maybe"}),
        ("/admin/mixer/tts", {"input_gain_db": 24.5}),
        ("/admin/mixer/tts", {"input_gain_db": -24.5}),
        ("/admin/mixer/tts", {"pan": 0.5}),
        ("/admin/mixer/master", {"is_soloed": True}),
        ("/admin/mixer/master", {"input_gain_db": 1.0}),
    ],
)
def test_invalid_changes_are_refused(app_state: _AppState, path: str, body: dict[str, object]) -> None:
    queue: Final = app_state.connect_overlay()

    response: Final = _make_client(app_state).post(path, json=body)

    assert response.status_code == 422
    assert app_state.database.get_mixer_channel_settings() == []
    assert queue.empty()


def _add_clip(app_state: _AppState, name: str) -> None:
    app_state.database.add_soundboard_command(
        name=name,
        filename=f"{name}.mp3",
        uploader_twitch_id=None,
        uploader_twitch_login=None,
        uploader_twitch_display_name=None,
    )


def _toast(headers: Mapping[str, str]) -> dict[str, str]:
    return json.loads(headers["HX-Trigger"])["toast"]


def test_the_soundboard_test_button_plays_a_random_clip(app_state: _AppState) -> None:
    _add_clip(app_state, "boing")
    queue: Final = app_state.connect_overlay()

    response: Final = _make_client(app_state).post("/admin/mixer/soundboard/test", headers=_HTMX)

    assert response.status_code == 200
    assert _drain(queue) == [SoundboardEvent(clip_url="/static/soundboard/boing.mp3", volume=1.0)]
    toast: Final = _toast(response.headers)
    assert toast["kind"] == "info"
    assert "!boing" in toast["message"]


def test_the_entrance_sound_test_button_plays_a_random_entrance_sound(app_state: _AppState) -> None:
    app_state.database.add_entrance_sound(twitch_user_id="42", filename="hello.mp3")
    queue: Final = app_state.connect_overlay()

    response: Final = _make_client(app_state).post("/admin/mixer/entrance_sound/test", headers=_HTMX)

    assert _drain(queue) == [
        SoundboardEvent(clip_url="/static/soundboard/hello.mp3", volume=1.0, sound_kind=SoundKind.ENTRANCE_SOUND)
    ]
    assert "entrance sound" in _toast(response.headers)["message"]


def test_the_tts_test_button_reads_out_a_test_sentence(app_state: _AppState) -> None:
    queue: Final = app_state.connect_overlay()

    response: Final = _make_client(app_state).post("/admin/mixer/tts/test", headers=_HTMX)

    events: Final = _drain(queue)
    assert len(events) >= 1
    assert all(isinstance(event, TtsEvent) for event in events)
    (text, language), *_ = app_state.tts_engine.synthesized
    assert (text, language) in TTS_TEST_SENTENCES
    assert text in _toast(response.headers)["message"]
    # It doesn't go through the TTS queue.
    assert app_state.tts_player.queue_state().recent == []


@pytest.mark.parametrize(
    ("channel", "reason"),
    [
        (MixerChannel.SOUNDBOARD, "no soundboard clips"),
        (MixerChannel.ENTRANCE_SOUND, "no entrance sounds"),
        (MixerChannel.TTS, "couldn't synthesize"),
    ],
)
def test_the_test_button_plays_a_tone_if_there_is_nothing_to_play(
    app_state: _AppState, channel: MixerChannel, reason: str
) -> None:
    app_state.tts_engine.fails = True
    queue: Final = app_state.connect_overlay()

    response: Final = _make_client(app_state).post(f"/admin/mixer/{channel.value}/test", headers=_HTMX)

    assert _drain(queue) == [MixerTestEvent(mixer_test=channel)]
    toast: Final = _toast(response.headers)
    assert toast["kind"] == "info"
    assert reason in toast["message"]
    assert "test tone" in toast["message"]


def test_the_master_test_button_plays_a_tone(app_state: _AppState) -> None:
    _add_clip(app_state, "boing")
    queue: Final = app_state.connect_overlay()

    response: Final = _make_client(app_state).post("/admin/mixer/master/test", headers=_HTMX)

    assert _drain(queue) == [MixerTestEvent(mixer_test=MixerChannel.MASTER)]
    assert "Master" in _toast(response.headers)["message"]


def test_the_test_button_says_when_the_channel_is_muted(app_state: _AppState) -> None:
    app_state.connect_overlay()
    app_state.database.store_mixer_channel_setting(channel="master", volume=1.0, is_muted=True)

    response: Final = _make_client(app_state).post("/admin/mixer/tts/test", headers=_HTMX)

    toast: Final = json.loads(response.headers["HX-Trigger"])["toast"]
    assert toast["kind"] == "warning"
    assert "muted" in toast["message"]


def test_the_test_button_says_when_another_channel_is_soloed(app_state: _AppState) -> None:
    app_state.connect_overlay()
    app_state.database.store_mixer_channel_setting(channel="soundboard", volume=1.0, is_muted=False, is_soloed=True)

    response: Final = _make_client(app_state).post("/admin/mixer/tts/test", headers=_HTMX)

    toast: Final = json.loads(response.headers["HX-Trigger"])["toast"]
    assert toast["kind"] == "warning"
    assert "soloed" in toast["message"]


def test_the_test_button_says_when_no_overlay_is_connected(app_state: _AppState) -> None:
    response: Final = _make_client(app_state).post("/admin/mixer/soundboard/test", headers=_HTMX)

    assert response.status_code == 200
    toast: Final = json.loads(response.headers["HX-Trigger"])["toast"]
    assert toast["title"] == "No overlay connected"


@pytest.mark.parametrize(
    ("settings", "text"),
    [
        ([], "Every channel is on."),
        ([("tts", True, False), ("master", True, False)], "Muted: TTS, Master."),
        ([("soundboard", False, True)], "Soloed: Soundboard (the other channels are silent)."),
    ],
)
def test_the_overview_says_whats_muted_or_soloed_and_links_to_the_mixer(
    app_state: _AppState, settings: list[tuple[str, bool, bool]], text: str
) -> None:
    for channel, is_muted, is_soloed in settings:
        app_state.database.store_mixer_channel_setting(
            channel=channel, volume=1.0, is_muted=is_muted, is_soloed=is_soloed
        )

    response: Final = _make_client(app_state).get("/admin/")

    assert response.status_code == 200
    assert len(find_all_by_test_id(response.text, "mixer-summary")) == 1
    assert text in response.text
    assert 'href="/admin/mixer"' in response.text
    # The controls are on the mixer page.
    assert find_all_by_test_id(response.text, "mixer-strip") == []


# --- Limiters (#386) ------------------------------------------------------------------------------------------------


def test_limiters_are_bypassed_until_changed(app_state: _AppState) -> None:
    state: Final = load_mixer_state(app_state.database)

    assert all(state.channel(channel).limiter == LimiterSettings(is_bypassed=True) for channel in MixerChannel)


def test_changing_a_limiter_saves_it_and_tells_the_overlays(app_state: _AppState) -> None:
    queue: Final = app_state.connect_overlay()
    client: Final = _make_client(app_state)

    response: Final = client.post("/admin/mixer/tts/limiter", json={"is_bypassed": False, "ceiling_db": -6.0})
    assert response.status_code == 200
    # Only the changed settings change.
    client.post("/admin/mixer/tts/limiter", json={"release_ms": 250.0, "output_gain_db": 3.0})

    expected: Final = LimiterSettings(is_bypassed=False, ceiling_db=-6.0, release_ms=250.0, output_gain_db=3.0)
    state: Final = load_mixer_state(app_state.database)
    assert state.channel(MixerChannel.TTS).limiter == expected
    assert state.channel(MixerChannel.MASTER).limiter == LimiterSettings()
    events: Final = _drain(queue)
    assert len(events) == 2
    assert isinstance(events[-1], MixerEvent)
    assert events[-1].mixer.channel(MixerChannel.TTS).limiter == expected


@pytest.mark.parametrize(
    "body",
    [
        {"ceiling_db": 0.5},
        {"ceiling_db": -31.0},
        {"output_gain_db": -1.0},
        {"output_gain_db": 12.5},
        {"input_gain_db": 3.0},
        {"release_ms": 5.0},
        {"release_ms": 1001.0},
        {"lookahead_ms": 0.5},
        {"lookahead_ms": 11.0},
        {"knee_db": 3.0},
        {"is_enabled": True},
        {"is_bypassed": "maybe"},
    ],
)
def test_invalid_limiter_settings_are_refused(app_state: _AppState, body: dict[str, object]) -> None:
    queue: Final = app_state.connect_overlay()

    response: Final = _make_client(app_state).post("/admin/mixer/tts/limiter", json=body)

    assert response.status_code == 422
    assert load_mixer_state(app_state.database).channel(MixerChannel.TTS).limiter == LimiterSettings()
    assert _drain(queue) == []


def test_the_mixer_page_shows_a_limiter_per_channel(app_state: _AppState) -> None:
    app_state.database.store_limiter_setting(
        LimiterSetting(
            channel="master", is_bypassed=False, ceiling_db=-3.0, output_gain_db=2.0, release_ms=200.0, lookahead_ms=4.0
        )
    )

    response: Final = _make_client(app_state).get("/admin/mixer")

    limiters: Final = find_all_by_test_id(response.text, "limiter")
    assert [limiter["data-limiter-channel"] for limiter in limiters] == [
        "soundboard",
        "entrance_sound",
        "tts",
        "overlay",
        "master",
    ]
    assert [limiter["data-enabled"] for limiter in limiters] == ["false", "false", "false", "false", "true"]
    assert 'data-url="/admin/mixer/master/limiter"' in response.text
    assert 'id="strip-master-limiter-bypass" name="is_bypassed" checked' not in response.text
    assert 'id="strip-tts-limiter-bypass" name="is_bypassed" checked' in response.text
    assert "−3.0 dBFS" in response.text
    assert "2.0 dB" in response.text
    assert "200 ms" in response.text
    assert 'hx-post="/admin/mixer/master/test"' in response.text


# --- Mixer page (#392) ----------------------------------------------------------------------------------------------


def test_the_mixer_page_shows_a_strip_per_channel(app_state: _AppState) -> None:
    app_state.database.store_mixer_channel_setting(
        channel="tts", volume=0.5, is_muted=True, input_gain_db=6.0, is_soloed=True
    )

    response: Final = _make_client(app_state).get("/admin/mixer")

    assert response.status_code == 200
    strips: Final = find_all_by_test_id(response.text, "mixer-strip")
    assert [strip["data-strip-channel"] for strip in strips] == [
        "soundboard",
        "entrance_sound",
        "tts",
        "overlay",
        "master",
    ]
    tts: Final = strips[2]
    assert tts["data-url"] == "/admin/mixer/tts"
    assert tts["data-muted"] == "true"
    assert tts["data-soloed"] == "true"
    # 0.5 is −6.0 dB: 70 % of the fader's travel.
    fader: Final = re.search(r'<input[^>]*id="strip-tts-fader"[^>]*>', response.text)
    assert fader is not None
    assert 'value="70.0"' in fader.group()
    assert 'aria-valuetext="−6.0 dB"' in fader.group()
    gain: Final = re.search(r'<input[^>]*id="strip-tts-gain"[^>]*>', response.text)
    assert gain is not None
    assert 'aria-valuetext="+6.0 dB"' in gain.group()
    # The master has no input gain and no solo.
    assert "Master input gain" not in response.text
    assert 'aria-label="Solo Master"' not in response.text
    assert 'aria-label="Solo TTS"' in response.text
    assert 'popovertarget="strip-tts-limiter"' in response.text
    # Each strip shows its channel's icon on the nameplate.
    icons: Final = re.findall(r'strip-icon"[^>]*><use href="/static/icons\.svg#([\w-]+)"', response.text)
    assert icons == ["pads", "entrance", "speaking-head", "layers", "sliders"]


def test_every_mixer_channel_has_an_icon_in_the_sprite() -> None:
    sprite: Final = (Path(__file__).parents[2] / "static" / "icons.svg").read_text()
    for channel in MixerChannel:
        assert f'<symbol id="{channel_icon(channel)}"' in sprite


def test_the_desk_shows_every_channel_with_the_master_last() -> None:
    # Regression: the page listed its strips by hand, and the Overlay channel (#347) was missing.
    channels: Final = desk_channels()
    assert set(channels) == set(MixerChannel)
    assert len(channels) == len(MixerChannel)
    assert channels[-1] is MixerChannel.MASTER
