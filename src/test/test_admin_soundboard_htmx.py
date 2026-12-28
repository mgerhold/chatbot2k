"""Tests for managing soundboard clips with htmx (/admin/soundboard): uploading, renaming and deleting without a
page reload, with inline errors (422), toasts and the events that keep the page up to date."""

import json
import re
from collections.abc import Iterator
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Final
from typing import Optional

import pytest
from fastapi import FastAPI
from fastapi import HTTPException
from fastapi import UploadFile
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.routes import admin
from chatbot2k.routes import commands as commands_routes
from chatbot2k.routes import moderation
from chatbot2k.routes import viewer
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from chatbot2k.utils import soundboard as soundboard_utils
from test.html_helpers import find_all_by_test_id
from test.roles_fakes import MODERATORS_ID
from test.roles_fakes import fake_roles
from test.roles_fakes import seed_builtin_roles
from test.web_access_fakes import grant_all_to_broadcaster

_BROADCASTER: Final = UserInfo(id="1", login="streamer", display_name="Streamer")
_HTMX: Final = {"HX-Request": "true"}


class _AppState:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.is_soundboard_enabled = True
        # Who may play each clip (#505, R7), with fake Twitch and Discord sources.
        self.roles = fake_roles(database).roles

    @property
    def command_handlers(self) -> list[SimpleNamespace]:
        return [SimpleNamespace(name="hello")] + [
            SimpleNamespace(name=command.name) for command in self.database.get_soundboard_commands()
        ]

    def reload_command_handlers(self) -> None:
        pass


@pytest.fixture
def app_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_AppState]:
    clips_directory = tmp_path / "clips"
    clips_directory.mkdir()
    monkeypatch.setattr(admin, "SOUNDBOARD_FILES_DIRECTORY", clips_directory)
    monkeypatch.setattr(soundboard_utils, "SOUNDBOARD_FILES_DIRECTORY", clips_directory)

    async def _detect_extension(contents: bytes) -> Optional[str]:
        return ".mp3" if contents.startswith(b"ID3") else None

    monkeypatch.setattr(admin, "get_file_extension_by_mime_type", _detect_extension)

    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    seed_builtin_roles(database)
    (clips_directory / "bonk.mp3").write_bytes(b"ID3 bonk")
    database.add_soundboard_command(
        name="bonk",
        filename="bonk.mp3",
        uploader_twitch_id="2",
        uploader_twitch_login="viewer",
        uploader_twitch_display_name="Viewer",
    )
    yield _AppState(database)


def _make_client(app_state: _AppState) -> TestClient:
    app = FastAPI()
    app.include_router(admin.router)
    app.include_router(moderation.router)
    app.include_router(viewer.router)
    app.include_router(commands_routes.router)
    app.dependency_overrides[get_app_state] = lambda: app_state
    app.dependency_overrides[get_broadcaster_user] = lambda: _BROADCASTER
    grant_all_to_broadcaster(app)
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


def _events(headers: Mapping[str, str]) -> dict[str, object]:
    return json.loads(headers["HX-Trigger"])


def _names(app_state: _AppState) -> list[str]:
    return sorted(command.name for command in app_state.database.get_soundboard_commands())


def test_page_shows_the_library(app_state: _AppState) -> None:
    response = _make_client(app_state).get("/admin/soundboard")

    assert response.status_code == 200
    rows = find_all_by_test_id(response.text, "soundboard-clip")
    assert [row["data-search"] for row in rows] == ["bonk viewer"]
    assert '<script type="application/json" id="existing-commands">["bonk", "hello"]</script>' in response.text


def test_upload_adds_the_clip_to_the_library(app_state: _AppState) -> None:
    response = _make_client(app_state).post(
        "/admin/soundboard/upload",
        data={"command_name": "!airhorn", "variant": "sheet", "show_uploader": "on"},
        files={"file": ("airhorn.mp3", b"ID3 airhorn", "audio/mpeg")},
        headers=_HTMX,
    )

    assert response.status_code == 200
    assert _names(app_state) == ["airhorn", "bonk"]
    # The empty form comes back, and the new row is added to the top of the library.
    assert 'id="upload-sheet-form"' in response.text
    assert 'hx-swap-oob="afterbegin:#clip-rows"' in response.text
    assert [row["data-search"] for row in find_all_by_test_id(response.text, "soundboard-clip")] == ["airhorn streamer"]
    events = _events(response.headers)
    assert events["commandNamesChanged"] == {"added": ["airhorn"], "removed": []}
    assert "closeDialogs" in events


def _uploader_of(app_state: _AppState, name: str) -> tuple[Optional[str], Optional[str], Optional[str]]:
    command = next(command for command in app_state.database.get_soundboard_commands() if command.name == name)
    return command.uploader_twitch_id, command.uploader_twitch_login, command.uploader_twitch_display_name


def test_upload_form_offers_to_show_the_broadcasters_name_by_default(app_state: _AppState) -> None:
    response = _make_client(app_state).get("/admin/soundboard")

    checkboxes = re.findall(r'<input type="checkbox" id="upload-(?:inline|sheet)-show-uploader"[^>]*>', response.text)
    assert len(checkboxes) == 2
    assert all('name="show_uploader"' in checkbox and " checked" in checkbox for checkbox in checkboxes)
    assert "your display name (Streamer) is shown publicly" in response.text


@pytest.mark.parametrize(
    ("show_uploader", "expected_uploader"),
    [(True, ("1", "streamer", "Streamer")), (False, (None, None, None))],
)
def test_upload_stores_the_broadcaster_as_uploader_only_if_wanted(
    app_state: _AppState, show_uploader: bool, expected_uploader: tuple[Optional[str], Optional[str], Optional[str]]
) -> None:
    form: Final = {"command_name": "airhorn", "variant": "inline"} | ({"show_uploader": "on"} if show_uploader else {})
    response = _make_client(app_state).post(
        "/admin/soundboard/upload",
        data=form,
        files={"file": ("airhorn.mp3", b"ID3 airhorn", "audio/mpeg")},
        headers=_HTMX,
    )

    assert response.status_code == 200
    assert _uploader_of(app_state, "airhorn") == expected_uploader
    # The form comes back empty, with the checkbox checked again.
    assert re.search(r'id="upload-inline-show-uploader"[^>]* checked', response.text)


def test_invalid_upload_keeps_the_unchecked_name_checkbox(app_state: _AppState) -> None:
    response = _make_client(app_state).post(
        "/admin/soundboard/upload",
        data={"command_name": "hello", "variant": "inline"},
        files={"file": ("clip.mp3", b"ID3 x", "audio/mpeg")},
        headers=_HTMX,
    )

    assert response.status_code == 422
    checkbox = re.search(r'<input type="checkbox" id="upload-inline-show-uploader"[^>]*>', response.text)
    assert checkbox is not None and " checked" not in checkbox.group(0)


@pytest.mark.parametrize(
    ("command_name", "file_contents", "expected_error"),
    [
        ("hello", b"ID3 x", "!hello already exists. Choose another name."),
        ("", b"ID3 x", "Enter a command name."),
        ("bonk(", b"ID3 x", "!bonk( isn&#39;t a valid regular expression."),
        ("new", b"not audio", "Unsupported file format. Use MP3, WAV, OGG, FLAC, AAC, M4A, MP4, WEBM."),
    ],
)
def test_invalid_upload_returns_the_form_with_the_error(
    app_state: _AppState, command_name: str, file_contents: bytes, expected_error: str
) -> None:
    response = _make_client(app_state).post(
        "/admin/soundboard/upload",
        data={"command_name": command_name, "variant": "inline"},
        files={"file": ("clip.mp3", file_contents, "audio/mpeg")},
        headers=_HTMX,
    )

    assert response.status_code == 422
    assert expected_error in response.text
    assert f'value="{command_name}"' in response.text
    assert _names(app_state) == ["bonk"]


def test_too_large_upload_shows_the_error_at_the_file(app_state: _AppState, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _too_large(file: UploadFile) -> bytes:
        raise HTTPException(status_code=413, detail="The file is too large (max. 25 MB).")

    monkeypatch.setattr(admin, "read_uploaded_clip", _too_large)

    response = _make_client(app_state).post(
        "/admin/soundboard/upload",
        data={"command_name": "big"},
        files={"file": ("big.mp3", b"ID3", "audio/mpeg")},
        headers=_HTMX,
    )

    assert response.status_code == 422
    assert "The file is too large (max. 25 MB)." in response.text


def test_editor_shows_rename_volume_and_delete(app_state: _AppState) -> None:
    response = _make_client(app_state).get("/admin/soundboard/edit/BONK")

    assert response.status_code == 200
    assert "Edit !bonk" in response.text
    assert 'data-original-name="bonk"' in response.text
    # One form for the name and the volume (#475; Apply and OK, #485); closing it with unsaved changes asks first.
    (form,) = find_all_by_test_id(response.text, "clip-editor-form")
    assert form["hx-post"] == "/admin/soundboard/update/bonk"
    assert "data-unsaved-warning" in form
    assert 'name="volume_db"' in response.text
    assert "data-save-url" not in response.text
    assert "Save name" not in response.text
    assert "Delete !bonk?" in response.text


def _volume(app_state: _AppState, name: str) -> float:
    return next(c.volume for c in app_state.database.get_soundboard_commands() if c.name == name)


def test_the_volume_is_saved_with_the_sheet(app_state: _AppState) -> None:
    client = _make_client(app_state)
    old_row_id = find_all_by_test_id(client.get("/admin/soundboard").text, "soundboard-clip")[0]["id"]

    response = client.post(
        "/admin/soundboard/update/bonk", data={"command_name": "bonk", "volume_db": "-20"}, headers=_HTMX
    )

    assert response.status_code == 200
    assert _volume(app_state, "bonk") == pytest.approx(0.1)
    # Not renamed: the sheet stays as it is, only the clip's row in the library is replaced.
    assert response.headers["HX-Reswap"] == "none"
    assert f'hx-swap-oob="outerHTML:#{old_row_id}"' in response.text
    events = _events(response.headers)
    assert "changesSaved" in events
    assert events["toast"] == {"kind": "success", "message": "!bonk saved."}


def test_who_may_play_the_clip_is_saved_with_the_sheet(app_state: _AppState) -> None:
    """#505, R7: the clip's audience; a role that doesn't exist saves nothing, and renaming keeps the audience."""
    client = _make_client(app_state)
    editor = client.get("/admin/soundboard/edit/bonk").text
    assert 'name="audience"' in editor and '<option value="none" selected>Everyone (no restriction)</option>' in editor

    refused = client.post(
        "/admin/soundboard/update/bonk", data={"command_name": "bonk2", "audience": "role:99"}, headers=_HTMX
    )
    assert refused.status_code == 422
    assert "doesn&#39;t exist anymore" in refused.text
    assert [command.name for command in app_state.database.get_soundboard_commands()] == ["bonk"]

    saved = client.post(
        "/admin/soundboard/update/bonk",
        data={"command_name": "bonk2", "audience": f"role:{MODERATORS_ID}"},
        headers=_HTMX,
    )
    assert saved.status_code == 200
    assert f'<option value="role:{MODERATORS_ID}" selected>' in saved.text
    audiences = {row.command_key: (row.kind, row.role_id) for row in app_state.database.get_command_audiences()}
    assert audiences["command.bonk2"] == ("role", MODERATORS_ID) and "command.bonk" not in audiences


def test_ok_closes_the_sheet_once_saved(app_state: _AppState) -> None:
    """#485: OK sends `close`, Apply doesn't; only a successful save with OK closes the sheet."""
    client = _make_client(app_state)

    applied = client.post("/admin/soundboard/update/bonk", data={"command_name": "bonk"}, headers=_HTMX)
    assert "closeDialogs" not in _events(applied.headers)

    for data in ({"command_name": "bonk", "close": "1"}, {"command_name": "bonk3", "close": "1"}):
        response = client.post(f"/admin/soundboard/update/{_names(app_state)[0]}", data=data, headers=_HTMX)
        assert response.status_code == 200
        assert "closeDialogs" in _events(response.headers)
    assert _names(app_state) == ["bonk3"]

    failed = client.post("/admin/soundboard/update/bonk3", data={"command_name": "hello", "close": "1"}, headers=_HTMX)
    assert failed.status_code == 422
    assert "HX-Trigger" not in failed.headers


def test_the_sheet_has_apply_and_ok(app_state: _AppState) -> None:
    html = _make_client(app_state).get("/admin/soundboard/edit/bonk", headers=_HTMX).text
    (form,) = find_all_by_test_id(html, "clip-editor-form")
    assert form["hx-disabled-elt"] == "find [data-sheet-apply], find [data-sheet-ok]"
    assert re.search(r'<button type="submit" class="btn btn-secondary"[^>]*data-sheet-apply', html)
    assert re.search(r'<button type="submit" class="btn btn-primary"[^>]*name="close"[^>]*value="1"', html)
    assert ">Save<" not in html


def test_an_untouched_fader_keeps_the_saved_volume(app_state: _AppState) -> None:
    """The fader shows the saved volume rounded to its steps; saving the sheet doesn't round the volume."""
    app_state.database.update_soundboard_command_volume(name="bonk", volume=0.65)
    client = _make_client(app_state)
    position = re.search(r'value="([^"]+)" name="volume_db"', client.get("/admin/soundboard/edit/bonk").text)
    assert position is not None

    client.post("/admin/soundboard/update/bonk", data={"command_name": "bonk", "volume_db": position[1]}, headers=_HTMX)

    assert _volume(app_state, "bonk") == 0.65


def test_a_name_that_cant_be_used_saves_nothing_and_keeps_the_unsaved_volume(app_state: _AppState) -> None:
    response = _make_client(app_state).post(
        "/admin/soundboard/update/bonk", data={"command_name": "hello", "volume_db": "-20"}, headers=_HTMX
    )

    assert response.status_code == 422
    assert _volume(app_state, "bonk") == 1.0
    assert 'value="-20.0" name="volume_db"' in response.text
    assert 'data-dirty="true"' in response.text


def test_rename_replaces_the_row_and_updates_the_names(app_state: _AppState) -> None:
    client = _make_client(app_state)
    old_row_id = find_all_by_test_id(client.get("/admin/soundboard").text, "soundboard-clip")[0]["id"]

    response = client.post("/admin/soundboard/update/bonk", data={"command_name": "!Bonk2"}, headers=_HTMX)

    assert response.status_code == 200
    assert _names(app_state) == ["bonk2"]
    assert "Edit !bonk2" in response.text
    assert f'hx-swap-oob="outerHTML:#{old_row_id}"' in response.text
    assert _events(response.headers)["commandNamesChanged"] == {"added": ["bonk2"], "removed": ["bonk"]}


def test_rename_to_a_taken_name_keeps_the_input(app_state: _AppState) -> None:
    response = _make_client(app_state).post(
        "/admin/soundboard/update/bonk", data={"command_name": "hello"}, headers=_HTMX
    )

    assert response.status_code == 422
    assert "!hello already exists. Choose another name." in response.text
    assert 'value="hello"' in response.text
    assert _names(app_state) == ["bonk"]


def test_rename_to_an_invalid_regular_expression_keeps_the_name(app_state: _AppState) -> None:
    response = _make_client(app_state).post(
        "/admin/soundboard/update/bonk", data={"command_name": "bonk[s"}, headers=_HTMX
    )

    assert response.status_code == 422
    assert "!bonk[s isn&#39;t a valid regular expression." in response.text
    assert _names(app_state) == ["bonk"]


def test_rename_to_a_regular_expression(app_state: _AppState) -> None:
    response = _make_client(app_state).post(
        "/admin/soundboard/update/bonk", data={"command_name": "bonk(s|ed)?"}, headers=_HTMX
    )

    assert response.status_code == 200
    assert _names(app_state) == ["bonk(s|ed)?"]


def test_a_clip_named_by_a_regular_expression_can_be_edited_and_deleted(app_state: _AppState) -> None:
    # "?" (and "#") would end the URL path if the name weren't escaped in the clip's URLs.
    client = _make_client(app_state)
    client.post("/admin/soundboard/update/bonk", data={"command_name": "bonk(s|ed)?"}, headers=_HTMX)
    escaped = "bonk%28s%7Ced%29%3F"

    page = client.get("/admin/soundboard").text
    assert f'hx-get="/admin/soundboard/edit/{escaped}"' in page
    editor = client.get(f"/admin/soundboard/edit/{escaped}", headers=_HTMX)
    assert editor.status_code == 200
    assert "Edit !bonk(s|ed)?" in editor.text
    assert f'hx-post="/admin/soundboard/update/{escaped}"' in editor.text
    saved = client.post(
        f"/admin/soundboard/update/{escaped}",
        data={"command_name": "bonk(s|ed)?", "volume_db": "-6"},
        headers=_HTMX,
    )
    assert saved.status_code == 200
    assert client.post(f"/admin/soundboard/delete/{escaped}", headers=_HTMX).status_code == 200
    assert _names(app_state) == []


def test_editor_explains_regular_expressions(app_state: _AppState) -> None:
    response = _make_client(app_state).get("/admin/soundboard/edit/bonk")

    assert "The name can also be a regular expression" in response.text
    assert "bonk(s|ed)?" in response.text


def test_delete_removes_the_clip_and_its_file(app_state: _AppState) -> None:
    response = _make_client(app_state).post("/admin/soundboard/delete/bonk", headers=_HTMX)

    assert response.status_code == 200
    assert response.text == ""
    assert _names(app_state) == []
    assert not (admin.SOUNDBOARD_FILES_DIRECTORY / "bonk.mp3").exists()
    events = _events(response.headers)
    assert events["commandNamesChanged"] == {"added": [], "removed": ["bonk"]}
    assert events["toast"] == {"kind": "success", "message": "!bonk deleted."}


def test_deleting_a_missing_clip_just_removes_the_row(app_state: _AppState) -> None:
    response = _make_client(app_state).post("/admin/soundboard/delete/gone", headers=_HTMX)

    assert response.status_code == 200
    assert _events(response.headers)["toast"] == {"kind": "info", "message": "!gone was already deleted."}


def test_without_htmx_rename_redirects_back(app_state: _AppState) -> None:
    response = _make_client(app_state).post("/admin/soundboard/update/bonk", data={"command_name": "boing"})

    assert response.status_code == 303
    assert _names(app_state) == ["boing"]
