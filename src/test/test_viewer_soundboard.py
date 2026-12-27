"""Tests for the viewer's soundboard page (/viewer/soundboard): suggesting, renaming and deleting pending clips, with
inline errors, with htmx and without JavaScript."""

import asyncio
import re
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Final
from typing import Optional

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_authenticated_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.routes import admin
from chatbot2k.routes import commands
from chatbot2k.routes import moderation
from chatbot2k.routes import viewer
from chatbot2k.translation_key import TranslationKey
from chatbot2k.types.commands import Command
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from chatbot2k.utils.soundboard import MAX_CLIP_NOTE_LENGTH
from test.html_helpers import find_all_by_test_id
from test.html_helpers import find_by_test_id

_VIEWER: Final = UserInfo(id="7", login="viewer", display_name="Viewer")
_HTMX: Final = {"HX-Request": "true"}


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    database.store_configuration_setting(ConfigurationSettingKind.MAX_PENDING_SOUNDBOARD_CLIPS, "3")
    database.store_configuration_setting(ConfigurationSettingKind.MAX_PENDING_SOUNDBOARD_CLIPS_PER_USER, "2")
    yield database


def _add_clip(database: Database, name: str, *, user_id: str = "7", filename: Optional[str] = None) -> int:
    database.add_pending_soundboard_clip(
        name=name,
        filename=filename or f"{name}.mp3",
        uploader_twitch_id=user_id,
        uploader_twitch_login=f"user{user_id}",
        uploader_twitch_display_name=f"User {user_id}",
        may_persist_uploader_info=False,
    )
    return next(clip.id or 0 for clip in database.get_all_pending_soundboard_clips() if clip.name == name)


def _names(database: Database, user_id: str = "7") -> list[str]:
    return sorted(clip.name for clip in database.get_pending_soundboard_clips_by_twitch_user_id(twitch_user_id=user_id))


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, database: Database) -> TestClient:
    async def _resolve_broadcaster_id(app_state: object, user_id: str) -> Optional[str]:
        return None

    async def _get_file_extension_by_mime_type(contents: bytes) -> Optional[str]:
        return None if contents == b"not audio" else ".mp3"

    monkeypatch.setattr(viewer, "resolve_broadcaster_id", _resolve_broadcaster_id)
    monkeypatch.setattr(viewer, "get_file_extension_by_mime_type", _get_file_extension_by_mime_type)
    monkeypatch.setattr(viewer, "SOUNDBOARD_FILES_DIRECTORY", tmp_path / "clips")

    app_state = SimpleNamespace(
        database=database,
        config=SimpleNamespace(twitch_channel="the_broadcaster", smtp_settings=object()),
        translations_manager=SimpleNamespace(
            get_translation={
                TranslationKey.SOUNDBOARD_CLIP_SUGGESTED: "New clip!",
                TranslationKey.SOUNDBOARD_CLIP_SUGGESTED_BY_USER: "New clip by {uploader}!",
            }.__getitem__
        ),
        command_queue=asyncio.Queue[Command](),
    )
    app = FastAPI()
    app.include_router(commands.router)
    app.include_router(admin.router)
    app.include_router(moderation.router)
    app.include_router(viewer.router)
    app.dependency_overrides[get_app_state] = lambda: app_state
    app.dependency_overrides[get_authenticated_user] = lambda: _VIEWER
    app.dependency_overrides[get_common_context] = lambda: CommonContext(
        bot_name="TestBot",
        author_name="Tester",
        copyright_year=2026,
        current_user=_VIEWER,
        profile_image_url=None,
        is_broadcaster=False,
        pending_clips_count=0,
        unread_notifications_count=0,
        total_notifications_count=0,
    )
    return TestClient(app, follow_redirects=False)


def _upload(
    client: TestClient,
    name: str = "boom",
    *,
    agree_terms: bool = True,
    contents: Optional[bytes] = b"fake audio",
    htmx: bool = True,
    note: Optional[str] = None,
) -> httpx2.Response:
    data = {"command_name": name}
    if note is not None:
        data["note"] = note
    if agree_terms:
        data["agree_terms"] = "on"
    return client.post(
        "/viewer/soundboard/upload",
        data=data,
        files={"file": ("boom.mp3", contents, "audio/mpeg")} if contents is not None else None,
        headers=_HTMX if htmx else {},
    )


def _oob(html: str, testid: str) -> bool:
    return find_by_test_id(html, testid).get("hx-swap-oob") == "true"


def _counter(html: str, testid: str) -> str:
    """The visible text of a counter card, e.g. "Your pending clips 1 / 2"."""
    find_by_test_id(html, testid)
    card = html.split(f'data-testid="{testid}"', 1)[1].split("</div>", 1)[0]
    return " ".join(re.sub(r"<[^>]+>", " ", card.split(">", 1)[1]).split())


def test_page_lists_only_the_viewers_clips_and_the_counters(client: TestClient, database: Database) -> None:
    _add_clip(database, "mine")
    _add_clip(database, "theirs", user_id="99")

    html = client.get("/viewer/soundboard").text

    assert len(find_all_by_test_id(html, "viewer-pending-clip")) == 1
    assert 'value="mine"' in html
    assert "theirs" not in html
    assert _counter(html, "own-pending-clips-counter") == "Your pending clips 1 / 2"
    assert _counter(html, "all-pending-clips-counter") == "All pending clips 2 / 3"


def test_page_shows_an_empty_state_without_clips(client: TestClient) -> None:
    html = client.get("/viewer/soundboard").text

    assert find_all_by_test_id(html, "viewer-pending-clip") == []
    assert "No clips waiting for review" in html


def test_upload_with_htmx_returns_a_fresh_form_and_updates_the_list(client: TestClient, database: Database) -> None:
    response = _upload(client, "!Boom ")

    assert response.status_code == 200
    html: str = response.text
    assert _names(database) == ["Boom"]
    # A fresh form, plus the list and the counters out of band.
    assert 'id="viewer-upload-section"' in html
    assert _oob(html, "viewer-pending-clips")
    assert _oob(html, "viewer-clip-counters")
    assert 'value="Boom"' in html
    assert '"toast"' in response.headers["HX-Trigger"]


def test_upload_without_javascript_redirects(client: TestClient, database: Database) -> None:
    response = _upload(client, htmx=False)

    assert response.status_code == 303
    assert _names(database) == ["boom"]


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"agree_terms": False}, "Accept the terms to suggest a clip."),
        ({"name": "  ! "}, "Enter a command name."),
        ({"contents": None}, "Choose an audio or video file."),
        ({"contents": b"not audio"}, "Unsupported file format."),
    ],
)
def test_upload_shows_inline_errors(
    client: TestClient, database: Database, tmp_path: Path, kwargs: dict[str, object], message: str
) -> None:
    response = _upload(client, **kwargs)  # type: ignore[arg-type]

    assert response.status_code == 422
    html: str = response.text
    assert message in html
    assert 'aria-invalid="true"' in html
    assert "hx-swap-oob" not in html
    assert _names(database) == []
    assert not (tmp_path / "clips").exists() or list((tmp_path / "clips").iterdir()) == []


def test_upload_keeps_the_entered_values_after_an_error(client: TestClient) -> None:
    html: str = _upload(client, "kept", contents=None).text

    assert 'value="kept"' in html
    assert 'name="agree_terms" value="on" required checked' in html


def test_upload_stores_the_note_trimmed(client: TestClient, database: Database) -> None:
    response = _upload(client, note="  It's from the <b>last</b> stream.\r\nRe-upload, louder now.  ")

    assert response.status_code == 200
    [clip] = database.get_pending_soundboard_clips_by_twitch_user_id(twitch_user_id="7")
    assert clip.note == "It's from the <b>last</b> stream.\nRe-upload, louder now."
    # The viewer's card shows it, escaped.
    assert "&lt;b&gt;last&lt;/b&gt;" in response.text
    assert "<b>last</b>" not in response.text


def test_upload_without_a_note_stores_none(client: TestClient, database: Database) -> None:
    _upload(client, note="   ")

    [clip] = database.get_pending_soundboard_clips_by_twitch_user_id(twitch_user_id="7")
    assert clip.note is None


def test_upload_rejects_a_note_that_is_too_long(client: TestClient, database: Database) -> None:
    response = _upload(client, note="x" * (MAX_CLIP_NOTE_LENGTH + 1))

    assert response.status_code == 422
    assert f"Keep the note to {MAX_CLIP_NOTE_LENGTH} characters." in response.text
    # The note is kept in the form.
    assert "x" * (MAX_CLIP_NOTE_LENGTH + 1) in response.text
    assert _names(database) == []


def test_upload_accepts_a_note_at_the_limit(client: TestClient, database: Database) -> None:
    assert _upload(client, note="x" * MAX_CLIP_NOTE_LENGTH).status_code == 200
    assert _names(database) == ["boom"]


def test_update_changes_and_removes_the_note(client: TestClient, database: Database) -> None:
    clip_id = _add_clip(database, "boom")

    response = client.post(
        f"/viewer/soundboard/update/{clip_id}", data={"command_name": "boom", "note": "New note"}, headers=_HTMX
    )
    assert response.status_code == 200
    assert "Note saved." in response.headers["HX-Trigger"]
    [clip] = database.get_pending_soundboard_clips_by_twitch_user_id(twitch_user_id="7")
    assert clip.note == "New note"

    response = client.post(f"/viewer/soundboard/update/{clip_id}", data={"command_name": "boom"}, headers=_HTMX)
    assert "Note removed." in response.headers["HX-Trigger"]
    [clip] = database.get_pending_soundboard_clips_by_twitch_user_id(twitch_user_id="7")
    assert clip.note is None


def test_update_rejects_a_note_that_is_too_long(client: TestClient, database: Database) -> None:
    clip_id = _add_clip(database, "boom")

    response = client.post(
        f"/viewer/soundboard/update/{clip_id}",
        data={"command_name": "renamed", "note": "x" * (MAX_CLIP_NOTE_LENGTH + 1)},
        headers=_HTMX,
    )

    assert response.status_code == 422
    assert f"Keep the note to {MAX_CLIP_NOTE_LENGTH} characters." in response.text
    # Nothing is saved, not even the valid name.
    assert _names(database) == ["boom"]


def test_upload_rejects_a_name_that_is_already_pending(client: TestClient, database: Database) -> None:
    _add_clip(database, "Boom", user_id="99")

    response = _upload(client, "boom")

    assert response.status_code == 422
    assert "!boom is already waiting for review" in response.text
    assert _names(database) == []


def test_upload_error_without_javascript_renders_the_whole_page(client: TestClient) -> None:
    response = _upload(client, agree_terms=False, htmx=False)

    assert response.status_code == 422
    html: str = response.text
    assert "<h1" in html
    assert "Accept the terms to suggest a clip." in html


def test_upload_form_is_disabled_at_the_personal_limit(client: TestClient, database: Database) -> None:
    _add_clip(database, "one")
    _add_clip(database, "two")

    html = client.get("/viewer/soundboard").text
    assert "You&#39;ve reached your limit" in html or "You've reached your limit" in html
    assert '<fieldset class="flex min-w-0 flex-col gap-4" disabled>' in html

    response = _upload(client, "three")
    assert response.status_code == 422
    assert "You can suggest more once the broadcaster has reviewed them." in response.text
    assert _names(database) == ["one", "two"]


def test_upload_form_is_disabled_when_the_queue_is_full(client: TestClient, database: Database) -> None:
    for name in ("a", "b", "c"):
        _add_clip(database, name, user_id="99")

    html = client.get("/viewer/soundboard").text

    assert "The review queue is full" in html


def test_rename_with_htmx_returns_the_card(client: TestClient, database: Database) -> None:
    clip_id = _add_clip(database, "old")

    response = client.post(
        f"/viewer/soundboard/update/{clip_id}",
        data={"command_name": "!new", "may_persist_uploader_info": "on"},
        headers=_HTMX,
    )

    assert response.status_code == 200
    [card] = find_all_by_test_id(response.text, "viewer-pending-clip")
    assert card["id"] == f"viewer-clip-{clip_id}"
    assert 'value="new"' in response.text
    assert _names(database) == ["new"]
    [clip] = database.get_pending_soundboard_clips_by_twitch_user_id(twitch_user_id="7")
    assert clip.may_persist_uploader_info
    assert "Renamed to !new." in response.headers["HX-Trigger"]


@pytest.mark.parametrize(
    ("name", "message"),
    [("", "Enter a command name."), ("TAKEN", "!TAKEN is already waiting for review")],
)
def test_rename_shows_inline_errors(client: TestClient, database: Database, name: str, message: str) -> None:
    clip_id = _add_clip(database, "old")
    _add_clip(database, "taken", user_id="99")

    response = client.post(f"/viewer/soundboard/update/{clip_id}", data={"command_name": name}, headers=_HTMX)

    assert response.status_code == 422
    assert message in response.text
    assert 'aria-invalid="true"' in response.text
    assert _names(database) == ["old"]


def test_rename_to_the_same_name_in_another_case_is_allowed(client: TestClient, database: Database) -> None:
    clip_id = _add_clip(database, "boom")

    response = client.post(f"/viewer/soundboard/update/{clip_id}", data={"command_name": "Boom"}, headers=_HTMX)

    assert response.status_code == 200
    assert _names(database) == ["Boom"]


def test_rename_without_javascript_redirects(client: TestClient, database: Database) -> None:
    clip_id = _add_clip(database, "old")

    response = client.post(f"/viewer/soundboard/update/{clip_id}", data={"command_name": "new"})

    assert response.status_code == 303
    assert _names(database) == ["new"]


def test_delete_with_htmx_updates_the_list_and_removes_the_file(
    client: TestClient, database: Database, tmp_path: Path
) -> None:
    clips = tmp_path / "clips"
    clips.mkdir()
    (clips / "gone.mp3").write_bytes(b"audio")
    clip_id = _add_clip(database, "gone")
    _add_clip(database, "stays")

    response = client.post(f"/viewer/soundboard/delete/{clip_id}", headers=_HTMX)

    assert response.status_code == 200
    assert _names(database) == ["stays"]
    assert not (clips / "gone.mp3").exists()
    assert _oob(response.text, "viewer-pending-clips")
    assert 'value="stays"' in response.text
    # The personal limit (2) is no longer reached, so the form is enabled again.
    assert 'id="viewer-upload-section"' in response.text
    assert "closeDialogs" in response.headers["HX-Trigger"]


def test_delete_without_reaching_a_limit_change_leaves_the_form_alone(client: TestClient, database: Database) -> None:
    clip_id = _add_clip(database, "gone")

    response = client.post(f"/viewer/soundboard/delete/{clip_id}", headers=_HTMX)

    assert response.status_code == 200
    assert 'id="viewer-upload-section"' not in response.text
    assert "No clips waiting for review" in response.text


def test_delete_without_javascript_redirects(client: TestClient, database: Database) -> None:
    clip_id = _add_clip(database, "gone")

    response = client.post(f"/viewer/soundboard/delete/{clip_id}")

    assert response.status_code == 303
    assert _names(database) == []


def test_other_users_clips_are_not_found(client: TestClient, database: Database) -> None:
    foreign = _add_clip(database, "theirs", user_id="99")

    assert (
        client.post(f"/viewer/soundboard/update/{foreign}", data={"command_name": "x"}, headers=_HTMX).status_code
        == 404
    )
    assert client.post(f"/viewer/soundboard/delete/{foreign}", headers=_HTMX).status_code == 404
    assert _names(database, "99") == ["theirs"]
