"""End-to-end tests for soundboard and entrance videos on their layer (#432, #457): the overlay draws them in the
container of the layer their kind is routed to (hidden with it), in the clip's placement (cropped and rotated), the
placement editor on the soundboard's edit sheet (one view with the player; rotation, crop and random ranges) with its
preview on the overlay, and "Play on stream" on the soundboard page."""

import re
import time
from collections.abc import Callable
from typing import Final

from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.mixer import SoundKind
from chatbot2k.models.soundboard_event import SoundboardEvent
from chatbot2k.types.clip_placement import ClipPlacement
from chatbot2k.types.clip_placement import PlacementCrop
from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.server import E2EAppState

# The test video is one second long: slowed down, it plays long enough to look at it.
_SLOW_VIDEOS: Final = """
const originalPlay = HTMLMediaElement.prototype.play;
HTMLMediaElement.prototype.play = function () {
  this.defaultPlaybackRate = 0.0625;
  this.playbackRate = 0.0625;
  return originalPlay.call(this);
};
"""
_CLIP_URL: Final = "/static/soundboard/wave.webm"


def _wait_until(condition: Callable[[], bool], message: str) -> None:
    deadline: Final = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline, message
        time.sleep(0.05)


def _open_overlay(page: Page, state: E2EAppState, *, preview: bool = False) -> None:
    before: Final = set(state.overlay_event_queues)
    page.add_init_script(_SLOW_VIDEOS)
    page.goto(state.overlay_url(preview=preview))
    if not preview:
        # Browsers only start the audio context after a user interaction. OBS doesn't have this restriction.
        page.mouse.click(1, 1)
        page.wait_for_function("window.overlayMixer.contextState() === 'running'")
    _wait_until(lambda: bool(set(state.overlay_event_queues) - before), "The overlay didn't connect")
    page.wait_for_function("(() => { const s = window.overlayStage.status(); return s.renderer || s.error; })()")


def _clips(page: Page) -> list[dict[str, object]]:
    return page.evaluate("window.overlayStage.elements().filter((e) => e.template.startsWith('clip'))")


def _wait_for_clip(page: Page, template: str = "clip") -> dict[str, object]:
    page.wait_for_function(
        "(template) => window.overlayStage.elements().some((e) => e.template === template && e.ready)",
        arg=template,
        polling=100,
        timeout=8000,
    )
    return next(clip for clip in _clips(page) if clip["template"] == template)


def test_a_routed_video_shows_in_its_layer_and_hides_with_it(page: Page, e2e_state: E2EAppState, data: E2EData) -> None:
    data.add_clip("wave", video=True)
    layer_id: Final = data.add_layer("Clips", kinds=("soundboard",))
    data.add_layer("Alerts")  # (on top)
    overlay = page.context.new_page()
    _open_overlay(overlay, e2e_state)

    e2e_state.send_to_overlays(SoundboardEvent(clip_url=_CLIP_URL, volume=0.5))

    clip: Final = _wait_for_clip(overlay)
    assert clip["layerId"] == layer_id
    assert clip["container"] == f"layer {layer_id}"
    assert clip["visible"] is True
    # Without a placement, it fills the canvas (the video is 16:9).
    assert clip["bounds"] == [0, 0, 1920, 1080]
    # Its sound plays through its layer's strip.
    overlay.wait_for_function(
        "(key) => window.overlayMixer.routedMedia().some((m) => m.kind === 'soundboard' && m.strip === key)",
        arg=f"layer-{layer_id}",
        polling=100,
    )

    # Hiding the layer hides the video.
    response = page.request.post(
        f"/admin/stage/layers/{layer_id}/visibility", form={"is_visible": "false"}, headers={"HX-Request": "true"}
    )
    assert response.ok
    overlay.wait_for_function(
        "window.overlayStage.elements().some((e) => e.template === 'clip' && e.visible === false)", polling=100
    )


def test_an_unrouted_video_shows_above_every_layer(page: Page, e2e_state: E2EAppState, data: E2EData) -> None:
    data.add_clip("wave", video=True)
    data.add_layer("Alerts")
    overlay = page.context.new_page()
    _open_overlay(overlay, e2e_state)

    e2e_state.send_to_overlays(SoundboardEvent(clip_url=_CLIP_URL, volume=1.0))

    clip: Final = _wait_for_clip(overlay)
    assert clip["layerId"] is None
    assert clip["container"] == "no layer"
    overlay.wait_for_function(
        "window.overlayMixer.routedMedia().some((m) => m.kind === 'soundboard' && m.strip === null)", polling=100
    )


def test_a_video_shows_in_its_placement(page: Page, e2e_state: E2EAppState, data: E2EData) -> None:
    data.add_entrance_sound("100", video=True)
    layer_id: Final = data.add_layer("Entrances", kinds=("entrance_sound",))
    overlay = page.context.new_page()
    _open_overlay(overlay, e2e_state)

    # A square box: the 16:9 video fits into it, centered.
    e2e_state.send_to_overlays(
        SoundboardEvent(
            clip_url="/static/soundboard/entrance-100.webm",
            volume=1.0,
            sound_kind=SoundKind.ENTRANCE_SOUND,
            placement=ClipPlacement(x=100, y=200, width=400, height=400).pick(),
        )
    )

    clip: Final = _wait_for_clip(overlay)
    assert clip["container"] == f"layer {layer_id}"
    assert clip["bounds"] == [100, 288, 400, 225]


def test_the_stage_preview_shows_videos_silently(page: Page, e2e_state: E2EAppState, data: E2EData) -> None:
    data.add_clip("wave", video=True)
    data.add_layer("Clips", kinds=("soundboard",))
    _open_overlay(page, e2e_state, preview=True)

    e2e_state.send_to_overlays(SoundboardEvent(clip_url=_CLIP_URL, volume=1.0))

    clip: Final = _wait_for_clip(page)
    assert clip["muted"] is True


def test_the_placement_editor_saves_and_previews_on_the_overlay(
    page: Page, e2e_state: E2EAppState, data: E2EData
) -> None:
    data.add_clip("wave", video=True)
    layer_id: Final = data.add_layer("Clips", kinds=("soundboard",))
    overlay = page.context.new_page()
    _open_overlay(overlay, e2e_state)
    page.bring_to_front()
    page.goto("/admin/soundboard")
    page.get_by_role("button", name="Edit !wave").click()
    editor = page.get_by_test_id("placement-editor")
    expect(editor).to_be_visible()
    width = editor.get_by_label("Width (px)", exact=True)
    height = editor.get_by_label("Height (px)", exact=True)
    expect(width).to_have_value("1920")
    assert_accessible(page)

    # Typed: with "keep aspect ratio" (the video is 16:9), the height follows.
    width.fill("960")
    width.press("Tab")
    expect(height).to_have_value("540")
    editor.get_by_role("button", name="Center").click()
    expect(editor.get_by_label("X (px)", exact=True)).to_have_value("480")
    expect(editor.get_by_label("Y (px)", exact=True)).to_have_value("270")

    # Dragged: the box moves (and snaps to the edges).
    box = editor.locator("[data-placement-box]")
    box.scroll_into_view_if_needed()
    bounds = box.bounding_box()
    assert bounds is not None
    page.mouse.move(bounds["x"] + bounds["width"] / 2, bounds["y"] + bounds["height"] / 2)
    page.mouse.down()
    page.mouse.move(bounds["x"] + bounds["width"] * 1.5, bounds["y"], steps=8)
    page.mouse.up()
    expect(editor.get_by_label("X (px)", exact=True)).to_have_value("960")
    expect(editor.get_by_label("Y (px)", exact=True)).to_have_value("0")

    # A corner: resized, keeping the ratio.
    corner = editor.locator("[data-placement-handle='sw']")
    corner_box = corner.bounding_box()
    assert corner_box is not None
    page.mouse.move(corner_box["x"] + 7, corner_box["y"] + 7)
    page.mouse.down()
    page.mouse.move(corner_box["x"] + 7 + bounds["width"] / 2, corner_box["y"] + 7, steps=8)
    page.mouse.up()
    # (The mouse moves in whole screen pixels: a few canvas pixels off.)
    page.wait_for_function(
        "(input) => Math.abs(Number(input.value) - 480) <= 8", arg=width.element_handle(), polling=100
    )
    placed: Final = ClipPlacement(
        x=int(editor.get_by_label("X (px)", exact=True).input_value()),
        y=int(editor.get_by_label("Y (px)", exact=True).input_value()),
        width=int(width.input_value()),
        height=int(height.input_value()),
    )
    assert abs(placed.height - placed.width * 9 / 16) <= 1
    # The opposite corner stayed.
    assert (placed.x + placed.width, placed.y) == (1920, 0)

    # The preview: on the overlay, on the clip's layer, without sound and with a frame, not saved.
    editor.get_by_role("button", name="Show on overlay").click()
    expect(page.get_by_role("status").filter(has_text="Showing !wave on the overlay")).to_be_visible()
    preview: Final = _wait_for_clip(overlay, "clip-preview")
    assert preview["container"] == f"layer {layer_id}"
    assert preview["muted"] is True
    assert preview["bounds"] == [placed.x, 0, placed.width, placed.height]
    assert e2e_state.database.get_clip_placement("wave.webm", is_entrance_sound=False) is None

    editor.get_by_role("button", name="Save placement").click()
    expect(page.get_by_role("status").filter(has_text="Placement saved.")).to_be_visible()
    _wait_until(
        lambda: e2e_state.database.get_clip_placement("wave.webm", is_entrance_sound=False) == placed,
        "The placement wasn't saved",
    )


def test_a_video_is_cropped_and_rotated_around_its_box_center(
    page: Page, e2e_state: E2EAppState, data: E2EData
) -> None:
    data.add_clip("wave", video=True)
    overlay = page.context.new_page()
    _open_overlay(overlay, e2e_state)
    video_size: Final = overlay.evaluate(
        """async (url) => {
            const video = document.createElement("video");
            video.src = url;
            await new Promise((resolve) => video.addEventListener("loadedmetadata", resolve, { once: true }));
            return [video.videoWidth, video.videoHeight];
        }""",
        _CLIP_URL,
    )

    # Cropped to the left half (a 8:9 picture), fitted into a 16:9 box, rotated by 30°.
    e2e_state.send_to_overlays(
        SoundboardEvent(
            clip_url=_CLIP_URL,
            volume=1.0,
            placement=ClipPlacement(
                x=100, y=100, width=640, height=360, rotation=30.0, crop=PlacementCrop(right=50.0)
            ).pick(),
        )
    )

    clip: Final = _wait_for_clip(overlay)
    assert clip["rotation"] == 30.0
    assert clip["crop"] == [0, 0, round(video_size[0] / 2), video_size[1]]
    # (Before the rotation) 320 × 360, centered in the box.
    assert clip["bounds"] == [260, 100, 320, 360]


def _wait_for_value(page: Page, selector: str, condition: str) -> None:
    page.wait_for_function(
        f"(() => {{ const v = Number(document.querySelector({selector!r})?.value); return {condition}; }})()",
        polling=100,
    )


def test_the_editor_sets_rotation_crop_and_random_ranges(page: Page, e2e_state: E2EAppState, data: E2EData) -> None:
    data.add_clip("wave", video=True)
    page.goto("/admin/soundboard")
    page.get_by_role("button", name="Edit !wave").click()
    editor = page.get_by_test_id("placement-editor")
    # (Typed before the editor's script runs, the values would be read as the start.)
    expect(editor).to_have_attribute("data-placement-ready", "true")
    width = editor.get_by_label("Width (px)", exact=True)
    width.fill("640")
    width.press("Tab")
    expect(editor.get_by_label("Height (px)", exact=True)).to_have_value("360")
    area = editor.get_by_test_id("placement-area")
    expect(area).to_be_hidden()

    # Rotation: the box turns.
    rotation = editor.get_by_label("Rotation (°)", exact=True)
    rotation.fill("15")
    rotation.press("Tab")
    expect(editor.locator("[data-placement-box]")).to_have_attribute("style", re.compile(r"rotate\(15deg\)"))

    # Crop: the video in the box shows only its right half, fitted into the box (half as wide).
    crop_left = editor.get_by_label("Left crop", exact=True)
    crop_left.fill("50")
    crop_left.press("Tab")
    crop = editor.locator("[data-placement-crop]")
    expect(crop).to_have_attribute("style", re.compile(r"width: 50%"))

    # Random X: a range; the area where the video can land shows.
    max_x = editor.get_by_label("X, up to", exact=True)
    expect(max_x).to_be_hidden()
    editor.get_by_label("Random X", exact=True).check()
    expect(max_x).to_be_visible()
    expect(max_x).to_be_enabled()
    max_x.fill("1000")
    max_x.press("Tab")
    expect(area).to_be_visible()
    # Random size: the widest box at the far end stays inside the canvas.
    editor.get_by_label("Random size", exact=True).check()
    max_width = editor.get_by_label("Width, up to", exact=True)
    # (A range starts at the value itself.)
    expect(max_width).to_have_value("640")
    max_width.fill("1600")
    max_width.press("Tab")
    # (1000 + 1600 would stick out: the largest X follows.)
    _wait_for_value(page, "[name=width_max]", "v === 1600")
    _wait_for_value(page, "[name=x_max]", "v === 320")
    max_width.fill("800")
    max_width.press("Tab")
    max_x.fill("1000")
    max_x.press("Tab")
    expect(max_x).to_have_value("1000")
    assert_accessible(page)

    editor.get_by_role("button", name="Save placement").click()
    expect(page.get_by_role("status").filter(has_text="Placement saved.")).to_be_visible()
    _wait_until(
        lambda: (
            e2e_state.database.get_clip_placement("wave.webm", is_entrance_sound=False)
            == ClipPlacement(
                x=0,
                y=0,
                width=640,
                height=360,
                rotation=15.0,
                crop=PlacementCrop(left=50.0),
                x_max=1000,
                width_max=800,
            )
        ),
        "The placement wasn't saved",
    )

    # Random X off again: saved as a fixed value.
    editor.get_by_label("Random X", exact=True).uncheck()
    expect(max_x).to_be_hidden()
    editor.get_by_role("button", name="Save placement").click()
    _wait_until(
        lambda: (
            (placement := e2e_state.database.get_clip_placement("wave.webm", is_entrance_sound=False)) is not None
            and placement.x_max is None
            and placement.width_max == 800
        ),
        "Random X wasn't switched off",
    )


def test_the_player_plays_the_video_in_the_placement_frame(page: Page, data: E2EData) -> None:
    data.add_clip("wave", video=True)
    page.add_init_script(_SLOW_VIDEOS)
    page.goto("/admin/soundboard")
    page.get_by_role("button", name="Edit !wave").click()
    editor = page.get_by_test_id("placement-editor")
    expect(editor).to_be_visible()

    editor.get_by_role("button", name="Play !wave").click()

    # One view: the playing video is in the frame's crop element (where the placement puts it), the still one hides.
    playing = editor.locator("[data-placement-crop] > video:not(.placement-video)")
    expect(playing).to_have_count(1)
    page.wait_for_function(
        "() => { const v = document.querySelector('[data-placement-crop] > video:not(.placement-video)');"
        + " return v && !v.paused; }",
        polling=100,
    )
    expect(editor.locator(".placement-video")).to_have_css("visibility", "hidden")


def test_play_on_stream_from_the_soundboard_page(page: Page, e2e_state: E2EAppState, data: E2EData) -> None:
    data.add_clip("wave", video=True)
    e2e_state.database.set_soundboard_clip_placement(
        name="wave", placement=ClipPlacement(x=100, y=100, width=320, height=180, x_max=500)
    )
    # Even while the soundboard is switched off.
    e2e_state.is_soundboard_enabled = False
    overlay = page.context.new_page()
    _open_overlay(overlay, e2e_state)
    page.bring_to_front()
    page.goto("/admin/soundboard")

    page.get_by_role("button", name="Play !wave on stream").click()

    expect(page.get_by_role("status").filter(has_text="Playing !wave on stream.")).to_be_visible()
    clip: Final = _wait_for_clip(overlay)
    bounds = clip["bounds"]
    assert isinstance(bounds, list)
    assert 100 <= bounds[0] <= 500
    assert bounds[2:] == [320, 180]
    assert clip["muted"] is False
