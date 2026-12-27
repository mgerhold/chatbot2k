"""End-to-end tests for the overlay reloading itself when the server has a newer version (#382)."""

import time
from typing import Final

from playwright.sync_api import Route

from chatbot2k.models.tts_event import TtsEvent
from chatbot2k.overlay_version import overlay_version
from e2e.helpers import silent_wav
from e2e.overlay import OverlayPage
from e2e.overlay import fetch_overlay
from e2e.server import E2EAppState

# Counts the page loads of the overlay (sessionStorage survives a reload) and records when they happen.
_COUNT_LOADS: Final = """
sessionStorage.setItem("__loads", String(Number(sessionStorage.getItem("__loads") || "0") + 1));
sessionStorage.setItem("__lastLoadAt", String(Date.now()));
"""

# The overlay reconnects 5 s after its event stream ends.
_RECONNECT_TIMEOUT_MS: Final = 15_000


def _connected(state: E2EAppState) -> set[object]:
    return set(state.overlay_event_queues)


def _wait_for_new_connection(state: E2EAppState, before: set[object]) -> None:
    deadline: Final = time.monotonic() + _RECONNECT_TIMEOUT_MS / 1000
    while not _connected(state) - before:
        assert time.monotonic() < deadline, "The overlay didn't (re)connect to /overlay/events"
        time.sleep(0.05)


def _open_overlay(overlay: OverlayPage, state: E2EAppState) -> None:
    before: Final = _connected(state)
    overlay.page.add_init_script(_COUNT_LOADS)
    overlay.goto(state)
    # Browsers only play audio after a user interaction. OBS doesn't have this restriction.
    overlay.page.mouse.click(1, 1)
    _wait_for_new_connection(state, before)


def _loads(overlay: OverlayPage) -> int:
    return int(overlay.evaluate("Number(sessionStorage.getItem('__loads'))"))


def test_the_page_knows_its_version(overlay: OverlayPage, e2e_state: E2EAppState) -> None:
    _open_overlay(overlay, e2e_state)

    assert overlay.evaluate("window.overlayVersion.page") == overlay_version()
    response: Final = fetch_overlay(overlay.page, e2e_state)
    assert response.headers["cache-control"] == "no-cache"


def test_the_overlay_reloads_itself_for_a_new_version(overlay: OverlayPage, e2e_state: E2EAppState) -> None:
    _open_overlay(overlay, e2e_state)

    # A deploy: the server serves a new version and restarts (the overlay's event stream ends).
    e2e_state.overlay_version = "new-version"
    e2e_state.reconnect_overlays()

    overlay.wait_for_function("window.overlayVersion?.page === 'new-version'", timeout=_RECONNECT_TIMEOUT_MS)
    # Once, and the new page doesn't reload again.
    before: Final = _connected(e2e_state)
    e2e_state.reconnect_overlays()
    _wait_for_new_connection(e2e_state, before)
    overlay.page.wait_for_timeout(500)
    assert _loads(overlay) == 2


def test_a_restart_without_changes_doesnt_reload(overlay: OverlayPage, e2e_state: E2EAppState) -> None:
    _open_overlay(overlay, e2e_state)

    before: Final = _connected(e2e_state)
    e2e_state.reconnect_overlays()
    _wait_for_new_connection(e2e_state, before)

    overlay.page.wait_for_timeout(500)
    assert _loads(overlay) == 1
    assert overlay.evaluate("window.overlayVersion.isReloadPending()") is False


def test_a_page_that_cant_be_updated_reloads_only_once(
    overlay: OverlayPage, e2e_state: E2EAppState, expected_console_errors: list[str]
) -> None:
    # Chromium doesn't count a page served by `page.route` as local, and blocks its level meter socket to 127.0.0.1.
    expected_console_errors.append("ERR_BLOCKED_BY_LOCAL_NETWORK_ACCESS_CHECKS")
    _open_overlay(overlay, e2e_state)
    # From now on, the overlay page stays the old one (e.g. a cache that ignores `no-cache`).
    old_page: Final = fetch_overlay(overlay.page, e2e_state).text

    def serve_old_page(route: Route) -> None:
        route.fulfill(status=200, content_type="text/html; charset=utf-8", body=old_page)

    overlay.page.route("**/overlay?*", serve_old_page)

    e2e_state.overlay_version = "new-version"
    before: Final = _connected(e2e_state)
    e2e_state.reconnect_overlays()
    overlay.wait_for_function("Number(sessionStorage.getItem('__loads')) === 2", timeout=_RECONNECT_TIMEOUT_MS)
    _wait_for_new_connection(e2e_state, before)

    # The reloaded page still has the old version, and gets the new one again: it keeps running.
    overlay.page.wait_for_timeout(1000)
    assert _loads(overlay) == 2
    assert overlay.evaluate("window.overlayVersion.page") == overlay_version()
    assert overlay.evaluate("window.overlayVersion.isReloadPending()") is False


def test_the_reload_waits_until_the_sound_has_played(overlay: OverlayPage, e2e_state: E2EAppState) -> None:
    _open_overlay(overlay, e2e_state)
    audio_id = e2e_state.tts_audio_store.add(silent_wav(8.0), keep_for_seconds=60)
    e2e_state.send_to_overlays(TtsEvent(tts_audio_url=f"/overlay/tts/{audio_id}.wav", volume=1.0))
    # Wait until it really plays (through the mixer, or without it if the audio context isn't running): the mixer
    # lists it when it starts, and drops it if it fails or ends.
    playing: Final = "window.overlayMixer.routedMedia().length + window.overlayMixer.mediaVolumes().length === 1"
    overlay.wait_for_function(playing, polling=50)
    overlay.page.wait_for_timeout(300)
    assert overlay.evaluate(playing)
    started_at: Final = time.time() * 1000

    # A deploy while the sound plays: the overlay learns the new version when it reconnects, ~5 s later.
    e2e_state.overlay_version = "new-version"
    e2e_state.reconnect_overlays()

    overlay.wait_for_function("window.overlayVersion?.page === 'new-version'", timeout=_RECONNECT_TIMEOUT_MS)
    reloaded_at: Final = float(overlay.evaluate("Number(sessionStorage.getItem('__lastLoadAt'))"))
    # It waited for the 8 s sound to end instead of cutting it off at ~5 s.
    assert reloaded_at - started_at > 7500
