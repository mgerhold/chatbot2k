"""Tests for the placement of video clips on the overlay (#432): the model, storing it per clip, sending it with the
clip, the editor on the soundboard and entrance sound sheets, saving and previewing it."""

import asyncio
import json
from collections.abc import Iterator
from collections.abc import Mapping
from pathlib import Path
from typing import Final
from typing import Optional
from uuid import UUID
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlmodel import SQLModel

from chatbot2k.app_state import AppState
from chatbot2k.database.engine import Database
from chatbot2k.database.engine import placement_of
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_moderator_user
from chatbot2k.mixer import SoundKind
from chatbot2k.models.overlay_event import OverlayEvent
from chatbot2k.models.soundboard_event import ClipPreview
from chatbot2k.models.soundboard_event import ClipPreviewEvent
from chatbot2k.models.soundboard_event import SoundboardEvent
from chatbot2k.routes import admin
from chatbot2k.routes import commands as commands_routes
from chatbot2k.routes import moderation
from chatbot2k.routes import viewer
from chatbot2k.stage.hub import StageHub
from chatbot2k.types.clip_placement import FULL_SCREEN
from chatbot2k.types.clip_placement import ClipPlacement
from chatbot2k.types.clip_placement import placement_from_columns
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from chatbot2k.utils import soundboard as soundboard_utils
from chatbot2k.utils.twitch import TwitchUserInfo
from test.html_helpers import find_all_by_test_id

_BROADCASTER: Final = UserInfo(id="1", login="streamer", display_name="Streamer")
_HTMX: Final = {"HX-Request": "true"}
_FRIEND: Final = TwitchUserInfo(id="100", login="friend", display_name="Friend", profile_image_url="/friend.png")
_BOX: Final = ClipPlacement(x=1280, y=40, width=600, height=338)
_BOX_FORM: Final = {"x": "1280", "y": "40", "width": "600", "height": "338"}


class _AppState:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.is_soundboard_enabled = True
        self.overlay_event_queues: dict[UUID, asyncio.Queue[OverlayEvent]] = {}
        self.stage = StageHub()

    async def publish_overlay_event(self, event: OverlayEvent) -> None:
        for queue in self.overlay_event_queues.values():
            await queue.put(event)

    def connect_overlay(self) -> asyncio.Queue[OverlayEvent]:
        queue: Final = asyncio.Queue[OverlayEvent]()
        self.overlay_event_queues[uuid4()] = queue
        return queue

    def reload_command_handlers(self) -> None:
        pass


@pytest.fixture
def app_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_AppState]:
    clips: Final = tmp_path / "clips"
    clips.mkdir()
    monkeypatch.setattr(admin, "SOUNDBOARD_FILES_DIRECTORY", clips)
    monkeypatch.setattr(soundboard_utils, "SOUNDBOARD_FILES_DIRECTORY", clips)

    async def _detect_extension(contents: bytes) -> Optional[str]:
        return ".webm" if contents.startswith(b"WEBM") else None

    async def _by_ids(user_ids: list[str], app_state: object) -> dict[str, TwitchUserInfo]:
        return {_FRIEND.id: _FRIEND} if _FRIEND.id in user_ids else {}

    monkeypatch.setattr(admin, "get_file_extension_by_mime_type", _detect_extension)
    monkeypatch.setattr(admin, "get_twitch_user_info_by_ids", _by_ids)

    database: Final = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    for filename in ("wave.webm", "bonk.mp3", "friend.webm"):
        (clips / filename).write_bytes(b"WEBM" if filename.endswith(".webm") else b"ID3")
    database.add_soundboard_command(
        name="wave",
        filename="wave.webm",
        uploader_twitch_id=None,
        uploader_twitch_login=None,
        uploader_twitch_display_name=None,
    )
    database.add_soundboard_command(
        name="bonk",
        filename="bonk.mp3",
        uploader_twitch_id=None,
        uploader_twitch_login=None,
        uploader_twitch_display_name=None,
    )
    database.add_entrance_sound(twitch_user_id=_FRIEND.id, filename="friend.webm")
    yield _AppState(database)


def _make_client(app_state: _AppState) -> TestClient:
    app = FastAPI()
    app.include_router(admin.router)
    app.include_router(moderation.router)
    app.include_router(viewer.router)
    app.include_router(commands_routes.router)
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


def _toast(headers: Mapping[str, str]) -> dict[str, str]:
    return json.loads(headers["HX-Trigger"])["toast"]


def _drain(queue: asyncio.Queue[OverlayEvent]) -> list[OverlayEvent]:
    events: Final[list[OverlayEvent]] = []
    while not queue.empty():
        events.append(queue.get_nowait())
    return events


def _soundboard_placement(app_state: _AppState, name: str) -> Optional[ClipPlacement]:
    command: Final = next(c for c in app_state.database.get_soundboard_commands() if c.name == name)
    return placement_of(command)


def _entrance_placement(app_state: _AppState) -> Optional[ClipPlacement]:
    entry: Final = app_state.database.get_entrance_sound_by_twitch_user_id(twitch_user_id=_FRIEND.id)
    assert entry is not None
    return placement_of(entry)


@pytest.mark.parametrize(
    "values",
    [
        {"x": -1, "y": 0, "width": 100, "height": 100},
        {"x": 0, "y": 0, "width": 31, "height": 100},
        {"x": 0, "y": 0, "width": 100, "height": 17},
        {"x": 1900, "y": 0, "width": 100, "height": 100},  # Sticks out on the right.
        {"x": 0, "y": 1000, "width": 100, "height": 100},  # Sticks out at the bottom.
        {"x": 0, "y": 0, "width": 1921, "height": 100},
    ],
)
def test_a_placement_is_a_box_inside_the_canvas(values: dict[str, int]) -> None:
    with pytest.raises(ValidationError):
        ClipPlacement.model_validate(values)


def test_the_whole_canvas_is_full_screen() -> None:
    assert FULL_SCREEN.is_full_screen
    assert not _BOX.is_full_screen
    assert ClipPlacement(x=1888, y=1062, width=32, height=18).x == 1888


def test_a_placement_needs_all_columns() -> None:
    assert placement_from_columns(1280, 40, 600, 338) == _BOX
    assert placement_from_columns(1280, None, 600, 338) is None
    # Values that aren't valid (any more) are no placement.
    assert placement_from_columns(1900, 0, 100, 100) is None


def test_the_placement_is_stored_per_clip_and_full_screen_is_none(app_state: _AppState) -> None:
    database: Final = app_state.database
    database.set_soundboard_clip_placement(name="WAVE", placement=_BOX)
    database.set_entrance_sound_placement(
        twitch_user_id=_FRIEND.id, placement=ClipPlacement(x=0, y=0, width=64, height=36)
    )

    assert _soundboard_placement(app_state, "wave") == _BOX
    assert _soundboard_placement(app_state, "bonk") is None
    assert database.get_clip_placement("wave.webm", is_entrance_sound=False) == _BOX
    assert database.get_clip_placement("friend.webm", is_entrance_sound=True) == ClipPlacement(
        x=0, y=0, width=64, height=36
    )
    assert database.get_clip_placement("friend.webm", is_entrance_sound=False) is None

    database.set_soundboard_clip_placement(name="wave", placement=FULL_SCREEN)
    assert database.get_clip_placement("wave.webm", is_entrance_sound=False) is None
    with pytest.raises(KeyError):
        database.set_soundboard_clip_placement(name="missing", placement=_BOX)
    with pytest.raises(KeyError):
        database.set_entrance_sound_placement(twitch_user_id="999", placement=None)


def test_a_renamed_clip_keeps_its_placement(app_state: _AppState) -> None:
    app_state.database.set_soundboard_clip_placement(name="wave", placement=_BOX)

    app_state.database.update_soundboard_command_name(old_name="wave", new_name="hi")

    assert _soundboard_placement(app_state, "hi") == _BOX


@pytest.mark.parametrize(
    ("filename", "kind", "expected"),
    [
        ("wave.webm", SoundKind.SOUNDBOARD, _BOX),
        ("friend.webm", SoundKind.ENTRANCE_SOUND, ClipPlacement(x=0, y=0, width=64, height=36)),
        ("bonk.mp3", SoundKind.SOUNDBOARD, None),
    ],
)
def test_a_clip_is_sent_with_its_kind_and_placement(
    app_state: _AppState, filename: str, kind: SoundKind, expected: Optional[ClipPlacement]
) -> None:
    """The overlay shows the video on the layer its kind is routed to (#435), in its placement."""
    app_state.database.set_soundboard_clip_placement(name="wave", placement=_BOX)
    app_state.database.set_entrance_sound_placement(
        twitch_user_id=_FRIEND.id, placement=ClipPlacement(x=0, y=0, width=64, height=36)
    )
    queue: Final = app_state.connect_overlay()

    asyncio.run(
        AppState.enqueue_soundboard_clip_url(
            app_state,  # type: ignore[arg-type]
            f"/static/soundboard/{filename}",
            0.5,
            kind,
        )
    )

    assert _drain(queue) == [
        SoundboardEvent(clip_url=f"/static/soundboard/{filename}", volume=0.5, sound_kind=kind, placement=expected)
    ]
    data: Final = json.loads(SoundboardEvent(clip_url="/x.webm", volume=1.0, placement=_BOX).model_dump_json())
    assert data["placement"] == {"x": 1280, "y": 40, "width": 600, "height": 338}


def test_the_soundboard_sheet_has_the_placement_editor_for_videos(app_state: _AppState) -> None:
    app_state.database.set_soundboard_clip_placement(name="wave", placement=_BOX)
    client: Final = _make_client(app_state)

    video: Final = client.get("/admin/soundboard/edit/wave", headers=_HTMX)
    audio: Final = client.get("/admin/soundboard/edit/bonk", headers=_HTMX)

    assert video.status_code == 200
    assert len(find_all_by_test_id(video.text, "placement-editor")) == 1
    for name, value in _BOX_FORM.items():
        assert f'name="{name}"\n                       value="{value}"' in video.text
    assert 'hx-post="/admin/soundboard/placement/wave"' in video.text
    assert 'hx-post="/admin/soundboard/placement/wave/preview"' in video.text
    assert find_all_by_test_id(audio.text, "placement-editor") == []


def test_the_entrance_sound_sheet_has_the_placement_editor_for_videos(app_state: _AppState) -> None:
    response: Final = _make_client(app_state).get(f"/admin/entrance-sounds/{_FRIEND.id}/edit", headers=_HTMX)

    assert response.status_code == 200
    assert len(find_all_by_test_id(response.text, "placement-editor")) == 1
    # No placement yet: the whole canvas.
    assert 'name="width"\n                       value="1920"' in response.text
    assert f'hx-post="/admin/entrance-sounds/{_FRIEND.id}/placement"' in response.text


def test_saving_the_placement(app_state: _AppState) -> None:
    client: Final = _make_client(app_state)

    soundboard: Final = client.post("/admin/soundboard/placement/wave", data=_BOX_FORM, headers=_HTMX)
    entrance: Final = client.post(f"/admin/entrance-sounds/{_FRIEND.id}/placement", data=_BOX_FORM, headers=_HTMX)

    assert soundboard.status_code == 200
    assert _toast(soundboard.headers)["message"] == "Placement saved."
    assert entrance.status_code == 200
    assert _soundboard_placement(app_state, "wave") == _BOX
    assert _entrance_placement(app_state) == _BOX


@pytest.mark.parametrize(
    ("url", "form", "status_code"),
    [
        ("/admin/soundboard/placement/wave", {**_BOX_FORM, "x": "1400"}, 422),  # Outside the canvas.
        ("/admin/soundboard/placement/wave", {"x": "0", "y": "0", "width": "100"}, 422),
        ("/admin/soundboard/placement/bonk", _BOX_FORM, 400),  # Not a video.
        ("/admin/soundboard/placement/missing", _BOX_FORM, 404),
        ("/admin/entrance-sounds/999/placement", _BOX_FORM, 404),
        ("/admin/soundboard/placement/bonk/preview", _BOX_FORM, 400),
    ],
)
def test_invalid_placements_are_refused(app_state: _AppState, url: str, form: dict[str, str], status_code: int) -> None:
    response: Final = _make_client(app_state).post(url, data=form, headers=_HTMX)

    assert response.status_code == status_code
    assert _soundboard_placement(app_state, "wave") is None


def test_the_preview_shows_the_unsaved_box_on_the_overlay(app_state: _AppState) -> None:
    queue: Final = app_state.connect_overlay()
    client: Final = _make_client(app_state)

    response: Final = client.post("/admin/soundboard/placement/wave/preview", data=_BOX_FORM, headers=_HTMX)

    assert response.status_code == 200
    assert _toast(response.headers)["message"] == "Showing !wave on the overlay, without sound."
    assert _drain(queue) == [
        ClipPreviewEvent(
            clip_preview=ClipPreview(
                clip_url="/static/soundboard/wave.webm",
                sound_kind=SoundKind.SOUNDBOARD,
                placement=_BOX,
                label="!wave",
            )
        )
    ]
    # Not saved.
    assert _soundboard_placement(app_state, "wave") is None

    client.post(f"/admin/entrance-sounds/{_FRIEND.id}/placement/preview", data=_BOX_FORM, headers=_HTMX)
    (event,) = _drain(queue)
    assert isinstance(event, ClipPreviewEvent)
    assert event.clip_preview.sound_kind == SoundKind.ENTRANCE_SOUND
    assert event.clip_preview.clip_url == "/static/soundboard/friend.webm"


def test_the_preview_without_an_overlay_says_so(app_state: _AppState) -> None:
    response: Final = _make_client(app_state).post(
        "/admin/soundboard/placement/wave/preview", data=_BOX_FORM, headers=_HTMX
    )

    assert response.status_code == 200
    assert _toast(response.headers)["title"] == "No overlay connected"


def test_replacing_an_entrance_sound_keeps_the_placement(app_state: _AppState) -> None:
    app_state.database.set_entrance_sound_placement(twitch_user_id=_FRIEND.id, placement=_BOX)

    response: Final = _make_client(app_state).post(
        f"/admin/entrance-sounds/{_FRIEND.id}/replace",
        files={"file": ("new.webm", b"WEBM new", "video/webm")},
        headers=_HTMX,
    )

    assert response.status_code == 200
    entry: Final = app_state.database.get_entrance_sound_by_twitch_user_id(twitch_user_id=_FRIEND.id)
    assert entry is not None
    assert entry.filename != "friend.webm"
    assert placement_of(entry) == _BOX
