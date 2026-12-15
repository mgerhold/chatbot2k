"""Tests for the soundboard status ("Enabled on stream" / "Disabled on stream") shown next to the Soundboard tab
on the publicly visible main page."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_common_context
from chatbot2k.routes import commands
from chatbot2k.routes import viewer
from chatbot2k.types.template_contexts import CommonContext


class _FakeDatabase:
    def get_constants(self) -> list[object]:
        return []


class _FakeDictionary:
    def as_dict(self) -> dict[str, str]:
        return {}


def _make_client(*, is_soundboard_enabled: bool) -> TestClient:
    app_state_mock = type(
        "FakeAppState",
        (),
        {
            "command_handlers": [],
            "database": _FakeDatabase(),
            "dictionary": _FakeDictionary(),
            "is_soundboard_enabled": is_soundboard_enabled,
        },
    )()

    app = FastAPI()
    app.include_router(commands.router)
    app.include_router(viewer.router)
    app.dependency_overrides[get_app_state] = lambda: app_state_mock
    app.dependency_overrides[get_common_context] = lambda: CommonContext(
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
    return TestClient(app)


def test_shows_enabled_status_text_when_enabled() -> None:
    client = _make_client(is_soundboard_enabled=True)

    response = client.get("/")

    assert response.status_code == 200
    assert 'data-state="on"' in response.text
    assert "Enabled on stream" in response.text


def test_shows_disabled_status_text_when_disabled() -> None:
    client = _make_client(is_soundboard_enabled=False)

    response = client.get("/")

    assert response.status_code == 200
    assert 'data-state="off"' in response.text
    assert "Disabled on stream" in response.text
