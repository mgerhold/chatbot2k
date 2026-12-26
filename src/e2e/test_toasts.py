"""End-to-end tests for the toasts: where they appear, and how long they stay (#312)."""

from typing import Final

from playwright.sync_api import Page
from playwright.sync_api import expect

from e2e.helpers import Viewport
from e2e.helpers import assert_accessible

# The server's `HX-Trigger: {"toast": ...}` header becomes this event (see frontend/app.js).
_SHOW_TOAST: Final = """
([kind, message]) => document.body.dispatchEvent(new CustomEvent("toast", {detail: {kind, message}}))
"""


def _show_toast(page: Page, kind: str, message: str) -> None:
    page.evaluate(_SHOW_TOAST, [kind, message])


def test_toast_position(page: Page, viewport: Viewport) -> None:
    page.goto("/admin/")
    _show_toast(page, "success", "Saved.")
    toast = page.locator(".toast").filter(has_text="Saved.")
    expect(toast).to_be_visible()

    box = toast.bounding_box()
    app_bar = page.locator(".app-bar").bounding_box()
    assert box is not None
    assert app_bar is not None
    if viewport.is_mobile:
        # Phones: at the bottom, across the full width (unchanged).
        assert box["y"] > viewport.height / 2
        assert box["width"] >= viewport.width - 32 - 1
    else:
        # Desktop: centered, just below the app bar.
        assert abs(box["x"] + box["width"] / 2 - viewport.width / 2) <= 1
        assert app_bar["y"] + app_bar["height"] <= box["y"] <= app_bar["y"] + app_bar["height"] + 24


def test_error_toasts_stay_until_dismissed(page: Page) -> None:
    page.clock.install()
    page.goto("/admin/")
    _show_toast(page, "success", "Saved.")
    _show_toast(page, "error", "Couldn't save.")
    success = page.get_by_role("status").filter(has_text="Saved.")
    error = page.get_by_role("alert").filter(has_text="Couldn't save.")
    expect(success).to_be_visible()
    expect(error).to_be_visible()
    assert_accessible(page)

    # Success toasts disappear on their own, errors don't.
    page.clock.run_for(60_000)
    expect(success).to_have_count(0)
    expect(error).to_be_visible()

    error.get_by_role("button", name="Dismiss").click()
    expect(error).to_have_count(0)


def test_toasts_appear_above_an_open_sheet(page: Page, viewport: Viewport) -> None:
    page.goto("/admin/")
    _show_toast(page, "error", "Older error.")
    page.get_by_test_id("reset-entrance-sounds").get_by_role("button", name="Reset session").click()
    dialog = page.locator("#reset-entrance-sounds-dialog")
    expect(dialog).to_be_visible()
    _show_toast(page, "error", "Couldn't reset.")

    older = page.get_by_role("alert").filter(has_text="Older error.")
    newer = page.get_by_role("alert").filter(has_text="Couldn't reset.")
    if viewport.is_mobile:
        # Phones: the toasts stay in the page, so they don't cover the sheet's buttons at the bottom.
        expect(dialog.locator(".toast")).to_have_count(0)
        return

    # Desktop: inside the dialog, above its backdrop, where they can be dismissed.
    expect(dialog.locator(".toast")).to_have_count(2)
    assert_accessible(page)
    newer.get_by_role("button", name="Dismiss").click()
    expect(newer).to_have_count(0)

    # When the dialog closes, the error that is still open goes back into the page.
    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_be_hidden()
    expect(page.locator("#toast-region").locator(".toast")).to_have_count(1)
    expect(older).to_be_visible()
    older.get_by_role("button", name="Dismiss").click()
    expect(older).to_have_count(0)
