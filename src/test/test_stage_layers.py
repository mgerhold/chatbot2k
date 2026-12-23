"""Tests for the layers of the Stage (#346): saving them, the Stage page's routes, and the `stage_layers` message the
overlays get."""

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Final
from unittest.mock import MagicMock
from uuid import UUID
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.mixer import MixerEvent
from chatbot2k.mixer import SoundKind
from chatbot2k.mixer import load_mixer_state
from chatbot2k.models.overlay_event import OverlayEvent
from chatbot2k.routes import admin
from chatbot2k.routes import commands as commands_routes
from chatbot2k.routes import moderation
from chatbot2k.routes import overlay
from chatbot2k.routes import viewer
from chatbot2k.stage.hub import StageHub
from chatbot2k.stage.layers import MAX_LAYER_NAME_LENGTH
from chatbot2k.stage.layers import LayerError
from chatbot2k.stage.layers import LayerState
from chatbot2k.stage.layers import StageLayersEvent
from chatbot2k.stage.layers import StageLayersState
from chatbot2k.stage.layers import add_layer
from chatbot2k.stage.layers import load_stage_layers
from chatbot2k.stage.layers import move_layer
from chatbot2k.stage.layers import set_layer_order
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from test.html_helpers import find_all_by_test_id

_BROADCASTER: Final = UserInfo(id="1", login="streamer", display_name="Streamer")
_HTMX: Final = {"HX-Request": "true"}


class _AppState:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.config = MagicMock(twitch_redirect_uri="https://bot.example/auth/twitch/callback")
        self.overlay_event_queues: dict[UUID, asyncio.Queue[OverlayEvent]] = {}
        self.is_shutting_down = asyncio.Event()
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


def _names(app_state: _AppState) -> list[str]:
    """The layers from the bottom to the top."""
    return [layer.name for layer in load_stage_layers(app_state.database).layers]


def _add(app_state: _AppState, *names: str) -> list[int]:
    for name in names:
        asyncio.run(add_layer(app_state, name))  # type: ignore[arg-type]
    return [layer.id for layer in load_stage_layers(app_state.database).layers]


# --- Saving ---------------------------------------------------------------------------------------------------------


def test_there_are_no_layers_at_first(app_state: _AppState) -> None:
    assert load_stage_layers(app_state.database) == StageLayersState()


def test_a_new_layer_goes_on_top_visible_at_full_volume(app_state: _AppState) -> None:
    _add(app_state, "Background", "Alerts")

    layers: Final = load_stage_layers(app_state.database).layers
    assert [(layer.name, layer.position) for layer in layers] == [("Background", 0), ("Alerts", 1)]
    assert all(layer.is_visible and layer.volume == 1.0 and not layer.is_muted for layer in layers)


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("", "Enter a name"),
        ("   ", "Enter a name"),
        ("x" * (MAX_LAYER_NAME_LENGTH + 1), "at most"),
        ("ALERTS", "already is a layer"),
    ],
)
def test_layer_names_must_be_unique_and_not_empty(app_state: _AppState, name: str, message: str) -> None:
    _add(app_state, "Alerts")

    with pytest.raises(LayerError, match=message):
        asyncio.run(add_layer(app_state, name))  # type: ignore[arg-type]


def test_moving_a_layer_stops_at_the_top_and_bottom(app_state: _AppState) -> None:
    ids: Final = _add(app_state, "A", "B", "C")

    asyncio.run(move_layer(app_state, ids[0], steps=1))  # type: ignore[arg-type]
    assert _names(app_state) == ["B", "A", "C"]
    asyncio.run(move_layer(app_state, ids[0], steps=10))  # type: ignore[arg-type]
    assert _names(app_state) == ["B", "C", "A"]
    asyncio.run(move_layer(app_state, ids[2], steps=-10))  # type: ignore[arg-type]
    assert _names(app_state) == ["C", "B", "A"]


def test_an_order_must_list_every_layer_once(app_state: _AppState) -> None:
    ids: Final = _add(app_state, "A", "B")

    with pytest.raises(LayerError, match="every layer exactly once"):
        asyncio.run(set_layer_order(app_state, [ids[0]]))  # type: ignore[arg-type]
    asyncio.run(set_layer_order(app_state, [ids[1], ids[0]]))  # type: ignore[arg-type]
    assert _names(app_state) == ["B", "A"]


def test_a_hidden_or_muted_layer_has_no_gain() -> None:
    layer: Final = LayerState(id=1, name="A", position=0, is_visible=True, volume=0.5, is_muted=False)

    assert layer.gain == 0.5
    assert layer.model_copy(update={"is_visible": False}).gain == 0.0
    assert layer.model_copy(update={"is_muted": True}).gain == 0.0


def test_a_hidden_layer_that_plays_while_hidden_keeps_its_gain_unless_muted() -> None:
    layer: Final = LayerState(
        id=1, name="A", position=0, is_visible=False, volume=0.5, is_muted=False, plays_while_hidden=True
    )

    assert layer.gain == 0.5
    assert not layer.is_effectively_muted
    assert layer.model_copy(update={"is_muted": True}).gain == 0.0
    # (Visible, the flag changes nothing.)
    assert layer.model_copy(update={"is_visible": True}).gain == 0.5


def _layer(app_state: _AppState, layer_id: int) -> LayerState:
    layer: Final = load_stage_layers(app_state.database).layer(layer_id)
    assert layer is not None
    return layer


def test_unmuting_a_hidden_layer_plays_it_while_hidden_and_muting_goes_back_to_the_default(
    app_state: _AppState,
) -> None:
    """#433: hiding mutes by default; the mute button of a hidden layer shows it muted (grayed out), unmuting makes its
    sounds audible while it stays hidden, and muting it again restores "hidden means muted"."""
    ids: Final = _add(app_state, "Music")
    client: Final = _make_client(app_state)
    mute_url: Final = f"/admin/stage/layers/{ids[0]}/mute"

    response = client.post(f"/admin/stage/layers/{ids[0]}/visibility", data={"is_visible": "false"}, headers=_HTMX)
    assert _layer(app_state, ids[0]).gain == 0.0
    button = find_all_by_test_id(response.text, "layer-mute")[0]
    assert button.get("aria-pressed") == "true"
    assert button.get("data-muted-while-hidden") == "true"
    assert "stage-layer-muted-hidden" in (button.get("class") or "")
    assert ">Unmute Music</span>" in response.text

    response = client.post(mute_url, data={"is_muted": "false"}, headers=_HTMX)
    layer = _layer(app_state, ids[0])
    assert (layer.is_visible, layer.is_muted, layer.plays_while_hidden, layer.gain) == (False, False, True, 1.0)
    button = find_all_by_test_id(response.text, "layer-mute")[0]
    assert button.get("aria-pressed") == "false"
    assert button.get("data-muted-while-hidden") == "false"

    response = client.post(mute_url, data={"is_muted": "true"}, headers=_HTMX)
    layer = _layer(app_state, ids[0])
    assert (layer.is_muted, layer.plays_while_hidden, layer.gain) == (False, False, 0.0)

    # Shown again, it plays (it was only muted by hiding it).
    client.post(f"/admin/stage/layers/{ids[0]}/visibility", data={"is_visible": "true"}, headers=_HTMX)
    assert _layer(app_state, ids[0]).gain == 1.0


def test_a_layer_muted_before_hiding_it_can_be_unmuted_while_hidden(app_state: _AppState) -> None:
    ids: Final = _add(app_state, "Music")
    client: Final = _make_client(app_state)
    client.post(f"/admin/stage/layers/{ids[0]}/mute", data={"is_muted": "true"}, headers=_HTMX)
    client.post(f"/admin/stage/layers/{ids[0]}/visibility", data={"is_visible": "false"}, headers=_HTMX)

    client.post(f"/admin/stage/layers/{ids[0]}/mute", data={"is_muted": "false"}, headers=_HTMX)

    layer: Final = _layer(app_state, ids[0])
    assert (layer.is_muted, layer.plays_while_hidden, layer.gain) == (False, True, 1.0)


def test_the_layer_rows_have_no_state_text_and_the_elements_layer_list_follows(app_state: _AppState) -> None:
    """#433: no "Visible"/"Hidden" text (the toggles show it), and every change to the layers also sends the layer list
    of the Elements card (out of band)."""
    _add(app_state, "Background")
    client: Final = _make_client(app_state)

    response: Final = client.post("/admin/stage/layers", data={"name": "Alerts"}, headers=_HTMX)

    assert "Hidden (and muted)" not in response.text
    assert find_all_by_test_id(response.text, "layer-state") == []
    assert len(find_all_by_test_id(response.text, "layer-sounds")) == 2
    assert response.text.count("No sounds routed here") == 2
    assert '<select hx-swap-oob="innerHTML:#test-layer">' in response.text
    assert ">Alerts</option>" in response.text.split('hx-swap-oob="innerHTML:#test-layer"')[1]
    page: Final = client.get("/admin/stage")
    # The page itself has the list in its select, not out of band.
    assert "hx-swap-oob" not in page.text.split('id="stage-layers"')[1].split('id="stage-overlay-url"')[0]


def test_the_setup_is_at_the_bottom_and_linked_while_no_overlay_is_connected(app_state: _AppState) -> None:
    """#433: the overlay URL card is the last part of the page, the preview has the full width, and the status links to
    the setup while no overlay is connected."""
    client: Final = _make_client(app_state)

    page: Final = client.get("/admin/stage").text

    assert (
        page.index('id="stage-preview-card"') < page.index('id="stage-layers"') < page.index('id="stage-overlay-setup"')
    )
    link: Final = find_all_by_test_id(page, "stage-setup-link")
    assert [element.get("href") for element in link] == ["#stage-overlay-setup"]

    app_state.connect_overlay()
    status: Final = client.get("/admin/stage/status").text
    assert find_all_by_test_id(status, "stage-setup-link") == []


def test_a_new_key_also_replaces_the_preview(app_state: _AppState) -> None:
    response: Final = _make_client(app_state).post("/admin/stage/key", headers=_HTMX)

    key: Final = app_state.database.retrieve_configuration_setting(ConfigurationSettingKind.OVERLAY_KEY)
    assert '<div id="stage-preview-card" hx-swap-oob="innerHTML">' in response.text
    assert find_all_by_test_id(response.text, "stage-preview")[0].get("src") == f"/overlay?key={key}&preview=1"


# --- The page and its routes ----------------------------------------------------------------------------------------


def test_the_stage_page_shows_the_overlay_url_with_its_key_and_the_layers(app_state: _AppState) -> None:
    _add(app_state, "Background", "Alerts")

    response: Final = _make_client(app_state).get("/admin/stage")

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    key: Final = app_state.database.retrieve_configuration_setting(ConfigurationSettingKind.OVERLAY_KEY)
    assert key
    url_field: Final = find_all_by_test_id(response.text, "overlay-url")[0]
    # Masked until "Reveal" is pressed (#430): the full URL is only in the attribute that Copy and Reveal use.
    assert url_field.get("value") == "https://bot.example/overlay?key=" + "\u2022" * 12
    assert key not in str(url_field.get("value"))
    assert url_field.get("data-secret-value") == f"https://bot.example/overlay?key={key}"
    preview: Final = find_all_by_test_id(response.text, "stage-preview")[0]
    assert preview.get("src") == f"/overlay?key={key}&preview=1"
    # The top layer first.
    assert [row.get("data-layer-name") for row in find_all_by_test_id(response.text, "stage-layer")] == [
        "Alerts",
        "Background",
    ]
    # No overlay is connected.
    assert find_all_by_test_id(response.text, "stage-status")[0].get("data-overlay-count") == "0"
    assert "No overlay connected" in response.text


def test_adding_a_layer_answers_with_the_list_and_tells_the_overlays(app_state: _AppState) -> None:
    queue: Final = app_state.connect_overlay()

    response: Final = _make_client(app_state).post("/admin/stage/layers", data={"name": "  Alerts  "}, headers=_HTMX)

    assert response.status_code == 200
    assert [row.get("data-layer-name") for row in find_all_by_test_id(response.text, "stage-layer")] == ["Alerts"]
    assert "Layer added." in response.headers["HX-Trigger"]
    assert _drain(queue) == [
        StageLayersEvent(stage_layers=load_stage_layers(app_state.database)),
        MixerEvent(mixer=load_mixer_state(app_state.database)),  # The layers are the mixer's strips (#435).
    ]


def test_an_invalid_name_shows_an_error_and_changes_nothing(app_state: _AppState) -> None:
    _add(app_state, "Alerts")
    queue: Final = app_state.connect_overlay()

    response: Final = _make_client(app_state).post("/admin/stage/layers", data={"name": "alerts"}, headers=_HTMX)

    assert response.status_code == 422
    assert response.headers["HX-Reswap"] == "none"
    assert "already is a layer" in response.headers["HX-Trigger"]
    assert _names(app_state) == ["Alerts"]
    assert _drain(queue) == []


def test_without_htmx_the_forms_redirect_to_the_page(app_state: _AppState) -> None:
    response: Final = _make_client(app_state).post("/admin/stage/layers", data={"name": "Alerts"})

    assert response.status_code == 303
    assert response.headers["location"].endswith("/admin/stage")
    assert _names(app_state) == ["Alerts"]


def test_renaming_moving_hiding_muting_and_the_volume(app_state: _AppState) -> None:
    ids: Final = _add(app_state, "A", "B")
    client: Final = _make_client(app_state)
    queue: Final = app_state.connect_overlay()

    assert client.post(f"/admin/stage/layers/{ids[0]}/rename", data={"name": "Alerts"}, headers=_HTMX).is_success
    assert client.post(f"/admin/stage/layers/{ids[0]}/move", data={"direction": "up"}, headers=_HTMX).is_success
    assert client.post(
        f"/admin/stage/layers/{ids[0]}/visibility", data={"is_visible": "false"}, headers=_HTMX
    ).is_success
    assert client.post(f"/admin/stage/layers/{ids[1]}/mute", data={"is_muted": "true"}, headers=_HTMX).is_success
    assert client.post(f"/admin/stage/layers/{ids[1]}/volume", json={"volume": 0.25}).is_success

    state: Final = load_stage_layers(app_state.database)
    assert [(layer.name, layer.is_visible, layer.is_muted, layer.volume) for layer in state.layers] == [
        ("B", True, True, 0.25),
        ("Alerts", False, False, 1.0),
    ]
    events: Final = _drain(queue)
    assert len(events) == 10  # Each change: the layers, then the mixer (#435).
    assert events[-2:] == [StageLayersEvent(stage_layers=state), MixerEvent(mixer=load_mixer_state(app_state.database))]


@pytest.mark.parametrize(
    ("path", "data"),
    [
        ("move", {"direction": "sideways"}),
        ("visibility", {"is_visible": "maybe"}),
        ("mute", {"is_muted": ""}),
        ("rename", {"name": ""}),
    ],
)
def test_invalid_changes_are_refused(app_state: _AppState, path: str, data: dict[str, str]) -> None:
    ids: Final = _add(app_state, "A")

    response: Final = _make_client(app_state).post(f"/admin/stage/layers/{ids[0]}/{path}", data=data, headers=_HTMX)

    assert response.status_code == 422


@pytest.mark.parametrize("volume", [-0.1, 2.0])
def test_the_volume_goes_from_off_to_plus_6_db(app_state: _AppState, volume: float) -> None:
    ids: Final = _add(app_state, "A")

    response: Final = _make_client(app_state).post(f"/admin/stage/layers/{ids[0]}/volume", json={"volume": volume})

    assert response.status_code == 422
    assert load_stage_layers(app_state.database).layers[0].volume == 1.0


def test_changing_a_layer_that_doesnt_exist_fails(app_state: _AppState) -> None:
    client: Final = _make_client(app_state)

    assert client.post("/admin/stage/layers/99/rename", data={"name": "X"}, headers=_HTMX).status_code == 422
    assert client.post("/admin/stage/layers/99/delete", headers=_HTMX).status_code == 422
    assert client.post("/admin/stage/layers/99/volume", json={"volume": 0.5}).status_code == 422


def test_routing_a_kind_of_sound_to_a_layer_and_back(app_state: _AppState) -> None:
    ids: Final = _add(app_state, "Alerts")
    client: Final = _make_client(app_state)

    response: Final = client.post("/admin/stage/routes/tts", data={"layer_id": str(ids[0])}, headers=_HTMX)
    assert response.status_code == 200
    state: Final = load_stage_layers(app_state.database)
    assert state.sound_routes == {SoundKind.TTS: ids[0]}
    assert state.route(SoundKind.TTS) == state.layers[0]
    assert "Sounds: TTS" in response.text

    assert client.post("/admin/stage/routes/tts", data={"layer_id": ""}, headers=_HTMX).is_success
    assert load_stage_layers(app_state.database).sound_routes == {}


def test_routing_to_an_unknown_layer_or_kind_fails(app_state: _AppState) -> None:
    client: Final = _make_client(app_state)

    assert client.post("/admin/stage/routes/tts", data={"layer_id": "99"}, headers=_HTMX).status_code == 422
    assert client.post("/admin/stage/routes/tts", data={"layer_id": "abc"}, headers=_HTMX).status_code == 422
    assert client.post("/admin/stage/routes/fireworks", data={"layer_id": ""}, headers=_HTMX).status_code == 422


def test_deleting_a_layer_drops_its_routes_and_tells_the_overlays(app_state: _AppState) -> None:
    ids: Final = _add(app_state, "Alerts", "Top")
    app_state.database.set_stage_sound_route(SoundKind.TTS.value, ids[0])
    queue: Final = app_state.connect_overlay()

    response: Final = _make_client(app_state).post(f"/admin/stage/layers/{ids[0]}/delete", headers=_HTMX)

    assert response.status_code == 200
    assert "closeDialogs" in response.headers["HX-Trigger"]
    state: Final = load_stage_layers(app_state.database)
    assert [layer.name for layer in state.layers] == ["Top"]
    assert state.layers[0].position == 0
    assert state.sound_routes == {}
    assert app_state.database.get_stage_sound_routes() == []
    assert _drain(queue) == [
        StageLayersEvent(stage_layers=state),
        MixerEvent(mixer=load_mixer_state(app_state.database)),
    ]


# --- The overlay ----------------------------------------------------------------------------------------------------


def test_the_layers_message_is_what_the_overlay_reads(app_state: _AppState) -> None:
    ids: Final = _add(app_state, "Alerts")
    app_state.database.set_stage_sound_route(SoundKind.SOUNDBOARD.value, ids[0])

    data: Final = json.loads(StageLayersEvent(stage_layers=load_stage_layers(app_state.database)).model_dump_json())

    assert data == {
        "stage_layers": {
            "layers": [
                {
                    "id": ids[0],
                    "name": "Alerts",
                    "position": 0,
                    "is_visible": True,
                    "volume": 1.0,
                    "is_muted": False,
                    "plays_while_hidden": False,
                }
            ],
            "sound_routes": {"soundboard": ids[0]},
        }
    }


def test_routes_of_kinds_that_no_longer_exist_are_ignored(app_state: _AppState) -> None:
    ids: Final = _add(app_state, "Alerts")
    app_state.database.set_stage_sound_route("kazoo", ids[0])

    assert load_stage_layers(app_state.database).sound_routes == {}
