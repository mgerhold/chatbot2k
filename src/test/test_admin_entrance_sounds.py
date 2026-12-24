"""Tests for the admin's entrance sounds (/admin/entrance-sounds): adding with a Twitch user lookup and a file,
replacing the file, deleting, inline errors and the session reset."""

import re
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
        self.entrance_sound_handler = SimpleNamespace(reset_entrance_sounds_session=self._reset)

    def _reset(self) -> None:
        self.resets += 1


@pytest.fixture
def clips(tmp_path: Path) -> Path:
    directory = tmp_path / "clips"
    directory.mkdir()
    return directory


@pytest.fixture
def app_state(tmp_path: Path, clips: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_AppState]:
    monkeypatch.setattr(admin, "SOUNDBOARD_FILES_DIRECTORY", clips)

    async def _detect_extension(contents: bytes) -> Optional[str]:
        if contents.startswith(b"ID3"):
            return ".mp3"
        return ".webm" if contents.startswith(b"WEBM") else None

    async def _by_ids(user_ids: list[str], app_state: object) -> dict[str, TwitchUserInfo]:
        return {user.id: user for user in _USERS.values() if user.id in user_ids}

    async def _by_login(login: str, app_state: object) -> Optional[TwitchUserInfo]:
        return _USERS.get(login)

    monkeypatch.setattr(admin, "get_file_extension_by_mime_type", _detect_extension)
    monkeypatch.setattr(admin, "get_twitch_user_info_by_ids", _by_ids)
    monkeypatch.setattr(admin, "get_twitch_user_by_login", _by_login)

    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    (clips / "friend.mp3").write_bytes(b"ID3 friend")
    database.add_entrance_sound(twitch_user_id="100", filename="friend.mp3")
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


def _sounds(app_state: _AppState) -> dict[str, str]:
    return {entry.twitch_user_id: entry.filename for entry in app_state.database.get_all_entry_sounds()}


def test_page_lists_the_sounds_with_a_player(client: TestClient) -> None:
    html = client.get("/admin/entrance-sounds").text

    [card] = find_all_by_test_id(html, "entrance-sound")
    assert card["data-search"] == "friend"
    assert f'data-src="/{admin.RELATIVE_SOUNDBOARD_FILES_DIRECTORY.as_posix()}/friend.mp3"' in html
    assert 'aria-label="Play entrance sound of Friend"' in html
    assert "MP3 · Audio" in html
    assert 'data-dialog-open="reset-entrance-sounds-dialog"' in html


def test_unknown_twitch_users_are_shown_by_id(client: TestClient, app_state: _AppState) -> None:
    app_state.database.add_entrance_sound(twitch_user_id="999", filename="x.mp3")

    html = client.get("/admin/entrance-sounds").text

    assert len(find_all_by_test_id(html, "entrance-sound")) == 2
    assert ">999</p>" in html


def test_new_editor_has_the_lookup_and_the_file_field(client: TestClient) -> None:
    html = client.get("/admin/entrance-sounds/new", headers=_HTMX).text

    assert "data-twitch-lookup" in html
    assert 'data-requires-twitch-user=""' in html
    assert 'type="file"' in html
    assert 'hx-encoding="multipart/form-data"' in html


def test_edit_editor_shows_the_current_sound(client: TestClient) -> None:
    html = client.get("/admin/entrance-sounds/100/edit", headers=_HTMX).text

    assert "Edit entrance sound" in html
    assert "data-twitch-lookup" not in html
    assert "Replace with" in html
    # One form (#475; Apply and OK, #485): a new file is optional; closing with unsaved changes asks first.
    (form,) = find_all_by_test_id(html, "entrance-sound-form")
    assert form["hx-post"] == "/admin/entrance-sounds/100/update"
    assert "data-unsaved-warning" in form
    assert not re.search(r'type="file"[^>]*\brequired\b', html)
    assert "/admin/entrance-sounds/100/delete" in html


def test_editor_of_a_missing_sound_is_404(client: TestClient) -> None:
    assert client.get("/admin/entrance-sounds/999/edit", headers=_HTMX).status_code == 404


def test_add_saves_the_file_and_updates_the_list(client: TestClient, app_state: _AppState, clips: Path) -> None:
    response = client.post(
        "/admin/entrance-sounds/upload",
        data={"twitch_username": "@Buddy"},
        files={"file": ("buddy.webm", b"WEBM buddy", "video/webm")},
        headers=_HTMX,
    )

    assert response.status_code == 200
    assert response.headers["HX-Reswap"] == "none"
    assert "Entrance sound for Buddy added." in response.headers["HX-Trigger"]
    filename = _sounds(app_state)["200"]
    assert filename.endswith(".webm")
    assert (clips / filename).read_bytes() == b"WEBM buddy"
    assert len(find_all_by_test_id(response.text, "entrance-sound")) == 2
    assert 'hx-swap-oob="innerHTML"' in response.text


@pytest.mark.parametrize(
    ("username", "content", "field", "message"),
    [
        ("", b"ID3 x", "twitch_username", "Enter a Twitch username."),
        ("nobody", b"ID3 x", "twitch_username", "User not found."),
        ("friend", b"ID3 x", "twitch_username", "Friend already has an entrance sound."),
        ("buddy", b"nope", "file", "Unsupported file format."),
    ],
)
def test_add_shows_inline_errors(
    client: TestClient, app_state: _AppState, clips: Path, username: str, content: bytes, field: str, message: str
) -> None:
    response = client.post(
        "/admin/entrance-sounds/upload",
        data={"twitch_username": username},
        files={"file": ("clip.mp3", content, "audio/mpeg")},
        headers=_HTMX,
    )

    assert response.status_code == 422
    assert message in response.text
    assert 'aria-invalid="true"' in response.text
    assert find_by_test_id(response.text, "entrance-sound-editor") is not None
    assert set(_sounds(app_state)) == {"100"}
    assert sorted(path.name for path in clips.iterdir()) == ["friend.mp3"]
    if field == "twitch_username":
        assert f'value="{username}"' in response.text


def test_add_without_a_file_shows_an_inline_error(client: TestClient) -> None:
    response = client.post("/admin/entrance-sounds/upload", data={"twitch_username": "buddy"}, headers=_HTMX)

    assert response.status_code == 422
    assert "Choose an audio or video file." in response.text


def test_add_without_htmx_redirects_or_fails(client: TestClient) -> None:
    ok = client.post(
        "/admin/entrance-sounds/upload",
        data={"twitch_username": "buddy"},
        files={"file": ("clip.mp3", b"ID3 x", "audio/mpeg")},
    )
    assert ok.status_code == 303

    bad = client.post("/admin/entrance-sounds/upload", data={"twitch_username": "nobody"})
    assert bad.status_code == 400


def test_replace_swaps_the_file(client: TestClient, app_state: _AppState, clips: Path) -> None:
    response = client.post(
        "/admin/entrance-sounds/100/update",
        files={"file": ("new.mp3", b"ID3 new", "audio/mpeg")},
        headers=_HTMX,
    )

    assert response.status_code == 200
    assert "Entrance sound for Friend saved." in response.headers["HX-Trigger"]
    # The sheet comes back for the new file; the list is updated out of band.
    assert find_by_test_id(response.text, "entrance-sound-editor") is not None
    assert 'hx-swap-oob="innerHTML"' in response.text
    filename = _sounds(app_state)["100"]
    assert filename != "friend.mp3"
    assert (clips / filename).read_bytes() == b"ID3 new"
    assert not (clips / "friend.mp3").exists()


def test_saving_without_a_new_file_keeps_the_old_one(client: TestClient, app_state: _AppState) -> None:
    response = client.post("/admin/entrance-sounds/100/update", headers=_HTMX)

    assert response.status_code == 200
    assert response.headers["HX-Reswap"] == "none"
    assert _sounds(app_state) == {"100": "friend.mp3"}


def test_ok_closes_the_sheet_once_saved(client: TestClient) -> None:
    """#485: OK sends `close`, Apply doesn't; only a successful save with OK closes the sheet."""
    applied = client.post("/admin/entrance-sounds/100/update", headers=_HTMX)
    assert "closeDialogs" not in applied.headers["HX-Trigger"]

    response = client.post("/admin/entrance-sounds/100/update", data={"close": "1"}, headers=_HTMX)
    assert response.status_code == 200
    assert "closeDialogs" in response.headers["HX-Trigger"]

    failed = client.post(
        "/admin/entrance-sounds/100/update",
        data={"close": "1"},
        files={"file": ("notes.txt", b"not a clip", "text/plain")},
        headers=_HTMX,
    )
    assert failed.status_code == 422
    assert "closeDialogs" not in failed.headers.get("HX-Trigger", "")


def test_replace_with_a_bad_file_keeps_the_old_one(client: TestClient, app_state: _AppState, clips: Path) -> None:
    response = client.post(
        "/admin/entrance-sounds/100/update",
        files={"file": ("new.mp3", b"nope", "audio/mpeg")},
        headers=_HTMX,
    )

    assert response.status_code == 422
    assert "Unsupported file format." in response.text
    assert _sounds(app_state) == {"100": "friend.mp3"}
    assert (clips / "friend.mp3").exists()


def test_delete_removes_the_sound_and_its_file(client: TestClient, app_state: _AppState, clips: Path) -> None:
    response = client.post("/admin/entrance-sounds/100/delete", headers=_HTMX)

    assert response.status_code == 200
    assert "Entrance sound for Friend deleted." in response.headers["HX-Trigger"]
    assert _sounds(app_state) == {}
    assert not (clips / "friend.mp3").exists()
    assert find_all_by_test_id(response.text, "entrance-sound") == []


def test_delete_of_a_missing_sound_is_404(client: TestClient) -> None:
    assert client.post("/admin/entrance-sounds/999/delete", headers=_HTMX).status_code == 404


def test_reset_session_from_the_page(client: TestClient, app_state: _AppState) -> None:
    response = client.post("/moderation/entrance-sounds/reset-session", headers=_HTMX)

    assert response.status_code == 200
    assert app_state.resets == 1
    assert "closeDialogs" in response.headers["HX-Trigger"]
    assert (
        client.post("/moderation/entrance-sounds/reset-session").headers["location"].endswith("/admin/entrance-sounds")
    )
