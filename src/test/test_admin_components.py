"""Tests for the component review page of the redesign (/admin/components): only the broadcaster can open it, and
its demo form follows the htmx conventions (inline errors with 422, toast and closing dialogs on success, redirect
without htmx)."""

import json
from types import SimpleNamespace
from typing import Final
from typing import Optional

import pytest
from fastapi import FastAPI
from fastapi import HTTPException
from fastapi.testclient import TestClient

from chatbot2k import dependencies
from chatbot2k import main
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_current_user
from chatbot2k.dependencies import get_moderator_user
from chatbot2k.routes import admin
from chatbot2k.routes import moderation
from chatbot2k.routes import viewer
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from test.html_helpers import find_by_test_id

_USER: Final = UserInfo(id="1", login="coder2k", display_name="coder2k")
_HTMX_HEADERS: Final = {"HX-Request": "true"}


class _FakeDatabase:
    def __init__(self, filenames: list[str]) -> None:
        self._filenames = filenames

    def get_soundboard_commands(self) -> list[object]:
        return [SimpleNamespace(name=f"!clip{index}", filename=name) for index, name in enumerate(self._filenames)]


def _make_client(*, filenames: Optional[list[str]] = None, is_broadcaster: bool = True) -> TestClient:
    app = FastAPI()
    app.add_exception_handler(HTTPException, main.http_exception_handler)  # type: ignore[reportArgumentType]
    app.include_router(admin.router)
    app.include_router(moderation.router)
    app.include_router(viewer.router)
    app.dependency_overrides[get_app_state] = lambda: SimpleNamespace(database=_FakeDatabase(filenames or []))
    if is_broadcaster:
        app.dependency_overrides[get_broadcaster_user] = lambda: _USER
        app.dependency_overrides[get_moderator_user] = app.dependency_overrides[get_broadcaster_user]
    else:
        app.dependency_overrides[get_current_user] = lambda: _USER
    app.dependency_overrides[get_common_context] = lambda: CommonContext(
        bot_name="TestBot",
        author_name="Tester",
        copyright_year=2026,
        current_user=_USER,
        profile_image_url=None,
        is_broadcaster=is_broadcaster,
        pending_clips_count=2,
        unread_notifications_count=0,
        total_notifications_count=0,
    )
    return TestClient(app, follow_redirects=False)


def test_broadcaster_sees_the_component_review_page() -> None:
    client = _make_client(filenames=["a.mp3", "b.mp4"])

    response = client.get("/admin/components")

    assert response.status_code == 200
    find_by_test_id(response.text, "component-review")
    assert 'data-src="/static/soundboard/a.mp3" data-media="audio"' in response.text
    assert 'data-src="/static/soundboard/b.mp4" data-media="video"' in response.text


def test_page_works_without_soundboard_clips() -> None:
    client = _make_client()

    response = client.get("/admin/components")

    assert response.status_code == 200
    assert "No audio clip on the soundboard" in response.text
    assert "No video clip on the soundboard" in response.text


def test_other_users_cannot_open_the_page(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _is_user_broadcaster(app_state: object, user_id: str) -> bool:
        return False

    monkeypatch.setattr(dependencies, "is_user_broadcaster", _is_user_broadcaster)
    monkeypatch.setattr(main, "get_app_state", SimpleNamespace)
    client = _make_client(is_broadcaster=False)

    response = client.get("/admin/components", headers=_HTMX_HEADERS)

    assert response.status_code == 403


def test_invalid_demo_form_comes_back_with_inline_errors() -> None:
    client = _make_client()

    response = client.post(
        "/admin/components/demo-form",
        data={"command": "hello", "response_text": ""},
        headers=_HTMX_HEADERS,
    )

    assert response.status_code == 422
    assert "Commands start with “!”" in response.text
    assert "Enter the response the bot should send." in response.text
    assert 'value="hello"' in response.text  # The input is kept.
    assert "HX-Trigger" not in response.headers


def test_valid_demo_form_closes_the_dialog_and_shows_a_toast() -> None:
    client = _make_client()

    response = client.post(
        "/admin/components/demo-form",
        data={"command": "!hello", "response_text": "Hi!"},
        headers=_HTMX_HEADERS,
    )

    assert response.status_code == 200
    events = json.loads(response.headers["HX-Trigger"])
    assert events["toast"]["kind"] == "success"
    assert "closeDialogs" in events
    assert 'aria-invalid="true"' not in response.text


def test_demo_form_without_htmx_redirects_back() -> None:
    client = _make_client()

    response = client.post("/admin/components/demo-form", data={"command": "!hello", "response_text": "Hi!"})

    assert response.status_code == 303
    assert response.headers["location"].endswith("/admin/components")
