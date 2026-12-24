"""The OBS connection test page (#360) is a static page: the bot serves it, and nothing on the server handles the
obs-websocket password, which stays in the URL fragment of the OBS browser source."""

import re
from pathlib import Path
from typing import Final

from fastapi.testclient import TestClient

from chatbot2k import main

_STATIC: Final = Path(__file__).resolve().parents[2] / "static"
_SOURCES: Final = Path(__file__).resolve().parents[1] / "chatbot2k"


def test_the_page_and_its_script_are_served() -> None:
    client: Final = TestClient(main.app)

    page: Final = client.get("/static/obs-test.html")
    script: Final = client.get("/static/obs-test.js")

    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    assert '<script src="/static/obs-test.js">' in page.text
    assert script.status_code == 200


def test_the_page_cannot_send_anything_back_to_the_server() -> None:
    page: Final = (_STATIC / "obs-test.html").read_text(encoding="utf-8")
    script: Final = (_STATIC / "obs-test.js").read_text(encoding="utf-8")

    policy: Final = re.search(r'http-equiv="Content-Security-Policy"\s+content="([^"]+)"', page)
    assert policy is not None
    directives: Final = {part.split()[0]: part.split()[1:] for part in policy.group(1).split(";") if part.strip()}
    assert directives["default-src"] == ["'none'"]
    # WebSockets to this PC only: no `'self'`, so no fetch, beacon or event stream to the bot.
    assert directives["connect-src"] == ["ws://localhost:*", "ws://127.0.0.1:*"]
    assert directives["form-action"] == ["'none'"]
    for call in ("fetch(", "XMLHttpRequest", "sendBeacon", "EventSource", "localStorage", "sessionStorage", "console."):
        assert call not in script, call


def test_the_page_only_reads_from_obs() -> None:
    script: Final = (_STATIC / "obs-test.js").read_text(encoding="utf-8")

    allowed: Final = re.search(r"READ_ONLY_REQUESTS = new Set\(\[([^\]]*)\]\)", script)
    assert allowed is not None
    requests: Final = re.findall(r'"(\w+)"', allowed.group(1))
    assert requests == ["GetVersion", "GetSceneList", "GetCurrentProgramScene"]


def test_no_server_code_handles_the_password() -> None:
    mentions: Final = [
        path.relative_to(_SOURCES)
        for path in _SOURCES.rglob("*.py")
        if "obs-test" in path.read_text(encoding="utf-8") or "#obs=" in path.read_text(encoding="utf-8")
    ]

    assert mentions == []
