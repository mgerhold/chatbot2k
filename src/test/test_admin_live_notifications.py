"""Tests for the admin's live notifications (/admin/live-notifications): adding with a Twitch user lookup, editing
and deleting in the edit sheet, with inline errors and without Discord."""

import asyncio
from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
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
        self.monitored_channels_changed = asyncio.Event()
        self.discord_text_channels: Optional[list[str]] = ["general", "stream-alerts"]


@pytest.fixture
def app_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_AppState]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    database.add_live_notification_channel(
        broadcaster_id="100", text_template="{broadcaster} is live!", target_channel="general"
    )
    state = _AppState(database)

    async def _by_ids(user_ids: list[str], app_state: object) -> dict[str, TwitchUserInfo]:
        return {user.id: user for user in _USERS.values() if user.id in user_ids}

    async def _by_logins(logins: list[str], app_state: object) -> dict[str, TwitchUserInfo]:
        return {login: _USERS[login] for login in logins if login in _USERS}

    async def _by_login(login: str, app_state: object) -> Optional[TwitchUserInfo]:
        return _USERS.get(login)

    async def _discord_channels(app_state: object) -> Optional[list[str]]:
        return state.discord_text_channels

    monkeypatch.setattr(admin, "get_twitch_user_info_by_ids", _by_ids)
    monkeypatch.setattr(admin, "get_twitch_user_info_by_logins", _by_logins)
    monkeypatch.setattr(admin, "get_twitch_user_by_login", _by_login)
    monkeypatch.setattr(admin, "get_available_discord_text_channels", _discord_channels)
    yield state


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


def _channels(app_state: _AppState) -> list[tuple[str, str, str]]:
    return sorted(
        (entry.broadcaster_id, entry.target_channel, entry.text_template)
        for entry in app_state.database.get_live_notification_channels()
    )


def _id(app_state: _AppState) -> int:
    return app_state.database.get_live_notification_channels()[0].id or 0


def test_page_lists_the_channels(client: TestClient) -> None:
    html = client.get("/admin/live-notifications").text

    [card] = find_all_by_test_id(html, "live-notification")
    assert card["data-search"] == "friend general {broadcaster} is live!"
    assert "to #general" in html


def test_page_shows_when_each_channel_was_last_live(client: TestClient, app_state: _AppState) -> None:
    app_state.database.add_live_notification_channel(broadcaster_id="200", text_template="x", target_channel="general")
    never_html: Final = client.get("/admin/live-notifications").text
    assert "Not seen live yet" in never_html
    assert "data-library-sort" in find_by_test_id(never_html, "live-notification-sort")

    now: Final = datetime.now(UTC)
    grace: Final = timedelta(minutes=3)
    three_days_ago: Final = now - timedelta(days=3)
    app_state.database.update_live_notification_channels_live_status(
        live_since_by_broadcaster_id={"200": three_days_ago - timedelta(hours=1)},
        now=three_days_ago,
        offline_grace=grace,
    )
    app_state.database.update_live_notification_channels_live_status(
        live_since_by_broadcaster_id={"100": now - timedelta(hours=1)}, now=now, offline_grace=grace
    )

    html: Final = client.get("/admin/live-notifications").text

    buddy_card, friend_card = find_all_by_test_id(html, "live-notification")
    assert friend_card["data-sort-name"] == "friend"
    assert buddy_card["data-sort-name"] == "buddy"
    assert float(friend_card["data-sort-last-live"] or 0) > float(buddy_card["data-sort-last-live"] or 0)
    assert "Live now" in html
    assert "Last live 3 days ago" in html


def test_unknown_twitch_users_are_shown_by_id(client: TestClient, app_state: _AppState) -> None:
    app_state.database.add_live_notification_channel(broadcaster_id="999", text_template="x", target_channel="general")

    html = client.get("/admin/live-notifications").text

    assert len(find_all_by_test_id(html, "live-notification")) == 2
    assert ">999</p>" in html


def test_lookup_api(client: TestClient) -> None:
    assert client.get("/admin/api/validate-twitch-user", params={"username": "@Buddy "}).json() == {
        "valid": True,
        "user_id": "200",
        "login": "buddy",
        "display_name": "Buddy",
        "profile_image_url": "/buddy.png",
    }
    assert client.get("/admin/api/validate-twitch-user", params={"username": "nobody"}).json()["valid"] is False


def test_new_editor_offers_the_discord_channels(client: TestClient) -> None:
    html = client.get("/admin/live-notifications/new", headers=_HTMX).text

    assert "data-twitch-lookup" in html
    assert 'data-requires-twitch-user=""' in html
    assert '<option value="stream-alerts">#stream-alerts</option>' in html
    assert "{broadcaster} is replaced with the channel" in html


def test_without_discord_the_channel_is_typed_in(client: TestClient, app_state: _AppState) -> None:
    app_state.discord_text_channels = None

    html = client.get("/admin/live-notifications/new", headers=_HTMX).text

    assert '<input class="input" type="text" id="live-notification-channel"' in html
    assert "Discord isn't reachable right now" in html


def test_add(client: TestClient, app_state: _AppState) -> None:
    response = client.post(
        "/admin/live-notifications/add",
        data={"broadcaster_name": "Buddy", "target_channel": "stream-alerts", "text_template": "Go!"},
        headers=_HTMX,
    )

    assert response.status_code == 200
    assert ("200", "stream-alerts", "Go!") in _channels(app_state)
    assert len(find_all_by_test_id(response.text, "live-notification")) == 2
    assert "Live notifications for Buddy added." in response.headers["HX-Trigger"]
    assert app_state.monitored_channels_changed.is_set()


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"broadcaster_name": ""}, "Enter a Twitch username."),
        ({"broadcaster_name": "nobody"}, "User not found."),
        ({"broadcaster_name": "friend"}, "Live notifications for Friend are already set up."),
        ({"target_channel": ""}, "Choose a channel."),
        ({"target_channel": "secret"}, "Choose a channel from the list."),
        ({"text_template": " "}, "Enter the message."),
    ],
)
def test_add_shows_inline_errors(client: TestClient, app_state: _AppState, data: dict[str, str], message: str) -> None:
    valid = {"broadcaster_name": "buddy", "target_channel": "general", "text_template": "Go!"}

    response = client.post("/admin/live-notifications/add", data=valid | data, headers=_HTMX)

    assert response.status_code == 422
    assert message in response.text
    assert len(_channels(app_state)) == 1
    assert not app_state.monitored_channels_changed.is_set()


def test_update(client: TestClient, app_state: _AppState) -> None:
    response = client.post(
        f"/admin/live-notifications/update/{_id(app_state)}",
        data={"target_channel": "stream-alerts", "text_template": "Live!"},
        headers=_HTMX,
    )

    assert response.status_code == 200
    assert _channels(app_state) == [("100", "stream-alerts", "Live!")]
    assert "Live notifications for Friend saved." in response.headers["HX-Trigger"]


def test_delete(client: TestClient, app_state: _AppState) -> None:
    response = client.post(f"/admin/live-notifications/delete/{_id(app_state)}", headers=_HTMX)

    assert response.status_code == 200
    assert _channels(app_state) == []
    assert "Live notifications for Friend deleted." in response.headers["HX-Trigger"]


def test_without_javascript(client: TestClient, app_state: _AppState) -> None:
    response = client.post(
        "/admin/live-notifications/add",
        data={"broadcaster_name": "buddy", "target_channel": "general", "text_template": "Go!"},
    )

    assert response.status_code == 303
    assert len(_channels(app_state)) == 2
