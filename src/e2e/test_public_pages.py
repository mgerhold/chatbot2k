"""End-to-end tests for the sign-in page, the legal notice and the error page."""

import re

from playwright.sync_api import Page
from playwright.sync_api import expect

from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.server import E2EAppState


def test_login(page: Page, e2e_state: E2EAppState) -> None:
    e2e_state.is_signed_in = False
    page.goto("/login?next=/viewer/soundboard")

    expect(page.get_by_role("heading", level=1)).to_have_text("Sign in")
    link = page.get_by_role("link", name="Sign in via Twitch")
    expect(link).to_have_attribute("href", "/auth/twitch/login?next=%2Fviewer%2Fsoundboard")
    assert_accessible(page)


def test_legal_notice(page: Page, data: E2EData) -> None:
    page.goto("/legal-notice")

    expect(page).to_have_title(re.compile(r"— Legal Notice$"))
    expect(page.get_by_role("heading", level=1)).to_have_text("Legal Notice")
    expect(page.get_by_role("heading", level=2)).to_have_count(6)
    assert_accessible(page)


def test_legal_notice_footer_link(page: Page, data: E2EData) -> None:
    page.goto("/login")

    page.get_by_role("contentinfo").get_by_role("link", name="Legal Notice").click()

    expect(page).to_have_url("/legal-notice")


def test_old_imprint_url_redirects_to_legal_notice(page: Page, data: E2EData) -> None:
    page.goto("/imprint")

    expect(page).to_have_url("/legal-notice")
    expect(page.get_by_role("heading", level=1)).to_have_text("Legal Notice")


def test_unknown_page(page: Page, base_url: str, expected_console_errors: list[str]) -> None:
    expected_console_errors.append("status of 404")
    page.goto("/")
    response = page.goto("/does-not-exist", referer=f"{base_url}/")

    assert response is not None
    assert response.status == 404
    expect(page.get_by_role("heading", level=1)).to_have_text("Page not found")
    assert_accessible(page)
    page.get_by_role("button", name="Go back").click()
    expect(page).to_have_url("/")


def test_error_with_a_reason(page: Page, expected_console_errors: list[str]) -> None:
    expected_console_errors.append("status of 405")
    response = page.goto("/viewer/soundboard/delete/12345")  # GET on a POST route.

    assert response is not None
    assert response.status == 405
    expect(page.get_by_role("heading", level=1)).to_have_text("That didn't work")
    expect(page.get_by_test_id("error-detail")).to_have_text("Method Not Allowed")
    # Opened directly: there is no page to go back to.
    expect(page.get_by_role("button", name="Go back")).to_be_hidden()
    expect(page.get_by_role("link", name="Go to home")).to_be_visible()
