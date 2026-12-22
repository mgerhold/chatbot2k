"""End-to-end tests for the level meters (#385) and limiters (#386) of the mixer: they run on the overlay and are
shown and set on the mixer page."""

import time
from typing import Final

import pytest
from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.database.tables import LimiterSetting
from chatbot2k.mixer import load_mixer_state
from chatbot2k.models.tts_event import TtsEvent
from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.helpers import tone_wav
from e2e.server import E2EAppState

_NO_LEVELS: Final = " ".join(
    [
        "The overlay sends no levels, so the meters (and whether the limiters run) can't be shown. It needs https",
        "(or localhost) and a connection that allows WebSockets, and in a normal browser a click on the page.",
    ]
)

# The strips: two layers, "Soundboard" and "TTS", with these kinds of sounds routed to them (#435). (The database is
# fresh for each test, so their IDs are known.)
_SOUNDBOARD: Final = "layer-1"
_TTS: Final = "layer-2"

# (dB) The overlay measures the browser's playback, resampled and in blocks.
_TOLERANCE: Final = 1.5


@pytest.fixture(autouse=True)
def _layers(data: E2EData) -> None:
    assert f"layer-{data.add_layer('Soundboard', kinds=('soundboard',))}" == _SOUNDBOARD
    assert f"layer-{data.add_layer('TTS', kinds=('tts',))}" == _TTS


def _open_overlay(page: Page, state: E2EAppState, *, click: bool = True) -> None:
    connected_before: Final = set(state.overlay_event_queues)
    page.goto(state.overlay_url())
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
    page.goto("/admin/mixer")
    meters = page.get_by_test_id("mixer")
    expect(meters.get_by_test_id("level-meter")).to_have_count(3)
    # Nothing plays yet: an overlay that measures silence.
    expect(meters).to_have_attribute("data-metering", "true")
    expect(page.get_by_test_id("meter-status")).to_be_hidden()

    # A sine tone with amplitude 0.5: peak −6 dBFS, RMS −9 dBFS.
    audio_id: Final = e2e_state.tts_audio_store.add(tone_wav(8.0, amplitude=0.5), keep_for_seconds=60)
    e2e_state.send_to_overlays(TtsEvent(tts_audio_url=f"/overlay/tts/{audio_id}.wav", volume=1.0))

    for channel in (_TTS, "master"):
        _wait_for_level(page, channel, "peakDb", -6.0)
        _wait_for_level(page, channel, "rmsDb", -9.0)
    # The other strips are silent.
    assert meters.locator(f'[data-level-meter="{_SOUNDBOARD}"]').get_attribute("data-peak-db") == ""
    assert_accessible(page)


def test_without_an_overlay_the_meters_say_so(page: Page) -> None:
    page.goto("/admin/mixer")

    expect(page.get_by_test_id("meter-status")).to_have_text(
        "No overlay connected: meters need the overlay running (OBS)."
    )
    expect(page.get_by_test_id("mixer")).to_have_attribute("data-metering", "false")


def test_an_overlay_that_sends_no_levels_is_reported(page: Page, e2e_state: E2EAppState) -> None:
    # Not clicked: the browser keeps the audio context suspended, so nothing is measured (as without a secure context).
    overlay = page.context.new_page()
    _open_overlay(overlay, e2e_state, click=False)
    page.bring_to_front()

    page.goto("/admin/mixer")

    expect(page.get_by_test_id("meter-status")).to_have_text(_NO_LEVELS)


def test_a_limiter_switched_on_keeps_a_loud_strip_below_its_ceiling(page: Page, e2e_state: E2EAppState) -> None:
    overlay = page.context.new_page()
    _open_overlay(overlay, e2e_state)
    page.bring_to_front()
    page.goto("/admin/mixer")
    limiter = page.get_by_test_id("limiter").and_(page.locator(f'[data-limiter-channel="{_TTS}"]'))

    limiter.get_by_role("button", name="Limiter settings, TTS").click()
    limiter.get_by_role("switch", name="Bypass the limiter of TTS").uncheck()
    expect(limiter.locator("[data-limiter-state]")).to_have_text("On")
    ceiling = limiter.get_by_role("slider", name="Ceiling")
    ceiling.fill("-12")
    expect(limiter.locator("[data-setting-value]").first).to_have_text("−12.0 dBFS")
    overlay.wait_for_function("(key) => window.overlayMixer.activeLimiters().includes(key)", arg=_TTS, polling=100)
    assert_accessible(page)

    # A sine at −6 dBFS peak: 6 dB above the ceiling.
    audio_id: Final = e2e_state.tts_audio_store.add(tone_wav(8.0, amplitude=0.5), keep_for_seconds=60)
    e2e_state.send_to_overlays(TtsEvent(tts_audio_url=f"/overlay/tts/{audio_id}.wav", volume=1.0))

    _wait_for_level(page, _TTS, "peakDb", -12.0)
    _wait_for_level(page, "master", "peakDb", -12.0)
    page.wait_for_function(
        """(key) => {
            const meter = document.querySelector(`[data-limiter-channel="${key}"] [data-limiter-meter="input"]`);
            return Math.abs(Number(meter.dataset.peakDb || 99) + 6) <= 1.5;
        }""",
        arg=_TTS,
        polling=100,
    )
    page.wait_for_function(
        """(key) => {
            const meter = document.querySelector(`[data-limiter-channel="${key}"] [data-limiter-meter="reduction"]`);
            return Math.abs(Number(meter.dataset.reductionDb || 99) + 6) <= 1.5;
        }""",
        arg=_TTS,
        polling=100,
    )
    expect(limiter.get_by_test_id("limiter-inactive")).to_be_hidden()

    # Saved, for the next overlay.
    tts_strip = load_mixer_state(e2e_state.database).strip(_TTS)
    assert tts_strip is not None
    tts_limiter = tts_strip.limiter
    assert not tts_limiter.is_bypassed
    assert tts_limiter.ceiling_db == -12.0


_LIMITER_ON: Final = LimiterSetting(
    channel="master", is_bypassed=False, ceiling_db=-1.0, output_gain_db=0.0, release_ms=100.0, lookahead_ms=5.0
)

# Makes the overlay page an old one, without limiters: the worklet's "limiter" processor does nothing and reports
# nothing (as an overlay that hasn't reloaded since the limiters were deployed).
_WITHOUT_LIMITERS: Final = """
const OriginalNode = window.AudioWorkletNode;
window.AudioWorkletNode = class extends OriginalNode {
  constructor(context, name, options) {
    super(context, name === "limiter" ? "level-meter" : name, options);
    if (name === "limiter") {
      const port = this.port;
      Object.defineProperty(this, "port", { value: { postMessage() {}, set onmessage(handler) {} } });
      port.onmessage = () => {};
    }
  }
};
"""


def test_a_limiter_the_overlay_doesnt_run_is_reported(page: Page, e2e_state: E2EAppState) -> None:
    e2e_state.database.store_limiter_setting(_LIMITER_ON)
    overlay = page.context.new_page()
    overlay.add_init_script(_WITHOUT_LIMITERS)
    _open_overlay(overlay, e2e_state)
    page.bring_to_front()

    page.goto("/admin/mixer")
    limiter = page.get_by_test_id("limiter").and_(page.locator('[data-limiter-channel="master"]'))
    limiter.get_by_role("button", name="Limiter settings, Master").click()

    expect(limiter.get_by_test_id("limiter-inactive")).to_be_visible()


def test_without_levels_the_limiters_arent_called_inactive(page: Page, e2e_state: E2EAppState) -> None:
    # The overlay may run the limiter without being able to send levels (e.g. a proxy that blocks WebSockets): the
    # status line says that the card can't know.
    e2e_state.database.store_limiter_setting(_LIMITER_ON)
    overlay = page.context.new_page()
    _open_overlay(overlay, e2e_state, click=False)
    page.bring_to_front()

    page.goto("/admin/mixer")
    limiter = page.get_by_test_id("limiter").and_(page.locator('[data-limiter-channel="master"]'))
    limiter.get_by_role("button", name="Limiter settings, Master").click()

    expect(page.get_by_test_id("meter-status")).to_contain_text("whether the limiters run")
    page.wait_for_timeout(1500)
    expect(limiter.get_by_test_id("limiter-inactive")).to_be_hidden()
