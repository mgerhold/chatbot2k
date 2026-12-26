"""End-to-end tests for the toasts: where they appear, and how long they stay (#312, #550)."""

from typing import Final

import pytest
from playwright.sync_api import FloatRect
from playwright.sync_api import Page
from playwright.sync_api import expect

from e2e.helpers import PHONE
from e2e.helpers import E2EData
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

    # Inside the dialog, above its backdrop, where they can be dismissed (on phones too, #550).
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


def _overlaps(a: FloatRect, b: FloatRect) -> bool:
    return (
        a["x"] < b["x"] + b["width"]
        and b["x"] < a["x"] + a["width"]
        and a["y"] < b["y"] + b["height"]
        and b["y"] < a["y"] + a["height"]
    )


@pytest.mark.parametrize("viewport", [PHONE], ids=lambda viewport: viewport.name)
def test_toasts_at_the_top_of_a_sheet_on_phones(page: Page, data: E2EData, viewport: Viewport) -> None:
    page.goto("/admin/constants")
    page.get_by_role("button", name="Add constant").first.click()
    sheet = page.get_by_role("dialog", name="Add constant")
    sheet.get_by_label("Name").fill("DISCORD_LINK")
    sheet.get_by_label("Text").fill("https://discord.gg/abc")
    _show_toast(page, "success", "Copied.")
    _show_toast(page, "error", "Couldn't copy.")

    success = sheet.get_by_role("status").filter(has_text="Copied.")
    error = sheet.get_by_role("alert").filter(has_text="Couldn't copy.")
    expect(success).to_be_visible()
    expect(error).to_be_visible()
    assert_accessible(page)

    # At the top of the screen, clear of the sheet's buttons at the bottom.
    cancel = sheet.get_by_role("button", name="Cancel")
    save = sheet.get_by_role("button", name="Add constant")
    buttons = [cancel.bounding_box(), save.bounding_box()]
    for toast in (success, error):
        box = toast.bounding_box()
        assert box is not None
        assert box["y"] + box["height"] < viewport.height / 2
        for button in buttons:
            assert button is not None
            assert not _overlaps(box, button)
    # Both buttons get the clicks (Playwright checks that nothing covers them).
    cancel.click(trial=True)
    save.click(trial=True)

    # The sticky error can be dismissed without closing the sheet.
    error.get_by_role("button", name="Dismiss").click()
    expect(error).to_have_count(0)
    expect(sheet).to_be_visible()
    expect(sheet.get_by_label("Name")).to_have_value("DISCORD_LINK")

    save.click()
    expect(page.get_by_role("status").filter(has_text="{DISCORD_LINK} added.")).to_be_visible()
    expect(page.get_by_role("dialog")).to_have_count(0)
    assert [constant.name for constant in data.database.get_constants()] == ["DISCORD_LINK"]
