"""End-to-end tests for the alert editor's layout (#698): three columns (structure, preview, inspector) or the preview
with the tabs "Structure | Inspector", the toggle between them (remembered per browser; until one is chosen, the
window's width decides), selecting that opens the inspector, panels that stay in view, and compact tree rows."""

from typing import Final

import pytest
from playwright.sync_api import FloatRect
from playwright.sync_api import Page
from playwright.sync_api import expect

from e2e.alert_editor import FollowAlert
from e2e.alert_editor import open_editor
from e2e.helpers import E2EData
from e2e.helpers import Viewport
from e2e.helpers import assert_accessible


def _box(page: Page, testid: str) -> FloatRect:
    box: Final = page.get_by_test_id(testid).bounding_box()
    assert box is not None
    return box


def _tree_row(page: Page, name: str) -> None:
    page.get_by_test_id("alert-tree").get_by_role("link", name=name, exact=True).click()


def test_wide_windows_get_three_columns(page: Page, data: E2EData, viewport: Viewport) -> None:
    if viewport.is_mobile:
        pytest.skip("Three columns only fit on large screens.")
    alert: Final = FollowAlert(data.database)
    open_editor(page, alert)
    expect(page.get_by_test_id("alert-layout-columns")).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_test_id("alert-tabs")).to_be_hidden()
    tree: Final = _box(page, "alert-panel-structure")
    preview: Final = _box(page, "alert-preview-card")
    inspector: Final = _box(page, "alert-panel-inspector")
    assert tree["x"] + tree["width"] <= preview["x"]
    assert preview["x"] + preview["width"] <= inspector["x"]
    # The panels aren't tabs here.
    expect(page.get_by_test_id("alert-panel-inspector")).not_to_have_attribute("role", "tabpanel")
    assert_accessible(page)

    # Both side panels stay in view while the page scrolls past the preview.
    page.mouse.move(preview["x"] + preview["width"] / 2, preview["y"] + 100)
    page.mouse.wheel(0, 500)
    page.wait_for_function("() => window.scrollY > 300")
    for testid in ("alert-panel-structure", "alert-panel-inspector"):
        expect(page.get_by_test_id(testid)).to_be_in_viewport()
        assert _box(page, testid)["y"] >= 0


def test_the_layout_toggle_is_remembered(page: Page, data: E2EData, viewport: Viewport) -> None:
    if viewport.is_mobile:
        pytest.skip("The toggle only shows on large screens.")
    alert: Final = FollowAlert(data.database)
    open_editor(page, alert)
    page.get_by_test_id("alert-layout-tabs").click()
    expect(page.get_by_test_id("alert-layout-tabs")).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_test_id("alert-tabs")).to_be_visible()
    expect(page.get_by_test_id("alert-panel-structure")).to_be_visible()
    expect(page.get_by_test_id("alert-panel-inspector")).to_be_hidden()
    # The tabs are next to the preview.
    assert _box(page, "alert-tabs")["x"] > _box(page, "alert-preview-card")["x"] + 300
    assert_accessible(page)

    # Selecting opens the inspector.
    _tree_row(page, "Rect")
    expect(page.get_by_test_id("alert-tab-inspector")).to_have_attribute("aria-selected", "true")
    expect(page.get_by_test_id("alert-panel-inspector")).to_be_visible()
    expect(page.get_by_test_id("alert-element-card")).to_be_visible()
    expect(page.get_by_test_id("alert-panel-structure")).to_be_hidden()
    page.get_by_test_id("alert-tab-structure").click()
    expect(page.get_by_test_id("alert-panel-structure")).to_be_visible()

    # The choice outlasts reloads, and the window's width no longer decides.
    page.reload()
    expect(page.get_by_test_id("alert-layout-tabs")).to_have_attribute("aria-pressed", "true")
    page.set_viewport_size({"width": 1600, "height": 900})
    expect(page.get_by_test_id("alert-tabs")).to_be_visible()

    page.get_by_test_id("alert-layout-columns").click()
    expect(page.get_by_test_id("alert-tabs")).to_be_hidden()
    page.set_viewport_size({"width": 1100, "height": 900})
    expect(page.get_by_test_id("alert-layout-columns")).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_test_id("alert-panel-structure")).to_be_visible()
    expect(page.get_by_test_id("alert-panel-inspector")).to_be_visible()


def test_until_one_is_chosen_the_width_decides(page: Page, data: E2EData, viewport: Viewport) -> None:
    if viewport.is_mobile:
        pytest.skip("Covered on large screens.")
    alert: Final = FollowAlert(data.database)
    page.set_viewport_size({"width": 1100, "height": 900})
    open_editor(page, alert)
    expect(page.get_by_test_id("alert-layout-tabs")).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_test_id("alert-tabs")).to_be_visible()
    page.set_viewport_size({"width": 1400, "height": 900})
    expect(page.get_by_test_id("alert-layout-columns")).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_test_id("alert-tabs")).to_be_hidden()


def test_phones_get_tabs_below_the_preview(page: Page, data: E2EData, viewport: Viewport) -> None:
    if not viewport.is_mobile:
        pytest.skip("Covered on large screens.")
    alert: Final = FollowAlert(data.database)
    open_editor(page, alert)
    expect(page.get_by_test_id("alert-layout-toggle")).to_be_hidden()
    tabs: Final = page.get_by_test_id("alert-tabs")
    expect(tabs).to_be_visible()
    assert _box(page, "alert-tabs")["y"] > _box(page, "alert-preview-card")["y"]
    expect(page.get_by_test_id("alert-panel-inspector")).to_have_attribute("role", "tabpanel")
    expect(page.get_by_test_id("alert-panel-inspector")).to_be_hidden()
    assert_accessible(page)

    _tree_row(page, "Text")
    expect(page.get_by_test_id("alert-tab-inspector")).to_have_attribute("aria-selected", "true")
    expect(page.get_by_test_id("alert-element-card")).to_be_visible()

    # The arrow keys move between the tabs.
    page.get_by_test_id("alert-tab-inspector").focus()
    page.keyboard.press("ArrowLeft")
    expect(page.get_by_test_id("alert-tab-structure")).to_be_focused()
    expect(page.get_by_test_id("alert-panel-structure")).to_be_visible()


def test_tree_rows_are_compact(page: Page, data: E2EData, viewport: Viewport) -> None:
    if viewport.is_mobile:
        pytest.skip("With touch, the rows stay big enough to hit.")
    alert: Final = FollowAlert(data.database)
    open_editor(page, alert)
    for layout in ("columns", "tabs"):
        page.get_by_test_id(f"alert-layout-{layout}").click()
        heights = page.evaluate(
            "() => [...document.querySelectorAll('.alert-tree-row')].map((row) => row.getBoundingClientRect().height)"
        )
        assert heights and max(heights) <= 30, heights
