"""End-to-end tests for the admin navigation: sidebar on desktop, bottom navigation with "More" on phones."""

import pytest
from playwright.sync_api import Locator
from playwright.sync_api import Page
from playwright.sync_api import expect

from e2e.helpers import E2EData
from e2e.helpers import Viewport
from e2e.helpers import assert_accessible


def _menu(page: Page, viewport: Viewport) -> Locator:
    """The admin menu: the sidebar on large screens, the "More" sheet (opened here) on phones."""
    if viewport.is_mobile:
        page.get_by_role("navigation", name="Admin", exact=True).get_by_role("button", name="More").click()
        return page.get_by_role("navigation", name="All admin sections")
    return page.get_by_role("navigation", name="Admin sections")


def _open_groups(menu: Locator) -> list[str]:
    return [
        (header.locator("[data-nav-group-label]").text_content() or "").strip()
        for header in menu.locator('[data-nav-group-toggle][aria-expanded="true"]').all()
    ]


def test_more_menu_lists_all_sections(page: Page, viewport: Viewport) -> None:
    if not viewport.is_mobile:
        pytest.skip("The bottom navigation only exists on small screens.")
    page.goto("/admin/")
    bottom_nav = page.get_by_role("navigation", name="Admin", exact=True)
    expect(bottom_nav.get_by_role("link", name="Overview")).to_have_attribute("aria-current", "page")

    bottom_nav.get_by_role("button", name="More").click()
    menu = page.get_by_role("dialog", name="Admin menu")
    expect(menu).to_be_visible()
    # The groups are an accordion: on the overview, Live is open.
    for name in ("Pending Clips", "TTS Queue", "Audio Mixer", "Public site", "Viewer area", "Log out"):
        expect(menu.get_by_role("link", name=name)).to_be_visible()
    expect(menu.get_by_role("link", name="Constants")).to_be_hidden()
    assert_accessible(page)

    menu.get_by_role("button", name="Chat & Viewers").click()
    expect(menu.get_by_role("link", name="Constants")).to_be_visible()
    expect(menu.get_by_role("link", name="Pending Clips")).to_be_hidden()
    menu.get_by_role("link", name="Constants").click()
    expect(page).to_have_url("/admin/constants")


def test_exactly_one_menu_group_is_open(page: Page, viewport: Viewport) -> None:
    page.goto("/admin/")
    menu = _menu(page, viewport)
    expect(menu.locator("[data-nav-group-toggle]")).to_have_count(5)
    assert _open_groups(menu) == ["Live"]

    setup = menu.get_by_role("button", name="Setup")
    setup.click()
    expect(setup).to_have_attribute("aria-expanded", "true")
    assert _open_groups(menu) == ["Setup"]
    expect(page).to_have_url("/admin/")
    expect(menu.get_by_role("link", name="General Settings")).to_be_visible()
    expect(menu.get_by_role("link", name="Audio Mixer")).to_be_hidden()

    # The open group's header keeps it open.
    setup.click()
    assert _open_groups(menu) == ["Setup"]
    assert_accessible(page)


def test_menu_groups_work_with_the_keyboard(page: Page, viewport: Viewport) -> None:
    if viewport.is_mobile:
        pytest.skip("Covered on the sidebar.")
    page.goto("/admin/")
    menu = _menu(page, viewport)
    menu.get_by_role("button", name="Live").focus()

    page.keyboard.press("ArrowDown")
    expect(menu.get_by_role("button", name="Automation")).to_be_focused()
    page.keyboard.press("End")
    expect(menu.get_by_role("button", name="Setup")).to_be_focused()
    page.keyboard.press("Enter")
    assert _open_groups(menu) == ["Setup"]
    page.keyboard.press("Home")
    expect(menu.get_by_role("button", name="Live")).to_be_focused()


def test_the_group_of_the_current_page_is_open_and_the_overview_remembers_it(page: Page, viewport: Viewport) -> None:
    page.goto("/admin/scripts")
    menu = _menu(page, viewport)
    assert _open_groups(menu) == ["Automation"]
    expect(menu.get_by_role("link", name="Scripts")).to_have_attribute("aria-current", "page")

    menu.get_by_role("button", name="Discord").click()
    page.goto("/admin/")
    menu = _menu(page, viewport)
    assert _open_groups(menu) == ["Discord"]


def test_closed_live_group_shows_the_pending_clips_badge(page: Page, viewport: Viewport, data: E2EData) -> None:
    if viewport.is_mobile:
        pytest.skip("The sidebar only exists on large screens.")
    data.add_pending_clip("airhorn")
    data.add_pending_clip("gong")
    page.goto("/admin/")
    menu = _menu(page, viewport)
    group_badge = menu.get_by_test_id("nav-group-badge")

    expect(group_badge).to_be_hidden()
    menu.get_by_role("button", name="Setup").click()
    expect(group_badge).to_be_visible()
    expect(group_badge).to_contain_text("2")
    menu.get_by_role("button", name="Live").click()
    expect(group_badge).to_be_hidden()


@pytest.mark.parametrize(("label", "path"), [("TTS Queue", "/admin/tts"), ("Lanes", "/admin/lanes")])
def test_tts_queue_and_lanes_entries_keep_the_admin_navigation(
    page: Page, viewport: Viewport, label: str, path: str
) -> None:
    # Their own pages in the admin workspace, not the moderator area's (#495).
    page.goto("/admin/")
    _menu(page, viewport).get_by_role("link", name=label).click()
    expect(page).to_have_url(path)
    expect(page.locator('nav[aria-label="Admin"]')).to_have_count(1)
    expect(page.locator('nav[aria-label="Moderation"], nav[aria-label="Moderator sections"]')).to_have_count(0)
    expect(_menu(page, viewport).get_by_role("link", name=label)).to_have_attribute("aria-current", "page")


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
