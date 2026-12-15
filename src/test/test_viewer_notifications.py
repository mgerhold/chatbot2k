"""Tests for the viewer's notifications (/viewer/notifications): toggling read state, "Mark all as read" and
deleting, with htmx and without JavaScript."""

from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Final

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_authenticated_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.routes import commands
from chatbot2k.routes import viewer
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from test.html_helpers import find_all_by_test_id

_VIEWER: Final = UserInfo(id="7", login="viewer", display_name="Viewer")
_HTMX: Final = {"HX-Request": "true"}


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    now = datetime.now(UTC)
    database.add_notification(twitch_user_id="7", message="Older &amp; read", sent_at=now - timedelta(days=2))
    database.add_notification(twitch_user_id="7", message="Newer", sent_at=now - timedelta(hours=3))
    database.add_notification(twitch_user_id="99", message="Someone else's", sent_at=now)
    first = database.get_notifications(twitch_user_id="7")[-1]
    assert first.id is not None
    database.mark_notification_as_read(notification_id=first.id)
    yield database


def _make_client(database: Database) -> TestClient:
    app = FastAPI()
    app.include_router(commands.router)
    app.include_router(viewer.router)
    app.dependency_overrides[get_app_state] = lambda: SimpleNamespace(database=database)
    app.dependency_overrides[get_authenticated_user] = lambda: _VIEWER
    app.dependency_overrides[get_common_context] = lambda: CommonContext(
        bot_name="TestBot",
        author_name="Tester",
        copyright_year=2026,
        current_user=_VIEWER,
        profile_image_url=None,
        is_broadcaster=False,
        pending_clips_count=0,
        unread_notifications_count=1,
        total_notifications_count=2,
    )
    return TestClient(app, follow_redirects=False)


def _ids(database: Database, user_id: str = "7") -> list[int]:
    return [notification.id or 0 for notification in database.get_notifications(twitch_user_id=user_id)]


def _read_states(database: Database) -> list[bool]:
    return [notification.has_been_read for notification in database.get_notifications(twitch_user_id="7")]


def test_page_lists_the_viewers_notifications_newest_first(database: Database) -> None:
    html = _make_client(database).get("/viewer/notifications").text

    cards = find_all_by_test_id(html, "notification")
    assert [card["data-read"] for card in cards] == ["false", "true"]
    assert html.index("Newer") < html.index("Older &amp; read")
    assert "Someone else" not in html
    assert ">3 hours ago</time>" in html


def test_toggle_read_with_htmx_returns_the_card(database: Database) -> None:
    newest = _ids(database)[0]
    client = _make_client(database)

    response = client.post(f"/viewer/notifications/mark-as-read/{newest}", headers=_HTMX)

    assert response.status_code == 200
    [card] = find_all_by_test_id(response.text, "notification")
    assert card["data-read"] == "true"
    assert "Mark as unread" in response.text
    assert _read_states(database) == [True, True]

    response = client.post(f"/viewer/notifications/mark-as-unread/{newest}", headers=_HTMX)
    assert find_all_by_test_id(response.text, "notification")[0]["data-read"] == "false"
    assert _read_states(database) == [False, True]


def test_toggle_read_without_javascript_redirects(database: Database) -> None:
    response = _make_client(database).post(f"/viewer/notifications/mark-as-read/{_ids(database)[0]}")

    assert response.status_code == 303
    assert response.headers["location"].endswith("/viewer/notifications")


def test_other_users_notifications_are_not_found(database: Database) -> None:
    [foreign] = _ids(database, "99")
    client = _make_client(database)

    assert client.post(f"/viewer/notifications/mark-as-read/{foreign}", headers=_HTMX).status_code == 404
    assert client.post(f"/viewer/notifications/delete/{foreign}", headers=_HTMX).status_code == 404
    assert _ids(database, "99") == [foreign]


def test_mark_all_as_read(database: Database) -> None:
    response = _make_client(database).post("/viewer/notifications/mark-all-as-read", headers=_HTMX)

    assert response.status_code == 200
    assert 'id="notification-list"' in response.text
    assert [card["data-read"] for card in find_all_by_test_id(response.text, "notification")] == ["true", "true"]
    assert _read_states(database) == [True, True]


@pytest.mark.parametrize(
    ("headers", "expected_status"),
    [
        (_HTMX, 200),  # Sent by the page after the "Undo" toast closed.
        ({}, 200),  # Sent with `navigator.sendBeacon()` when leaving the page.
        ({"content-type": "application/x-www-form-urlencoded"}, 303),  # A form without JavaScript.
    ],
)
def test_delete(database: Database, headers: dict[str, str], expected_status: int) -> None:
    newest, oldest = _ids(database)

    response = _make_client(database).post(f"/viewer/notifications/delete/{newest}", headers=headers)

    assert response.status_code == expected_status
    assert _ids(database) == [oldest]
