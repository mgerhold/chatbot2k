"""Tests for the audio mixer (#318, #392, #435): the strips (layers, groups, master), saving them, the routing of the
kinds of sound, the mixer page and the overlay events."""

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
from chatbot2k.database.tables import MixerEffectChain
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.entrance_sounds import EntranceSoundHandler
from chatbot2k.mixer import MASTER_ICON
from chatbot2k.mixer import MAX_EFFECTS
from chatbot2k.mixer import MAX_GROUPS
from chatbot2k.mixer import MAX_SENDS
from chatbot2k.mixer import MAX_VOLUME
from chatbot2k.mixer import OUTPUT_NONE
from chatbot2k.mixer import STRIP_ICONS
from chatbot2k.mixer import BitcrusherSettings
from chatbot2k.mixer import CompressorSettings
from chatbot2k.mixer import EchoSettings
from chatbot2k.mixer import EffectType
from chatbot2k.mixer import EqSettings
from chatbot2k.mixer import GroupStrip
from chatbot2k.mixer import LayerStrip
from chatbot2k.mixer import LimiterSettings
from chatbot2k.mixer import MixerChannelState
from chatbot2k.mixer import MixerEvent
from chatbot2k.mixer import MixerState
from chatbot2k.mixer import MixerTestEvent
from chatbot2k.mixer import ReverbSettings
from chatbot2k.mixer import RobotSettings
from chatbot2k.mixer import SendSettings
from chatbot2k.mixer import SendTap
from chatbot2k.mixer import SoundKind
from chatbot2k.mixer import effects_to_json
from chatbot2k.mixer import kind_icon
from chatbot2k.mixer import load_mixer_state
from chatbot2k.mixer import parse_strip_key
from chatbot2k.mixer import update_master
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
from chatbot2k.stage.layers import StageLayersEvent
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


# --- Model ----------------------------------------------------------------------------------------------------------


def _layer(layer_id: int, **strip: object) -> LayerStrip:
    return LayerStrip(id=layer_id, name=f"L{layer_id}", strip=MixerChannelState.model_validate(strip))


def _group(group_id: int, **strip: object) -> GroupStrip:
    return GroupStrip(id=group_id, name=f"G{group_id}", strip=MixerChannelState.model_validate(strip))


def test_a_fresh_install_has_only_the_master(app_state: _AppState) -> None:
    state: Final = load_mixer_state(app_state.database)

    assert state.master == MixerChannelState()
    assert state.master.effects == (LimiterSettings(id=1, is_bypassed=True),)
    assert (state.layers, state.groups, state.sound_routes) == ((), (), {})


def test_every_layer_has_a_strip_with_its_volume_and_mute(app_state: _AppState) -> None:
    layer: Final = app_state.database.add_stage_layer("Alerts")
    assert layer.id is not None
    app_state.database.update_stage_layer(layer.id, volume=0.5, is_muted=True, input_gain_db=-3.0, icon="bell")

    state: Final = load_mixer_state(app_state.database)

    assert state.layers == (
        LayerStrip(
            id=layer.id,
            name="Alerts",
            icon="bell",
            strip=MixerChannelState(input_gain_db=-3.0, volume=0.5, is_muted=True),
        ),
    )


def test_the_strip_keys() -> None:
    assert parse_strip_key("master") == ("master", None)
    assert parse_strip_key("layer-12") == ("layer", 12)
    assert parse_strip_key("group-3") == ("group", 3)
    for invalid in ("tts", "layer-0", "layer-", "group-x", "Master", "layer-1-2"):
        with pytest.raises(ValueError, match="Not a mixer strip"):
            parse_strip_key(invalid)


def test_the_fader_goes_up_to_6_db() -> None:
    assert MixerChannelState(volume=MAX_VOLUME).volume == pytest.approx(10 ** (6 / 20))  # pyright: ignore[reportUnknownMemberType]
    with pytest.raises(ValidationError):
        MixerChannelState(volume=MAX_VOLUME + 0.01)


def test_a_chain_can_have_any_effects_but_each_id_once() -> None:
    assert MixerChannelState(effects=()).effects == ()
    chain: Final = MixerChannelState(effects=(EchoSettings(id=3), EchoSettings(id=1), LimiterSettings(id=2)))
    assert [effect.type for effect in chain.effects] == [EffectType.ECHO, EffectType.ECHO, EffectType.LIMITER]
    assert chain.effect(1) == EchoSettings(id=1)
    assert chain.effect(4) is None
    with pytest.raises(ValidationError, match="different IDs"):
        MixerChannelState(effects=(EchoSettings(id=1), LimiterSettings(id=1)))
    with pytest.raises(ValidationError):
        MixerChannelState(effects=tuple(EchoSettings(id=i) for i in range(1, MAX_EFFECTS + 2)))


def test_every_effect_is_bypassed_by_default() -> None:
    for effect_type in EffectType:
        effect = MixerChannelState.model_validate({"effects": [{"type": effect_type, "id": 1}]}).effects[0]
        assert effect.is_bypassed, effect_type


def test_a_hidden_layer_is_silent_unless_it_plays_while_hidden() -> None:
    hidden: Final = _layer(1).model_copy(update={"is_visible": False})
    state: Final = MixerState(layers=(hidden,))

    assert state.is_silenced("layer-1")
    assert hidden.is_muted_while_hidden
    playing: Final = hidden.model_copy(update={"plays_while_hidden": True})
    assert not MixerState(layers=(playing,)).is_silenced("layer-1")
    assert not playing.is_muted_while_hidden


def test_solo_in_place_with_groups() -> None:
    """A soloed layer is heard (and its group, so it can be heard through it); the layers of a soloed group are heard;
    everything else, and sounds without a layer, are silent. The master never is."""
    state: Final = MixerState(
        layers=(
            _layer(1, is_soloed=True).model_copy(update={"group_id": 1}),
            _layer(2).model_copy(update={"group_id": 1}),
            _layer(3).model_copy(update={"group_id": 2}),
            _layer(4),
        ),
        groups=(_group(1), _group(2, is_soloed=True), _group(3)),
        sound_routes={SoundKind.TTS: 4},
    )

    assert state.is_any_soloed
    heard: Final = {"master", *(f"layer-{i}" for i in range(1, 5)), "group-1", "group-2", "group-3"}
    assert {key for key in heard if not state.is_silenced(key)} == {
        "master",
        "layer-1",
        "group-1",
        "layer-3",
        "group-2",
    }
    assert state.is_kind_silenced(SoundKind.TTS)
    # Without a route: silent while something is soloed.
    assert state.is_kind_silenced(SoundKind.SOUNDBOARD)
    assert not MixerState().is_kind_silenced(SoundKind.SOUNDBOARD)


def test_mute_wins_and_a_muted_group_silences_its_layers() -> None:
    state: Final = MixerState(
        layers=(_layer(1, is_soloed=True, is_muted=True), _layer(2).model_copy(update={"group_id": 1})),
        groups=(_group(1, is_muted=True),),
    )

    assert state.is_silenced("layer-1")
    assert state.is_silenced("layer-2")
    assert state.is_silenced("group-1")


def test_a_muted_master_silences_everything() -> None:
    state: Final = MixerState(master=MixerChannelState(is_muted=True), layers=(_layer(1),), groups=(_group(1),))

    assert all(state.is_silenced(key) for key in ("master", "layer-1", "group-1"))
    assert state.is_kind_silenced(SoundKind.TTS)


@pytest.mark.parametrize("changes", [{"input_gain_db": 3.0}, {"is_soloed": True}])
def test_the_master_has_no_input_gain_and_no_solo(app_state: _AppState, changes: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="no input gain and no solo"):
        asyncio.run(update_master(app_state, changes))  # type: ignore[arg-type]


# --- Overlay events -------------------------------------------------------------------------------------------------


def test_the_mixer_event_is_what_the_overlay_reads() -> None:
    state: Final = MixerState(
        master=MixerChannelState(volume=0.8),
        layers=(
            LayerStrip(
                id=3,
                name="Alerts",
                icon="bell",
                group_id=1,
                is_visible=False,
                plays_while_hidden=True,
                strip=MixerChannelState(input_gain_db=-6.0, volume=0.25, is_soloed=True),
            ),
        ),
        groups=(GroupStrip(id=1, name="Effects", strip=MixerChannelState(is_muted=True)),),
        sound_routes={SoundKind.TTS: 3},
    )
    data: Final = json.loads(MixerEvent(mixer=state).model_dump_json())

    limiter: Final = {
        "id": 1,
        "type": "limiter",
        "is_bypassed": True,
        "ceiling_db": -1.0,
        "output_gain_db": 0.0,
        "release_ms": 100.0,
        "lookahead_ms": 5.0,
    }

    def strip(**changes: object) -> dict[str, object]:
        return {
            "input_gain_db": 0.0,
            "volume": 1.0,
            "is_muted": False,
            "is_soloed": False,
            "effects": [limiter],
            **changes,
        }

    assert data == {
        "mixer": {
            "master": strip(volume=0.8),
            "layers": [
                {
                    "id": 3,
                    "name": "Alerts",
                    "icon": "bell",
                    "position": 0,
                    "group_id": 1,
                    "is_visible": False,
                    "plays_while_hidden": True,
                    "strip": strip(input_gain_db=-6.0, volume=0.25, is_soloed=True),
                    "sends": [],
                }
            ],
            "groups": [
                {
                    "id": 1,
                    "name": "Effects",
                    "icon": "queue",
                    "position": 0,
                    "strip": strip(is_muted=True),
                    "output": "master",
                }
            ],
            "sound_routes": {"tts": 3},
        }
    }
    assert json.loads(MixerTestEvent(mixer_test="layer-3").model_dump_json()) == {"mixer_test": "layer-3"}


def test_soundboard_clips_and_entrance_sounds_say_their_kind() -> None:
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
    app_state.database.store_mixer_channel_setting(channel="master", volume=0.6, is_muted=False)
    # The stream ends after the first event (as when the bot shuts down), so the test can read it completely.
    app_state.is_shutting_down.set()

    response: Final = _make_client(app_state).get(f"/overlay/events?key={get_overlay_key(app_state.database)}")

    assert response.status_code == 200
    # Between them the ID of the connection; after them the layers (see `test_overlay_key`).
    events: Final = [event + "\r\n\r\n" for event in response.text.split("\r\n\r\n")[:-1]]
    assert events[0] == sse_encode(OverlayVersionEvent(overlay_version=overlay_version()))
    assert events[2] == sse_encode(MixerEvent(mixer=load_mixer_state(app_state.database)))
    assert app_state.overlay_event_queues == {}


# --- Routes of the mixer page ---------------------------------------------------------------------------------------


def _add_layer(app_state: _AppState, name: str) -> int:
    layer: Final = app_state.database.add_stage_layer(name)
    assert layer.id is not None
    return layer.id


def test_changing_the_master_saves_it_and_tells_the_overlays(app_state: _AppState) -> None:
    queue: Final = app_state.connect_overlay()
    client: Final = _make_client(app_state)

    assert client.post("/admin/mixer/master", json={"volume": 0.7}).status_code == 200
    assert client.post("/admin/mixer/master", json={"is_muted": True}).status_code == 200

    state: Final = load_mixer_state(app_state.database)
    assert state.master == MixerChannelState(volume=0.7, is_muted=True)
    assert _drain(queue)[-1] == MixerEvent(mixer=state)


def test_a_layers_strip_is_the_layer(app_state: _AppState) -> None:
    """The fader and mute of a layer's strip are the layer's volume and mute on the Stage page (#435)."""
    layer_id: Final = _add_layer(app_state, "Alerts")
    queue: Final = app_state.connect_overlay()
    client: Final = _make_client(app_state)

    assert client.post(
        f"/admin/mixer/layer-{layer_id}", json={"input_gain_db": -4.5, "is_soloed": True, "volume": 1.5}
    ).is_success
    assert client.post(f"/admin/mixer/layer-{layer_id}", json={"is_muted": True}).is_success

    stage_layer: Final = app_state.database.get_stage_layer(layer_id)
    assert stage_layer is not None
    assert (stage_layer.volume, stage_layer.is_muted, stage_layer.input_gain_db, stage_layer.is_soloed) == (
        1.5,
        True,
        -4.5,
        True,
    )
    events: Final = _drain(queue)
    # The renderer's layers and the mixer, for each change.
    assert [type(event) for event in events] == [StageLayersEvent, MixerEvent] * 2
    assert events[-1] == MixerEvent(mixer=load_mixer_state(app_state.database))


def test_unmuting_a_hidden_layers_strip_plays_it_while_hidden(app_state: _AppState) -> None:
    layer_id: Final = _add_layer(app_state, "Music")
    app_state.database.update_stage_layer(layer_id, is_visible=False)
    client: Final = _make_client(app_state)

    page: Final = client.get("/admin/mixer").text
    strip: Final = find_all_by_test_id(page, "mixer-strip")[0]
    assert (strip["data-muted"], strip["data-muted-while-hidden"], strip["data-hidden"]) == ("true", "true", "true")

    assert client.post(f"/admin/mixer/layer-{layer_id}", json={"is_muted": False}).is_success

    layer: Final = load_mixer_state(app_state.database).layer(layer_id)
    assert layer is not None
    assert layer.plays_while_hidden
    assert not load_mixer_state(app_state.database).is_silenced(f"layer-{layer_id}")


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/admin/mixer/layer-1", {"volume": 2.0}),
        ("/admin/mixer/layer-1", {"volume": -0.1}),
        ("/admin/mixer/layer-1", {"is_muted": "maybe"}),
        ("/admin/mixer/layer-1", {"input_gain_db": 24.5}),
        ("/admin/mixer/layer-1", {"input_gain_db": -24.5}),
        ("/admin/mixer/layer-1", {"pan": 0.5}),
        ("/admin/mixer/master", {"is_soloed": True}),
        ("/admin/mixer/master", {"input_gain_db": 1.0}),
    ],
)
def test_invalid_changes_are_refused(app_state: _AppState, path: str, body: dict[str, object]) -> None:
    assert _add_layer(app_state, "Alerts") == 1
    before: Final = load_mixer_state(app_state.database)
    queue: Final = app_state.connect_overlay()

    response: Final = _make_client(app_state).post(path, json=body)

    assert response.status_code == 422
    assert load_mixer_state(app_state.database) == before
    assert queue.empty()


@pytest.mark.parametrize("path", ["/admin/mixer/tts", "/admin/mixer/layer-7", "/admin/mixer/group-1"])
def test_strips_that_dont_exist_are_not_found(app_state: _AppState, path: str) -> None:
    assert _make_client(app_state).post(path, json={"volume": 0.5}).status_code == 404


def test_groups_can_be_added_renamed_fed_and_deleted(app_state: _AppState) -> None:
    layer_id: Final = _add_layer(app_state, "Alerts")
    client: Final = _make_client(app_state)
    queue: Final = app_state.connect_overlay()

    response = client.post("/admin/mixer/groups", data={"name": " Effects "}, headers=_HTMX)
    # The page again, for htmx to take the desk from (#456): no reload.
    assert response.status_code == 200
    assert "HX-Refresh" not in response.headers
    assert 'id="mixer-desk-area"' in response.text
    assert _toast(response.headers)["message"] == "Added the group Effects."
    assert "closeDialogs" in response.headers["HX-Trigger"]
    group = load_mixer_state(app_state.database).groups[0]
    assert (group.name, group.icon) == ("Effects", "queue")
    assert client.post("/admin/mixer/groups", data={"name": "effects"}, headers=_HTMX).status_code == 422

    assert client.post(f"/admin/mixer/groups/{group.id}/rename", data={"name": "FX"}, headers=_HTMX).is_success
    assert client.post(f"/admin/mixer/group-{group.id}", json={"volume": 0.5, "is_soloed": True}).is_success
    assert client.post(
        f"/admin/mixer/layer-{layer_id}/output", data={"group_id": str(group.id)}, headers=_HTMX
    ).is_success
    state = load_mixer_state(app_state.database)
    assert state.groups[0].name == "FX"
    assert state.groups[0].strip == MixerChannelState(volume=0.5, is_soloed=True)
    assert state.layers[0].group_id == group.id
    assert isinstance(_drain(queue)[-1], MixerEvent)

    # Only a layer feeds a group.
    assert client.post("/admin/mixer/master/output", data={"group_id": str(group.id)}, headers=_HTMX).status_code == 422

    assert client.post(f"/admin/mixer/groups/{group.id}/delete", headers=_HTMX).is_success
    state = load_mixer_state(app_state.database)
    assert state.groups == ()
    assert state.layers[0].group_id is None


def test_a_new_group_can_be_fed_by_chosen_layers_right_away(app_state: _AppState) -> None:
    alerts: Final = _add_layer(app_state, "Alerts")
    voices: Final = _add_layer(app_state, "Voices")
    music: Final = _add_layer(app_state, "Music")
    other: Final = app_state.database.add_mixer_group("Other", icon="queue")
    app_state.database.update_stage_layer(music, group_id=other.id)
    client: Final = _make_client(app_state)
    queue: Final = app_state.connect_overlay()

    response: Final = client.post(
        "/admin/mixer/groups",
        data={"name": "Talk", "layer_ids": [str(alerts), str(music)]},
        headers=_HTMX,
    )

    assert response.status_code == 200
    state: Final = load_mixer_state(app_state.database)
    talk: Final = state.groups[1]
    assert talk.name == "Talk"
    assert {layer.id: layer.group_id for layer in state.layers} == {alerts: talk.id, voices: None, music: talk.id}
    # One update for the overlay.
    events: Final = _drain(queue)
    assert len(events) == 1
    assert isinstance(events[0], MixerEvent)
    assert events[0].mixer == state


@pytest.mark.parametrize("layer_ids", [["99"], ["one"]])
def test_a_new_group_with_unknown_layers_is_refused(app_state: _AppState, layer_ids: list[str]) -> None:
    _add_layer(app_state, "Alerts")
    client: Final = _make_client(app_state)

    response: Final = client.post("/admin/mixer/groups", data={"name": "Talk", "layer_ids": layer_ids}, headers=_HTMX)

    assert response.status_code == 422
    assert response.headers["HX-Reswap"] == "none"
    assert load_mixer_state(app_state.database).groups == ()


def test_groups_are_added_and_deleted_on_the_desk(app_state: _AppState) -> None:
    alerts: Final = _add_layer(app_state, "Alerts")
    group: Final = app_state.database.add_mixer_group("Effects", icon="queue")
    app_state.database.update_stage_layer(alerts, group_id=group.id)

    response: Final = _make_client(app_state).get("/admin/mixer")

    # The plus between the last strip and the master, and its dialog with the layers to route (and where they go now).
    assert len(find_all_by_test_id(response.text, "mixer-add-group")) == 1
    assert response.text.index('data-testid="mixer-add-group"') < response.text.index('class="desk-master"')
    assert response.text.index(f'data-strip-channel="group-{group.id}"') < response.text.index(
        'data-testid="mixer-add-group"'
    )
    choices: Final = find_all_by_test_id(response.text, "mixer-add-group-layer")
    assert [choice["value"] for choice in choices] == [str(alerts)]
    assert "(now feeds Effects)" in response.text
    # The pen on the group's strip opens its dialog (#463): rename it there, or delete it after another prompt.
    edits: Final = find_all_by_test_id(response.text, "strip-edit")
    assert [edit["data-dialog-open"] for edit in edits] == [f"edit-group-{group.id}"]
    assert f'id="edit-group-{group.id}"' in response.text
    assert f'hx-post="/admin/mixer/groups/{group.id}/rename"' in response.text
    deletes: Final = find_all_by_test_id(response.text, "mixer-group-delete")
    assert [delete["data-dialog-open"] for delete in deletes] == [f"delete-group-{group.id}"]
    assert f'id="delete-group-{group.id}"' in response.text
    # No groups card below the desk any more.
    assert 'id="mixer-groups"' not in response.text


def test_the_plus_is_disabled_at_the_most_groups(app_state: _AppState) -> None:
    for number in range(MAX_GROUPS):
        app_state.database.add_mixer_group(f"Group {number}", icon="queue")

    response: Final = _make_client(app_state).get("/admin/mixer")

    plus: Final = find_all_by_test_id(response.text, "mixer-add-group")
    assert len(plus) == 1
    assert "disabled" in plus[0]


def test_a_group_change_without_htmx_goes_back_to_the_page(app_state: _AppState) -> None:
    response: Final = _make_client(app_state).post("/admin/mixer/groups", data={"name": "Talk"}, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].endswith("/admin/mixer")


def test_the_routing_table_sends_a_kind_to_a_layer_or_the_master(app_state: _AppState) -> None:
    layer_id: Final = _add_layer(app_state, "Voices")
    client: Final = _make_client(app_state)
    queue: Final = app_state.connect_overlay()

    response: Final = client.post("/admin/mixer/routes/tts", data={"layer_id": str(layer_id)}, headers=_HTMX)

    assert response.is_success
    assert "the layer Voices" in _toast(response.headers)["message"]
    assert load_mixer_state(app_state.database).sound_routes == {SoundKind.TTS: layer_id}
    assert isinstance(_drain(queue)[-1], MixerEvent)
    assert client.post("/admin/mixer/routes/tts", data={"layer_id": ""}, headers=_HTMX).is_success
    assert load_mixer_state(app_state.database).sound_routes == {}
    assert client.post("/admin/mixer/routes/tts", data={"layer_id": "99"}, headers=_HTMX).status_code == 422


def test_icons_can_be_chosen_from_the_set(app_state: _AppState) -> None:
    layer_id: Final = _add_layer(app_state, "Voices")
    client: Final = _make_client(app_state)

    assert client.post(f"/admin/mixer/layer-{layer_id}/icon", data={"icon": "mic"}, headers=_HTMX).status_code == 204
    assert client.post(f"/admin/mixer/layer-{layer_id}/icon", data={"icon": "rocket"}, headers=_HTMX).status_code == 422
    assert client.post("/admin/mixer/master/icon", data={"icon": "mic"}, headers=_HTMX).status_code == 422

    assert load_mixer_state(app_state.database).layers[0].icon == "mic"


def test_deleting_a_layer_deletes_its_effects(app_state: _AppState) -> None:
    layer_id: Final = _add_layer(app_state, "Voices")
    client: Final = _make_client(app_state)
    client.post(f"/admin/mixer/layer-{layer_id}/effects/1", json={"is_bypassed": False})
    assert len(app_state.database.get_mixer_effect_chains()) == 1

    client.post(f"/admin/stage/layers/{layer_id}/delete", headers=_HTMX)

    assert app_state.database.get_mixer_effect_chains() == []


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


def _layer_for(app_state: _AppState, kind: SoundKind) -> int:
    layer_id: Final = _add_layer(app_state, kind.value)
    app_state.database.set_stage_sound_route(kind.value, layer_id)
    return layer_id


def test_a_layers_test_button_plays_a_random_clip_of_its_soundboard(app_state: _AppState) -> None:
    _add_clip(app_state, "boing")
    layer_id: Final = _layer_for(app_state, SoundKind.SOUNDBOARD)
    queue: Final = app_state.connect_overlay()

    response: Final = _make_client(app_state).post(f"/admin/mixer/layer-{layer_id}/test", headers=_HTMX)

    assert response.status_code == 200
    assert _drain(queue) == [SoundboardEvent(clip_url="/static/soundboard/boing.mp3", volume=1.0)]
    toast: Final = _toast(response.headers)
    assert toast["kind"] == "info"
    assert "!boing" in toast["message"]


def test_a_layers_test_button_plays_an_entrance_sound(app_state: _AppState) -> None:
    app_state.database.add_entrance_sound(twitch_user_id="42", filename="hello.mp3")
    layer_id: Final = _layer_for(app_state, SoundKind.ENTRANCE_SOUND)
    queue: Final = app_state.connect_overlay()

    response: Final = _make_client(app_state).post(f"/admin/mixer/layer-{layer_id}/test", headers=_HTMX)

    assert _drain(queue) == [
        SoundboardEvent(clip_url="/static/soundboard/hello.mp3", volume=1.0, sound_kind=SoundKind.ENTRANCE_SOUND)
    ]
    assert "entrance sound" in _toast(response.headers)["message"]


def test_a_layers_test_button_reads_out_a_test_sentence(app_state: _AppState) -> None:
    layer_id: Final = _layer_for(app_state, SoundKind.TTS)
    queue: Final = app_state.connect_overlay()

    response: Final = _make_client(app_state).post(f"/admin/mixer/layer-{layer_id}/test", headers=_HTMX)

    events: Final = _drain(queue)
    assert len(events) >= 1
    assert all(isinstance(event, TtsEvent) for event in events)
    (text, language), *_ = app_state.tts_engine.synthesized
    assert (text, language) in TTS_TEST_SENTENCES
    assert text in _toast(response.headers)["message"]
    # It doesn't go through the TTS queue.
    assert app_state.tts_player.queue_state().recent == []


@pytest.mark.parametrize(
    ("kind", "reason"),
    [
        (SoundKind.SOUNDBOARD, "no soundboard clips"),
        (SoundKind.ENTRANCE_SOUND, "no entrance sounds"),
        (SoundKind.TTS, "couldn't synthesize"),
    ],
)
def test_the_test_button_plays_a_tone_if_there_is_nothing_to_play(
    app_state: _AppState, kind: SoundKind, reason: str
) -> None:
    app_state.tts_engine.fails = True
    layer_id: Final = _layer_for(app_state, kind)
    queue: Final = app_state.connect_overlay()

    response: Final = _make_client(app_state).post(f"/admin/mixer/layer-{layer_id}/test", headers=_HTMX)

    assert _drain(queue) == [MixerTestEvent(mixer_test=f"layer-{layer_id}")]
    toast: Final = _toast(response.headers)
    assert toast["kind"] == "info"
    assert reason in toast["message"]
    assert "test tone" in toast["message"]


@pytest.mark.parametrize("key", ["master", "layer-1", "group-1"])
def test_the_master_groups_and_layers_without_sounds_play_a_tone(app_state: _AppState, key: str) -> None:
    _add_clip(app_state, "boing")
    _add_layer(app_state, "Empty")
    app_state.database.add_mixer_group("Effects", icon="queue")
    queue: Final = app_state.connect_overlay()

    response: Final = _make_client(app_state).post(f"/admin/mixer/{key}/test", headers=_HTMX)

    assert _drain(queue) == [MixerTestEvent(mixer_test=key)]
    assert "test tone" in _toast(response.headers)["message"]


def test_the_test_button_says_when_the_strip_is_muted(app_state: _AppState) -> None:
    app_state.connect_overlay()
    app_state.database.store_mixer_channel_setting(channel="master", volume=1.0, is_muted=True)

    response: Final = _make_client(app_state).post("/admin/mixer/master/test", headers=_HTMX)

    toast: Final = _toast(response.headers)
    assert toast["kind"] == "warning"
    assert "muted" in toast["message"]


def test_the_test_button_says_when_another_strip_is_soloed(app_state: _AppState) -> None:
    app_state.connect_overlay()
    first: Final = _add_layer(app_state, "A")
    _add_layer(app_state, "B")
    app_state.database.update_stage_layer(first, is_soloed=True)

    response: Final = _make_client(app_state).post("/admin/mixer/layer-2/test", headers=_HTMX)

    toast: Final = _toast(response.headers)
    assert toast["kind"] == "warning"
    assert "soloed" in toast["message"]


def test_the_test_button_says_when_no_overlay_is_connected(app_state: _AppState) -> None:
    response: Final = _make_client(app_state).post("/admin/mixer/master/test", headers=_HTMX)

    assert response.status_code == 200
    assert _toast(response.headers)["title"] == "No overlay connected"


@pytest.mark.parametrize(
    ("muted_master", "soloed_layer", "text"),
    [
        (False, False, "Every strip is on."),
        (True, False, "Muted: Master."),
        (False, True, "Soloed: Alerts (the others are silent)."),
    ],
)
def test_the_overview_says_whats_muted_or_soloed_and_links_to_the_mixer(
    app_state: _AppState, muted_master: bool, soloed_layer: bool, text: str
) -> None:
    layer_id: Final = _add_layer(app_state, "Alerts")
    app_state.database.update_stage_layer(layer_id, is_soloed=soloed_layer)
    app_state.database.store_mixer_channel_setting(channel="master", volume=1.0, is_muted=muted_master)

    response: Final = _make_client(app_state).get("/admin/")

    assert response.status_code == 200
    assert len(find_all_by_test_id(response.text, "mixer-summary")) == 1
    assert text in response.text
    assert 'href="/admin/mixer"' in response.text
    # The controls are on the mixer page.
    assert find_all_by_test_id(response.text, "mixer-strip") == []


# --- Effects (#386, #398) -------------------------------------------------------------------------------------------


def test_changing_a_limiter_saves_it_and_tells_the_overlays(app_state: _AppState) -> None:
    layer_id: Final = _add_layer(app_state, "Voices")
    queue: Final = app_state.connect_overlay()
    client: Final = _make_client(app_state)

    response: Final = client.post(
        f"/admin/mixer/layer-{layer_id}/effects/1", json={"is_bypassed": False, "ceiling_db": -6.0}
    )
    assert response.status_code == 200
    # Only the changed settings change.
    client.post(f"/admin/mixer/layer-{layer_id}/effects/1", json={"release_ms": 250.0, "output_gain_db": 3.0})

    expected: Final = LimiterSettings(is_bypassed=False, ceiling_db=-6.0, release_ms=250.0, output_gain_db=3.0)
    state: Final = load_mixer_state(app_state.database)
    assert state.layers[0].strip.effects == (expected,)
    assert state.master.effects == (LimiterSettings(),)
    events: Final = _drain(queue)
    assert len(events) == 2
    assert isinstance(events[-1], MixerEvent)
    assert events[-1].mixer.layers[0].strip.effects == (expected,)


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
        {"id": 2},
        {"type": "echo"},
    ],
)
def test_invalid_limiter_settings_are_refused(app_state: _AppState, body: dict[str, object]) -> None:
    queue: Final = app_state.connect_overlay()

    response: Final = _make_client(app_state).post("/admin/mixer/master/effects/1", json=body)

    assert response.status_code == 422
    assert load_mixer_state(app_state.database).master.effects == (LimiterSettings(),)
    assert _drain(queue) == []


def test_adding_effects_puts_them_before_the_limiter_bypassed(app_state: _AppState) -> None:
    layer_id: Final = _add_layer(app_state, "Voices")
    queue: Final = app_state.connect_overlay()
    client: Final = _make_client(app_state)

    response: Final = client.post(f"/admin/mixer/layer-{layer_id}/effects", data={"type": "reverb"}, headers=_HTMX)
    assert response.status_code == 200
    assert json.loads(response.headers["HX-Trigger-After-Settle"]) == {
        "mixer-effect-added": {"key": f"layer-{layer_id}/2"}
    }
    # The same type again, and another limiter (which goes last).
    client.post(f"/admin/mixer/layer-{layer_id}/effects", data={"type": "reverb"}, headers=_HTMX)
    client.post(f"/admin/mixer/layer-{layer_id}/effects", data={"type": "limiter"}, headers=_HTMX)
    client.post(f"/admin/mixer/layer-{layer_id}/effects", data={"type": "eq"}, headers=_HTMX)

    effects: Final = load_mixer_state(app_state.database).layers[0].strip.effects
    assert [(effect.id, effect.type) for effect in effects] == [
        (2, EffectType.REVERB),
        (3, EffectType.REVERB),
        (5, EffectType.EQ),
        (1, EffectType.LIMITER),
        (4, EffectType.LIMITER),
    ]
    assert all(effect.is_bypassed for effect in effects)
    assert effects[0] == ReverbSettings(id=2)
    events: Final = _drain(queue)
    assert len(events) == 4
    assert isinstance(events[-1], MixerEvent)
    assert events[-1].mixer.layers[0].strip.effects == effects


def test_every_type_of_effect_can_go_on_the_master(app_state: _AppState) -> None:
    client: Final = _make_client(app_state)
    for effect_type in EffectType:
        assert client.post("/admin/mixer/master/effects", data={"type": effect_type.value}).status_code == 303

    types: Final = [effect.type for effect in load_mixer_state(app_state.database).master.effects]
    assert sorted(types) == sorted([*EffectType, EffectType.LIMITER])


def test_a_chain_is_limited(app_state: _AppState) -> None:
    client: Final = _make_client(app_state)
    for _ in range(MAX_EFFECTS - 1):
        client.post("/admin/mixer/master/effects", data={"type": "echo"}, headers=_HTMX)

    response: Final = client.post("/admin/mixer/master/effects", data={"type": "echo"}, headers=_HTMX)

    assert response.status_code == 422
    assert len(load_mixer_state(app_state.database).master.effects) == MAX_EFFECTS


@pytest.mark.parametrize("effect_type", ["", "chorus", "LIMITER"])
def test_unknown_effect_types_are_refused(app_state: _AppState, effect_type: str) -> None:
    response: Final = _make_client(app_state).post(
        "/admin/mixer/master/effects", data={"type": effect_type}, headers=_HTMX
    )

    assert response.status_code == 422
    assert load_mixer_state(app_state.database).master.effects == (LimiterSettings(),)


def test_effects_of_unknown_strips_or_ids_are_not_found(app_state: _AppState) -> None:
    client: Final = _make_client(app_state)

    assert client.post("/admin/mixer/layer-9/effects", data={"type": "echo"}).status_code == 404
    assert client.post("/admin/mixer/master/effects/2", json={"is_bypassed": False}).status_code == 404
    assert client.post("/admin/mixer/layer-9/effects/1", json={"is_bypassed": False}).status_code == 404


def test_changing_an_effect_validates_it_by_its_type(app_state: _AppState) -> None:
    client: Final = _make_client(app_state)
    client.post("/admin/mixer/master/effects", data={"type": "eq"})

    assert (
        client.post("/admin/mixer/master/effects/2", json={"band_2_gain_db": 4.5, "is_high_pass_on": True}).status_code
        == 200
    )
    # A limiter's setting isn't one of the EQ's.
    assert client.post("/admin/mixer/master/effects/2", json={"ceiling_db": -3.0}).status_code == 422
    assert client.post("/admin/mixer/master/effects/2", json={"band_1_gain_db": 19.0}).status_code == 422
    assert client.post("/admin/mixer/master/effects", data={"type": "reverb"}).status_code == 303
    assert client.post("/admin/mixer/master/effects/3", json={"space": "hall", "mix_percent": 40}).status_code == 200
    assert client.post("/admin/mixer/master/effects/3", json={"space": "stadium"}).status_code == 422

    effects: Final = load_mixer_state(app_state.database).master.effects
    assert effects[0] == EqSettings(id=2, band_2_gain_db=4.5, is_high_pass_on=True)
    assert effects[1] == ReverbSettings(id=3, space="hall", mix_percent=40.0)  # pyright: ignore[reportArgumentType]


def test_the_compressor_bitcrusher_and_robot_voice_validate_their_settings(app_state: _AppState) -> None:
    client: Final = _make_client(app_state)
    for effect_type in ("compressor", "bitcrusher", "robot"):
        assert client.post("/admin/mixer/master/effects", data={"type": effect_type}).status_code == 303

    assert (
        client.post(
            "/admin/mixer/master/effects/2",
            json={"is_bypassed": False, "threshold_db": -30.0, "ratio": 8.0, "knee_db": 0.0, "makeup_gain_db": 6.0},
        ).status_code
        == 200
    )
    assert client.post("/admin/mixer/master/effects/2", json={"ratio": 0.5}).status_code == 422
    assert client.post("/admin/mixer/master/effects/2", json={"attack_ms": 0.0}).status_code == 422
    assert client.post("/admin/mixer/master/effects/3", json={"bits": 4, "sample_rate_hz": 4000}).status_code == 200
    assert client.post("/admin/mixer/master/effects/3", json={"bits": 0}).status_code == 422
    assert client.post("/admin/mixer/master/effects/3", json={"bits": 4.5}).status_code == 422
    assert client.post("/admin/mixer/master/effects/4", json={"frequency_hz": 30, "mix_percent": 60}).status_code == 200
    assert client.post("/admin/mixer/master/effects/4", json={"frequency_hz": 5}).status_code == 422

    effects: Final = load_mixer_state(app_state.database).master.effects
    assert effects == (
        CompressorSettings(id=2, is_bypassed=False, threshold_db=-30.0, ratio=8.0, knee_db=0.0, makeup_gain_db=6.0),
        BitcrusherSettings(id=3, bits=4, sample_rate_hz=4000.0),
        RobotSettings(id=4, frequency_hz=30.0, mix_percent=60.0),
        LimiterSettings(id=1),
    )


def test_removing_and_reordering_effects(app_state: _AppState) -> None:
    client: Final = _make_client(app_state)
    for effect_type in ("echo", "pan", "distortion"):
        client.post("/admin/mixer/master/effects", data={"type": effect_type})
    queue: Final = app_state.connect_overlay()

    assert client.post("/admin/mixer/master/effects/order", json={"ids": [1, 4, 2, 3]}).status_code == 200
    assert [effect.id for effect in load_mixer_state(app_state.database).master.effects] == [1, 4, 2, 3]
    # Not every effect, or one twice: the page is out of date.
    assert client.post("/admin/mixer/master/effects/order", json={"ids": [1, 4, 2]}).status_code == 409
    assert client.post("/admin/mixer/master/effects/order", json={"ids": [1, 4, 2, 2]}).status_code == 409

    response: Final = client.post("/admin/mixer/master/effects/1/delete", headers=_HTMX)
    assert response.status_code == 200
    assert "Removed Limiter." in response.headers["HX-Trigger"]
    assert [effect.id for effect in load_mixer_state(app_state.database).master.effects] == [4, 2, 3]
    assert client.post("/admin/mixer/master/effects/1/delete", headers=_HTMX).status_code == 422
    # Every effect removed: the chain stays empty (no limiter comes back).
    for effect_id in (4, 2, 3):
        client.post(f"/admin/mixer/master/effects/{effect_id}/delete")
    assert load_mixer_state(app_state.database).master.effects == ()
    assert len(_drain(queue)) == 5


def test_an_invalid_saved_chain_falls_back_to_the_default(app_state: _AppState) -> None:
    app_state.database.store_mixer_effect_chain(MixerEffectChain(channel="master", effects_json='[{"type": "nope"}]'))

    assert load_mixer_state(app_state.database).master.effects == (LimiterSettings(),)


# --- Mixer page (#392, #435) ----------------------------------------------------------------------------------------


def test_a_fresh_mixer_page_shows_the_master_and_explains_layers(app_state: _AppState) -> None:
    response: Final = _make_client(app_state).get("/admin/mixer")

    assert response.status_code == 200
    strips: Final = find_all_by_test_id(response.text, "mixer-strip")
    assert [strip["data-strip-channel"] for strip in strips] == ["master"]
    assert len(find_all_by_test_id(response.text, "mixer-no-layers")) == 1
    assert 'href="/admin/stage"' in response.text
    # Every kind of sound is in the routing table, going to the master.
    assert len(find_all_by_test_id(response.text, "mixer-route")) == len(SoundKind)


def test_the_mixer_page_shows_the_layers_top_first_then_the_groups_then_the_master(app_state: _AppState) -> None:
    bottom: Final = _add_layer(app_state, "Background")
    top: Final = _add_layer(app_state, "Alerts")
    group: Final = app_state.database.add_mixer_group("Effects", icon="star")
    app_state.database.update_stage_layer(
        top, volume=0.5, is_muted=True, input_gain_db=6.0, is_soloed=True, icon="bell", group_id=group.id
    )
    app_state.database.set_stage_sound_route("tts", top)
    app_state.database.store_mixer_effect_chain(
        MixerEffectChain(
            channel="master",
            effects_json=effects_to_json(
                [
                    EqSettings(id=2),
                    LimiterSettings(
                        id=1, is_bypassed=False, ceiling_db=-3.0, output_gain_db=2.0, release_ms=200.0, lookahead_ms=4.0
                    ),
                ]
            ),
        )
    )

    response: Final = _make_client(app_state).get("/admin/mixer")

    strips: Final = find_all_by_test_id(response.text, "mixer-strip")
    assert [strip["data-strip-channel"] for strip in strips] == [
        f"layer-{top}",
        f"layer-{bottom}",
        f"group-{group.id}",
        "master",
    ]
    alerts: Final = strips[0]
    assert alerts["data-url"] == f"/admin/mixer/layer-{top}"
    assert (alerts["data-muted"], alerts["data-soloed"], alerts["data-group-id"]) == ("true", "true", str(group.id))
    # 0.5 is −6.0 dB: 70 % of the fader's travel.
    fader: Final = re.search(rf'<input[^>]*id="strip-layer-{top}-fader"[^>]*>', response.text)
    assert fader is not None
    assert 'value="70.0"' in fader.group()
    assert 'aria-valuetext="−6.0 dB"' in fader.group()
    gain: Final = re.search(rf'<input[^>]*id="strip-layer-{top}-gain"[^>]*>', response.text)
    assert gain is not None
    assert 'aria-valuetext="+6.0 dB"' in gain.group()
    # The master has no input gain, no solo and no icon picker.
    assert "Master input gain" not in response.text
    assert 'aria-label="Solo Master"' not in response.text
    assert 'aria-label="Solo Alerts"' in response.text
    assert 'aria-label="Solo Effects"' in response.text
    assert len(find_all_by_test_id(response.text, "strip-icon-button")) == 3
    # The icons on the nameplates.
    icons: Final = re.findall(r'strip-icon"[^>]*><use href="/static/icons\.svg#([\w-]+)"', response.text)
    assert icons == ["bell", "layers", "star", MASTER_ICON]
    # What's routed to a layer, and where a layer goes.
    assert [element.get("data-testid") for element in find_all_by_test_id(response.text, "strip-sources")] == [
        "strip-sources"
    ] * 2
    assert ">TTS</span>" in response.text
    assert len(find_all_by_test_id(response.text, "strip-output")) == 2
    # The effects: every strip has its limiter, the master an EQ before it.
    effects: Final = find_all_by_test_id(response.text, "effect")
    assert [(effect["data-effect-key"], effect["data-effect-type"], effect["data-enabled"]) for effect in effects] == [
        (f"layer-{top}/1", "limiter", "false"),
        (f"layer-{bottom}/1", "limiter", "false"),
        (f"group-{group.id}/1", "limiter", "false"),
        ("master/2", "eq", "false"),
        ("master/1", "limiter", "true"),
    ]
    assert effects[-1]["data-url"] == "/admin/mixer/master/effects/1"
    assert "−3.0 dBFS" in response.text
    # Every strip can add any type of effect.
    assert len(find_all_by_test_id(response.text, "effect-add")) == 4
    assert len(find_all_by_test_id(response.text, "effect-menu-item")) == 4 * len(EffectType)
    assert 'hx-post="/admin/mixer/master/test"' in response.text
    assert len(find_all_by_test_id(response.text, "strip-edit")) == 1
    # Each layer's strip links to the layer on the Stage page (#463).
    links: Final = find_all_by_test_id(response.text, "strip-stage-link")
    assert [link["href"] for link in links] == [f"/admin/stage#layer-{top}", f"/admin/stage#layer-{bottom}"]


def test_every_icon_is_in_the_sprite() -> None:
    sprite: Final = (Path(__file__).parents[2] / "static" / "icons.svg").read_text()
    for icon in (*STRIP_ICONS, MASTER_ICON, *(kind_icon(kind) for kind in SoundKind)):
        assert f'<symbol id="{icon}"' in sprite


# --- Sends and side-chains (#398) -----------------------------------------------------------------------------------


def _with_side_chain(app_state: _AppState, channel: str) -> int:
    """Adds a compressor with its side-chain on to a strip; its effect ID."""
    client: Final = _make_client(app_state)
    client.post(f"/admin/mixer/{channel}/effects", data={"type": "compressor"}, headers=_HTMX)
    strip: Final = load_mixer_state(app_state.database).strip(channel)
    assert strip is not None
    effect_id: Final = next(effect.id for effect in strip.effects if effect.type == EffectType.COMPRESSOR)
    response: Final = client.post(
        f"/admin/mixer/{channel}/effects/{effect_id}/side-chain", data={"is_side_chain_on": "on"}, headers=_HTMX
    )
    assert response.status_code == 200
    return effect_id


def test_the_compressor_has_hold_and_a_side_chain_switch() -> None:
    assert CompressorSettings() == CompressorSettings(hold_ms=0.0, is_side_chain_on=False)
    CompressorSettings(hold_ms=2_000.0)
    with pytest.raises(ValidationError):
        CompressorSettings(hold_ms=2_001.0)
    with pytest.raises(ValidationError):
        CompressorSettings(hold_ms=-1.0)


def test_sends_are_validated() -> None:
    assert SendSettings(group_id=1) == SendSettings(id=1, group_id=1, level_db=0.0, is_on=False, tap=SendTap.PRE_FADER)
    for bad in ({"level_db": 6.5}, {"level_db": -61.0}, {"tap": "sideways"}, {"group_id": 0}, {"extra": 1}):
        with pytest.raises(ValidationError):
            SendSettings.model_validate({"group_id": 1, **bad})
    with pytest.raises(ValidationError):
        LayerStrip(id=1, name="A", sends=tuple(SendSettings(id=i, group_id=1) for i in range(1, MAX_SENDS + 2)))
    with pytest.raises(ValidationError, match="different IDs"):
        LayerStrip(id=1, name="A", sends=(SendSettings(id=1, group_id=1), SendSettings(id=1, group_id=2)))


def test_routing_loops_are_found() -> None:
    """A group keying a compressor on a strip whose sound flows into the group loops: the group itself, a layer that
    goes into it, a layer that sends into it, and through another side-chain group too."""
    compressor: Final = CompressorSettings(id=7, is_side_chain_on=True)

    def strip() -> MixerChannelState:
        return MixerChannelState(effects=(compressor,))

    state: Final = MixerState(
        layers=(
            LayerStrip(id=1, name="TTS", strip=strip(), sends=(SendSettings(id=1, group_id=1),)),
            LayerStrip(id=2, name="Music", strip=strip(), group_id=2),
            LayerStrip(id=3, name="Sfx", strip=strip(), sends=(SendSettings(id=1, group_id=3),)),
        ),
        groups=(
            GroupStrip(id=1, name="Duck", strip=strip()),
            GroupStrip(id=2, name="Bus", strip=strip()),
            GroupStrip(id=3, name="Duck 2", strip=strip(), output="layer-1/7"),
        ),
    )

    assert [target.key for target in state.side_chain_targets()] == [
        "layer-3/7",
        "layer-2/7",
        "layer-1/7",
        "group-1/7",
        "group-2/7",
        "group-3/7",
    ]
    assert state.side_chain_targets()[0].label == "Sfx · Compressor"
    # Group 1 is fed by layer 1 (send), and through group 3 (keying layer 1) by layer 3.
    assert not state.can_output_to(1, "group-1/7")
    assert not state.can_output_to(1, "layer-1/7")
    assert not state.can_output_to(1, "layer-3/7")
    assert state.can_output_to(1, "layer-2/7")
    assert state.can_output_to(1, "group-2/7")
    assert not state.can_output_to(2, "layer-2/7")
    assert state.can_output_to(1, "master") and state.can_output_to(1, "none")
    assert not state.can_output_to(1, "layer-9/7")
    # Group 3 keys layer 1: layer 1 can't go or send into group 3 (nor can anything that reaches it).
    assert not state.can_feed(1, 3)
    assert state.can_feed(2, 3)


def test_a_side_chain_group_isnt_heard() -> None:
    state: Final = MixerState(
        layers=(_layer(1).model_copy(update={"group_id": 1}),),
        groups=(_group(1).model_copy(update={"output": "none"}),),
    )

    assert state.is_silenced("group-1")
    assert state.is_silenced("layer-1")


def test_sends_can_be_added_changed_retargeted_and_removed(app_state: _AppState) -> None:
    layer_id: Final = _add_layer(app_state, "TTS")
    first: Final = app_state.database.add_mixer_group("Duck", icon="queue").id
    second: Final = app_state.database.add_mixer_group("Reverb", icon="queue").id
    client: Final = _make_client(app_state)
    queue: Final = app_state.connect_overlay()
    base: Final = f"/admin/mixer/layer-{layer_id}/sends"

    response = client.post(base, data={"group_id": str(first)}, headers=_HTMX)
    assert response.status_code == 200
    assert json.loads(response.headers["HX-Trigger-After-Settle"]) == {
        "mixer-effect-added": {"key": f"layer-{layer_id}/send-1"}
    }
    assert _toast(response.headers)["message"] == "Added a send to Duck (off)."
    client.post(base, data={"group_id": str(first)}, headers=_HTMX)
    layer = load_mixer_state(app_state.database).layers[0]
    assert layer.sends == (SendSettings(id=1, group_id=first or 0), SendSettings(id=2, group_id=first or 0))

    assert client.post(f"{base}/1", json={"level_db": -6.0, "is_on": True, "tap": "post_fader"}).is_success
    assert client.post(f"{base}/2/target", data={"group_id": str(second)}, headers=_HTMX).is_success
    layer = load_mixer_state(app_state.database).layers[0]
    assert layer.sends == (
        SendSettings(id=1, group_id=first or 0, level_db=-6.0, is_on=True, tap=SendTap.POST_FADER),
        SendSettings(id=2, group_id=second or 0),
    )
    events: Final = _drain(queue)
    assert isinstance(events[-1], MixerEvent)
    assert events[-1].mixer.layers[0].sends == layer.sends

    assert client.post(f"{base}/1", json={"level_db": 7.0}).status_code == 422
    assert client.post(f"{base}/1", json={"group_id": second}).status_code == 422
    assert client.post(f"{base}/9", json={"is_on": True}).status_code == 404
    assert client.post(base, data={"group_id": "99"}, headers=_HTMX).status_code == 422
    # Only layers have sends.
    assert client.post(f"/admin/mixer/group-{first}/sends", data={"group_id": str(second)}).status_code == 404
    assert client.post("/admin/mixer/master/sends", data={"group_id": str(second)}).status_code == 404

    assert client.post(f"{base}/1/delete", headers=_HTMX).is_success
    assert [send.id for send in load_mixer_state(app_state.database).layers[0].sends] == [2]
    # Deleting a group removes the sends into it.
    client.post(f"/admin/mixer/groups/{second}/delete", headers=_HTMX)
    assert load_mixer_state(app_state.database).layers[0].sends == ()
    assert app_state.database.get_stage_layer(layer_id).sends_json == "[]"  # type: ignore[union-attr]


def test_a_layer_has_at_most_eight_sends(app_state: _AppState) -> None:
    layer_id: Final = _add_layer(app_state, "TTS")
    group_id: Final = app_state.database.add_mixer_group("Duck", icon="queue").id
    client: Final = _make_client(app_state)
    for _ in range(MAX_SENDS):
        assert client.post(f"/admin/mixer/layer-{layer_id}/sends", data={"group_id": str(group_id)}).status_code < 400
    response: Final = client.post(
        f"/admin/mixer/layer-{layer_id}/sends", data={"group_id": str(group_id)}, headers=_HTMX
    )
    assert response.status_code == 422
    assert len(load_mixer_state(app_state.database).layers[0].sends) == MAX_SENDS


def test_a_group_can_go_to_a_side_chain_target_and_loops_are_refused(app_state: _AppState) -> None:
    tts: Final = _add_layer(app_state, "TTS")
    music: Final = _add_layer(app_state, "Music")
    duck: Final = app_state.database.add_mixer_group("Duck", icon="queue").id or 0
    client: Final = _make_client(app_state)
    compressor: Final = _with_side_chain(app_state, f"layer-{music}")
    client.post(f"/admin/mixer/layer-{tts}/sends", data={"group_id": str(duck)}, headers=_HTMX)
    target: Final = f"layer-{music}/{compressor}"

    response = client.post(f"/admin/mixer/group-{duck}/output", data={"output": target}, headers=_HTMX)
    assert response.status_code == 200
    assert 'id="mixer-desk-area"' in response.text
    assert load_mixer_state(app_state.database).groups[0].output == target

    # Music can't go or send into Duck now: Duck keys Music's compressor.
    response = client.post(f"/admin/mixer/layer-{music}/sends", data={"group_id": str(duck)}, headers=_HTMX)
    assert response.status_code == 422
    assert "loop" in response.headers["HX-Trigger"]
    assert (
        client.post(f"/admin/mixer/layer-{music}/output", data={"group_id": str(duck)}, headers=_HTMX).status_code
        == 422
    )
    # A compressor on TTS (which sends into Duck) or on Duck itself can't be its target.
    tts_compressor: Final = _with_side_chain(app_state, f"layer-{tts}")
    duck_compressor: Final = _with_side_chain(app_state, f"group-{duck}")
    for output in (f"layer-{tts}/{tts_compressor}", f"group-{duck}/{duck_compressor}", "layer-1/99", "elsewhere"):
        assert (
            client.post(f"/admin/mixer/group-{duck}/output", data={"output": output}, headers=_HTMX).status_code == 422
        )
    assert load_mixer_state(app_state.database).groups[0].output == target

    # The page grays them out.
    page: Final = client.get("/admin/mixer").text
    options: Final = re.findall(r'<option value="([^"]+)"[^>]*?( disabled)?>', page)
    assert (f"layer-{tts}/{tts_compressor}", " disabled") in options
    assert (f"group-{duck}/{duck_compressor}", " disabled") in options
    assert (target, "") in options
    assert (str(duck), " disabled") in options  # (Music's output.)
    assert len(find_all_by_test_id(page, "group-output")) == 1
    assert len(find_all_by_test_id(page, "send")) == 1


@pytest.mark.parametrize("how", ["remove", "side-chain off", "delete strip"])
def test_a_lost_side_chain_target_sets_the_group_to_none(app_state: _AppState, how: str) -> None:
    music: Final = _add_layer(app_state, "Music")
    duck: Final = app_state.database.add_mixer_group("Duck", icon="queue").id or 0
    client: Final = _make_client(app_state)
    compressor: Final = _with_side_chain(app_state, f"layer-{music}")
    client.post(f"/admin/mixer/group-{duck}/output", data={"output": f"layer-{music}/{compressor}"}, headers=_HTMX)
    queue: Final = app_state.connect_overlay()

    match how:
        case "remove":
            client.post(f"/admin/mixer/layer-{music}/effects/{compressor}/delete", headers=_HTMX)
        case "side-chain off":
            client.post(f"/admin/mixer/layer-{music}/effects/{compressor}/side-chain", data={}, headers=_HTMX)
        case _:
            client.post(f"/admin/stage/layers/{music}/delete", headers=_HTMX)

    assert load_mixer_state(app_state.database).groups[0].output == OUTPUT_NONE
    # Saved, so a new compressor with the same ID doesn't take over.
    assert app_state.database.get_mixer_groups()[0].output == OUTPUT_NONE
    events: Final = [event for event in _drain(queue) if isinstance(event, MixerEvent)]
    assert events[-1].mixer.groups[0].output == OUTPUT_NONE


def test_saved_routing_that_points_nowhere_is_cleaned_up_on_load(app_state: _AppState) -> None:
    layer_id: Final = _add_layer(app_state, "TTS")
    group_id: Final = app_state.database.add_mixer_group("Duck", icon="queue").id or 0
    app_state.database.update_mixer_group(group_id, output="layer-1/5")
    app_state.database.update_stage_layer(layer_id, sends_json='[{"id": 1, "group_id": 42}, {"id": 2, "group_id": 1}]')

    state: Final = load_mixer_state(app_state.database)

    assert state.groups[0].output == OUTPUT_NONE
    assert state.layers[0].sends == (SendSettings(id=2, group_id=group_id),)
    app_state.database.update_stage_layer(layer_id, sends_json="not json")
    assert load_mixer_state(app_state.database).layers[0].sends == ()
