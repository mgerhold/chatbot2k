"""End-to-end tests for texts that shrink to fit their box (#622) in the overlay renderer, on its manual clock (#574): a
short text keeps its size, a longer one shrinks until it fits, and one that doesn't fit even at the smallest size is
cut off with an ellipsis. What's drawn stays inside the box, and the frames at a fixed time are the same every run."""

from typing import Any
from typing import Final
from typing import cast

from playwright.sync_api import Page

from chatbot2k.stage.animations import NO_ANIMATION
from chatbot2k.stage.elements import ElementShow
from chatbot2k.stage.elements import ElementShowEvent
from chatbot2k.stage.templates import TextNode
from e2e.overlay import OverlayPage
from e2e.server import E2EAppState

_BOX_WIDTH: Final = 600
_BOX_HEIGHT: Final = 150
_FONT_SIZE: Final = 64
_MIN_FONT_SIZE: Final = 20
_SHORT: Final = "Hi!"
_MEDIUM: Final = "This text is too long for one line at the full size, so it shrinks."
_LONG: Final = " ".join(["Far too many words for this little box, even at the smallest size."] * 6)
# Each text's top left corner (its anchor), one below the other.
_TEXTS: Final = {"short": (_SHORT, 100), "medium": (_MEDIUM, 330), "long": (_LONG, 560)}
_LEFT: Final = 100
_TIME_MS: Final = 500
# Glyphs and antialiasing may stick out of the measured box by a pixel or two.
_TOLERANCE: Final = 3


def _element(element_id: str, text: str, y: int, *, x: int = _LEFT, fit: bool = True) -> ElementShow:
    return ElementShow(
        id=element_id,
        template="test",
        layer_id=None,
        root=TextNode(
            text=text,
            x=x,
            y=y,
            font_size=_FONT_SIZE,
            fill="#ffffff",
            max_width=_BOX_WIDTH,
            max_height=_BOX_HEIGHT,
            fit="shrink" if fit else "none",
            min_font_size=_MIN_FONT_SIZE,
        ),
        enter=NO_ANIMATION,
        exit=NO_ANIMATION,
    )


# The bounding box (left, top, right, bottom) of the drawn pixels of the frame (a PNG data URL) inside a rectangle.
_DRAWN_BOX: Final = """async ([url, left, top, width, height]) => {
    const image = new Image();
    image.src = url;
    await image.decode();
    const canvas = document.createElement("canvas");
    canvas.width = 1920;
    canvas.height = 1080;
    const context = canvas.getContext("2d");
    context.drawImage(image, 0, 0);
    const data = context.getImageData(left, top, width, height).data;
    let box = null;
    for (let y = 0; y < height; y++) {
        for (let x = 0; x < width; x++) {
            if (data[(y * width + x) * 4 + 3] === 0) continue;
            const [px, py] = [left + x, top + y];
            box = box
                ? [Math.min(box[0], px), Math.min(box[1], py), Math.max(box[2], px), Math.max(box[3], py)]
                : [px, py, px, py];
        }
    }
    return box;
}"""


def _show_all(overlay: OverlayPage, state: E2EAppState) -> None:
    overlay.open_manual(state)
    elements: Final = [_element(element_id, text, y) for element_id, (text, y) in _TEXTS.items()]
    # A long text without fitting, to the right: it isn't fitted.
    elements.append(_element("fixed", _LONG[:60], 100, x=1100, fit=False))
    for element in elements:
        state.send_to_overlays(ElementShowEvent(element_show=element))
    ids: Final = ", ".join(f"'{element.id}'" for element in elements)
    overlay.wait_for(f"[{ids}].every((id) => window.overlayStage.elements().some((e) => e.id === id && e.ready))")
    overlay.seek(_TIME_MS)


def _fitted(overlay: OverlayPage, element_id: str) -> dict[str, Any]:
    fitted: Final = cast(list[dict[str, Any]], overlay.element(element_id)["fitted"])
    assert len(fitted) == 1, fitted
    return fitted[0]


def _record(overlay: OverlayPage) -> tuple[dict[str, dict[str, Any]], str]:
    return {element_id: _fitted(overlay, element_id) for element_id in _TEXTS}, overlay.frame_hash()


def test_texts_shrink_to_fit_their_box_or_are_cut_off(page: Page, e2e_state: E2EAppState) -> None:
    overlay: Final = OverlayPage(page.context.new_page())
    _show_all(overlay, e2e_state)
    short, medium, long = (_fitted(overlay, element_id) for element_id in _TEXTS)

    # The short text keeps its size and its text, on one line.
    assert short["path"] == ""
    assert (short["fontSize"], short["text"], short["truncated"], short["breakWords"]) == (
        _FONT_SIZE,
        _SHORT,
        False,
        False,
    )
    assert short["height"] < _FONT_SIZE * 2
    # The medium one shrinks to a whole pixel size in between, and fits.
    assert _MIN_FONT_SIZE < medium["fontSize"] < _FONT_SIZE
    assert medium["fontSize"] == int(medium["fontSize"])
    assert (medium["text"], medium["truncated"]) == (_MEDIUM, False)
    # The long one is at the smallest size, cut off after the last line that fits, with an ellipsis.
    assert (long["fontSize"], long["truncated"]) == (_MIN_FONT_SIZE, True)
    shown: Final = str(long["text"])
    assert shown.endswith("\u2026")
    assert len(shown) < len(_LONG)
    lines: Final = shown.split("\n")
    assert len(lines) >= 2
    assert " ".join(line.strip() for line in lines)[:-1].rstrip() in _LONG
    for fitted in (short, medium, long):
        assert fitted["width"] <= _BOX_WIDTH + 1, fitted
        assert fitted["height"] <= _BOX_HEIGHT, fitted
    # Without fitting, a text isn't measured or changed.
    assert "fitted" not in overlay.element("fixed")

    # What's drawn stays in each box.
    frame: Final = overlay.evaluate("window.overlayStage.clock.frame()")
    for element_id, (_, top) in _TEXTS.items():
        drawn = overlay.evaluate(_DRAWN_BOX, [frame, 0, top - 60, 1000, _BOX_HEIGHT + 120])
        assert drawn is not None, element_id
        left, upper, right, lower = drawn
        assert left >= _LEFT - _TOLERANCE, (element_id, drawn)
        assert upper >= top - _TOLERANCE, (element_id, drawn)
        assert right <= _LEFT + _BOX_WIDTH + _TOLERANCE, (element_id, drawn)
        assert lower <= top + _BOX_HEIGHT + _TOLERANCE, (element_id, drawn)
    # The long text fills its box nearly to the bottom.
    long_drawn: Final = overlay.evaluate(_DRAWN_BOX, [frame, 0, 500, 1000, _BOX_HEIGHT + 120])
    assert long_drawn[3] >= 560 + _BOX_HEIGHT - 2 * _MIN_FONT_SIZE

    # A fresh page at the same time: the same fit and the same frame.
    first: Final = _record(overlay)
    again: Final = OverlayPage(page.context.new_page())
    _show_all(again, e2e_state)
    assert _record(again) == first
