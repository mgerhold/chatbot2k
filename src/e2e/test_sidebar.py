"""End-to-end tests for the collapsible left menu (#698): on every page with one (admin, moderation, viewer area), it
collapses to a strip of icons with the names as tooltips, and the browser remembers it."""

from typing import Final

import pytest
from playwright.sync_api import Page
from playwright.sync_api import expect

from e2e.helpers import Viewport
from e2e.helpers import assert_accessible


def _width(page: Page) -> float:
    box: Final = page.get_by_test_id("sidebar").bounding_box()
    assert box is not None
    return box["width"]


@pytest.mark.parametrize(
    ("path", "menu", "link"),
    [
        ("/admin/", "Admin sections", "Overview"),
        ("/moderation/", "Moderator sections", "Dashboard"),
        ("/viewer/profile", "Viewer sections", "Profile"),
    ],
)
def test_the_menu_collapses_to_icons_and_stays_so(
    page: Page, viewport: Viewport, path: str, menu: str, link: str
) -> None:
    if viewport.is_mobile:
        pytest.skip("The left menu only exists on large screens.")
    page.goto(path)
    toggle: Final = page.get_by_test_id("sidebar-toggle")
    expect(toggle).to_have_attribute("aria-pressed", "false")
    expanded: Final = _width(page)

    toggle.click()
    expect(toggle).to_have_attribute("aria-pressed", "true")
    expect(toggle).to_have_accessible_name("Expand the menu")
    page.wait_for_function("() => document.querySelector('[data-app-sidebar]').getBoundingClientRect().width < 100")
    assert _width(page) < expanded / 2
    # The names are tooltips now, and screen readers still read them.
    entry: Final = page.get_by_role("navigation", name=menu).get_by_role("link", name=link)
    expect(entry).to_have_attribute("title", link)
    expect(entry.locator(".nav-item-label")).not_to_be_in_viewport()
    assert_accessible(page)

    # Remembered in this browser, on the other areas' pages, too.
    page.goto("/admin/alerts")
    expect(page.get_by_test_id("sidebar-toggle")).to_have_attribute("aria-pressed", "true")
    assert _width(page) < expanded / 2

    page.get_by_test_id("sidebar-toggle").click()
    expect(page.get_by_test_id("sidebar-toggle")).to_have_attribute("aria-pressed", "false")
    page.reload()
    expect(page.get_by_test_id("sidebar-toggle")).to_have_attribute("aria-pressed", "false")
    page.wait_for_function("() => document.querySelector('[data-app-sidebar]').getBoundingClientRect().width > 200")


def test_the_collapsed_admin_menu_shows_every_entry(page: Page, viewport: Viewport) -> None:
    if viewport.is_mobile:
        pytest.skip("The left menu only exists on large screens.")
    page.goto("/admin/")
    page.get_by_test_id("sidebar-toggle").click()
    menu: Final = page.get_by_role("navigation", name="Admin sections")
    # The groups' headers go; all their entries show, also those of closed groups.
    expect(menu.locator("[data-nav-group-toggle]").first).to_be_hidden()
    for name in ("Pending Clips", "Alerts", "Constants"):
        expect(menu.get_by_role("link", name=name)).to_be_visible()
    menu.get_by_role("link", name="Constants").click()
    expect(page).to_have_url("/admin/constants")
