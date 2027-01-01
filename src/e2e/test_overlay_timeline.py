"""End-to-end tests for the timeline of templates' nodes (#577) on the renderer's manual clock (#574): nested groups,
enter and exit presets, tweens with yoyo, and sound cues (recorded only: the preview is silent). Properties and frames
at fixed times follow the formulas and repeat in every run."""

from typing import Final

from playwright.sync_api import Page

from chatbot2k.stage.animations import NO_ANIMATION
from chatbot2k.stage.animations import AnimationPreset
from chatbot2k.stage.elements import ElementHide
from chatbot2k.stage.elements import ElementHideEvent
from chatbot2k.stage.elements import ElementShow
from chatbot2k.stage.elements import ElementShowEvent
from chatbot2k.stage.elements import StageElementsEvent
from chatbot2k.stage.templates import GroupNode
from chatbot2k.stage.templates import MotionClip
from chatbot2k.stage.templates import NodeMotion
from chatbot2k.stage.templates import RectNode
from chatbot2k.stage.templates import SoundCue
from chatbot2k.stage.templates import TweenClip
from e2e.overlay import OverlayPage
from e2e.server import E2EAppState

# A group that fades in and moves right; inside it, a square that goes down and back up again (yoyo).
_GROUP: Final = ElementShow(
    id="group",
    template="test",
    layer_id=None,
    seed=42,
    root=GroupNode(
        x=500,
        y=400,
        motion=NodeMotion(
            enter=MotionClip(preset=AnimationPreset.FADE, at_ms=0, duration_ms=1000, easing="linear"),
            tweens=[TweenClip(property="x", to=700, at_ms=0, duration_ms=1000)],
        ),
        children=[
            RectNode(
                width=100,
                height=100,
                fill="#ff0000",
                motion=NodeMotion(
                    tweens=[TweenClip(property="y", to=50, at_ms=500, duration_ms=500, yoyo=True)],
                ),
            ),
        ],
    ),
    enter=NO_ANIMATION,
    exit=NO_ANIMATION,
)
_GROUP_TIMES_MS: Final = (0, 250, 500, 750, 1000, 1250, 1500, 2000)

# A square that slides in from the left half a second late, and one that pops in around its center.
_PRESETS: Final = ElementShow(
    id="presets",
    template="test",
    layer_id=None,
    root=GroupNode(
        children=[
            RectNode(
                x=100,
                y=100,
                width=200,
                height=100,
                fill="#00aaff",
                motion=NodeMotion(enter=MotionClip(preset=AnimationPreset.SLIDE_LEFT, at_ms=500, duration_ms=500)),
            ),
            RectNode(
                x=800,
                y=500,
                width=200,
                height=200,
                fill="#22cc22",
                motion=NodeMotion(enter=MotionClip(preset=AnimationPreset.POP, at_ms=0, duration_ms=450)),
            ),
        ],
    ),
    enter=NO_ANIMATION,
    exit=NO_ANIMATION,
)
# From 40 px beyond the left edge: x = 100 - (100 + 200) - 40.
_SLIDE_FROM: Final = -240

# Fades out 200 ms after the hide, in 400 ms; with sound cues before the hide, in the outro and after it's removed.
_LEAVING: Final = ElementShow(
    id="leaving",
    template="test",
    layer_id=None,
    root=RectNode(
        x=300,
        y=300,
        width=300,
        height=200,
        fill="#ffaa00",
        motion=NodeMotion(exit=MotionClip(preset=AnimationPreset.FADE, at_ms=200, duration_ms=400)),
    ),
    sounds=[
        SoundCue(asset="a", src="/static/stage/sparkle.gif", at_ms=0, volume=0.5),
        SoundCue(asset="b", src="/static/stage/sparkle.gif", at_ms=300),
        SoundCue(asset="c", src="/static/stage/sparkle.gif", at_ms=1400),
        SoundCue(asset="d", src="/static/stage/sparkle.gif", at_ms=1700),
    ],
    enter=NO_ANIMATION,
    exit=NO_ANIMATION,
)


# The alpha (0 to 255) of the frame (a PNG data URL) in the middle of `_LEAVING`'s rectangle.
_PIXEL_ALPHA: Final = """async (url) => {
    const image = new Image();
    image.src = url;
    await image.decode();
    const canvas = document.createElement("canvas");
    canvas.width = 1920;
    canvas.height = 1080;
    const context = canvas.getContext("2d");
    context.drawImage(image, 0, 0);
    return context.getImageData(450, 400, 1, 1).data[3];
}"""


def _quad_in(t: float) -> float:
    return t * t


def _quad_out(t: float) -> float:
    return t * (2 - t)


def _cubic_out(t: float) -> float:
    return 1 - (1 - t) ** 3


def _back_out(t: float) -> float:
    return 1 + 2.70158 * (t - 1) ** 3 + 1.70158 * (t - 1) ** 2


def _number(value: object) -> float:
    assert isinstance(value, (int, float)), value
    return float(value)


def _nodes(overlay: OverlayPage, element_id: str) -> dict[str, dict[str, object]]:
    element: Final = overlay.element(element_id)
    assert element is not None
    nodes = element["nodes"]
    assert isinstance(nodes, list)
    return {str(node["path"]): node for node in nodes}  # type: ignore[index]


def _show(overlay: OverlayPage, state: E2EAppState, element: ElementShow) -> None:
    state.send_to_overlays(ElementShowEvent(element_show=element))
    overlay.wait_for(f"window.overlayStage.elements().some((e) => e.id === '{element.id}' && e.ready)")


def _run_group(overlay: OverlayPage, state: E2EAppState) -> list[tuple[dict[str, dict[str, object]], str]]:
    overlay.open_manual(state)
    _show(overlay, state, _GROUP)
    records: Final[list[tuple[dict[str, dict[str, object]], str]]] = []
    for t in _GROUP_TIMES_MS:
        overlay.seek(t)
        records.append((_nodes(overlay, "group"), overlay.frame_hash()))
    return records


def test_a_group_moves_and_fades_its_children_and_a_yoyo_comes_back(page: Page, e2e_state: E2EAppState) -> None:
    overlay: Final = OverlayPage(page.context.new_page())
    first: Final = _run_group(overlay, e2e_state)
    for t, (nodes, _) in zip(_GROUP_TIMES_MS, first, strict=True):
        progress = min(1.0, t / 1000)
        group, square = nodes[""], nodes["0"]
        assert abs(_number(group["x"]) - (500 + 200 * progress)) <= 0.01, (t, group)
        assert abs(_number(group["alpha"]) - progress) <= 0.001, (t, group)
        # Down from 500 to 1000 ms, back up until 1500 ms.
        down = 0.0 if t <= 500 else 50 * (t - 500) / 500 if t <= 1000 else max(0.0, 50 * (1500 - t) / 500)
        assert abs(_number(square["y"]) - down) <= 0.01, (t, square)
        # Its own alpha stays, but it shows with the group's; it moves with the group.
        assert square["alpha"] == 1
        assert abs(_number(square["shownAlpha"]) - progress) <= 0.001, (t, square)
        assert abs(_number(square["globalX"]) - _number(group["x"])) <= 0.01, (t, square)
        assert abs(_number(square["globalY"]) - (400 + down)) <= 0.01, (t, square)
    assert overlay.element("group")["seed"] == 42
    hashes: Final = [frame for _, frame in first]
    assert len(set(hashes[1:7])) == 6

    # Back into the middle of it: the same frame again.
    overlay.seek(750)
    assert (_nodes(overlay, "group"), overlay.frame_hash()) == first[3]

    # A fresh page: the same properties and frames.
    assert _run_group(OverlayPage(page.context.new_page()), e2e_state) == first


def test_presets_start_late_slide_from_the_edge_and_pop_around_the_center(page: Page, e2e_state: E2EAppState) -> None:
    overlay: Final = OverlayPage(page.context.new_page())
    overlay.open_manual(e2e_state)
    _show(overlay, e2e_state, _PRESETS)
    for t in (0, 225, 450, 499, 750, 1000, 1200):
        overlay.seek(t)
        nodes = _nodes(overlay, "presets")
        sliding, popping = nodes["0"], nodes["1"]
        # The slide waits until 500 ms (off screen until then), then comes in with cubicOut.
        slide = 0.0 if t < 500 else min(1.0, (t - 500) / 500)
        expected_x = _SLIDE_FROM + (100 - _SLIDE_FROM) * _cubic_out(slide)
        assert abs(_number(sliding["x"]) - expected_x) <= 0.01, (t, sliding)
        assert sliding["y"] == 100
        # Pop: scale from 0.3 with backOut, alpha with quadOut in the first 40 %, around the center (100, 100).
        progress = min(1.0, t / 450)
        scale = 1.0 if progress >= 1 else 0.3 + 0.7 * _back_out(progress)
        assert abs(_number(popping["scale"]) - scale) <= 0.001, (t, popping)
        assert abs(_number(popping["alpha"]) - _quad_out(min(1.0, progress / 0.4))) <= 0.001, (t, popping)
        assert abs(_number(popping["x"]) - (800 + 100 * (1 - scale))) <= 0.01, (t, popping)
        assert abs(_number(popping["y"]) - (500 + 100 * (1 - scale))) <= 0.01, (t, popping)


def test_exits_count_from_the_hide_and_sound_cues_follow_the_element(page: Page, e2e_state: E2EAppState) -> None:
    overlay: Final = OverlayPage(page.context.new_page())
    overlay.open_manual(e2e_state)
    empty: Final = overlay.frame_hash()
    _show(overlay, e2e_state, _LEAVING)
    overlay.seek(400)
    assert overlay.element("leaving")["cues"] == [{"asset": "a", "at": 0}, {"asset": "b", "at": 300}]
    overlay.seek(1000)
    shown: Final = overlay.frame_hash()
    e2e_state.send_to_overlays(ElementHideEvent(element_hide=ElementHide(id="leaving", exit=NO_ANIMATION)))
    # Its own exit is none: it keeps showing until its node's exit is over (200 + 400 ms after the hide at 1000).
    overlay.wait_for("window.overlayStage.elements().length === 0")
    overlay.page.wait_for_timeout(200)
    assert overlay.frame_hash() == shown
    overlay.seek(1200)
    assert overlay.frame_hash() == shown
    for t in (1300, 1400, 1500, 1599):
        overlay.seek(t)
        assert overlay.frame_hash() not in (shown, empty), t
    # The cue at 1400 ms is in the outro: it plays.
    assert overlay.evaluate("window.overlayStage.cues().length") == 3
    overlay.seek(1600)
    assert overlay.frame_hash() == empty
    # The cue at 1700 ms is due after it was removed: it doesn't play. Nothing makes a sound in the preview.
    overlay.seek(2500)
    cues: Final = overlay.evaluate("window.overlayStage.cues()")
    assert cues == [
        {"volume": 0.5, "layerId": None, "kind": "overlay", "played": False},
        {"volume": 1.0, "layerId": None, "kind": "overlay", "played": False},
        {"volume": 1.0, "layerId": None, "kind": "overlay", "played": False},
    ]
    assert overlay.evaluate("document.querySelectorAll('audio, video').length") == 0


def test_the_fade_of_an_exit_follows_its_formula(page: Page, e2e_state: E2EAppState) -> None:
    overlay: Final = OverlayPage(page.context.new_page())
    overlay.open_manual(e2e_state)
    _show(overlay, e2e_state, _LEAVING)
    overlay.seek(1000)
    e2e_state.send_to_overlays(ElementHideEvent(element_hide=ElementHide(id="leaving", exit=NO_ANIMATION)))
    overlay.wait_for("window.overlayStage.elements().length === 0")
    # (It's no longer listed once hidden: its alpha is read from the frame, in the middle of the rectangle.)
    for t in (1100, 1200, 1400, 1500):
        overlay.seek(t)
        alpha = _number(overlay.evaluate(_PIXEL_ALPHA, overlay.evaluate("window.overlayStage.clock.frame()"))) / 255
        progress = max(0.0, min(1.0, (t - 1200) / 400))
        assert abs(alpha - (1 - _quad_in(progress))) <= 0.01, (t, alpha)


def test_a_replayed_element_shows_at_rest_without_its_sounds(page: Page, e2e_state: E2EAppState) -> None:
    replayed: Final = _PRESETS.model_copy(update={"id": "replayed", "at_rest": True, "sounds": _LEAVING.sounds})
    overlay: Final = OverlayPage(page.context.new_page())
    overlay.open_manual(e2e_state)
    e2e_state.send_to_overlays(StageElementsEvent(stage_elements=[replayed]))
    overlay.wait_for("window.overlayStage.elements().some((e) => e.id === 'replayed' && e.ready)")
    nodes: Final = _nodes(overlay, "replayed")
    assert nodes["0"]["x"] == 100
    assert nodes["1"]["scale"] == 1
    assert nodes["1"]["alpha"] == 1
    overlay.seek(3000)
    assert overlay.element("replayed")["cues"] == []
    assert overlay.evaluate("window.overlayStage.cues()") == []


def test_the_live_overlay_plays_the_timeline_on_the_real_clock(page: Page, e2e_state: E2EAppState) -> None:
    overlay: Final = OverlayPage(page.context.new_page())
    overlay.open(e2e_state, "")
    assert overlay.evaluate("window.overlayStage.clock") is None
    e2e_state.send_to_overlays(ElementShowEvent(element_show=_PRESETS.model_copy(update={"sounds": _LEAVING.sounds})))
    overlay.wait_for("window.overlayStage.elements().some((e) => e.id === 'presets' && e.ready)")
    # The slide starts after 500 ms and takes 500 ms; the cues at 0 and 300 ms play (the one at 1400 ms, too).
    overlay.wait_for(
        "(() => { const e = window.overlayStage.elements()[0]; return e.nodes[0].x === 100 && e.cues.length >= 2; })()"
    )
    nodes: Final = _nodes(overlay, "presets")
    assert nodes["1"]["scale"] == 1
    assert nodes["1"]["alpha"] == 1
    cues: Final = overlay.evaluate("window.overlayStage.cues()")
    assert isinstance(cues, list)
    assert cues[:2] == [
        {"volume": 0.5, "layerId": None, "kind": "overlay", "played": True},
        {"volume": 1.0, "layerId": None, "kind": "overlay", "played": True},
    ]
