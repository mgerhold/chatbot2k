"""End-to-end tests for text-to-speech on the overlay (/overlay).

The server already paces TTS audio, but the overlay plays it in order as well, so that TTS
never overlaps with itself even if events arrive in a burst (e.g. after a network delay).
"""

import time
from typing import Final

from chatbot2k.models.tts_event import TtsEvent
from chatbot2k.models.tts_event import TtsStopEvent
from e2e.helpers import silent_wav
from e2e.overlay import OverlayPage
from e2e.server import E2EAppState

# Records when media elements start and finish playing (TTS audio elements aren't in the DOM).
_RECORD_PLAYBACK: Final = """
window.__playback = [];
const originalPlay = HTMLMediaElement.prototype.play;
HTMLMediaElement.prototype.play = function () {
  const name = new URL(this.src).pathname;
  window.__playback.push({ event: "play", name, at: performance.now() });
  if (!this.__recorded) {
    this.__recorded = true;
    // The event's own time stamp is set before any listener runs, including the overlay's.
    this.addEventListener("ended", (event) => window.__playback.push({ event: "ended", name, at: event.timeStamp }));
  }
  return originalPlay.call(this);
};
"""


def _open_overlay(overlay: OverlayPage, state: E2EAppState) -> None:
    # The overlay of the previous test may still count as connected for a moment.
    connected_before: Final = set(state.overlay_event_queues)
    overlay.page.add_init_script(_RECORD_PLAYBACK)
    overlay.goto(state)
    # Browsers only play audio after a user interaction. OBS doesn't have this restriction.
    overlay.page.mouse.click(1, 1)
    deadline: Final = time.monotonic() + 5
    while not set(state.overlay_event_queues) - connected_before:
        assert time.monotonic() < deadline, "The overlay didn't connect to /overlay/events"
        time.sleep(0.05)


def _tts_event(state: E2EAppState, seconds: float) -> tuple[TtsEvent, str]:
    audio_id = state.tts_audio_store.add(silent_wav(seconds), keep_for_seconds=60)
    url = f"/overlay/tts/{audio_id}.wav"
    return TtsEvent(tts_audio_url=url, volume=1.0), url


def _playback(overlay: OverlayPage) -> list[dict[str, str | float]]:
    return overlay.evaluate("window.__playback")


def test_tts_audio_arriving_at_once_is_played_one_after_another(overlay: OverlayPage, e2e_state: E2EAppState) -> None:
    _open_overlay(overlay, e2e_state)
    first, first_url = _tts_event(e2e_state, 0.5)
    second, second_url = _tts_event(e2e_state, 0.3)
    e2e_state.send_to_overlays(first)
    e2e_state.send_to_overlays(second)

    overlay.wait_for_function("window.__playback.filter(entry => entry.event === 'ended').length === 2")
    times = {(entry["event"], entry["name"]): float(entry["at"]) for entry in _playback(overlay)}
    # (The order of the log itself doesn't prove anything: the overlay's own "ended" listener
    # starts the next audio before the recording listener runs.)
    assert times[("play", first_url)] < times[("ended", first_url)] <= times[("play", second_url)]
    assert times[("play", second_url)] < times[("ended", second_url)]
    # Each audio played completely (in milliseconds, with some tolerance).
    assert times[("ended", first_url)] - times[("play", first_url)] >= 450
    assert times[("ended", second_url)] - times[("play", second_url)] >= 250


def test_tts_audio_that_fails_to_load_does_not_block_the_queue(
    overlay: OverlayPage, e2e_state: E2EAppState, expected_console_errors: list[str]
) -> None:
    expected_console_errors.append("status of 404")
    _open_overlay(overlay, e2e_state)
    working, working_url = _tts_event(e2e_state, 0.3)
    e2e_state.send_to_overlays(TtsEvent(tts_audio_url="/overlay/tts/expired.wav", volume=1.0))
    e2e_state.send_to_overlays(working)

    overlay.wait_for_function("window.__playback.some(entry => entry.event === 'ended')")
    assert ("ended", working_url) in [(entry["event"], entry["name"]) for entry in _playback(overlay)]


def test_a_stop_event_stops_the_tts_audio_and_drops_the_queued_audio(
    overlay: OverlayPage, e2e_state: E2EAppState
) -> None:
    _open_overlay(overlay, e2e_state)
    long, long_url = _tts_event(e2e_state, 5.0)
    queued, queued_url = _tts_event(e2e_state, 0.3)
    e2e_state.send_to_overlays(long)
    e2e_state.send_to_overlays(queued)
    overlay.wait_for_function(f"window.__playback.some(entry => entry.name === {long_url!r})")

    # A moderator skipped the text (or turned TTS off).
    e2e_state.send_to_overlays(TtsStopEvent())
    # The overlay plays TTS audio again afterwards.
    after, after_url = _tts_event(e2e_state, 0.3)
    time.sleep(0.5)
    e2e_state.send_to_overlays(after)
    overlay.wait_for_function(
        f"window.__playback.some(entry => entry.event === 'ended' && entry.name === {after_url!r})"
    )

    played: Final = [(entry["event"], entry["name"]) for entry in _playback(overlay)]
    assert ("ended", long_url) not in played
    assert ("play", queued_url) not in played
