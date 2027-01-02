"""End-to-end tests for animated WebPs on the overlay (#702): an animated image element plays a WebP's frames (decoded
with WebCodecs), following the preview's manual clock like a GIF."""

import shutil
from pathlib import Path
from typing import Final

from playwright.sync_api import Page

from chatbot2k import constants
from chatbot2k.stage.animations import Animation
from chatbot2k.stage.animations import AnimationPreset
from chatbot2k.stage.assets import asset_url
from chatbot2k.stage.elements import ElementShow
from chatbot2k.stage.elements import ElementShowEvent
from chatbot2k.stage.templates import GifNode
from e2e.overlay import OverlayPage
from e2e.server import E2EAppState

# 32x32: red, green and blue for 100 ms each.
_ANIMATED: Final = Path(__file__).resolve().parent / "assets" / "animated.webp"


def _show(state: E2EAppState, src: str) -> None:
    state.send_to_overlays(
        ElementShowEvent(
            element_show=ElementShow(
                id="knight",
                template="test",
                layer_id=None,
                root=GifNode(asset="knight", src=src, x=100, y=100, width=200, height=200),
                enter=Animation(preset=AnimationPreset.NONE, duration_ms=0),
                exit=Animation(preset=AnimationPreset.NONE, duration_ms=0),
            )
        )
    )


def test_an_animated_webp_follows_the_manual_clock(page: Page, e2e_state: E2EAppState) -> None:
    constants.STAGE_ASSETS_DIRECTORY.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(_ANIMATED, constants.STAGE_ASSETS_DIRECTORY / "knight.webp")
    overlay: Final = OverlayPage(page.context.new_page())
    overlay.open_manual(e2e_state)
    empty: Final = overlay.frame_hash()
    _show(e2e_state, asset_url("knight.webp"))
    overlay.wait_for("window.overlayStage.elements().some((e) => e.id === 'knight' && e.ready)")

    frames: Final[list[str]] = []
    for t in (50, 150, 250, 350, 150):
        overlay.seek(t)
        frames.append(overlay.frame_hash())
    # Three different frames (red, green, blue), then from the start again (it loops), and the same frame again for the
    # same time.
    assert empty not in frames
    assert len(set(frames[:3])) == 3
    assert frames[3] == frames[0]
    assert frames[4] == frames[1]
