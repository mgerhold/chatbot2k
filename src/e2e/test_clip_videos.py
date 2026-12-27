"""End-to-end tests for soundboard and entrance videos on their layer (#432, #457): the overlay draws them in the
container of the layer their kind is routed to (hidden with it), in the clip's placement (cropped and rotated), the
placement editor on the soundboard's edit sheet (one view with the player; rotation, crop and random ranges) with its
preview on the overlay, and "Play on stream" on the soundboard page."""

import re
import time
from collections.abc import Callable
from typing import Final

import pytest
from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.mixer import SoundKind
from chatbot2k.models.soundboard_event import SoundboardEvent
from chatbot2k.types.clip_placement import ClipPlacement
from chatbot2k.types.clip_placement import PlacementCrop
from e2e.helpers import E2EData
from e2e.helpers import Viewport
from e2e.helpers import assert_accessible
from e2e.overlay import OverlayPage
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


def _open_overlay(overlay: OverlayPage, state: E2EAppState, *, preview: bool = False) -> None:
    before: Final = set(state.overlay_event_queues)
    overlay.page.add_init_script(_SLOW_VIDEOS)
    overlay.goto(state, preview=preview)
    if not preview:
        # Browsers only start the audio context after a user interaction. OBS doesn't have this restriction.
        overlay.page.mouse.click(1, 1)
        overlay.wait_for_function("window.overlayMixer.contextState() === 'running'")
    _wait_until(lambda: bool(set(state.overlay_event_queues) - before), "The overlay didn't connect")
    overlay.wait_for_function("(() => { const s = window.overlayStage.status(); return s.renderer || s.error; })()")


def _clips(overlay: OverlayPage) -> list[dict[str, object]]:
    return overlay.evaluate("window.overlayStage.elements().filter((e) => e.template.startsWith('clip'))")


def _wait_for_clip(overlay: OverlayPage, template: str = "clip") -> dict[str, object]:
    overlay.wait_for_function(
        "(template) => window.overlayStage.elements().some((e) => e.template === template && e.ready)",
        arg=template,
        polling=100,
        timeout=8000,
    )
    return next(clip for clip in _clips(overlay) if clip["template"] == template)


def test_a_routed_video_shows_in_its_layer_and_hides_with_it(page: Page, e2e_state: E2EAppState, data: E2EData) -> None:
    data.add_clip("wave", video=True)
    layer_id: Final = data.add_layer("Clips", kinds=("soundboard",))
    data.add_layer("Alerts")  # (on top)
    overlay = OverlayPage(page.context.new_page())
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
    overlay = OverlayPage(page.context.new_page())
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
    overlay = OverlayPage(page.context.new_page())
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


def test_the_stage_preview_shows_videos_silently(overlay: OverlayPage, e2e_state: E2EAppState, data: E2EData) -> None:
    data.add_clip("wave", video=True)
    data.add_layer("Clips", kinds=("soundboard",))
    _open_overlay(overlay, e2e_state, preview=True)

    e2e_state.send_to_overlays(SoundboardEvent(clip_url=_CLIP_URL, volume=1.0))

    clip: Final = _wait_for_clip(overlay)
    assert clip["muted"] is True


def test_the_placement_editor_saves_and_previews_on_the_overlay(
    page: Page, e2e_state: E2EAppState, data: E2EData
) -> None:
    data.add_clip("wave", video=True)
    layer_id: Final = data.add_layer("Clips", kinds=("soundboard",))
    overlay = OverlayPage(page.context.new_page())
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
    page.mouse.move(bounds["x"] + bounds["width"], bounds["y"], steps=8)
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

    # The preview: on the overlay, on the clip's layer, with sound (#464), like a real play (#475: no frame, no label),
    # not saved.
    show: Final = editor.get_by_role("button", name="Show on overlay")
    show.click()
    expect(page.get_by_role("status").filter(has_text="Showing !wave on the overlay")).to_be_visible()
    preview: Final = _wait_for_clip(overlay, "clip-preview")
    assert preview["container"] == f"layer {layer_id}"
    assert preview["muted"] is False
    assert preview["bounds"] == [placed.x, 0, placed.width, placed.height]
    assert preview["parts"] == 1
    assert e2e_state.database.get_clip_placement("wave.webm", is_entrance_sound=False) is None
    # Pressed again while it plays: a second play alongside, not a restart.
    show.click()
    overlay.wait_for_function(
        "window.overlayStage.elements().filter((e) => e.template === 'clip-preview' && e.ready).length === 2",
        polling=100,
        timeout=8000,
    )

    # One save for the whole sheet (#475); Apply keeps it open (#485).
    page.get_by_test_id("clip-editor-form").get_by_role("button", name="Apply", exact=True).click()
    expect(page.get_by_role("status").filter(has_text="!wave saved.")).to_be_visible()
    _wait_until(
        lambda: e2e_state.database.get_clip_placement("wave.webm", is_entrance_sound=False) == placed,
        "The placement wasn't saved",
    )


def test_a_video_is_cropped_and_rotated_around_its_box_center(
    page: Page, e2e_state: E2EAppState, data: E2EData
) -> None:
    data.add_clip("wave", video=True)
    overlay = OverlayPage(page.context.new_page())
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
    # Random size: the largest box is at most the canvas's size (it may reach past the edges, #475).
    editor.get_by_label("Random size", exact=True).check()
    max_width = editor.get_by_label("Width, up to", exact=True)
    # (A range starts at the value itself.)
    expect(max_width).to_have_value("640")
    max_width.fill("1600")
    max_width.press("Tab")
    _wait_for_value(page, "[name=width_max]", "v === 1600")
    _wait_for_value(page, "[name=x_max]", "v === 1000")
    # (1920 px wide would be 1080 px high: as wide as the canvas allows.)
    max_width.fill("1920")
    max_width.press("Tab")
    _wait_for_value(page, "[name=width_max]", "v === 1920")
    max_width.fill("800")
    max_width.press("Tab")
    max_x.fill("1000")
    max_x.press("Tab")
    expect(max_x).to_have_value("1000")
    assert_accessible(page)

    save = page.get_by_test_id("clip-editor-form").get_by_role("button", name="Apply", exact=True)
    save.click()
    expect(page.get_by_role("status").filter(has_text="!wave saved.")).to_be_visible()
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
    save.click()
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

    # One view: the playing video is in the frame's crop element (where the placement puts it), above the still one.
    playing = editor.locator("[data-placement-crop] > video:not(.placement-video)")
    expect(playing).to_have_count(1)
    page.wait_for_function(
        "() => { const v = document.querySelector('[data-placement-crop] > video:not(.placement-video)');"
        + " return v && !v.paused; }",
        polling=100,
    )
    expect(playing).to_have_css("z-index", "1")


def test_play_on_stream_from_the_soundboard_page(page: Page, e2e_state: E2EAppState, data: E2EData) -> None:
    data.add_clip("wave", video=True)
    e2e_state.database.set_soundboard_clip_placement(
        name="wave", placement=ClipPlacement(x=100, y=100, width=320, height=180, x_max=500)
    )
    # Even while the soundboard is switched off.
    e2e_state.is_soundboard_enabled = False
    overlay = OverlayPage(page.context.new_page())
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


def _drag(page: Page, start: tuple[float, float], end: tuple[float, float]) -> None:
    page.mouse.move(*start)
    page.mouse.down()
    page.mouse.move(*end, steps=8)
    page.mouse.up()


def _center(page: Page, selector: str) -> tuple[float, float]:
    bounds: Final = page.locator(selector).bounding_box()
    assert bounds is not None
    return bounds["x"] + bounds["width"] / 2, bounds["y"] + bounds["height"] / 2


def _show_canvas(page: Page) -> None:
    """(Checkboxes and fields below the frame scroll it away; the mouse only reaches what's on the screen.)"""
    page.evaluate("document.querySelector('[data-placement-canvas]').scrollIntoView({ block: 'center' })")


def _value_near(page: Page, name: str, expected: float, tolerance: float) -> None:
    _wait_for_value(page, f"[name={name}]", f"Math.abs(v - {expected}) <= {tolerance}")


def test_the_editor_updates_while_typing_and_rotates_crops_and_sets_ranges_with_the_mouse(
    page: Page, data: E2EData
) -> None:
    data.add_clip("wave", video=True)
    page.goto("/admin/soundboard")
    page.get_by_role("button", name="Edit !wave").click()
    editor = page.get_by_test_id("placement-editor")
    expect(editor).to_have_attribute("data-placement-ready", "true")
    # (The video's ratio must be known for the crop.)
    page.wait_for_function("document.querySelector('[data-placement-video]').readyState >= 1", polling=100)
    box = editor.locator("[data-placement-box]")
    box.scroll_into_view_if_needed()

    # Typing updates the frame right away, before the field is left (#464).
    width = editor.get_by_label("Width (px)", exact=True)
    width.click()
    width.press("Control+a")
    # (Half typed, "9" would be too small: it doesn't count once the whole number is there.)
    page.keyboard.type("960")
    expect(editor.get_by_label("Height (px)", exact=True)).to_have_value("540")
    expect(box).to_have_attribute("style", re.compile(r"width: 50%"))
    x = editor.get_by_label("X (px)", exact=True)
    x.click()
    x.press("Control+a")
    page.keyboard.type("100")
    expect(box).to_have_attribute("style", re.compile(r"left: 5\.208"))
    x.press("Tab")
    expect(x).to_have_value("100")
    expect(width).to_have_value("960")
    y = editor.get_by_label("Y (px)", exact=True)
    y.fill("200")
    y.press("Tab")

    canvas_bounds: Final = editor.locator("[data-placement-canvas]").bounding_box()
    assert canvas_bounds is not None
    scale: Final = 1920 / canvas_bounds["width"]

    _show_canvas(page)
    # The knob rotates the box (a quarter turn clockwise; it snaps to 90°).
    center: Final = _center(page, "[data-placement-box]")
    _drag(page, _center(page, "[data-placement-handle='rotate']"), (center[0] + 120, center[1]))
    expect(editor.get_by_label("Rotation (°)", exact=True)).to_have_value("90")
    rotation = editor.get_by_label("Rotation (°)", exact=True)
    rotation.fill("0")
    rotation.press("Tab")
    expect(box).not_to_have_attribute("style", re.compile(r"rotate"))

    _show_canvas(page)
    # The left crop bar crops a quarter of the picture away: the picture stays, the box shrinks to what's left.
    bounds = box.bounding_box()
    assert bounds is not None
    start = _center(page, "[data-placement-handle='crop-left']")
    _drag(page, start, (start[0] + bounds["width"] / 4, start[1]))
    _value_near(page, "crop_left", 25, 1)
    _value_near(page, "x", 340, 2 * scale)
    _value_near(page, "width", 720, 2 * scale)
    expect(editor.get_by_label("Height (px)", exact=True)).to_have_value("540")

    # Random X: the dashed box of the upper ends; its tag moves the largest X.
    ghost = editor.get_by_test_id("placement-ghost")
    expect(ghost).to_be_hidden()
    editor.get_by_label("Random X", exact=True).check()
    expect(ghost).to_be_visible()
    _show_canvas(page)
    start = _center(page, "[data-placement-handle='ghost-move']")
    _drag(page, start, (start[0] + 300 / scale, start[1]))
    x_value = int(x.input_value())
    _value_near(page, "x_max", x_value + 300, 2 * scale)

    # Random size: its corner sets the largest width.
    editor.get_by_label("Random size", exact=True).check()
    _show_canvas(page)
    width_value = int(width.input_value())
    start = _center(page, "[data-placement-handle='ghost-size']")
    _drag(page, start, (start[0] + 120 / scale, start[1]))
    _value_near(page, "width_max", width_value + 120, 2 * scale)

    # Random rotation: its knob sets the largest rotation (a quarter turn).
    editor.get_by_label("Random rotation", exact=True).check()
    _show_canvas(page)
    ghost_center = _center(page, "[data-placement-ghost]")
    _drag(page, _center(page, "[data-placement-handle='ghost-rotate']"), (ghost_center[0] - 120, ghost_center[1]))
    _value_near(page, "rotation_max", 90, 0)
    expect(editor.get_by_label("Rotation (°)", exact=True)).to_have_value("0")

    # Random crop: the frame of what the upper ends leave; its right edge sets the largest right crop.
    crop_max = editor.get_by_test_id("placement-crop-max")
    expect(crop_max).to_be_hidden()
    editor.get_by_label("Random crop", exact=True).check()
    expect(crop_max).to_be_visible()
    _show_canvas(page)
    bounds = box.bounding_box()
    assert bounds is not None
    # (The whole video is a third wider than the box, which shows three quarters of it.)
    full_width = bounds["width"] / 0.75
    edge = editor.locator("[data-placement-handle='crop-max-right']").bounding_box()
    assert edge is not None
    # (Above the crop bar in the middle, below the corner.)
    start = (edge["x"] + edge["width"] / 2, edge["y"] + edge["height"] / 5)
    _drag(page, start, (start[0] - full_width / 5, start[1]))
    _value_near(page, "crop_right_max", 20, 1.5)
    expect(editor.get_by_label("Right crop", exact=True)).to_have_value("0")
    assert_accessible(page)


def test_a_box_can_reach_past_the_canvas_edges(page: Page, e2e_state: E2EAppState, data: E2EData) -> None:
    """#475: a clip can be only partly visible; the frame shows a margin, and the box's handles stay in view."""
    data.add_clip("wave", video=True)
    overlay = OverlayPage(page.context.new_page())
    _open_overlay(overlay, e2e_state)
    page.bring_to_front()
    page.goto("/admin/soundboard")
    page.get_by_role("button", name="Edit !wave").click()
    editor = page.get_by_test_id("placement-editor")
    expect(editor).to_have_attribute("data-placement-ready", "true")
    width = editor.get_by_label("Width (px)", exact=True)
    width.fill("960")
    width.press("Tab")
    expect(editor.get_by_label("Height (px)", exact=True)).to_have_value("540")
    x = editor.get_by_label("X (px)", exact=True)
    y = editor.get_by_label("Y (px)", exact=True)

    # Dragged past the left and the top edge: at least 32×18 px stay on the canvas.
    _show_canvas(page)
    canvas_bounds: Final = editor.locator("[data-placement-canvas]").bounding_box()
    assert canvas_bounds is not None
    start = _center(page, "[data-placement-box]")
    _drag(page, start, (start[0] - canvas_bounds["width"] * 0.6, start[1] - canvas_bounds["height"] * 0.6))
    expect(x).to_have_value("-928")
    expect(y).to_have_value("-522")

    # The corners of the part that shows stay inside the frame (with its margin), and can still be dragged.
    stage_bounds: Final = editor.locator("[data-placement-stage]").bounding_box()
    assert stage_bounds is not None
    for corner in ("nw", "ne", "sw", "se"):
        handle = editor.locator(f"[data-placement-handle='{corner}']").bounding_box()
        assert handle is not None
        assert stage_bounds["x"] <= handle["x"] <= stage_bounds["x"] + stage_bounds["width"] - handle["width"]
        assert stage_bounds["y"] <= handle["y"] <= stage_bounds["y"] + stage_bounds["height"] - handle["height"]
    knob = editor.locator("[data-placement-handle='rotate']").bounding_box()
    assert knob is not None
    assert stage_bounds["x"] <= knob["x"] and stage_bounds["y"] <= knob["y"]

    # Typed: past the right edge.
    x.fill("1500")
    x.press("Tab")
    y.fill("700")
    y.press("Tab")
    expect(x).to_have_value("1500")
    page.get_by_test_id("clip-editor-form").get_by_role("button", name="Apply", exact=True).click()
    expect(page.get_by_role("status").filter(has_text="!wave saved.")).to_be_visible()
    _wait_until(
        lambda: (
            e2e_state.database.get_clip_placement("wave.webm", is_entrance_sound=False)
            == ClipPlacement(x=1500, y=700, width=960, height=540)
        ),
        "The placement wasn't saved",
    )

    # On the overlay, the box reaches past the canvas (the renderer cuts it off there).
    editor.get_by_role("button", name="Show on overlay").click()
    preview: Final = _wait_for_clip(overlay, "clip-preview")
    assert preview["bounds"] == [1500, 700, 960, 540]


def test_the_edit_sheet_is_wide_enough_for_the_placement_fields(page: Page, viewport: Viewport, data: E2EData) -> None:
    """#485: on desktop the edit sheet is wide, the frame is next to the fields, one row per value, and the numbers of
    random ranges are readable (not cut off in their fields)."""
    if viewport.is_mobile:
        pytest.skip("On phones the sheet stays a full-width bottom sheet.")
    data.add_clip("wave", video=True)
    page.goto("/admin/soundboard")
    page.get_by_role("button", name="Edit !wave").click()
    sheet = page.get_by_role("dialog", name="Edit !wave")
    editor = sheet.get_by_test_id("placement-editor")
    expect(editor).to_be_visible()
    sheet_box = sheet.bounding_box()
    assert sheet_box is not None
    assert sheet_box["width"] >= 0.85 * viewport.width

    for toggle in ("Random X", "Random Y", "Random size", "Random rotation", "Random crop"):
        editor.get_by_label(toggle, exact=True).check()
    for label, value in [
        ("X (px)", "1565"),
        ("X, up to", "1888"),
        ("Y (px)", "-1062"),
        ("Y, up to", "1062"),
        ("Width (px)", "1920"),
        ("Width, up to", "1920"),
        ("Rotation (°)", "-180.0"),
        ("Rotation, up to", "180.0"),
        ("Left crop, up to", "45.5"),
    ]:
        editor.get_by_label(label, exact=True).fill(value)

    # The frame on the left, the fields on the right.
    stage = editor.locator("[data-placement-stage]").bounding_box()
    fields = editor.locator("[data-placement-form]").bounding_box()
    assert stage is not None and fields is not None
    assert stage["x"] + stage["width"] <= fields["x"]
    # One row per value: X and Y are above each other.
    x_box = editor.get_by_label("X (px)", exact=True).bounding_box()
    y_box = editor.get_by_label("Y (px)", exact=True).bounding_box()
    assert x_box is not None and y_box is not None
    assert y_box["y"] > x_box["y"] + x_box["height"]

    cut_off = editor.locator("input[type=number]").evaluate_all(
        """(inputs) => inputs
            .filter((input) => input.offsetParent !== null)
            .filter((input) => input.scrollWidth > input.clientWidth)
            .map((input) => `${input.name}=${input.value}`)"""
    )
    assert cut_off == []
