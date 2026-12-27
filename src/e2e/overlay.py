"""The overlay in end-to-end tests, opened without its key ending up in failure output (#582).

The overlay's URL carries its key in the query string. pytest prints the arguments of the test function and of the
frame that failed, and explains failed `assert`s with the `repr` of every value in them; Playwright puts the URL into
the `repr` of a page, frame, locator and response, and into the message of a failed navigation or request. So:

- open the overlay with `OverlayPage(page.context.new_page()).goto(state)` (or the `overlay` fixture), never with
  `page.goto(state.overlay_url())`, and pass the `OverlayPage` (whose `repr` hides the URL) to helpers, not its page;
- in `assert`s, use `OverlayPage.evaluate` rather than `overlay.page.evaluate`;
- fetch the overlay page with `fetch_overlay`;
- compare values that contain the key into a `bool` first, and assert that (`assert same, "..."`).

`src/test/test_e2e_overlay_key.py` fails if a test calls `overlay_url()` itself."""

import hashlib
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING
from typing import Any
from typing import Final
from typing import Literal
from typing import Optional

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page

if TYPE_CHECKING:
    from e2e.server import E2EAppState

_KEY: Final = re.compile(r"key=[^&\s'\"]*")


class Secret(str):
    """A string that contains a secret (the overlay's key or its URL). Its `repr` doesn't show it, so it isn't printed
    as an argument or in an `assert`'s explanation. (Comparing two strings with `==` in an `assert` still shows them in
    pytest's diff: compare into a `bool` first.)"""

    __slots__ = ()

    def __repr__(self) -> str:
        return "<secret>"


def redact_overlay_key(text: str) -> str:
    """`text` with every `key=...` (as in the overlay's URL) masked, e.g. for error messages of the overlay page."""
    return _KEY.sub("key=<hidden>", text)


def _overlay_url(state: "E2EAppState", *, preview: bool = False, query: str = "", key: Optional[str] = None) -> Secret:
    """The overlay's URL with the current key (or `key`), plus `query` (e.g. "&clock=manual")."""
    url: Final = state.overlay_url(preview=preview) if key is None else f"/overlay?key={key}"
    return Secret(url + query)


def _wait_until(condition: Callable[[], bool], message: str) -> None:
    deadline: Final = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline, message
        time.sleep(0.05)


class OverlayPage:
    """A browser page for the overlay. Its `repr` doesn't show the URL, and a failed navigation doesn't either. It
    also has helpers for the renderer's tests (#574, #577), driven through `window.overlayStage`."""

    def __init__(self, page: Page) -> None:
        self.page = page

    def __repr__(self) -> str:
        return "<overlay page>"

    def goto(self, state: "E2EAppState", *, preview: bool = False, query: str = "") -> None:
        """Opens the overlay with the current key (`query` is added to its URL). Doesn't wait for anything else."""
        try:
            self.page.goto(_overlay_url(state, preview=preview, query=query))
        except PlaywrightError:
            raise AssertionError("The overlay page didn't load") from None

    def evaluate(self, expression: str, arg: object = None) -> Any:  # noqa: ANN401  # Like `Page.evaluate`.
        return self.page.evaluate(expression, arg)

    def wait_for_function(
        self,
        expression: str,
        *,
        arg: object = None,
        polling: float | Literal["raf"] = "raf",
        timeout: Optional[float] = None,
    ) -> None:
        self.page.wait_for_function(expression, arg=arg, polling=polling, timeout=timeout)

    def open(self, state: "E2EAppState", query: str) -> None:
        """Opens the overlay (`query` is added to its URL) and waits until it's connected and its renderer runs."""
        before: Final = set(state.overlay_event_queues)
        self.goto(state, query=query)
        _wait_until(lambda: bool(set(state.overlay_event_queues) - before), "The overlay didn't connect")
        self.page.wait_for_function(
            "(() => { const s = window.overlayStage.status(); return s.renderer || s.error; })()"
        )
        assert self.evaluate("window.overlayStage.status().renderer") in ("webgl", "webgpu", "canvas")

    def open_manual(self, state: "E2EAppState") -> None:
        """Opens the overlay as a preview on the manual clock (#574)."""
        self.open(state, "&preview=1&clock=manual&seed=7")
        assert self.evaluate("window.overlayStage.clock !== null")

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


@dataclass(frozen=True, repr=False)
class OverlayResponse:
    """The server's answer for the overlay page (whose HTML is handed the key, so it's not in the `repr` either)."""

    status: int
    headers: dict[str, str]
    text: str

    def __repr__(self) -> str:
        return f"<overlay response status={self.status}>"


def fetch_overlay(page: Page, state: "E2EAppState", *, key: Optional[str] = None) -> OverlayResponse:
    """Requests the overlay page with the current key (or `key`), in `page`'s browser context."""
    __tracebackhide__ = True  # Its arguments (`key`) aren't printed.
    try:
        response: Final = page.request.get(_overlay_url(state, key=key))
    except PlaywrightError:
        raise AssertionError("The overlay page couldn't be requested") from None
    return OverlayResponse(status=response.status, headers=response.headers, text=response.text())
