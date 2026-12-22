"""End-to-end tests for soundboard and entrance videos on their layer (#432): the overlay draws them in the container of
the layer their kind is routed to (hidden with it), in the clip's placement, and the placement editor on the
soundboard's edit sheet with its preview on the overlay."""

import time
from collections.abc import Callable
from typing import Final

from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.mixer import SoundKind
from chatbot2k.models.soundboard_event import SoundboardEvent
from chatbot2k.types.clip_placement import ClipPlacement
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
            placement=ClipPlacement(x=100, y=200, width=400, height=400),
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
    width = editor.get_by_label("Width")
    height = editor.get_by_label("Height")
    expect(width).to_have_value("1920")
    assert_accessible(page)

    # Typed: with "keep aspect ratio" (the video is 16:9), the height follows.
    width.fill("960")
    width.press("Tab")
    expect(height).to_have_value("540")
    editor.get_by_role("button", name="Center").click()
    expect(editor.get_by_label("X")).to_have_value("480")
    expect(editor.get_by_label("Y")).to_have_value("270")

    # Dragged: the box moves (and snaps to the edges).
    box = editor.locator("[data-placement-box]")
    box.scroll_into_view_if_needed()
    bounds = box.bounding_box()
    assert bounds is not None
    page.mouse.move(bounds["x"] + bounds["width"] / 2, bounds["y"] + bounds["height"] / 2)
    page.mouse.down()
    page.mouse.move(bounds["x"] + bounds["width"] * 1.5, bounds["y"], steps=8)
    page.mouse.up()
    expect(editor.get_by_label("X")).to_have_value("960")
    expect(editor.get_by_label("Y")).to_have_value("0")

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
        x=int(editor.get_by_label("X").input_value()),
        y=int(editor.get_by_label("Y").input_value()),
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
