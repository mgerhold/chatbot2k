"""End-to-end tests for the admin overview (/admin)."""

import re
import time

from playwright.sync_api import Page
from playwright.sync_api import Route
from playwright.sync_api import expect

from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.server import E2EAppState


def test_overview_shows_live_controls_and_sections(page: Page, data: E2EData) -> None:
    data.add_pending_clip("airhorn")
    data.add_clip("bonk")

    page.goto("/admin/")

    expect(page.get_by_role("heading", name="Overview", level=1)).to_be_visible()
    expect(page.get_by_test_id("overview-pending-clips")).to_contain_text("1 clip to review")
    expect(page.get_by_test_id("section-tile")).to_have_count(18)
    # The tiles are grouped like the admin menu.
    expect(page.get_by_test_id("section-group").get_by_role("heading")).to_have_text(
        ["Live", "Automation", "Chat & Viewers", "Discord", "Setup"]
    )
    assert_accessible(page)

    page.get_by_test_id("overview-pending-clips").get_by_role("link", name="Review").click()
    expect(page).to_have_url("/admin/pending-clips")


def test_session_reset_asks_for_confirmation(page: Page, e2e_state: E2EAppState) -> None:
    page.goto("/admin/")
    dialog = page.locator("#reset-entrance-sounds-dialog")

    page.get_by_test_id("reset-entrance-sounds").get_by_role("button", name="Reset session").click()
    expect(dialog).to_be_visible()
    assert_accessible(page)
    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_be_hidden()
    assert e2e_state.entrance_sound_handler.calls == []

    page.get_by_test_id("reset-entrance-sounds").get_by_role("button", name="Reset session").click()
    dialog.get_by_role("button", name="Reset session").click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_role("status").filter(has_text="Entrance sounds can play again")).to_be_visible()
    assert e2e_state.entrance_sound_handler.calls == ["reset_entrance_sounds_session"]
    assert e2e_state.automatic_shoutout_handler.calls == []


def test_soundboard_switch(page: Page, e2e_state: E2EAppState) -> None:
    page.goto("/admin/")
    switch = page.get_by_role("switch", name=re.compile(r"^Soundboard"))
    status = page.get_by_test_id("soundboard-status")

    expect(switch).to_be_checked()
    switch.click()
    expect(status).to_contain_text("Disabled")
    expect(switch).not_to_be_checked()
    # The switch shows the requested state right away, but ignores server-sent events until the server has answered.
    expect(switch).to_have_attribute("aria-busy", "false")
    assert e2e_state.is_soundboard_enabled is False

    # A change from elsewhere (e.g. a chat command) arrives via server-sent events.
    e2e_state.wait_for_soundboard_listener()
    e2e_state.is_soundboard_enabled = True
    expect(status).to_contain_text("Enabled")
    expect(switch).to_be_checked()


_RECORD_STATUS_TEXTS = """
() => {
    window.statusTexts = [];
    const status = document.querySelector("[data-switch-status]");
    new MutationObserver(() => window.statusTexts.push(status.textContent)).observe(status, {
        childList: true,
        characterData: true,
        subtree: true,
    });
}
"""


def test_soundboard_switch_shows_syncing_only_when_slow(page: Page) -> None:
    page.goto("/admin/")
    switch = page.get_by_role("switch", name=re.compile(r"^Soundboard"))
    status = page.get_by_test_id("soundboard-status")
    page.evaluate(_RECORD_STATUS_TEXTS)

    # A quick change shows the new state right away, without a flash of "Syncing…".
    switch.click()
    expect(status).to_contain_text("Disabled")
    page.wait_for_timeout(1000)
    assert "Syncing…" not in page.evaluate("window.statusTexts")

    # A slow one shows "Syncing…" until it's done.
    url = switch.get_attribute("data-url")
    assert url is not None

    def delay(route: Route) -> None:
        time.sleep(1.5)
        route.continue_()

    page.route(f"**{url}", delay)
    switch.click()
    expect(status).to_contain_text("Syncing…")
    expect(status).to_contain_text("Enabled")
    expect(switch).to_be_checked()


_RECORD_SOUNDBOARD_EVENTS = """
(url) => new Promise((resolve) => {
    window.soundboardEvents = [];
    const source = new EventSource(url);
    source.onmessage = (event) => window.soundboardEvents.push(JSON.parse(event.data).is_enabled);
    source.onopen = () => resolve();
})
"""


def test_soundboard_switch_shows_a_change_from_elsewhere_while_its_own_is_pending(
    page: Page, e2e_state: E2EAppState
) -> None:
    page.goto("/admin/")
    switch = page.get_by_role("switch", name=re.compile(r"^Soundboard"))
    status = page.get_by_test_id("soundboard-status")
    expect(switch).to_be_checked()
    e2e_state.wait_for_soundboard_listener()
    # A second listener in the page shows when an event has reached the page.
    events_url = switch.get_attribute("data-events-url")
    assert events_url is not None
    page.evaluate(_RECORD_SOUNDBOARD_EVENTS, events_url)

    # Hold back the answer to the switch's POST.
    url = switch.get_attribute("data-url")
    assert url is not None
    held_routes: list[Route] = []
    page.route(f"**{url}", held_routes.append)
    switch.click()
    expect(switch).to_have_attribute("aria-busy", "true")
    page.wait_for_function("window.soundboardEvents !== undefined")
    deadline = time.monotonic() + 5
    while not held_routes:
        assert time.monotonic() < deadline, "The switch didn't send its change"
        page.wait_for_timeout(50)

    # The server applies the switch's change (disabled), then a chat command enables the soundboard again.
    response = held_routes[0].fetch()
    assert e2e_state.is_soundboard_enabled is False
    e2e_state.is_soundboard_enabled = True
    page.wait_for_function("window.soundboardEvents.join() === 'false,true'")
    # (The switch's own stream gets the events at the same time as the second listener; leave it a moment.)
    page.wait_for_timeout(200)
    expect(switch).to_have_attribute("aria-busy", "true")

    # Once the POST has answered, the last event wins: the switch shows the server's real state.
    held_routes[0].fulfill(response=response)
    expect(switch).to_have_attribute("aria-busy", "false")
    expect(switch).to_be_checked()
    expect(status).to_contain_text("Enabled")
