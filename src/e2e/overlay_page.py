"""The overlay page in the end-to-end tests of the renderer (#574, #577), driven through `window.overlayStage`."""

import hashlib
import time
from collections.abc import Callable
from typing import Final
from typing import Optional

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page

from e2e.server import E2EAppState


def _wait_until(condition: Callable[[], bool], message: str) -> None:
    deadline: Final = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline, message
        time.sleep(0.05)


class OverlayPage:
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
