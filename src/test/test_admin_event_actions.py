"""Tests for the admin's raid event actions (/admin/event-actions): the action for all raiders and per streamer,
adding (with a Twitch user lookup), editing and deleting, with inline errors."""

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from typing import Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.database.engine import TwitchUserVariants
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


@dataclass
class _AppState:
    database: Database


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
    database.add_soundboard_command(
        name="Welcome",
        filename="welcome.mp3",
        uploader_twitch_id=None,
        uploader_twitch_login=None,
        uploader_twitch_display_name=None,
    )
    database.add_raid_event_action(
        twitch_user_id="100",
        chat_message_to_send="Hi {raider_name}!",
        soundboard_clip_to_play=None,
        should_shoutout=True,
    )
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


def _actions(app_state: _AppState) -> dict[Optional[str], tuple[Optional[str], Optional[str], bool]]:
    return {
        action.twitch_user_id: (action.chat_message_to_send, action.soundboard_clip_to_play, action.should_shoutout)
        for action in app_state.database.get_raid_event_actions()
    }


def _general_action(app_state: _AppState) -> None:
    app_state.database.add_raid_event_action(
        twitch_user_id=TwitchUserVariants.ALL_USERS,
        chat_message_to_send=None,
        soundboard_clip_to_play="Welcome",
        should_shoutout=False,
    )


def _id_of(app_state: _AppState, twitch_user_id: Optional[str]) -> int:
    return next(a.id or 0 for a in app_state.database.get_raid_event_actions() if a.twitch_user_id == twitch_user_id)


def test_page_without_a_general_action_offers_to_add_one(client: TestClient) -> None:
    html = client.get("/admin/event-actions").text

    assert find_by_test_id(html, "event-action-general-placeholder") is not None
    assert "/admin/event-actions/new?entry_type=general" in html
    [card] = find_all_by_test_id(html, "event-action")
    assert card["data-search"] == "friend hi {raider_name}! shoutout"


def test_page_with_a_general_action_lists_it_first(client: TestClient, app_state: _AppState) -> None:
    _general_action(app_state)

    html = client.get("/admin/event-actions").text

    assert find_all_by_test_id(html, "event-action-general-placeholder") == []
    general, friend = find_all_by_test_id(html, "event-action")
    assert general["data-search"] == "all raiders !welcome"
    assert str(friend["data-search"]).startswith("friend ")


def test_unknown_twitch_users_are_shown_by_id(client: TestClient, app_state: _AppState) -> None:
    app_state.database.add_raid_event_action(
        twitch_user_id="999", chat_message_to_send="x", soundboard_clip_to_play=None, should_shoutout=False
    )

    html = client.get("/admin/event-actions").text

    assert len(find_all_by_test_id(html, "event-action")) == 2
    assert ">999</p>" in html


@pytest.mark.parametrize(
    ("entry_type", "title", "has_lookup"),
    [("general", "Add action for all raiders", False), ("specific", "Add action for a streamer", True)],
)
def test_new_editor(client: TestClient, entry_type: str, title: str, has_lookup: bool) -> None:
    html = client.get("/admin/event-actions/new", params={"entry_type": entry_type}, headers=_HTMX).text

    assert title in html
    assert ("data-twitch-lookup" in html) == has_lookup
    assert f'name="entry_type" value="{entry_type}"' in html
    assert '<option value="!Welcome"></option>' in html


def test_edit_editor_shows_the_saved_values(client: TestClient, app_state: _AppState) -> None:
    html = client.get(f"/admin/event-actions/{_id_of(app_state, '100')}/edit", headers=_HTMX).text

    assert "Edit raid action" in html
    assert "Hi {raider_name}!</textarea>" in html
    assert 'id="event-action-shoutout" name="should_shoutout" value="on" checked' in html
    assert "the action for all raiders is used instead" in html
    assert client.get("/admin/event-actions/999/edit", headers=_HTMX).status_code == 404


def test_add_a_general_action(client: TestClient, app_state: _AppState) -> None:
    response = client.post(
        "/admin/event-actions/add",
        data={"entry_type": "general", "soundboard_clip": "!welcome"},
        headers=_HTMX,
    )

    assert response.status_code == 200
    assert response.headers["HX-Reswap"] == "none"
    assert "Raid action for all raiders added." in response.headers["HX-Trigger"]
    # The clip's name is stored as it is spelled in the soundboard.
    assert _actions(app_state)[None] == (None, "Welcome", False)
    assert 'hx-swap-oob="innerHTML"' in response.text
    assert len(find_all_by_test_id(response.text, "event-action")) == 2


def test_add_a_streamer_action(client: TestClient, app_state: _AppState) -> None:
    response = client.post(
        "/admin/event-actions/add",
        data={
            "entry_type": "specific",
            "twitch_username": "@Buddy",
            "chat_message": " Welcome! ",
            "should_shoutout": "on",
        },
        headers=_HTMX,
    )

    assert response.status_code == 200
    assert "Raid action for Buddy added." in response.headers["HX-Trigger"]
    assert _actions(app_state)["200"] == ("Welcome!", None, True)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"entry_type": "specific", "twitch_username": "buddy"}, "Choose at least one action"),
        ({"entry_type": "specific", "twitch_username": "", "should_shoutout": "on"}, "Enter a Twitch username."),
        ({"entry_type": "specific", "twitch_username": "nobody", "should_shoutout": "on"}, "User not found."),
        (
            {"entry_type": "specific", "twitch_username": "friend", "should_shoutout": "on"},
            "There already is an action for Friend. Edit it instead.",
        ),
        ({"entry_type": "specific", "twitch_username": "buddy", "soundboard_clip": "!nope"}, "no clip called !nope"),
    ],
)
def test_add_shows_inline_errors(client: TestClient, app_state: _AppState, data: dict[str, str], message: str) -> None:
    response = client.post("/admin/event-actions/add", data=data, headers=_HTMX)

    assert response.status_code == 422
    assert message in response.text.replace("&#39;", "'")
    assert 'aria-invalid="true"' in response.text
    assert find_by_test_id(response.text, "event-action-editor") is not None
    assert set(_actions(app_state)) == {"100"}


def test_only_one_general_action(client: TestClient, app_state: _AppState) -> None:
    _general_action(app_state)

    response = client.post(
        "/admin/event-actions/add", data={"entry_type": "general", "should_shoutout": "on"}, headers=_HTMX
    )

    assert response.status_code == 422
    assert "There already is an action for all raiders." in response.text


def test_add_without_htmx_redirects_or_fails(client: TestClient) -> None:
    ok = client.post("/admin/event-actions/add", data={"entry_type": "general", "should_shoutout": "on"})
    assert ok.status_code == 303

    bad = client.post("/admin/event-actions/add", data={"entry_type": "specific", "twitch_username": "nobody"})
    assert bad.status_code == 400


def test_update_saves_the_changes(client: TestClient, app_state: _AppState) -> None:
    response = client.post(
        f"/admin/event-actions/update/{_id_of(app_state, '100')}",
        data={"chat_message": "", "soundboard_clip": "welcome"},
        headers=_HTMX,
    )

    assert response.status_code == 200
    assert "Raid action for Friend saved." in response.headers["HX-Trigger"]
    assert _actions(app_state)["100"] == (None, "Welcome", False)


def test_update_requires_an_action(client: TestClient, app_state: _AppState) -> None:
    response = client.post(f"/admin/event-actions/update/{_id_of(app_state, '100')}", data={}, headers=_HTMX)

    assert response.status_code == 422
    assert "Choose at least one action" in response.text
    assert _actions(app_state)["100"] == ("Hi {raider_name}!", None, True)


def test_delete(client: TestClient, app_state: _AppState) -> None:
    _general_action(app_state)

    response = client.post(f"/admin/event-actions/delete/{_id_of(app_state, None)}", headers=_HTMX)

    assert response.status_code == 200
    assert "Raid action for all raiders deleted." in response.headers["HX-Trigger"]
    assert set(_actions(app_state)) == {"100"}
    assert find_by_test_id(response.text, "event-action-general-placeholder") is not None
    assert client.post("/admin/event-actions/delete/999", headers=_HTMX).status_code == 404
