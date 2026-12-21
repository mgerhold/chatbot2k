"""Tests for the audio mixer (#318): saving the channels, the routes of the mixer card and the overlay events."""

import asyncio
import json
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
from sqlmodel import SQLModel

from chatbot2k.channel_connection import ChannelConnectionManager
from chatbot2k.database.engine import Database
from chatbot2k.database.tables import LimiterSetting
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.entrance_sounds import EntranceSoundHandler
from chatbot2k.mixer import LimiterSettings
from chatbot2k.mixer import MixerChannel
from chatbot2k.mixer import MixerChannelState
from chatbot2k.mixer import MixerEvent
from chatbot2k.mixer import MixerState
from chatbot2k.mixer import MixerTestEvent
from chatbot2k.mixer import SoundKind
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


def test_channels_that_were_never_changed_are_at_full_volume(app_state: _AppState) -> None:
    state: Final = load_mixer_state(app_state.database)

    assert state.master == MixerChannelState(volume=1.0, is_muted=False)
    assert set(state.kinds) == set(SoundKind)
    assert all(channel == MixerChannelState(volume=1.0, is_muted=False) for channel in state.kinds.values())


def test_a_saved_channel_is_loaded_again(app_state: _AppState) -> None:
    app_state.database.store_mixer_channel_setting(channel="tts", volume=0.4, is_muted=True)
    app_state.database.store_mixer_channel_setting(channel="tts", volume=0.3, is_muted=True)

    state: Final = load_mixer_state(app_state.database)

    assert state.kinds[SoundKind.TTS] == MixerChannelState(volume=0.3, is_muted=True)
    assert state.kinds[SoundKind.SOUNDBOARD] == MixerChannelState()
    assert state.master == MixerChannelState()


def test_the_database_refuses_volumes_out_of_range(app_state: _AppState) -> None:
    with pytest.raises(ValueError, match="between 0.0 and 1.0"):
        app_state.database.store_mixer_channel_setting(channel="tts", volume=1.5, is_muted=False)


def test_changing_the_volume_keeps_the_mute_switch_and_tells_the_overlays(app_state: _AppState) -> None:
    queue: Final = app_state.connect_overlay()

    async def _change() -> None:
        await update_mixer_channel(app_state, MixerChannel.MASTER, is_muted=True)  # type: ignore[arg-type]
        await update_mixer_channel(app_state, MixerChannel.MASTER, volume=0.5)  # type: ignore[arg-type]

    asyncio.run(_change())

    state: Final = load_mixer_state(app_state.database)
    assert state.master == MixerChannelState(volume=0.5, is_muted=True)
    events: Final = _drain(queue)
    assert len(events) == 2
    assert events[-1] == MixerEvent(mixer=state)


# --- Overlay events -------------------------------------------------------------------------------------------------


def test_the_mixer_event_is_what_the_overlay_reads() -> None:
    state: Final = MixerState(
        master=MixerChannelState(volume=0.8),
        kinds={
            SoundKind.SOUNDBOARD: MixerChannelState(),
            SoundKind.ENTRANCE_SOUND: MixerChannelState(),
            SoundKind.TTS: MixerChannelState(volume=0.25, is_muted=True),
        },
    )
    data: Final = json.loads(MixerEvent(mixer=state).model_dump_json())

    assert data == {
        "mixer": {
            "master": {"volume": 0.8, "is_muted": False},
            "kinds": {
                "soundboard": {"volume": 1.0, "is_muted": False},
                "entrance_sound": {"volume": 1.0, "is_muted": False},
                "tts": {"volume": 0.25, "is_muted": True},
            },
            "limiters": {
                channel: {
                    "is_enabled": False,
                    "ceiling_db": -1.0,
                    "input_gain_db": 0.0,
                    "release_ms": 100.0,
                    "lookahead_ms": 5.0,
                }
                for channel in ("master", "soundboard", "entrance_sound", "tts")
            },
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

    response: Final = _make_client(app_state).get("/overlay/events")

    assert response.status_code == 200
    assert response.text == sse_encode(OverlayVersionEvent(overlay_version=overlay_version())) + sse_encode(
        MixerEvent(mixer=load_mixer_state(app_state.database))
    )
    assert app_state.overlay_event_queues == {}


# --- Routes of the mixer card ---------------------------------------------------------------------------------------


def test_setting_a_volume_saves_it_and_tells_the_overlays(app_state: _AppState) -> None:
    queue: Final = app_state.connect_overlay()

    response: Final = _make_client(app_state).post("/admin/mixer/tts/volume", json={"volume": 0.35})

    assert response.status_code == 200
    state: Final = load_mixer_state(app_state.database)
    assert state.kinds[SoundKind.TTS] == MixerChannelState(volume=0.35)
    assert _drain(queue) == [MixerEvent(mixer=state)]


def test_muting_a_channel_saves_it_and_tells_the_overlays(app_state: _AppState) -> None:
    queue: Final = app_state.connect_overlay()
    client: Final = _make_client(app_state)

    assert client.post("/admin/mixer/master/volume", json={"volume": 0.7}).status_code == 200
    assert client.post("/admin/mixer/master/muted", json={"is_muted": True}).status_code == 200

    state: Final = load_mixer_state(app_state.database)
    assert state.master == MixerChannelState(volume=0.7, is_muted=True)
    assert _drain(queue)[-1] == MixerEvent(mixer=state)


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/admin/mixer/tts/volume", {"volume": 1.01}),
        ("/admin/mixer/tts/volume", {"volume": -0.1}),
        ("/admin/mixer/alerts/volume", {"volume": 0.5}),
        ("/admin/mixer/tts/muted", {"is_muted": "maybe"}),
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


def test_the_test_button_says_when_no_overlay_is_connected(app_state: _AppState) -> None:
    response: Final = _make_client(app_state).post("/admin/mixer/soundboard/test", headers=_HTMX)

    assert response.status_code == 200
    toast: Final = json.loads(response.headers["HX-Trigger"])["toast"]
    assert toast["title"] == "No overlay connected"


def test_the_overview_shows_the_mixer(app_state: _AppState) -> None:
    app_state.database.store_mixer_channel_setting(channel="tts", volume=0.45, is_muted=True)

    response: Final = _make_client(app_state).get("/admin/")

    assert response.status_code == 200
    channels: Final = find_all_by_test_id(response.text, "mixer-channel")
    assert [channel["data-channel"] for channel in channels] == ["soundboard", "entrance_sound", "tts", "master"]
    assert 'id="volume-mixer-tts"' in response.text
    # 0.45 is −6.9 dB, shown at the nearest half dB.
    assert 'value="-7.0"' in response.text
    assert "−7.0 dB" in response.text
    assert 'data-save-url="/admin/mixer/tts/volume"' in response.text
    assert 'hx-post="/admin/mixer/master/test"' in response.text
    assert 'id="mixer-mute-tts" name="is_muted" checked' in response.text


# --- Limiters (#386) ------------------------------------------------------------------------------------------------


def test_limiters_are_off_until_changed(app_state: _AppState) -> None:
    assert load_mixer_state(app_state.database).limiters == {channel: LimiterSettings() for channel in MixerChannel}


def test_changing_a_limiter_saves_it_and_tells_the_overlays(app_state: _AppState) -> None:
    queue: Final = app_state.connect_overlay()
    client: Final = _make_client(app_state)

    response: Final = client.post("/admin/mixer/tts/limiter", json={"is_enabled": True, "ceiling_db": -6.0})
    assert response.status_code == 200
    # Only the changed settings change.
    client.post("/admin/mixer/tts/limiter", json={"release_ms": 250.0})

    expected: Final = LimiterSettings(is_enabled=True, ceiling_db=-6.0, release_ms=250.0)
    state: Final = load_mixer_state(app_state.database)
    assert state.limiters[MixerChannel.TTS] == expected
    assert state.limiters[MixerChannel.MASTER] == LimiterSettings()
    events: Final = _drain(queue)
    assert len(events) == 2
    assert isinstance(events[-1], MixerEvent)
    assert events[-1].mixer.limiters[MixerChannel.TTS] == expected


@pytest.mark.parametrize(
    "body",
    [
        {"ceiling_db": 0.5},
        {"ceiling_db": -31.0},
        {"input_gain_db": -1.0},
        {"input_gain_db": 12.5},
        {"release_ms": 5.0},
        {"release_ms": 1001.0},
        {"lookahead_ms": 0.5},
        {"lookahead_ms": 11.0},
        {"knee_db": 3.0},
        {"is_enabled": "maybe"},
    ],
)
def test_invalid_limiter_settings_are_refused(app_state: _AppState, body: dict[str, object]) -> None:
    queue: Final = app_state.connect_overlay()

    response: Final = _make_client(app_state).post("/admin/mixer/tts/limiter", json=body)

    assert response.status_code == 422
    assert load_mixer_state(app_state.database).limiters[MixerChannel.TTS] == LimiterSettings()
    assert _drain(queue) == []


def test_the_overview_shows_a_limiter_per_channel(app_state: _AppState) -> None:
    app_state.database.store_limiter_setting(
        LimiterSetting(
            channel="master", is_enabled=True, ceiling_db=-3.0, input_gain_db=2.0, release_ms=200.0, lookahead_ms=4.0
        )
    )

    response: Final = _make_client(app_state).get("/admin/")

    limiters: Final = find_all_by_test_id(response.text, "limiter")
    assert [limiter["data-limiter-channel"] for limiter in limiters] == [
        "soundboard",
        "entrance_sound",
        "tts",
        "master",
    ]
    assert 'data-url="/admin/mixer/master/limiter"' in response.text
    assert 'id="limiter-master-enabled" name="is_enabled" checked' in response.text
    assert 'id="limiter-tts-enabled" name="is_enabled" checked' not in response.text
    assert "−3.0 dBFS" in response.text
    assert "200 ms" in response.text
