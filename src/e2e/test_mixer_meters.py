"""End-to-end tests for the level meters of the mixer (#385): measured on the overlay, shown on the admin overview."""

import time
from typing import Final

from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.models.tts_event import TtsEvent
from e2e.helpers import assert_accessible
from e2e.helpers import tone_wav
from e2e.server import E2EAppState

# (dB) The overlay measures the browser's playback, resampled and in blocks.
_TOLERANCE: Final = 1.5


def _open_overlay(page: Page, state: E2EAppState, *, click: bool = True) -> None:
    connected_before: Final = set(state.overlay_event_queues)
    page.goto("/overlay")
    if click:
        # Browsers only start the audio context after a user interaction. OBS doesn't have this restriction.
        page.mouse.click(1, 1)
        page.wait_for_function("window.overlayMixer.meters().connected", polling=100)
    deadline: Final = time.monotonic() + 5
    while not set(state.overlay_event_queues) - connected_before:
        assert time.monotonic() < deadline, "The overlay didn't connect to /overlay/events"
        time.sleep(0.05)


def _wait_for_level(page: Page, channel: str, attribute: str, expected: float) -> None:
    page.wait_for_function(
        """([channel, attribute, expected, tolerance]) => {
            const value = document.querySelector(`[data-level-meter="${channel}"]`)?.dataset[attribute];
            return value !== undefined && value !== "" && Math.abs(Number(value) - expected) <= tolerance;
        }""",
        arg=[channel, attribute, expected, _TOLERANCE],
        polling=100,
    )


def test_the_meters_show_what_the_overlay_plays(page: Page, e2e_state: E2EAppState) -> None:
    overlay = page.context.new_page()
    _open_overlay(overlay, e2e_state)
    page.bring_to_front()
    page.goto("/admin/")
    meters = page.get_by_test_id("mixer")
    expect(meters.get_by_test_id("level-meter")).to_have_count(4)
    # Nothing plays yet: an overlay that measures silence.
    expect(meters).to_have_attribute("data-metering", "true")
    expect(page.get_by_test_id("meter-status")).to_be_hidden()

    e2e_state.database.store_mixer_channel_setting(channel="tts", volume=1.0, is_muted=False)
    # A sine tone with amplitude 0.5: peak −6 dBFS, RMS −9 dBFS.
    audio_id: Final = e2e_state.tts_audio_store.add(tone_wav(8.0, amplitude=0.5), keep_for_seconds=60)
    e2e_state.send_to_overlays(TtsEvent(tts_audio_url=f"/overlay/tts/{audio_id}.wav", volume=1.0))

    for channel in ("tts", "master"):
        _wait_for_level(page, channel, "peakDb", -6.0)
        _wait_for_level(page, channel, "rmsDb", -9.0)
    # The other channels are silent.
    assert meters.locator('[data-level-meter="soundboard"]').get_attribute("data-peak-db") == ""
    assert_accessible(page)


def test_without_an_overlay_the_meters_say_so(page: Page) -> None:
    page.goto("/admin/")

    expect(page.get_by_test_id("meter-status")).to_have_text(
        "No overlay connected: meters need the overlay running (OBS)."
    )
    expect(page.get_by_test_id("mixer")).to_have_attribute("data-metering", "false")


def test_an_overlay_that_sends_no_levels_is_reported(page: Page, e2e_state: E2EAppState) -> None:
    # Not clicked: the browser keeps the audio context suspended, so nothing is measured (as without a secure context).
    overlay = page.context.new_page()
    _open_overlay(overlay, e2e_state, click=False)
    page.bring_to_front()

    page.goto("/admin/")

    expect(page.get_by_test_id("meter-status")).to_have_text(
        "The overlay sends no levels. It needs https (or localhost), and in a normal browser a click on the page."
    )
