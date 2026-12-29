"""Tests for the placement of video clips on the overlay (#432, #457): the model (with rotation, crop and random
ranges), storing it per clip, sending it with the clip (random values drawn), the editor on the soundboard and entrance
sound sheets (one view with the player), saving it with the sheet's one Save button (#475) and previewing it, and
playing a clip on stream from the admin page."""

import asyncio
import json
import random
import re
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
from chatbot2k.types.clip_placement import PlacementCrop
from chatbot2k.types.clip_placement import PlacementPick
from chatbot2k.types.clip_placement import pick_of
from chatbot2k.types.clip_placement import placement_from_json
from chatbot2k.types.clip_placement import placement_to_json
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from chatbot2k.utils import soundboard as soundboard_utils
from chatbot2k.utils.twitch import TwitchUserInfo
from test.html_helpers import find_all_by_test_id
from test.roles_fakes import fake_roles
from test.web_access_fakes import grant_all_to_broadcaster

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
        # (The soundboard page lists the command names.)
        self.command_handlers: dict[str, object] = {}
        # Who may play each clip (#505, R7), with fake Twitch and Discord sources.
        self.roles = fake_roles(database).roles

    async def publish_overlay_event(self, event: OverlayEvent) -> None:
        for queue in self.overlay_event_queues.values():
            await queue.put(event)

    def connect_overlay(self) -> asyncio.Queue[OverlayEvent]:
        queue: Final = asyncio.Queue[OverlayEvent]()
        self.overlay_event_queues[uuid4()] = queue
        return queue

    def reload_command_handlers(self) -> None:
        pass

    async def play_clip_on_overlay(
        self, clip_url: str, volume: float, sound_kind: SoundKind = SoundKind.SOUNDBOARD
    ) -> None:
        await AppState.play_clip_on_overlay(self, clip_url, volume, sound_kind)  # type: ignore[arg-type]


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
        {"x": 0, "y": 0, "width": 31, "height": 100},
        {"x": 0, "y": 0, "width": 100, "height": 17},
        {"x": 0, "y": 0, "width": 1921, "height": 100},
        {"x": 0, "y": 0, "width": 100, "height": 1081},
        {"x": 1889, "y": 0, "width": 100, "height": 100},  # Less than 32 px on the canvas, on the right.
        {"x": 0, "y": 1063, "width": 100, "height": 100},  # … less than 18 px at the bottom.
        {"x": -69, "y": 0, "width": 100, "height": 100},  # … on the left.
        {"x": 0, "y": -83, "width": 100, "height": 100},  # … at the top.
    ],
)
def test_a_placement_keeps_some_of_its_box_on_the_canvas(values: dict[str, int]) -> None:
    with pytest.raises(ValidationError):
        ClipPlacement.model_validate(values)


@pytest.mark.parametrize(
    "values",
    [
        {"x": -68, "y": 0, "width": 100, "height": 100},
        {"x": 0, "y": -82, "width": 100, "height": 100},
        {"x": 1888, "y": 1062, "width": 100, "height": 100},
        {"x": -1888, "y": -1062, "width": 1920, "height": 1080},
    ],
)
def test_a_box_may_reach_past_the_canvas_edges(values: dict[str, int]) -> None:
    """#475: only part of the clip shows; at least 32×18 px of its box stay on the canvas."""
    placement: Final = ClipPlacement.model_validate(values)

    assert placement_from_json(placement_to_json(placement)) == placement


def test_the_whole_canvas_is_full_screen() -> None:
    assert FULL_SCREEN.is_full_screen
    assert not _BOX.is_full_screen
    assert ClipPlacement(x=1888, y=1062, width=32, height=18).x == 1888


def test_a_placement_is_stored_as_json_and_the_default_as_nothing() -> None:
    assert placement_from_json(placement_to_json(_BOX)) == _BOX
    assert placement_to_json(_BOX) == '{"x":1280,"y":40,"width":600,"height":338}'
    assert placement_to_json(FULL_SCREEN) is None
    assert placement_to_json(None) is None
    # Rotated or cropped, the whole canvas is a placement of its own.
    rotated: Final = FULL_SCREEN.model_copy(update={"rotation": 10.0})
    assert placement_from_json(placement_to_json(rotated)) == rotated
    assert placement_from_json(None) is None
    # Values that aren't valid (any more) are no placement.
    assert placement_from_json('{"x": 1900, "y": 0, "width": 100, "height": 100}') is None
    assert placement_from_json('{"x": -100, "y": 0, "width": 100, "height": 100}') is None
    assert placement_from_json("not json") is None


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
        SoundboardEvent(
            clip_url=f"/static/soundboard/{filename}", volume=0.5, sound_kind=kind, placement=pick_of(expected)
        )
    ]
    data: Final = json.loads(SoundboardEvent(clip_url="/x.webm", volume=1.0, placement=_BOX.pick()).model_dump_json())
    assert data["placement"] == {
        "x": 1280,
        "y": 40,
        "width": 600,
        "height": 338,
        "rotation": 0.0,
        "crop": {"left": 0.0, "top": 0.0, "right": 0.0, "bottom": 0.0},
    }


def test_the_soundboard_sheet_has_the_placement_editor_for_videos(app_state: _AppState) -> None:
    app_state.database.set_soundboard_clip_placement(name="wave", placement=_BOX)
    client: Final = _make_client(app_state)

    video: Final = client.get("/admin/soundboard/edit/wave", headers=_HTMX)
    audio: Final = client.get("/admin/soundboard/edit/bonk", headers=_HTMX)

    assert video.status_code == 200
    assert len(find_all_by_test_id(video.text, "placement-editor")) == 1
    for name, value in _BOX_FORM.items():
        assert re.search(rf'name="{name}"\s+value="{value}"', video.text)
    # One form, one Save (#475): the placement is part of the sheet's form.
    (form,) = find_all_by_test_id(video.text, "clip-editor-form")
    assert form["hx-post"] == "/admin/soundboard/update/wave"
    assert video.text.index('data-testid="clip-editor-form"') < video.text.index('data-testid="placement-editor"')
    assert 'hx-post="/admin/soundboard/placement/wave/preview"' in video.text
    assert "Save placement" not in video.text
    assert find_all_by_test_id(audio.text, "placement-editor") == []


def test_the_entrance_sound_sheet_has_the_placement_editor_for_videos(app_state: _AppState) -> None:
    response: Final = _make_client(app_state).get(f"/admin/entrance-sounds/{_FRIEND.id}/edit", headers=_HTMX)

    assert response.status_code == 200
    assert len(find_all_by_test_id(response.text, "placement-editor")) == 1
    # No placement yet: the whole canvas.
    assert re.search(r'name="width"\s+value="1920"', response.text)
    (form,) = find_all_by_test_id(response.text, "entrance-sound-form")
    assert form["hx-post"] == f"/admin/entrance-sounds/{_FRIEND.id}/update"
    assert "Save placement" not in response.text


def test_saving_the_placement_with_the_sheet(app_state: _AppState) -> None:
    """#475: the sheet's one Save sends the placement with the clip's other settings."""
    client: Final = _make_client(app_state)

    soundboard: Final = client.post(
        "/admin/soundboard/update/wave", data={"command_name": "wave", **_BOX_FORM}, headers=_HTMX
    )
    entrance: Final = client.post(f"/admin/entrance-sounds/{_FRIEND.id}/update", data=_BOX_FORM, headers=_HTMX)

    assert soundboard.status_code == 200
    assert _toast(soundboard.headers)["message"] == "!wave saved."
    assert entrance.status_code == 200
    assert _toast(entrance.headers)["message"] == "Entrance sound for Friend saved."
    for response in (soundboard, entrance):
        # The sheet stays as it is; it has no unsaved changes any more.
        assert response.headers["HX-Reswap"] == "none"
        assert "changesSaved" in json.loads(response.headers["HX-Trigger"])
    assert _soundboard_placement(app_state, "wave") == _BOX
    assert _entrance_placement(app_state) == _BOX


def test_a_box_past_the_canvas_edges_is_saved(app_state: _AppState) -> None:
    form: Final = {"command_name": "wave", "x": "-300", "y": "900", "width": "600", "height": "338"}

    response: Final = _make_client(app_state).post("/admin/soundboard/update/wave", data=form, headers=_HTMX)

    assert response.status_code == 200
    assert _soundboard_placement(app_state, "wave") == ClipPlacement(x=-300, y=900, width=600, height=338)


@pytest.mark.parametrize(
    ("url", "form", "status_code"),
    [
        # Less than 32 px of the box on the canvas.
        ("/admin/soundboard/update/wave", {"command_name": "wave", **_BOX_FORM, "x": "-580"}, 422),
        ("/admin/soundboard/update/wave", {"command_name": "wave", "x": "0", "y": "0", "width": "100"}, 422),
        ("/admin/soundboard/update/missing", {"command_name": "missing", **_BOX_FORM}, 404),
        ("/admin/entrance-sounds/999/update", _BOX_FORM, 404),
        ("/admin/soundboard/placement/bonk/preview", _BOX_FORM, 400),  # Not a video.
    ],
)
def test_invalid_placements_are_refused(app_state: _AppState, url: str, form: dict[str, str], status_code: int) -> None:
    response: Final = _make_client(app_state).post(url, data=form, headers=_HTMX)

    assert response.status_code == status_code
    assert _soundboard_placement(app_state, "wave") is None


def test_the_preview_shows_the_unsaved_box_on_the_overlay(app_state: _AppState) -> None:
    app_state.database.update_soundboard_command_volume(name="wave", volume=0.25)
    queue: Final = app_state.connect_overlay()
    client: Final = _make_client(app_state)

    response: Final = client.post("/admin/soundboard/placement/wave/preview", data=_BOX_FORM, headers=_HTMX)

    assert response.status_code == 200
    assert _toast(response.headers)["message"] == "Showing !wave on the overlay."
    # With its sound, at the clip's volume (#464).
    assert _drain(queue) == [
        ClipPreviewEvent(
            clip_preview=ClipPreview(
                clip_url="/static/soundboard/wave.webm",
                volume=0.25,
                sound_kind=SoundKind.SOUNDBOARD,
                placement=_BOX.pick(),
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
    assert event.clip_preview.volume == 1.0


def test_the_preview_plays_at_the_unsaved_volume(app_state: _AppState) -> None:
    """The sheet's volume fader is saved with the sheet (#475); the preview uses its unsaved position (in dB)."""
    queue: Final = app_state.connect_overlay()

    _make_client(app_state).post(
        "/admin/soundboard/placement/wave/preview", data={**_BOX_FORM, "volume_db": "-20"}, headers=_HTMX
    )

    (event,) = _drain(queue)
    assert isinstance(event, ClipPreviewEvent)
    assert event.clip_preview.volume == pytest.approx(0.1)


def test_the_preview_without_an_overlay_says_so(app_state: _AppState) -> None:
    response: Final = _make_client(app_state).post(
        "/admin/soundboard/placement/wave/preview", data=_BOX_FORM, headers=_HTMX
    )

    assert response.status_code == 200
    assert _toast(response.headers)["title"] == "No overlay connected"


def test_replacing_an_entrance_sound_keeps_the_placement(app_state: _AppState) -> None:
    app_state.database.set_entrance_sound_placement(twitch_user_id=_FRIEND.id, placement=_BOX)

    response: Final = _make_client(app_state).post(
        f"/admin/entrance-sounds/{_FRIEND.id}/update",
        files={"file": ("new.webm", b"WEBM new", "video/webm")},
        headers=_HTMX,
    )

    assert response.status_code == 200
    entry: Final = app_state.database.get_entrance_sound_by_twitch_user_id(twitch_user_id=_FRIEND.id)
    assert entry is not None
    assert entry.filename != "friend.webm"
    assert placement_of(entry) == _BOX
    # The sheet comes back for the new file, and the list is updated.
    assert "HX-Reswap" not in response.headers
    assert 'id="entrance-sound-list"' in response.text
    assert 'hx-swap-oob="innerHTML"' in response.text


def test_a_new_file_and_a_new_placement_are_saved_together(app_state: _AppState) -> None:
    response: Final = _make_client(app_state).post(
        f"/admin/entrance-sounds/{_FRIEND.id}/update",
        data=_BOX_FORM,
        files={"file": ("new.webm", b"WEBM new", "video/webm")},
        headers=_HTMX,
    )

    assert response.status_code == 200
    assert _entrance_placement(app_state) == _BOX


def test_a_file_that_cant_be_used_keeps_the_unsaved_placement_in_the_sheet(app_state: _AppState) -> None:
    response: Final = _make_client(app_state).post(
        f"/admin/entrance-sounds/{_FRIEND.id}/update",
        data=_BOX_FORM,
        files={"file": ("new.txt", b"not a clip", "text/plain")},
        headers=_HTMX,
    )

    assert response.status_code == 422
    assert re.search(r'name="x"\s+value="1280"', response.text)
    assert 'data-dirty="true"' in response.text
    # Nothing saved.
    assert _entrance_placement(app_state) is None


# Randomized placement, rotation and crop (#457).

_RANGES: Final = ClipPlacement(
    x=100,
    y=50,
    width=320,
    height=180,
    rotation=-10.0,
    crop=PlacementCrop(left=5.0),
    x_max=900,
    y_max=400,
    width_max=640,
    rotation_max=30.0,
    crop_max=PlacementCrop(left=20.0, top=10.0),
)
_RANGES_FORM: Final = {
    "x": "100",
    "y": "50",
    "width": "320",
    "height": "180",
    "rotation": "-10",
    "crop_left": "5",
    "crop_top": "0",
    "crop_right": "0",
    "crop_bottom": "0",
    "x_max": "900",
    "y_max": "400",
    "width_max": "640",
    "rotation_max": "30",
    "crop_left_max": "20",
    "crop_top_max": "10",
    "crop_right_max": "0",
    "crop_bottom_max": "0",
}


@pytest.mark.parametrize(
    "changes",
    [
        {"x_max": 99},  # Below the lower end.
        {"y_max": 49},
        {"width_max": 319},
        {"rotation_max": -11.0},
        {"crop_max": PlacementCrop(left=4.0)},
        {"x_max": 1889},  # Less than 32 px of the box at the far end on the canvas (#475).
        {"y_max": 1063},
        {"x": -289},  # … of the smallest box at the near end.
        {"width_max": 1921},
        {"height": 200, "width_max": 1920},  # The largest box would be 1200 px high.
        {"rotation": 181.0},
        {"rotation_max": 180.5},
    ],
)
def test_ranges_must_be_ordered_and_keep_some_of_the_box_on_the_canvas(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ClipPlacement.model_validate({**_RANGES.model_dump(), **changes})


@pytest.mark.parametrize(
    "crop",
    [{"left": 50.0, "right": 41.0}, {"top": 91.0}, {"bottom": -1.0}],
)
def test_the_crop_leaves_some_of_the_video(crop: dict[str, float]) -> None:
    with pytest.raises(ValidationError):
        PlacementCrop.model_validate(crop)


def test_a_pick_lies_within_the_ranges_and_the_size_keeps_the_ratio() -> None:
    rng: Final = random.Random(457)  # noqa: S311 # Not security-sensitive.
    picks: Final = [_RANGES.pick(rng) for _ in range(500)]

    for pick in picks:
        assert 100 <= pick.x <= 900
        assert 50 <= pick.y <= 400
        assert 320 <= pick.width <= 640
        assert pick.height == round(180 * pick.width / 320)
        assert pick.x + pick.width <= 1920
        assert pick.y + pick.height <= 1080
        assert -10.0 <= pick.rotation <= 30.0
        assert 5.0 <= pick.crop.left <= 20.0
        assert 0.0 <= pick.crop.top <= 10.0
        assert pick.crop.right == pick.crop.bottom == 0.0
    # Really random: the values differ from play to play.
    assert len({(pick.x, pick.y, pick.width, pick.rotation) for pick in picks}) > 400
    # Without ranges, every pick is the placement itself.
    fixed: Final = ClipPlacement(x=10, y=20, width=640, height=360, rotation=45.0, crop=PlacementCrop(top=12.5))
    assert fixed.pick(rng) == PlacementPick(
        x=10, y=20, width=640, height=360, rotation=45.0, crop=PlacementCrop(top=12.5)
    )
    assert not fixed.is_randomized
    assert _RANGES.is_randomized


def test_saving_rotation_crop_and_ranges(app_state: _AppState) -> None:
    client: Final = _make_client(app_state)

    response: Final = client.post(
        "/admin/soundboard/update/wave", data={"command_name": "wave", **_RANGES_FORM}, headers=_HTMX
    )

    assert response.status_code == 200
    assert _soundboard_placement(app_state, "wave") == _RANGES
    # A range that's switched off doesn't send its upper end: fixed again.
    fixed_form: Final = {key: value for key, value in _RANGES_FORM.items() if not key.endswith("_max")}
    assert client.post(f"/admin/entrance-sounds/{_FRIEND.id}/update", data=fixed_form, headers=_HTMX).is_success
    assert _entrance_placement(app_state) == ClipPlacement(
        x=100, y=50, width=320, height=180, rotation=-10.0, crop=PlacementCrop(left=5.0)
    )


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"x": "-400"}, "At least 32×18 pixels of the video's box must stay on the 1920×1080 canvas."),
        ({"height": "200", "width_max": "1920"}, "The largest size must not be bigger than the 1920×1080 canvas."),
        ({"rotation_max": "-20"}, "The largest rotation must not be less than the smallest."),
        ({"rotation": "200"}, "the rotation between −180° and 180°"),
        ({"crop_left": "abc"}, "Enter numbers for the placement."),
        ({"crop_left": "60", "crop_right": "40"}, "the crop at most 90 % per direction"),
    ],
)
def test_invalid_ranges_are_refused_with_a_reason(app_state: _AppState, changes: dict[str, str], message: str) -> None:
    response: Final = _make_client(app_state).post(
        "/admin/soundboard/update/wave", data={"command_name": "wave", **_RANGES_FORM, **changes}, headers=_HTMX
    )

    assert response.status_code == 422
    assert message in response.json()["detail"]
    assert _soundboard_placement(app_state, "wave") is None


def test_every_play_draws_new_random_values(app_state: _AppState) -> None:
    app_state.database.set_soundboard_clip_placement(name="wave", placement=_RANGES)
    queue: Final = app_state.connect_overlay()

    for _ in range(20):
        asyncio.run(AppState.enqueue_soundboard_clip_url(app_state, "/static/soundboard/wave.webm", 1.0))  # type: ignore[arg-type]

    events: Final = _drain(queue)
    placements: Final = [event.placement for event in events if isinstance(event, SoundboardEvent)]
    assert len(placements) == 20
    assert all(placement is not None and 100 <= placement.x <= 900 for placement in placements)
    assert len({placement.x for placement in placements if placement is not None}) > 1


def test_every_preview_draws_new_random_values(app_state: _AppState) -> None:
    queue: Final = app_state.connect_overlay()
    client: Final = _make_client(app_state)

    for _ in range(20):
        client.post("/admin/soundboard/placement/wave/preview", data=_RANGES_FORM, headers=_HTMX)

    # Each press is a preview of its own (#464): the overlay plays them alongside, each in its own drawn place.
    previews: Final = [event.clip_preview for event in _drain(queue) if isinstance(event, ClipPreviewEvent)]
    assert len(previews) == 20
    assert all(preview.placement is not None and 100 <= preview.placement.x <= 900 for preview in previews)
    assert len({preview.placement.x for preview in previews if preview.placement is not None}) > 1


def test_the_sheet_shows_the_ranges_and_one_view_for_preview_and_placement(app_state: _AppState) -> None:
    app_state.database.set_soundboard_clip_placement(name="wave", placement=_RANGES)

    response: Final = _make_client(app_state).get("/admin/soundboard/edit/wave", headers=_HTMX)

    # The player plays the video in the placement frame: it has no picture of its own.
    assert 'data-video-slot="clip-placement-slot"' in response.text
    assert 'id="clip-placement-slot"' in response.text
    assert "data-clip-video-slot" not in response.text
    for name in ("x_max", "y_max", "width_max", "rotation_max", "crop_left_max"):
        field = re.search(rf'<input[^>]*name="{name}"[^>]*>', response.text)
        assert field is not None
        assert "disabled" not in field.group()
    assert re.search(r'name="x_max"\s+value="900"', response.text)
    assert re.search(r'name="crop_left_max"\s+value="20.0"', response.text)
    # An audio clip keeps its player.
    audio: Final = _make_client(app_state).get("/admin/soundboard/edit/bonk", headers=_HTMX)
    assert "data-video-slot" not in audio.text


def test_fixed_values_have_disabled_upper_ends(app_state: _AppState) -> None:
    response: Final = _make_client(app_state).get(f"/admin/entrance-sounds/{_FRIEND.id}/edit", headers=_HTMX)

    assert 'data-video-slot="entrance-placement-slot"' in response.text
    for name in ("x_max", "y_max", "width_max", "rotation_max", "crop_left_max"):
        field = re.search(rf'<input[^>]*name="{name}"[^>]*>', response.text)
        assert field is not None
        assert "disabled" in field.group()


def test_play_on_stream_plays_even_while_the_soundboard_is_off(app_state: _AppState) -> None:
    app_state.is_soundboard_enabled = False
    app_state.database.set_soundboard_clip_placement(name="wave", placement=_RANGES)
    queue: Final = app_state.connect_overlay()
    client: Final = _make_client(app_state)

    response: Final = client.post("/admin/soundboard/play/WAVE", headers=_HTMX)

    assert response.status_code == 200
    assert _toast(response.headers)["message"] == "Playing !wave on stream."
    (event,) = _drain(queue)
    assert isinstance(event, SoundboardEvent)
    assert event.clip_url == "/static/soundboard/wave.webm"
    assert event.sound_kind == SoundKind.SOUNDBOARD
    assert event.placement is not None
    assert 100 <= event.placement.x <= 900
    # An audio clip plays too (no placement).
    assert client.post("/admin/soundboard/play/bonk", headers=_HTMX).is_success
    (audio,) = _drain(queue)
    assert isinstance(audio, SoundboardEvent)
    assert audio.placement is None
    assert client.post("/admin/soundboard/play/missing", headers=_HTMX).status_code == 404


def test_play_on_stream_without_an_overlay_says_so(app_state: _AppState) -> None:
    response: Final = _make_client(app_state).post("/admin/soundboard/play/wave", headers=_HTMX)

    assert response.status_code == 200
    assert _toast(response.headers)["title"] == "No overlay connected"


def test_the_soundboard_page_has_a_play_on_stream_button_per_clip(app_state: _AppState) -> None:
    response: Final = _make_client(app_state).get("/admin/soundboard")

    buttons: Final = find_all_by_test_id(response.text, "play-on-stream")
    assert sorted(button["hx-post"] or "" for button in buttons) == [
        "/admin/soundboard/play/bonk",
        "/admin/soundboard/play/wave",
    ]
