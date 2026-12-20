"""Tests for the admin's broadcasts (/admin/broadcasts): adding, editing and deleting broadcasts in the edit sheet,
with inline errors."""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_moderator_user
from chatbot2k.routes import admin
from chatbot2k.routes import commands
from chatbot2k.routes import moderation
from chatbot2k.routes import viewer
from chatbot2k.routes.admin import format_interval
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from test.html_helpers import find_all_by_test_id

_BROADCASTER: Final = UserInfo(id="1", login="streamer", display_name="Streamer")
_HTMX: Final = {"HX-Request": "true"}


class _AppState:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.reloads = 0

    async def reload_broadcasters(self) -> None:
        self.reloads += 1


@pytest.fixture
def app_state(tmp_path: Path) -> Iterator[_AppState]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    database.add_static_command(name="discord", response="Join us!")
    database.add_broadcast(interval_seconds=1800, message="Follow!", alias_command=None)
    yield _AppState(database)


@pytest.fixture
def client(app_state: _AppState) -> TestClient:
    app = FastAPI()
    app.include_router(commands.router)
    app.include_router(admin.router)
    app.include_router(moderation.router)
    app.include_router(viewer.router)
    app.dependency_overrides[get_app_state] = lambda: app_state
    app.dependency_overrides[get_broadcaster_user] = lambda: _BROADCASTER
    app.dependency_overrides[get_moderator_user] = app.dependency_overrides[get_broadcaster_user]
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


def _broadcasts(app_state: _AppState) -> list[tuple[int, str, object]]:
    return [
        (broadcast.interval_seconds, broadcast.message, broadcast.alias_command)
        for broadcast in sorted(app_state.database.get_broadcasts(), key=lambda b: b.id or 0)
    ]


def _id(app_state: _AppState) -> int:
    return app_state.database.get_broadcasts()[0].id or 0


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (45, "every 45 s"),
        (60, "every 1 min"),
        (1800, "every 30 min"),
        (5400, "every 1 h 30 min"),
        (7201, "every 2 h 1 s"),
    ],
)
def test_format_interval(seconds: int, text: str) -> None:
    assert format_interval(seconds) == text


def test_editor_splits_the_interval_into_amount_and_unit(client: TestClient, app_state: _AppState) -> None:
    html = client.get(f"/admin/broadcasts/{_id(app_state)}/edit", headers=_HTMX).text

    assert re.search(r'name="interval_amount"\s+value="30"', html)
    assert '<option value="minutes" selected>minutes</option>' in html
    assert '<option value="!discord">!discord</option>' in html
    assert 'id="broadcast-delete"' in html


def test_add_with_htmx_updates_the_list(client: TestClient, app_state: _AppState) -> None:
    response = client.post(
        "/admin/broadcasts/add",
        data={"interval_amount": "2", "interval_unit": "hours", "message": "Hydrate!", "alias_command": "!discord"},
        headers=_HTMX,
    )

    assert response.status_code == 200
    assert _broadcasts(app_state)[1] == (7200, "Hydrate!", "!discord")
    assert len(find_all_by_test_id(response.text, "broadcast")) == 2
    assert 'hx-swap-oob="innerHTML"' in response.text
    assert response.headers["HX-Reswap"] == "none"
    assert "Broadcast added." in response.headers["HX-Trigger"]
    assert app_state.reloads == 1


def test_add_without_javascript_redirects(client: TestClient, app_state: _AppState) -> None:
    response = client.post(
        "/admin/broadcasts/add", data={"interval_amount": "45", "interval_unit": "seconds", "message": "Hi"}
    )

    assert response.status_code == 303
    assert _broadcasts(app_state)[1] == (45, "Hi", None)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"interval_amount": "0"}, "Enter a whole number of at least 1."),
        ({"interval_amount": "1.5"}, "Enter a whole number of at least 1."),
        ({"interval_unit": "days"}, "Enter a whole number of at least 1."),
        ({"message": "  "}, "Enter the message."),
        ({"alias_command": "!unknown"}, "Choose a command from the list."),
    ],
)
def test_add_shows_inline_errors(client: TestClient, app_state: _AppState, data: dict[str, str], message: str) -> None:
    valid = {"interval_amount": "5", "interval_unit": "minutes", "message": "Hi", "alias_command": ""}

    response = client.post("/admin/broadcasts/add", data=valid | data, headers=_HTMX)

    assert response.status_code == 422
    assert message in response.text
    assert 'aria-invalid="true"' in response.text
    assert len(_broadcasts(app_state)) == 1
    assert app_state.reloads == 0


def test_update(client: TestClient, app_state: _AppState) -> None:
    response = client.post(
        f"/admin/broadcasts/{_id(app_state)}/update",
        data={"interval_amount": "10", "interval_unit": "minutes", "message": "Follow, please!", "alias_command": ""},
        headers=_HTMX,
    )

    assert response.status_code == 200
    assert _broadcasts(app_state) == [(600, "Follow, please!", None)]
    assert "Broadcast saved." in response.headers["HX-Trigger"]


def test_delete(client: TestClient, app_state: _AppState) -> None:
    response = client.post(f"/admin/broadcasts/{_id(app_state)}/delete", headers=_HTMX)

    assert response.status_code == 200
    assert _broadcasts(app_state) == []
    assert find_all_by_test_id(response.text, "broadcast") == []
    assert "Broadcast deleted." in response.headers["HX-Trigger"]


def test_missing_broadcasts_are_not_found(client: TestClient) -> None:
    assert client.get("/admin/broadcasts/999/edit", headers=_HTMX).status_code == 404
    assert client.post("/admin/broadcasts/999/delete", headers=_HTMX).status_code == 404
    assert (
        client.post(
            "/admin/broadcasts/999/update", data={"interval_amount": "1", "message": "x"}, headers=_HTMX
        ).status_code
        == 404
    )
