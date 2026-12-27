"""End-to-end tests for the renderer's manual clock (#574): only a preview with `clock=manual` gets it; on it, tweens,
GIFs, videos and scheduled callbacks follow the clock, and the frame at a given time is the same in every run."""

import hashlib
import time
from collections.abc import Callable
from typing import Final
from typing import Optional

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page

from chatbot2k.models.soundboard_event import SoundboardEvent
from chatbot2k.stage.animations import Animation
from chatbot2k.stage.animations import AnimationPreset
from chatbot2k.stage.elements import ElementHide
from chatbot2k.stage.elements import ElementHideEvent
from chatbot2k.stage.elements import ElementShow
from chatbot2k.stage.elements import ElementShowEvent
from chatbot2k.stage.templates import GifNode
from chatbot2k.stage.templates import GroupNode
from chatbot2k.stage.templates import RectNode
from e2e.helpers import E2EData
from e2e.server import E2EAppState

_DURATION_MS: Final = 1000
# Fading in (quadOut, as in frontend/overlay/animations.js), with a GIF, so GIF frames are compared, too.
_FADING: Final = ElementShow(
    id="fading",
    template="test",
    layer_id=None,
    root=GroupNode(
        x=200,
        y=300,
        children=[
            RectNode(width=400, height=200, fill="#ff0000"),
            GifNode(asset="sparkle", src="/static/stage/sparkle.gif", x=20, y=20, width=112, height=112),
        ],
    ),
    enter=Animation(preset=AnimationPreset.FADE, duration_ms=_DURATION_MS),
    exit=Animation(preset=AnimationPreset.FADE, duration_ms=400),
)
# Sliding in from the left (cubicOut): from 40 px beyond the left edge to x = 200.
_SLIDING: Final = ElementShow(
    id="sliding",
    template="test",
    layer_id=None,
    root=RectNode(x=200, y=700, width=400, height=200, fill="#00aaff"),
    enter=Animation(preset=AnimationPreset.SLIDE_LEFT, duration_ms=_DURATION_MS),
    exit=Animation(preset=AnimationPreset.NONE, duration_ms=0),
)
_SLIDE_FROM: Final = 200 - (200 + 400) - 40
_TIMES_MS: Final = (0, 100, 250, 500, 750, 1000, 1500)


def _quad_out(t: float) -> float:
    return t * (2 - t)


def _cubic_out(t: float) -> float:
    return 1 - (1 - t) ** 3


def _wait_until(condition: Callable[[], bool], message: str) -> None:
    deadline: Final = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline, message
        time.sleep(0.05)


class _Overlay:
    """An overlay page. Its URL carries the overlay's key, so it's kept out of failure output: pytest shows the
    arguments of failing frames, and this `repr` doesn't show the URL."""

    def __init__(self, page: Page) -> None:
        self.page = page

    def __repr__(self) -> str:
        return "<overlay page>"

    def open(self, state: E2EAppState, query: str) -> None:
        """Opens the overlay (`query` is added to its URL) and waits until it's connected."""
        before: Final = set(state.overlay_event_queues)
        try:
            self.page.goto(state.overlay_url() + query)
        except PlaywrightError:
            raise AssertionError("The overlay page didn't load") from None
        _wait_until(lambda: bool(set(state.overlay_event_queues) - before), "The overlay didn't connect")
        self.page.wait_for_function(
            "(() => { const s = window.overlayStage.status(); return s.renderer || s.error; })()"
        )
        assert self.evaluate("window.overlayStage.status().renderer") in ("webgl", "webgpu", "canvas")

    def open_manual(self, state: E2EAppState) -> None:
        self.open(state, "&preview=1&clock=manual&seed=7")
        assert self.evaluate("window.overlayStage.clock !== null")

    def evaluate(self, expression: str, arg: object = None) -> object:
        return self.page.evaluate(expression, arg)

    def wait_for(self, expression: str, timeout: float = 8000) -> None:
        self.page.wait_for_function(expression, polling=50, timeout=timeout)

    def seek(self, t: float) -> None:
        self.evaluate("(t) => window.overlayStage.clock.seek(t)", t)

    def element(self, element_id: str) -> dict[str, object]:
        return self.page.evaluate("(id) => window.overlayStage.elements().find((e) => e.id === id)", element_id)

    def clip(self) -> Optional[dict[str, object]]:
        return self.page.evaluate("window.overlayStage.elements().find((e) => e.template === 'clip')")

    def frame_hash(self) -> str:
        data_url: Final[str] = self.page.evaluate("window.overlayStage.clock.frame()")
        assert data_url.startswith("data:image/png;base64,")
        return hashlib.sha256(data_url.encode()).hexdigest()


def _number(value: object) -> float:
    assert isinstance(value, (int, float)), value
    return float(value)


def _run(overlay: _Overlay, state: E2EAppState) -> list[tuple[dict[str, object], dict[str, object], str]]:
    """Shows both elements on a fresh manual overlay and records them and the frame at each of `_TIMES_MS`."""
    overlay.open_manual(state)
    state.send_to_overlays(ElementShowEvent(element_show=_FADING))
    state.send_to_overlays(ElementShowEvent(element_show=_SLIDING))
    overlay.wait_for("window.overlayStage.elements().filter((e) => e.ready).length === 2")
    # Nothing moves on its own.
    overlay.page.wait_for_timeout(300)
    assert overlay.evaluate("window.overlayStage.clock.now()") == 0
    assert overlay.element("fading")["alpha"] == 0
    records: Final[list[tuple[dict[str, object], dict[str, object], str]]] = []
    for t in _TIMES_MS:
        overlay.seek(t)
        records.append((overlay.element("fading"), overlay.element("sliding"), overlay.frame_hash()))
    return records


def test_frames_at_fixed_times_follow_the_tween_and_repeat_in_every_run(page: Page, e2e_state: E2EAppState) -> None:
    overlay: Final = _Overlay(page.context.new_page())
    first: Final = _run(overlay, e2e_state)
    for t, (fading, sliding, _) in zip(_TIMES_MS, first, strict=True):
        progress = min(1.0, t / _DURATION_MS)
        assert abs(_number(fading["alpha"]) - _quad_out(progress)) <= 0.001, (t, fading)
        expected_x = _SLIDE_FROM + (200 - _SLIDE_FROM) * _cubic_out(progress)
        assert abs(_number(sliding["x"]) - expected_x) <= 1, (t, sliding)
    # The frames change while the elements move.
    hashes: Final = [frame for _, _, frame in first]
    assert len(set(hashes[:6])) == 6

    # A second run in a fresh page: the same properties and the same frames.
    second: Final = _run(_Overlay(page.context.new_page()), e2e_state)
    assert second == first


def test_seeking_back_into_a_running_tween_shows_the_same_frame(page: Page, e2e_state: E2EAppState) -> None:
    overlay: Final = _Overlay(page.context.new_page())
    overlay.open_manual(e2e_state)
    e2e_state.send_to_overlays(ElementShowEvent(element_show=_SLIDING))
    overlay.wait_for("window.overlayStage.elements().some((e) => e.ready)")
    overlay.seek(250)
    at_250: Final = (overlay.element("sliding"), overlay.frame_hash())
    overlay.seek(600)
    assert overlay.element("sliding") != at_250[0]
    overlay.seek(250)
    assert (overlay.element("sliding"), overlay.frame_hash()) == at_250
    # Before its start: where it started.
    overlay.seek(0)
    assert overlay.element("sliding")["x"] == round(_SLIDE_FROM)


def test_an_element_hides_on_the_clock(page: Page, e2e_state: E2EAppState) -> None:
    overlay: Final = _Overlay(page.context.new_page())
    overlay.open_manual(e2e_state)
    empty: Final = overlay.frame_hash()
    e2e_state.send_to_overlays(ElementShowEvent(element_show=_SLIDING))
    overlay.wait_for("window.overlayStage.elements().some((e) => e.ready)")
    overlay.seek(2000)
    shown: Final = overlay.frame_hash()
    e2e_state.send_to_overlays(ElementHideEvent(element_hide=ElementHide(id="sliding", exit=_FADING.exit)))
    # It leaves (fade, 400 ms) from the clock's time when the hide arrives (2000); meanwhile nothing moves on its own.
    overlay.wait_for("window.overlayStage.elements().length === 0")
    overlay.page.wait_for_timeout(300)
    assert overlay.frame_hash() == shown
    overlay.seek(2200)
    leaving: Final = overlay.frame_hash()
    assert leaving not in (shown, empty)
    overlay.page.wait_for_timeout(200)
    assert overlay.frame_hash() == leaving
    overlay.seek(2399)
    assert overlay.frame_hash() not in (leaving, empty)
    # Gone once the clock reaches its end.
    overlay.seek(2400)
    assert overlay.frame_hash() == empty


def test_callbacks_fire_at_their_clock_time_and_only_once(page: Page, e2e_state: E2EAppState) -> None:
    overlay: Final = _Overlay(page.context.new_page())
    overlay.open_manual(e2e_state)
    overlay.evaluate(
        """() => {
            window.fired = [];
            const clock = window.overlayStage.clock;
            for (const ms of [300, 100, 200, 100]) clock.after(ms, () => window.fired.push([ms, clock.now()]));
            const cancel = clock.after(150, () => window.fired.push(['cancelled', clock.now()]));
            cancel();
        }"""
    )
    overlay.page.wait_for_timeout(500)
    assert overlay.evaluate("window.fired") == []
    overlay.seek(99)
    assert overlay.evaluate("window.fired") == []
    # A jump fires them in time order, each with the clock at its own time.
    overlay.seek(250)
    assert overlay.evaluate("window.fired") == [[100, 100], [100, 100], [200, 200]]
    assert overlay.evaluate("window.overlayStage.clock.now()") == 250
    # Back and forward again: nothing fires twice.
    overlay.seek(0)
    overlay.seek(250)
    assert overlay.evaluate("window.fired") == [[100, 100], [100, 100], [200, 200]]
    overlay.evaluate("window.overlayStage.clock.step(50)")
    assert overlay.evaluate("window.fired") == [[100, 100], [100, 100], [200, 200], [300, 300]]


def test_a_video_follows_the_clock_and_ends_on_it(page: Page, e2e_state: E2EAppState, data: E2EData) -> None:
    data.add_clip("wave", video=True)
    overlay: Final = _Overlay(page.context.new_page())
    overlay.open_manual(e2e_state)
    e2e_state.send_to_overlays(SoundboardEvent(clip_url="/static/soundboard/wave.webm", volume=1.0))
    overlay.wait_for("window.overlayStage.elements().some((e) => e.template === 'clip' && e.ready)")
    overlay.page.wait_for_timeout(300)
    clip: Final = overlay.clip()
    assert clip is not None
    assert clip["time"] == 0
    assert clip["muted"] is True
    overlay.seek(400)
    assert (overlay.clip() or {}).get("time") == 0.4
    overlay.seek(200)
    assert (overlay.clip() or {}).get("time") == 0.2
    # The test video is one second long: removed once the clock passes its end, not before.
    overlay.seek(900)
    assert overlay.clip() is not None
    overlay.seek(1500)
    assert overlay.evaluate("window.overlayStage.elements()") == []


def test_only_a_preview_can_run_on_the_manual_clock(page: Page, e2e_state: E2EAppState) -> None:
    """The live overlay always runs on the real clock: `clock=manual` without `preview=1` is ignored."""
    overlay: Final = _Overlay(page.context.new_page())
    overlay.open(e2e_state, "&clock=manual")
    assert overlay.evaluate("window.overlayStage.clock") is None
    overlay.open(e2e_state, "&preview=1")
    assert overlay.evaluate("window.overlayStage.clock") is None
    overlay.open(e2e_state, "&preview=1&clock=manual")
    assert overlay.evaluate("window.overlayStage.clock.seed") == 1
    assert overlay.evaluate("window.overlayStage.clock.now()") == 0
