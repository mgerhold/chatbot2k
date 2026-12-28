"""Tests for rendering the HTML error page for browsers when a page does not exist or a request is invalid,
while other clients (e.g. `fetch()` calls) still get JSON responses."""

import json
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Annotated
from typing import Final

import pytest
from fastapi import FastAPI
from fastapi import Form
from fastapi import HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import PlainTextResponse
from starlette.responses import Response

from chatbot2k import main
from chatbot2k.types.template_contexts import CommonContext

_BROWSER_ACCEPT_HEADER: Final = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"


class _Volume(BaseModel):
    volume: float


def _make_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    async def _get_common_context(current_user: object, app_state: object, access: object) -> CommonContext:
        return CommonContext(
            bot_name="TestBot",
            author_name="Tester",
            copyright_year=2026,
            current_user=None,
            profile_image_url=None,
            is_broadcaster=False,
            pending_clips_count=0,
            unread_notifications_count=0,
            total_notifications_count=0,
        )

    monkeypatch.setattr(main, "get_app_state", SimpleNamespace)
    monkeypatch.setattr(main, "get_common_context", _get_common_context)

    app = FastAPI()
    app.add_exception_handler(HTTPException, main.http_exception_handler)  # type: ignore[reportArgumentType]
    app.add_exception_handler(StarletteHTTPException, main.starlette_http_exception_handler)  # type: ignore[reportArgumentType]
    app.add_exception_handler(RequestValidationError, main.validation_exception_handler)  # type: ignore[reportArgumentType]

    @app.post("/form")
    async def form(command_name: Annotated[str, Form()]) -> Response:  # type: ignore[reportUnusedFunction]
        return PlainTextResponse(command_name)

    @app.post("/api/volume")
    async def volume(body: _Volume) -> Response:  # type: ignore[reportUnusedFunction]
        return PlainTextResponse(str(body.volume))

    @app.get("/forbidden")
    async def forbidden() -> Response:  # type: ignore[reportUnusedFunction]
        raise HTTPException(status_code=403, detail="Nope")

    return TestClient(app)


def test_unknown_page_renders_error_page_for_browsers(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _make_client(monkeypatch)

    response = client.get("/does-not-exist", headers={"Accept": _BROWSER_ACCEPT_HEADER})

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")
    assert "Page not found" in response.text


def test_unknown_page_returns_json_for_other_clients(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _make_client(monkeypatch)

    response = client.get("/does-not-exist", headers={"Accept": "application/json"})

    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}


def test_wrong_method_renders_error_page_with_allow_header(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _make_client(monkeypatch)

    response = client.get("/form", headers={"Accept": _BROWSER_ACCEPT_HEADER})

    assert response.status_code == 405
    assert response.headers["content-type"].startswith("text/html")
    assert "Method Not Allowed" in response.text
    assert response.headers["allow"] == "POST"


def test_invalid_form_submission_renders_error_page(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _make_client(monkeypatch)

    response = client.post("/form", data={}, headers={"Accept": _BROWSER_ACCEPT_HEADER})

    assert response.status_code == 422
    assert response.headers["content-type"].startswith("text/html")
    assert "Invalid request: command_name: Field required" in response.text


def test_invalid_json_request_returns_json(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _make_client(monkeypatch)

    response = client.post("/api/volume", json={"volume": "loud"}, headers={"Accept": "*/*"})

    assert response.status_code == 422
    assert response.headers["content-type"] == "application/json"
    assert response.json()["detail"][0]["loc"] == ["body", "volume"]


def test_http_exceptions_raised_by_routes_still_render_error_page(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _make_client(monkeypatch)

    response = client.get("/forbidden")

    assert response.status_code == 403
    assert response.headers["content-type"].startswith("text/html")
    assert "Nope" in response.text


_HTMX_HEADERS: Final = {"HX-Request": "true", "Accept": "*/*"}


def _toast_message(headers: Mapping[str, str]) -> str:
    return json.loads(headers["HX-Trigger"])["toast"]["message"]


def test_failed_htmx_request_shows_error_toast_instead_of_error_page(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _make_client(monkeypatch)

    response = client.get("/forbidden", headers=_HTMX_HEADERS)

    assert response.status_code == 403
    assert response.text == ""
    assert response.headers["HX-Reswap"] == "none"
    assert _toast_message(response.headers) == "Nope"


def test_unknown_route_requested_by_htmx_shows_error_toast(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _make_client(monkeypatch)

    response = client.post("/does-not-exist", headers=_HTMX_HEADERS)

    assert response.status_code == 404
    assert response.headers["HX-Reswap"] == "none"
    assert _toast_message(response.headers) == "Not Found"


def test_invalid_htmx_form_submission_shows_error_toast(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _make_client(monkeypatch)

    response = client.post("/form", data={}, headers=_HTMX_HEADERS)

    # htmx swaps 422 responses (forms with inline errors), so this one must say explicitly to swap nothing.
    assert response.status_code == 422
    assert response.headers["HX-Reswap"] == "none"
    assert _toast_message(response.headers) == "Invalid request: command_name: Field required"


def test_main_app_registers_the_error_handlers() -> None:
    handlers = main.app.exception_handlers

    assert handlers[HTTPException] is main.http_exception_handler
    assert handlers[StarletteHTTPException] is main.starlette_http_exception_handler
    assert handlers[RequestValidationError] is main.validation_exception_handler


def _heading(html: str) -> str:
    return html.split('id="error-heading">', 1)[1].split("</h1>", 1)[0]


@pytest.mark.parametrize(
    ("path", "status_code", "heading"),
    [("/forbidden", 403, "No access"), ("/does-not-exist", 404, "Page not found"), ("/form", 405, "That didn't work")],
)
def test_error_page_has_a_friendly_heading(
    monkeypatch: pytest.MonkeyPatch, path: str, status_code: int, heading: str
) -> None:
    response = _make_client(monkeypatch).get(path, headers={"Accept": _BROWSER_ACCEPT_HEADER})

    assert response.status_code == status_code
    assert _heading(response.text).replace("&#39;", "'") == heading
    assert f"Error {status_code}" in response.text
    assert "Go to home" in response.text


def test_error_page_does_not_repeat_the_heading_as_detail(monkeypatch: pytest.MonkeyPatch) -> None:
    html = _make_client(monkeypatch).get("/does-not-exist", headers={"Accept": _BROWSER_ACCEPT_HEADER}).text

    assert 'data-testid="error-detail"' not in html
    assert "The link may be broken" in html
