"""Tests for the overlay's secret key (#345, #346): the overlay's routes need it, the Stage page can replace it, and it
never shows up in the logs. Also the first messages an overlay gets, and its status reports."""

import asyncio
import logging
import re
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
from starlette.websockets import WebSocketDisconnect

from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.meters import MeterRelay
from chatbot2k.mixer import MixerEvent
from chatbot2k.mixer import load_mixer_state
from chatbot2k.models.overlay_event import OverlayEvent
from chatbot2k.overlay_version import OverlayReconnectEvent
from chatbot2k.overlay_version import OverlayVersionEvent
from chatbot2k.overlay_version import overlay_version
from chatbot2k.routes import admin
from chatbot2k.routes import commands as commands_routes
from chatbot2k.routes import moderation
from chatbot2k.routes import overlay
from chatbot2k.routes import viewer
from chatbot2k.stage.elements import StageElementsEvent
from chatbot2k.stage.hub import RendererKind
from chatbot2k.stage.hub import StageHub
from chatbot2k.stage.layers import StageLayersEvent
from chatbot2k.stage.layers import load_stage_layers
from chatbot2k.stage.overlay_key import get_overlay_key
from chatbot2k.stage.overlay_key import is_overlay_key_valid
from chatbot2k.stage.overlay_key import rotate_overlay_key
from chatbot2k.stage.protocol import OverlayClientEvent
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from chatbot2k.utils.log_redaction import REDACTED
from chatbot2k.utils.log_redaction import SecretQueryParameterFilter
from chatbot2k.utils.log_redaction import install_log_redaction
from chatbot2k.utils.log_redaction import redact
from chatbot2k.utils.sse import sse_encode

_BROADCASTER: Final = UserInfo(id="1", login="streamer", display_name="Streamer")
_HTMX: Final = {"HX-Request": "true"}


class _AppState:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.config = MagicMock(twitch_redirect_uri="https://bot.example/auth/twitch/callback")
        self.overlay_event_queues: dict[UUID, asyncio.Queue[OverlayEvent]] = {}
        self.is_shutting_down = asyncio.Event()
        self.stage = StageHub()
        self.meter_relay = MeterRelay()

    async def publish_overlay_event(self, event: OverlayEvent) -> None:
        for queue in self.overlay_event_queues.values():
            await queue.put(event)


@pytest.fixture
def app_state(tmp_path: Path) -> Iterator[_AppState]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield _AppState(database)


def _make_client(app_state: _AppState) -> TestClient:
    app = FastAPI()
    app.include_router(admin.router)
    app.include_router(overlay.router)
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


# --- The key --------------------------------------------------------------------------------------------------------


def test_the_key_is_created_once_and_is_long_and_url_safe(app_state: _AppState) -> None:
    key: Final = get_overlay_key(app_state.database)

    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", key)
    assert get_overlay_key(app_state.database) == key
    assert is_overlay_key_valid(app_state.database, key)
    assert not is_overlay_key_valid(app_state.database, "")
    assert not is_overlay_key_valid(app_state.database, key[:-1])


@pytest.mark.parametrize("query", ["", "?key=", "?key=wrong", "?preview=1"])
def test_the_overlay_page_needs_the_key(app_state: _AppState, query: str) -> None:
    get_overlay_key(app_state.database)

    response: Final = _make_client(app_state).get(f"/overlay{query}")

    assert response.status_code == 403
    assert 'data-testid="overlay-key-invalid"' in response.text
    assert "<canvas" not in response.text and "overlay.bundle.js" not in response.text


def test_the_overlay_page_with_the_key(app_state: _AppState) -> None:
    key: Final = get_overlay_key(app_state.database)

    response: Final = _make_client(app_state).get(f"/overlay?key={key}")

    assert response.status_code == 200
    assert "overlay.bundle.js" in response.text
    assert response.headers["Referrer-Policy"] == "no-referrer"
    # The page doesn't contain the key: it reads it from its own URL.
    assert key not in response.text


@pytest.mark.parametrize("query", ["", "?key=wrong"])
def test_the_event_stream_and_the_status_need_the_key(app_state: _AppState, query: str) -> None:
    get_overlay_key(app_state.database)
    client: Final = _make_client(app_state)

    assert client.get(f"/overlay/events{query}").status_code == 403
    assert client.post(f"/overlay/status{query}", json={"client": str(uuid4()), "renderer": "webgl"}).status_code == 403
    assert app_state.overlay_event_queues == {}


@pytest.mark.parametrize("query", ["", "?key=wrong"])
def test_the_level_meters_need_the_key(app_state: _AppState, query: str) -> None:
    get_overlay_key(app_state.database)

    with pytest.raises(WebSocketDisconnect), _make_client(app_state).websocket_connect(f"/overlay/meters{query}"):
        pass


def test_a_new_key_replaces_the_old_one_and_disconnects_the_overlays(app_state: _AppState) -> None:
    old_key: Final = get_overlay_key(app_state.database)
    queue: Final = asyncio.Queue[OverlayEvent]()
    app_state.overlay_event_queues[uuid4()] = queue

    response: Final = _make_client(app_state).post("/admin/stage/key", headers=_HTMX)

    assert response.status_code == 200
    new_key: Final = get_overlay_key(app_state.database)
    assert new_key != old_key
    assert not is_overlay_key_valid(app_state.database, old_key)
    assert f"/overlay?key={new_key}" in response.text
    assert old_key not in response.text
    # The new URL is masked, too (#430).
    assert 'value="https://bot.example/overlay?key=' + "\u2022" * 12 + '"' in response.text
    assert "New overlay key" in response.headers["HX-Trigger"]
    assert queue.get_nowait() == OverlayReconnectEvent()
    assert _make_client(app_state).get(f"/overlay?key={old_key}").status_code == 403
    assert _make_client(app_state).get(f"/overlay?key={new_key}").status_code == 200


def test_a_new_key_closes_open_level_meter_sockets(app_state: _AppState) -> None:
    key: Final = get_overlay_key(app_state.database)

    with _make_client(app_state).websocket_connect(f"/overlay/meters?key={key}") as websocket:
        asyncio.run(rotate_overlay_key(app_state))  # type: ignore[arg-type]
        with pytest.raises(WebSocketDisconnect) as closed:
            websocket.receive_text()
    assert closed.value.code == 1008


def test_only_the_broadcaster_sees_the_stage_page(app_state: _AppState) -> None:
    app: Final = FastAPI()
    app.include_router(admin.router)
    app.dependency_overrides[get_app_state] = lambda: app_state
    # Signed out (no broadcaster): the admin router's dependency refuses every route, the Stage page's included.
    client: Final = TestClient(app, follow_redirects=False, raise_server_exceptions=False)

    for response in (client.get("/admin/stage"), client.post("/admin/stage/key")):
        assert response.status_code >= 400
    assert app_state.database.retrieve_configuration_setting(ConfigurationSettingKind.OVERLAY_KEY) is None


# --- Logs -----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("GET /overlay?key=abc_DEF-123 HTTP/1.1", f"GET /overlay?key={REDACTED} HTTP/1.1"),
        ("/overlay/events?key=abc&preview=true", f"/overlay/events?key={REDACTED}&preview=true"),
        ("/overlay/events?preview=true&key=abc", f"/overlay/events?preview=true&key={REDACTED}"),
        ('"WebSocket /overlay/meters?key=abc" [accepted]', f'"WebSocket /overlay/meters?key={REDACTED}" [accepted]'),
        ("/static/css/app.css?v=3f2a9c0d1b7e", "/static/css/app.css?v=3f2a9c0d1b7e"),
        ("monkey=banana", "monkey=banana"),
    ],
)
def test_the_key_is_redacted(text: str, expected: str) -> None:
    assert redact(text) == expected


def test_uvicorns_access_log_doesnt_contain_the_key(caplog: pytest.LogCaptureFixture) -> None:
    install_log_redaction()
    install_log_redaction()
    logger: Final = logging.getLogger("uvicorn.access")
    assert sum(isinstance(f, SecretQueryParameterFilter) for f in logger.filters) == 1

    with caplog.at_level(logging.INFO, logger="uvicorn.access"):
        logger.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:5000", "GET", "/overlay?key=s3cr3t", "1.1", 200)
        logging.getLogger("uvicorn.error").info(
            '%s - "WebSocket %s" [accepted]', "127.0.0.1", "/overlay/meters?key=s3cr3t"
        )

    assert "s3cr3t" not in caplog.text
    assert f"/overlay?key={REDACTED}" in caplog.text


def test_requests_to_the_overlay_dont_log_the_key(app_state: _AppState, caplog: pytest.LogCaptureFixture) -> None:
    install_log_redaction()
    key: Final = get_overlay_key(app_state.database)
    app_state.is_shutting_down.set()

    with caplog.at_level(logging.DEBUG):
        client: Final = _make_client(app_state)
        client.get(f"/overlay?key={key}")
        client.get(f"/overlay/events?key={key}")
        client.get("/overlay?key=wrong")
        client.post(f"/overlay/status?key={key}", json={"client": str(uuid4()), "renderer": "webgl"})

    # (The test client logs the URLs it requests itself.)
    server_records: Final = [record for record in caplog.records if not record.name.startswith("httpx")]
    assert server_records
    assert not any(key in record.getMessage() for record in server_records)


# --- What an overlay gets when it connects, and its status -----------------------------------------------------------


def test_an_overlay_gets_the_version_its_id_the_mixer_the_layers_and_the_persistent_elements(
    app_state: _AppState,
) -> None:
    key: Final = get_overlay_key(app_state.database)
    app_state.database.add_stage_layer("Alerts")
    # The stream ends after the first events (as when the bot shuts down), so the test can read it completely.
    app_state.is_shutting_down.set()

    response: Final = _make_client(app_state).get(f"/overlay/events?key={key}")

    assert response.status_code == 200
    events: Final = response.text.split("\r\n\r\n")[:-1]
    assert len(events) == 5
    assert events[0] + "\r\n\r\n" == sse_encode(OverlayVersionEvent(overlay_version=overlay_version()))
    client_id: Final = re.search(r'"overlay_client":"([0-9a-f-]+)"', events[1])
    assert client_id is not None
    assert events[1] + "\r\n\r\n" == sse_encode(OverlayClientEvent(overlay_client=UUID(client_id.group(1))))
    assert events[2] + "\r\n\r\n" == sse_encode(MixerEvent(mixer=load_mixer_state(app_state.database)))
    assert events[3] + "\r\n\r\n" == sse_encode(StageLayersEvent(stage_layers=load_stage_layers(app_state.database)))
    assert events[4] + "\r\n\r\n" == sse_encode(StageElementsEvent(stage_elements=[]))
    # Gone again.
    assert app_state.overlay_event_queues == {}
    assert app_state.stage.clients == {}


def test_previews_dont_count_as_overlays() -> None:
    hub: Final = StageHub()
    overlay_id, preview_id = uuid4(), uuid4()
    hub.register(overlay_id, is_preview=False)
    hub.register(preview_id, is_preview=True)

    assert hub.overlay_count([overlay_id, preview_id]) == 1
    # Connections that didn't register (e.g. in tests) count as overlays.
    assert hub.overlay_count([overlay_id, preview_id, uuid4()]) == 2


def test_the_status_shows_what_the_overlays_render_with() -> None:
    hub: Final = StageHub()
    first, second, preview = uuid4(), uuid4(), uuid4()
    for client_id in (first, second):
        hub.register(client_id, is_preview=False)
    hub.register(preview, is_preview=True)
    version: Final = hub.changes.version

    assert hub.report_renderer(first, RendererKind.WEBGL)
    assert hub.report_renderer(second, RendererKind.UNAVAILABLE, "no WebGL")
    assert hub.report_renderer(preview, RendererKind.CANVAS)
    assert not hub.report_renderer(uuid4(), RendererKind.WEBGL)

    status: Final = hub.status([first, second, preview])
    assert status.count == 2
    assert status.renderers == (RendererKind.WEBGL, RendererKind.UNAVAILABLE)
    assert status.is_rendering_unavailable
    assert status.renderer_errors == ("no WebGL",)
    assert hub.changes.version == version + 3


def test_an_overlay_reports_its_renderer(app_state: _AppState) -> None:
    key: Final = get_overlay_key(app_state.database)
    client_id: Final = uuid4()
    app_state.overlay_event_queues[client_id] = asyncio.Queue()
    app_state.stage.register(client_id, is_preview=False)
    client: Final = _make_client(app_state)

    response: Final = client.post(
        f"/overlay/status?key={key}", json={"client": str(client_id), "renderer": "unavailable", "error": "x" * 5000}
    )

    # Too long an error is refused.
    assert response.status_code == 422
    response_ok: Final = client.post(
        f"/overlay/status?key={key}", json={"client": str(client_id), "renderer": "unavailable", "error": "no GPU"}
    )
    assert response_ok.status_code == 204
    page: Final = client.get("/admin/stage/status")
    assert "Rendering unavailable" in page.text
    assert "no GPU" in page.text
    # A connection the server doesn't know (any more): ignored.
    unknown: Final = uuid4()
    assert (
        client.post(f"/overlay/status?key={key}", json={"client": str(unknown), "renderer": "webgl"}).status_code == 204
    )
    assert unknown not in app_state.stage.clients


def test_the_stage_page_says_what_the_overlay_renders_with(app_state: _AppState) -> None:
    client_id: Final = uuid4()
    app_state.overlay_event_queues[client_id] = asyncio.Queue()
    app_state.stage.register(client_id, is_preview=False)
    app_state.stage.report_renderer(client_id, RendererKind.WEBGL)

    page: Final = _make_client(app_state).get("/admin/stage/status")

    assert "1 overlay connected" in page.text
    assert "Renders with WebGL." in page.text
