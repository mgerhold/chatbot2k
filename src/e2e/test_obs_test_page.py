"""End-to-end tests for the OBS connection test page (#360, `static/obs-test.html`), against a fake obs-websocket v5.

The page reads the obs-websocket password from the URL fragment, authenticates and only reads. The tests check that the
password never reaches the bot's server and that the page sends no request that would change something in OBS.
"""

import base64
import hashlib
import json
import secrets
import socket
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from dataclasses import field
from typing import Any
from typing import Final
from urllib.parse import quote

import pytest
from playwright.sync_api import Page
from playwright.sync_api import Request
from playwright.sync_api import expect
from websockets.exceptions import ConnectionClosed
from websockets.sync.server import Server
from websockets.sync.server import ServerConnection
from websockets.sync.server import serve

# Not a real password: a made-up one with characters that need percent-encoding in a URL fragment.
_PASSWORD: Final = "e2e-fake+pass&word%"  # noqa: S105
# obs-websocket lists the scenes bottom first (index 0 is the lowest scene in OBS's scene list).
_SCENES: Final = ["Ending", "Just Chatting", "Starting Soon"]
_CURRENT_SCENE: Final = "Just Chatting"


def _sha256_base64(text: str) -> str:
    return base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()


@dataclass
class _FakeObsWebSocket:
    """Speaks just enough obs-websocket v5 for the page: Hello with an auth challenge, Identify, and the reads."""

    password: str
    port: int = 0
    identify: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    requests: list[str] = field(default_factory=list[str])

    def handle(self, connection: ServerConnection) -> None:
        salt: Final = base64.b64encode(secrets.token_bytes(32)).decode()
        challenge: Final = base64.b64encode(secrets.token_bytes(32)).decode()
        connection.send(
            json.dumps(
                {
                    "op": 0,
                    "d": {
                        "obsStudioVersion": "33.0.3",
                        "obsWebSocketVersion": "5.6.3",
                        "rpcVersion": 1,
                        "authentication": {"challenge": challenge, "salt": salt},
                    },
                }
            )
        )
        try:
            identify: Final = json.loads(connection.recv())
        except ConnectionClosed:
            return  # The page gave up, e.g. without a password.
        assert identify["op"] == 1
        self.identify.append(identify["d"])
        expected: Final = _sha256_base64(_sha256_base64(self.password + salt) + challenge)
        if identify["d"].get("authentication") != expected:
            connection.close(4009, "Authentication failed.")
            return
        connection.send(json.dumps({"op": 2, "d": {"negotiatedRpcVersion": 1}}))
        for raw in connection:
            message = json.loads(raw)
            assert message["op"] == 6
            request_type = message["d"]["requestType"]
            self.requests.append(request_type)
            connection.send(
                json.dumps(
                    {
                        "op": 7,
                        "d": {
                            "requestType": request_type,
                            "requestId": message["d"]["requestId"],
                            "requestStatus": {"result": True, "code": 100},
                            "responseData": self._response(request_type),
                        },
                    }
                )
            )

    @staticmethod
    def _response(request_type: str) -> dict[str, Any]:
        match request_type:
            case "GetVersion":
                return {
                    "obsVersion": "33.0.3",
                    "obsWebSocketVersion": "5.6.3",
                    "rpcVersion": 1,
                    "availableRequests": ["GetVersion", "GetSceneList", "GetCurrentProgramScene"],
                    "platform": "windows",
                    "platformDescription": "Windows 11 (10.0)",
                }
            case "GetSceneList":
                return {
                    "currentProgramSceneName": _CURRENT_SCENE,
                    "scenes": [{"sceneIndex": index, "sceneName": name} for index, name in enumerate(_SCENES)],
                }
            case "GetCurrentProgramScene":
                return {"sceneName": _CURRENT_SCENE, "currentProgramSceneName": _CURRENT_SCENE}
            case _:
                return {}


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def obs() -> Iterator[_FakeObsWebSocket]:
    fake: Final = _FakeObsWebSocket(password=_PASSWORD, port=_free_port())
    server: Final[Server] = serve(fake.handle, "127.0.0.1", fake.port, subprotocols=["obswebsocket.json"])  # pyright: ignore[reportArgumentType]
    thread: Final = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield fake
    server.shutdown()
    thread.join(timeout=5)


def _record_requests(page: Page) -> list[str]:
    urls: Final[list[str]] = []

    def _on_request(request: Request) -> None:
        urls.append(request.url)

    page.on("request", _on_request)
    return urls


def _open(page: Page, fragment: str) -> None:
    page.goto(f"/static/obs-test.html#{fragment}")


def test_the_page_reads_from_obs_and_keeps_the_password_off_the_server(
    page: Page, base_url: str, obs: _FakeObsWebSocket
) -> None:
    urls: Final = _record_requests(page)
    _open(page, f"obs={quote(_PASSWORD, safe='')}&port={obs.port}")

    expect(page.get_by_test_id("verdict")).to_contain_text("OK: connected, authenticated and read from OBS")
    facts: Final = page.get_by_test_id("facts")
    expect(facts.locator("[data-fact='OBS version'] td")).to_have_text("33.0.3")
    expect(facts.locator("[data-fact='obs-websocket version'] td")).to_have_text("5.6.3")
    expect(facts.locator("[data-fact='Current scene'] td")).to_have_text(_CURRENT_SCENE)
    # In OBS's order: the highest index at the top.
    expect(facts.locator("li")).to_have_text(list(reversed(_SCENES)))
    expect(facts.locator("li.current")).to_have_text(_CURRENT_SCENE)

    # Read-only: no events, and only the read requests.
    assert [identify.get("eventSubscriptions") for identify in obs.identify] == [0]
    assert sorted(obs.requests) == ["GetCurrentProgramScene", "GetSceneList", "GetVersion"]

    # The server only served the page and its script; the fragment (and so the password) never reached it.
    assert all(url.startswith(base_url) for url in urls)
    assert sorted(url.removeprefix(base_url) for url in urls) == ["/static/obs-test.html", "/static/obs-test.js"]
    assert _PASSWORD not in page.content()
    assert quote(_PASSWORD, safe="") not in page.locator("main").inner_html()


def test_a_wrong_password_is_reported(page: Page, obs: _FakeObsWebSocket) -> None:
    _open(page, f"obs=wrong&port={obs.port}")

    expect(page.get_by_test_id("verdict")).to_contain_text("authentication failed: the password is wrong")
    assert obs.requests == []


def test_a_missing_password_is_reported(page: Page, obs: _FakeObsWebSocket) -> None:
    _open(page, f"port={obs.port}")

    expect(page.get_by_test_id("verdict")).to_contain_text("the URL has no #obs=<password>")
    assert obs.identify == []
