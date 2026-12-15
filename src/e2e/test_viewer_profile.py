"""End-to-end tests for the viewer's profile (/viewer/profile)."""

from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.types.template_contexts import VerifyEmailContext
from e2e.helpers import SENT_EMAILS
from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.server import BROADCASTER


def test_set_and_verify_an_email_address(page: Page, data: E2EData) -> None:
    page.goto("/viewer/profile")
    section = page.get_by_test_id("email-section")
    expect(section.get_by_text("No email address")).to_be_visible()
    assert_accessible(page)

    section.get_by_label("Email address").fill("not-an-email")
    section.get_by_role("button", name="Save email").click()
    email_field = page.get_by_test_id("email-section").get_by_label("Email address")
    expect(page.get_by_text("Enter an email address like name@example.com.")).to_be_visible()
    expect(email_field).to_be_focused()
    expect(email_field).to_have_value("not-an-email")

    email_field.fill("me@example.com")
    page.get_by_role("button", name="Save email").click()
    expect(page.get_by_test_id("profile-notice")).to_contain_text("Check your inbox")
    expect(page.get_by_text("Not verified yet")).to_be_visible()
    assert_accessible(page)
    [(address, context)] = SENT_EMAILS
    assert address == "me@example.com"
    assert isinstance(context, VerifyEmailContext)

    page.goto(context.verification_link)
    expect(page.get_by_test_id("profile-notice")).to_contain_text("Email address verified")
    expect(page.get_by_test_id("email-status")).to_contain_text("Verified")


def test_delete_profile_asks_for_confirmation(page: Page, data: E2EData) -> None:
    data.database.upsert_user_profile(twitch_user_id=BROADCASTER.id, email="me@example.com")
    page.goto("/viewer/profile")

    page.get_by_test_id("danger-zone").get_by_role("button", name="Delete profile").click()
    dialog = page.get_by_role("dialog", name="Delete profile?")
    expect(dialog).to_be_visible()
    assert_accessible(page)
    dialog.get_by_role("button", name="Delete profile").click()

    expect(page.get_by_test_id("profile-notice")).to_contain_text("Profile deleted")
    expect(page.get_by_test_id("danger-zone")).to_contain_text("nothing to delete")
    assert data.database.get_user_profile(twitch_user_id=BROADCASTER.id) is None
