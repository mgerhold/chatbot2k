"""Tests for the admin's automatic shoutouts (/admin/automatic-shoutouts): adding with a Twitch user lookup,
removing after a confirmation, inline errors and the session reset."""

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Final
from typing import Optional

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
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from chatbot2k.utils.twitch import TwitchUserInfo
from test.html_helpers import find_all_by_test_id
from test.html_helpers import find_by_test_id

_BROADCASTER: Final = UserInfo(id="1", login="streamer", display_name="Streamer")
_HTMX: Final = {"HX-Request": "true"}
_USERS: Final = {
    "friend": TwitchUserInfo(id="100", login="friend", display_name="Friend", profile_image_url="/friend.png"),
    "buddy": TwitchUserInfo(id="200", login="buddy", display_name="Buddy", profile_image_url="/buddy.png"),
}


class _AppState:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.resets = 0
        self.automatic_shoutout_handler = SimpleNamespace(reset_automatic_shoutouts_session=self._reset)

    def _reset(self) -> None:
        self.resets += 1


@pytest.fixture
def app_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_AppState]:
    async def _by_ids(user_ids: list[str], app_state: object) -> dict[str, TwitchUserInfo]:
        return {user.id: user for user in _USERS.values() if user.id in user_ids}

    async def _by_login(login: str, app_state: object) -> Optional[TwitchUserInfo]:
        return _USERS.get(login)

    monkeypatch.setattr(admin, "get_twitch_user_info_by_ids", _by_ids)
    monkeypatch.setattr(admin, "get_twitch_user_by_login", _by_login)

    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    database.add_automatic_shoutout(twitch_user_id="100")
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


def _shoutouts(app_state: _AppState) -> set[str]:
    return {entry.twitch_user_id for entry in app_state.database.get_all_automatic_shoutouts()}


def test_page_lists_the_streamers(client: TestClient) -> None:
    html = client.get("/admin/automatic-shoutouts").text

    [card] = find_all_by_test_id(html, "automatic-shoutout")
    assert card["data-search"] == "friend"
    assert 'href="https://twitch.tv/friend"' in html
    assert "Remove Friend" in html
    assert 'data-dialog-open="reset-automatic-shoutouts-dialog"' in html


def test_unknown_twitch_users_are_shown_by_id(client: TestClient, app_state: _AppState) -> None:
    app_state.database.add_automatic_shoutout(twitch_user_id="999")

    html = client.get("/admin/automatic-shoutouts").text

    assert len(find_all_by_test_id(html, "automatic-shoutout")) == 2
    assert ">999</span>" in html


def test_new_editor_has_the_lookup(client: TestClient) -> None:
    html = client.get("/admin/automatic-shoutouts/new", headers=_HTMX).text

    assert "data-twitch-lookup" in html
    assert 'data-requires-twitch-user=""' in html


def test_remove_dialog_confirms_the_streamer(client: TestClient) -> None:
    html = client.get("/admin/automatic-shoutouts/100/remove", headers=_HTMX).text

    assert "Remove Friend?" in html
    assert find_by_test_id(html, "automatic-shoutout-remove") is not None
    assert 'hx-post="/admin/automatic-shoutouts/100/delete"' in html
    assert client.get("/admin/automatic-shoutouts/999/remove", headers=_HTMX).status_code == 404


def test_add_updates_the_list(client: TestClient, app_state: _AppState) -> None:
    response = client.post("/admin/automatic-shoutouts/add", data={"twitch_username": " @Buddy"}, headers=_HTMX)

    assert response.status_code == 200
    assert response.headers["HX-Reswap"] == "none"
    assert "Buddy gets automatic shoutouts now." in response.headers["HX-Trigger"]
    assert _shoutouts(app_state) == {"100", "200"}
    assert len(find_all_by_test_id(response.text, "automatic-shoutout")) == 2


@pytest.mark.parametrize(
    ("username", "message"),
    [
        ("", "Enter a Twitch username."),
        ("nobody", "User not found."),
        ("friend", "Friend already gets automatic shoutouts."),
    ],
)
def test_add_shows_inline_errors(client: TestClient, app_state: _AppState, username: str, message: str) -> None:
    response = client.post("/admin/automatic-shoutouts/add", data={"twitch_username": username}, headers=_HTMX)

    assert response.status_code == 422
    assert message in response.text
    assert 'aria-invalid="true"' in response.text
    assert _shoutouts(app_state) == {"100"}


def test_add_without_htmx_redirects_or_fails(client: TestClient) -> None:
    assert client.post("/admin/automatic-shoutouts/add", data={"twitch_username": "buddy"}).status_code == 303
    assert client.post("/admin/automatic-shoutouts/add", data={"twitch_username": "nobody"}).status_code == 400


def test_delete_updates_the_list(client: TestClient, app_state: _AppState) -> None:
    response = client.post("/admin/automatic-shoutouts/100/delete", headers=_HTMX)

    assert response.status_code == 200
    assert "Friend won" in response.headers["HX-Trigger"]
    assert _shoutouts(app_state) == set()
    assert find_all_by_test_id(response.text, "automatic-shoutout") == []
    assert client.post("/admin/automatic-shoutouts/100/delete", headers=_HTMX).status_code == 404


def test_reset_session_from_the_page(client: TestClient, app_state: _AppState) -> None:
    response = client.post("/moderation/automatic-shoutouts/reset-session", headers=_HTMX)

    assert response.status_code == 200
    assert app_state.resets == 1
    location = client.post("/moderation/automatic-shoutouts/reset-session").headers["location"]
    assert location.endswith("/admin/automatic-shoutouts")
