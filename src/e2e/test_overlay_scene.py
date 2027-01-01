"""End-to-end tests for scenes (#683) on the renderer's manual clock (#574): nodes with a lifetime of their own (hidden
before their start, their exit ending exactly at their end), a node that stays until the outro, the element hiding
and removing itself at the scene's times, and the speech's cues in the TTS channel."""

from typing import Final

from playwright.sync_api import Page

from chatbot2k.stage.animations import NO_ANIMATION
from chatbot2k.stage.animations import AnimationPreset
from chatbot2k.stage.elements import ElementShow
from chatbot2k.stage.elements import ElementShowEvent
from chatbot2k.stage.templates import GroupNode
from chatbot2k.stage.templates import MotionClip
from chatbot2k.stage.templates import NodeMotion
from chatbot2k.stage.templates import RectNode
from chatbot2k.stage.templates import SoundCue
from e2e.overlay import OverlayPage
from e2e.server import E2EAppState

_FADE: Final = MotionClip(preset=AnimationPreset.FADE, duration_ms=500, easing="linear")

# "own": shows from 500 ms, fades in until 1000 ms, fades out from 1500 until its end at 2000 ms. "stays": from the
# start until the outro (hidden at 2500 ms), then fades out in 500 ms. The element is removed at 3200 ms (the speech
# ends).
_SCENE: Final = ElementShow(
    id="scene",
    template="test",
    layer_id=None,
    root=GroupNode(
        children=[
            RectNode(
                id="own",
                x=100,
                y=100,
                width=200,
                height=200,
                fill="#ff0000",
                motion=NodeMotion(enter=_FADE, exit=_FADE, start_ms=500, end_ms=2000),
            ),
            RectNode(
                id="stays",
                x=600,
                y=100,
                width=200,
                height=200,
                fill="#00ff00",
                motion=NodeMotion(exit=_FADE),
            ),
        ],
    ),
    sounds=[SoundCue(asset="speech", src="/static/stage/chime.wav", at_ms=1000, kind="tts")],
    enter=NO_ANIMATION,
    exit=NO_ANIMATION,
    hide_at_ms=2500,
    remove_at_ms=3200,
)


def _alphas(overlay: OverlayPage) -> dict[str, float]:
    element: Final = overlay.element("scene")
    assert element is not None
    nodes = element["nodes"]
    assert isinstance(nodes, list)
    return {str(node["path"]): float(node["alpha"]) for node in nodes}  # type: ignore[index]


def test_a_scene_times_its_nodes_and_hides_and_removes_itself(page: Page, e2e_state: E2EAppState) -> None:
    overlay: Final = OverlayPage(page.context.new_page())
    overlay.open_manual(e2e_state)
    empty: Final = overlay.frame_hash()
    e2e_state.send_to_overlays(ElementShowEvent(element_show=_SCENE))
    overlay.wait_for("window.overlayStage.elements().some((e) => e.id === 'scene' && e.ready)")
    expected: Final = {
        0: (0.0, 1.0),
        499: (0.0, 1.0),
        750: (0.5, 1.0),
        1000: (1.0, 1.0),
        1750: (0.5, 1.0),
        2000: (0.0, 1.0),
    }
    for t, (own, stays) in expected.items():
        overlay.seek(t)
        alphas = _alphas(overlay)
        assert abs(alphas["0"] - own) <= 0.001, (t, alphas)
        assert abs(alphas["1"] - stays) <= 0.001, (t, alphas)
    # The speech's cue plays in the TTS channel (recorded only: the preview is silent).
    assert overlay.evaluate("window.overlayStage.cues()") == [
        {"volume": 1.0, "layerId": None, "kind": "tts", "played": False}
    ]
    # At 2500 ms it hides itself, and the outro's exit plays.
    overlay.seek(2500)
    overlay.wait_for("window.overlayStage.elements().length === 0")
    overlay.seek(2750)
    assert overlay.frame_hash() != empty
    overlay.seek(3200)
    assert overlay.frame_hash() == empty
