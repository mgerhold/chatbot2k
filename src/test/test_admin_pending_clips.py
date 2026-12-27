"""Tests for reviewing pending clips (/admin/pending-clips): the page, approving and rejecting with htmx (card
removed, toast, updated counts), inline errors when approving fails, and the fallback without htmx."""

import json
from collections.abc import Iterator
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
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
from chatbot2k.routes import moderation
from chatbot2k.routes import viewer
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from test.html_helpers import find_all_by_test_id

_BROADCASTER: Final = UserInfo(id="1", login="streamer", display_name="Streamer")
_HTMX: Final = {"HX-Request": "true"}


class _AppState:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.config = SimpleNamespace(twitch_channel="streamer", smtp_settings=None)
        self.reloads = 0

    @property
    def command_handlers(self) -> list[SimpleNamespace]:
        return [SimpleNamespace(name="Hello")] + [
            SimpleNamespace(name=command.name) for command in self.database.get_soundboard_commands()
        ]

    def reload_command_handlers(self) -> None:
        self.reloads += 1


@pytest.fixture
def app_state(tmp_path: Path) -> Iterator[_AppState]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    for index, (name, filename) in enumerate([("airhorn", "a.mp3"), ("hello", "b.webm"), ("old", "c.mov")]):
        database.add_pending_soundboard_clip(
            name=name,
            filename=filename,
            uploader_twitch_id=str(100 + index),
            uploader_twitch_login=f"viewer{index}",
            uploader_twitch_display_name=f"Viewer{index}",
            may_persist_uploader_info=index == 0,
            note="From <i>yesterday's</i> stream.\nPlease approve!" if index == 0 else None,
        )
    yield _AppState(database)


def _make_client(app_state: _AppState) -> TestClient:
    app = FastAPI()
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
        pending_clips_count=len(app_state.database.get_all_pending_soundboard_clips()),
        unread_notifications_count=0,
        total_notifications_count=0,
    )
    return TestClient(app, follow_redirects=False)


def _clip_id(app_state: _AppState, name: str) -> int:
    clip_id = next(clip.id for clip in app_state.database.get_all_pending_soundboard_clips() if clip.name == name)
    assert clip_id is not None
    return clip_id


def _events(headers: Mapping[str, str]) -> dict[str, object]:
    return json.loads(headers["HX-Trigger"])


def test_page_lists_the_clips_oldest_first_with_players(app_state: _AppState) -> None:
    response = _make_client(app_state).get("/admin/pending-clips")

    assert response.status_code == 200
    cards = find_all_by_test_id(response.text, "pending-clip")
    assert [card["id"] for card in cards] == [
        f"pending-clip-{_clip_id(app_state, name)}" for name in ("airhorn", "hello", "old")
    ]
    assert 'data-media="audio"' in response.text
    assert 'data-media="video"' in response.text
    # .mov can't be played by every browser: it's offered as a file instead.
    assert 'href="/static/soundboard/c.mov"' in response.text
    assert "Name visible after approval" in response.text
    assert "Name deleted after approval" in response.text
    assert '<script type="application/json" id="existing-commands">["hello"]</script>' in response.text


def test_the_uploaders_note_is_shown_escaped(app_state: _AppState) -> None:
    response = _make_client(app_state).get("/admin/pending-clips")

    # Only the clip with a note shows one.
    assert len(find_all_by_test_id(response.text, "pending-clip-note")) == 1
    airhorn_card = response.text.split(f'id="pending-clip-{_clip_id(app_state, "airhorn")}"')[1].split("</article>")[0]
    assert 'data-testid="pending-clip-note"' in airhorn_card
    assert "From &lt;i&gt;yesterday&#39;s&lt;/i&gt; stream.\nPlease approve!" in airhorn_card
    assert "<i>yesterday" not in response.text


def test_name_that_is_already_a_command_shows_the_warning(app_state: _AppState) -> None:
    response = _make_client(app_state).get("/admin/pending-clips")

    hello_card = response.text.split(f'id="pending-clip-{_clip_id(app_state, "hello")}"')[1].split("</article>")[0]
    assert 'data-state="warning"' in hello_card
    assert "data-name-warning\n" in hello_card or "data-name-warning " in hello_card
    assert "A command with this name already exists!" in hello_card


def test_approving_with_htmx_removes_the_card_and_updates_the_counts(app_state: _AppState) -> None:
    clip_id = _clip_id(app_state, "airhorn")

    response = _make_client(app_state).post(
        f"/moderation/pending-clips/approve/{clip_id}", data={"command_name": "!Airhorn "}, headers=_HTMX
    )

    assert response.status_code == 200
    assert response.text == ""
    events = _events(response.headers)
    assert events["pendingClipsChanged"] == {"count": 2}
    assert events["commandNamesChanged"] == {"added": ["airhorn"], "removed": []}
    assert events["toast"] == {
        "kind": "success",
        "title": "!Airhorn approved",
        "message": "It's on the soundboard now.",
    }
    assert [command.name for command in app_state.database.get_soundboard_commands()] == ["Airhorn"]
    assert app_state.reloads == 1
    # The uploader is notified.
    assert len(app_state.database.get_notifications(twitch_user_id="100")) == 1


def test_approving_a_taken_name_returns_the_card_with_the_error(app_state: _AppState) -> None:
    clip_id = _clip_id(app_state, "hello")

    response = _make_client(app_state).post(
        f"/moderation/pending-clips/approve/{clip_id}", data={"command_name": "hello"}, headers=_HTMX
    )

    assert response.status_code == 422
    assert "Approval failed" in response.text
    assert "!hello already exists. Choose another name." in response.text
    assert 'data-name="hello2"' in response.text
    assert len(app_state.database.get_all_pending_soundboard_clips()) == 3


def test_approving_without_a_name_keeps_the_card(app_state: _AppState) -> None:
    clip_id = _clip_id(app_state, "airhorn")

    response = _make_client(app_state).post(
        f"/moderation/pending-clips/approve/{clip_id}", data={"command_name": "  "}, headers=_HTMX
    )

    assert response.status_code == 422
    assert "Enter a command name." in response.text


def test_approving_with_an_invalid_regular_expression_keeps_the_card(app_state: _AppState) -> None:
    clip_id = _clip_id(app_state, "airhorn")

    response = _make_client(app_state).post(
        f"/moderation/pending-clips/approve/{clip_id}", data={"command_name": "air(horn"}, headers=_HTMX
    )

    assert response.status_code == 422
    assert "!air(horn isn&#39;t a valid regular expression." in response.text
    assert len(app_state.database.get_all_pending_soundboard_clips()) == 3


def test_rejecting_the_last_clip_shows_the_empty_state(app_state: _AppState) -> None:
    client = _make_client(app_state)
    for name in ("airhorn", "hello"):
        client.post(f"/moderation/pending-clips/reject/{_clip_id(app_state, name)}", headers=_HTMX)

    response = client.post(
        f"/moderation/pending-clips/reject/{_clip_id(app_state, 'old')}", data={"reason": "Too loud"}, headers=_HTMX
    )

    assert response.status_code == 200
    assert response.headers["HX-Retarget"] == "#pending-clips-queue"
    assert response.headers["HX-Reswap"] == "outerHTML"
    assert "No pending clips at the moment." in response.text
    assert _events(response.headers)["pendingClipsChanged"] == {"count": 0}
    assert "closeDialogs" in _events(response.headers)
    notifications = app_state.database.get_notifications(twitch_user_id="102")
    assert "Too loud" in notifications[0].message


def test_reviewing_a_clip_that_is_gone_just_removes_it(app_state: _AppState) -> None:
    response = _make_client(app_state).post(
        "/moderation/pending-clips/approve/999", data={"command_name": "x"}, headers=_HTMX
    )

    assert response.status_code == 200
    assert _events(response.headers)["toast"] == {"kind": "info", "message": "This clip was already reviewed."}


def test_without_htmx_approving_redirects_back(app_state: _AppState) -> None:
    clip_id = _clip_id(app_state, "airhorn")

    response = _make_client(app_state).post(
        f"/moderation/pending-clips/approve/{clip_id}",
        data={"command_name": "airhorn"},
        headers={"Referer": "http://testserver/admin/pending-clips"},
    )

    assert response.status_code == 303
    assert response.headers["location"].endswith("/admin/pending-clips")


def test_without_htmx_rejecting_from_the_moderator_area_redirects_there(app_state: _AppState) -> None:
    clip_id = _clip_id(app_state, "airhorn")

    response = _make_client(app_state).post(f"/moderation/pending-clips/reject/{clip_id}")

    assert response.status_code == 303
    assert response.headers["location"].endswith("/moderation/pending-clips")


def test_without_htmx_a_taken_name_shows_the_error_page(app_state: _AppState) -> None:
    clip_id = _clip_id(app_state, "hello")

    response = _make_client(app_state).post(
        f"/moderation/pending-clips/approve/{clip_id}", data={"command_name": "hello"}
    )

    assert response.status_code == 400


def test_empty_queue_shows_the_empty_state(tmp_path: Path) -> None:
    database = Database(tmp_path / "empty.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]

    response = _make_client(_AppState(database)).get("/admin/pending-clips")

    assert response.status_code == 200
    assert find_all_by_test_id(response.text, "pending-clips-empty")
    assert not find_all_by_test_id(response.text, "pending-clip")
