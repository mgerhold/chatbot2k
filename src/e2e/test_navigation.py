"""End-to-end tests for the admin navigation: sidebar on desktop, bottom navigation with "More" on phones."""

import pytest
from playwright.sync_api import Page
from playwright.sync_api import expect

from e2e.helpers import E2EData
from e2e.helpers import Viewport
from e2e.helpers import assert_accessible


def test_more_menu_lists_all_sections(page: Page, viewport: Viewport) -> None:
    if not viewport.is_mobile:
        pytest.skip("The bottom navigation only exists on small screens.")
    page.goto("/admin/")
    bottom_nav = page.get_by_role("navigation", name="Admin", exact=True)
    expect(bottom_nav.get_by_role("link", name="Overview")).to_have_attribute("aria-current", "page")

    bottom_nav.get_by_role("button", name="More").click()
    menu = page.get_by_role("dialog", name="Admin menu")
    expect(menu).to_be_visible()
    for name in ("General Settings", "Constants", "Event Actions", "Public site", "Viewer area", "Log out"):
        expect(menu.get_by_role("link", name=name)).to_be_visible()
    assert_accessible(page)

    menu.get_by_role("link", name="Constants").click()
    expect(page).to_have_url("/admin/constants")


def test_sidebar_marks_the_current_section(page: Page, viewport: Viewport) -> None:
    if viewport.is_mobile:
        pytest.skip("The sidebar only exists on large screens.")
    page.goto("/admin/soundboard")
    sidebar = page.get_by_role("navigation", name="Admin sections")

    expect(sidebar.get_by_role("link", name="Soundboard")).to_have_attribute("aria-current", "page")
    sidebar.get_by_role("link", name="Overview").click()
    expect(page).to_have_url("/admin/")


def test_pending_clips_badge_follows_reviews(page: Page, data: E2EData) -> None:
    data.add_pending_clip("airhorn")
    data.add_pending_clip("gong")
    page.goto("/admin/pending-clips")
    badge = page.locator("[data-pending-clips-badge]:visible").first

    expect(badge).to_contain_text("2")
    page.get_by_test_id("pending-clip").first.get_by_role("button", name="Approve").click()
    expect(page.get_by_test_id("pending-clip")).to_have_count(1)
    expect(badge).to_contain_text("1")
