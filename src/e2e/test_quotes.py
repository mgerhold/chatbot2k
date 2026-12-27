"""End-to-end tests for the Quotes page (#282): moderators approve waiting quotes, correct and delete quotes, and
search them; the broadcaster finds the page in the admin workspace."""

import pytest
from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.types.user_info import LoginPlatform
from chatbot2k.types.user_info import UserInfo
from chatbot2k.types.user_info import Viewer
from e2e.helpers import E2EData
from e2e.helpers import Viewport
from e2e.helpers import assert_accessible
from e2e.server import E2EAppState


@pytest.fixture
def moderator(e2e_state: E2EAppState, data: E2EData) -> None:
    """Signed in as a moderator (after `data`, which resets the state)."""
    e2e_state.viewer = Viewer(
        logged_in_with=LoginPlatform.TWITCH,
        twitch=UserInfo(id="7", login="a_mod", display_name="A_Mod"),
        discord=None,
    )
    e2e_state.is_viewer_a_moderator = True


@pytest.mark.usefixtures("moderator")
def test_a_moderator_approves_a_waiting_quote(page: Page, data: E2EData, viewport: Viewport) -> None:
    quote_id = data.add_quote("that's not a <b>bug</b>", status="pending", quoted="FunnyPerson")
    page.goto("/moderation/")
    navigation = page.get_by_role(
        "navigation", name="Moderation" if viewport.is_mobile else "Moderator sections", exact=True
    )
    expect(navigation.get_by_test_id("pending-quotes-badge")).to_contain_text("1")
    navigation.get_by_role("link", name="Quotes").click()

    expect(page).to_have_url("/moderation/quotes")
    pending = page.get_by_test_id("pending-quote")
    expect(pending).to_contain_text(f"#{quote_id} “that's not a <b>bug</b>”")
    assert_accessible(page)
    pending.get_by_role("button", name=f"Approve quote #{quote_id}").click()

    expect(page.get_by_test_id("quotes-notice")).to_contain_text(f"Quote #{quote_id} was approved.")
    expect(page.get_by_test_id("pending-quote")).to_have_count(0)
    expect(page.get_by_test_id("quote")).to_contain_text("Approved by A_Mod")


def test_the_broadcaster_corrects_and_deletes_quotes(page: Page, data: E2EData) -> None:
    first = data.add_quote("teh best quote")
    second = data.add_quote("another one")
    page.goto("/admin/quotes")
    expect(page.get_by_role("heading", name="Quotes", level=1)).to_be_visible()

    page.get_by_role("button", name=f"Edit quote #{first}").click()
    dialog = page.get_by_role("dialog", name=f"Edit quote #{first}")
    expect(dialog).to_be_visible()
    assert_accessible(page)
    dialog.get_by_label("Text").fill("the best quote")
    dialog.get_by_role("button", name="Save").click()

    expect(page).to_have_url(f"/admin/quotes?message=corrected&quote={first}")
    corrected = page.get_by_test_id("quote").filter(has_text=f"#{first}")
    expect(corrected).to_contain_text("“the best quote”")
    expect(corrected).to_contain_text("As written: “teh best quote”")

    page.get_by_role("button", name=f"Delete quote #{second}").click()
    page.get_by_role("dialog", name=f"Delete quote #{second}?").get_by_role("button", name="Delete").click()

    expect(page.get_by_test_id("quotes-notice")).to_contain_text(f"Quote #{second} was deleted.")
    expect(page.get_by_test_id("quote")).to_have_count(1)


def test_searching_quotes(page: Page, data: E2EData) -> None:
    data.add_quote("about cats")
    data.add_quote("about dogs", quoted="DogPerson")
    page.goto("/admin/quotes")

    page.get_by_role("searchbox", name="Search").fill("dogperson")
    page.get_by_role("button", name="Search").click()

    expect(page.get_by_test_id("quote")).to_have_count(1)
    expect(page.get_by_test_id("quote")).to_contain_text("about dogs")


@pytest.mark.usefixtures("moderator")
def test_a_moderator_shows_a_quote_of_an_unbanned_viewer_again(page: Page, data: E2EData) -> None:
    quote_id = data.add_quote("banned words", quoted="BannedPerson")
    data.database.set_quotes_of_user_hidden(platform="twitch", user_id="2", hidden=True)
    page.goto("/moderation/quotes")
    quote = page.get_by_test_id("quote")
    expect(quote).to_contain_text("Hidden: banned")
    assert_accessible(page)

    quote.get_by_role("button", name=f"Show quote #{quote_id} again").click()

    expect(page.get_by_test_id("quotes-notice")).to_contain_text(f"Quote #{quote_id} is shown again.")
    expect(page.get_by_test_id("quote")).not_to_contain_text("Hidden: banned")
