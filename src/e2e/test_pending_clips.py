"""End-to-end tests for reviewing pending clips (/admin/pending-clips)."""

from playwright.sync_api import Page
from playwright.sync_api import expect

from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.helpers import expect_first_frame


def _command_names(data: E2EData) -> list[str]:
    return sorted(command.name for command in data.database.get_soundboard_commands())


def test_approve_the_last_clip_shows_the_empty_state(page: Page, data: E2EData) -> None:
    data.add_pending_clip("airhorn")
    page.goto("/admin/pending-clips")
    assert_accessible(page)

    page.get_by_test_id("pending-clip").get_by_role("button", name="Approve").click()

    expect(page.get_by_role("status").filter(has_text="!airhorn approved")).to_be_visible()
    expect(page.get_by_test_id("pending-clips-empty")).to_be_visible()
    assert _command_names(data) == ["airhorn"]


def test_taken_name_offers_the_next_free_name(page: Page, data: E2EData) -> None:
    data.add_clip("bonk")
    data.add_pending_clip("bonk")
    page.goto("/admin/pending-clips")
    card = page.get_by_test_id("pending-clip")
    approve = card.get_by_role("button", name="Approve")

    expect(card.get_by_text("A command with this name already exists!")).to_be_visible()
    expect(approve).to_be_disabled()

    card.get_by_role("button", name="Use !bonk2").click()
    expect(card.get_by_label("Suggested command")).to_have_value("bonk2")
    expect(approve).to_be_enabled()
    approve.click()

    expect(page.get_by_test_id("pending-clips-empty")).to_be_visible()
    assert _command_names(data) == ["bonk", "bonk2"]


def test_reject_asks_for_confirmation(page: Page, data: E2EData) -> None:
    data.add_pending_clip("airhorn")
    data.add_pending_clip("gong")
    page.goto("/admin/pending-clips")
    first_card = page.get_by_test_id("pending-clip").first

    first_card.get_by_role("button", name="Reject").click()
    dialog = page.get_by_role("dialog", name="Reject clip?")
    expect(dialog).to_be_visible()
    assert_accessible(page)
    dialog.get_by_role("button", name="Reject clip").click()

    expect(dialog).to_be_hidden()
    expect(page.get_by_test_id("pending-clip")).to_have_count(1)
    expect(page.get_by_test_id("pending-clip").get_by_label("Suggested command")).to_have_value("gong")
    assert data.database.get_number_of_pending_soundboard_clips() == 1
    assert _command_names(data) == []


def test_focus_review_shows_one_clip_at_a_time(page: Page, data: E2EData) -> None:
    for name in ("airhorn", "gong", "wow"):
        data.add_pending_clip(name)
    page.goto("/admin/pending-clips")
    visible_cards = page.locator("[data-testid=pending-clip]:visible")

    expect(visible_cards).to_have_count(3)
    page.get_by_role("button", name="Focus review").click()
    expect(visible_cards).to_have_count(1)
    expect(visible_cards.get_by_label("Suggested command")).to_have_value("airhorn")

    page.get_by_role("button", name="Next clip").click()
    expect(visible_cards.get_by_label("Suggested command")).to_have_value("gong")

    # Approving moves on to the next clip.
    visible_cards.get_by_role("button", name="Approve").click()
    expect(page.get_by_test_id("pending-clip")).to_have_count(2)
    expect(visible_cards).to_have_count(1)
    expect(visible_cards.get_by_label("Suggested command")).to_have_value("wow")


def test_video_clip_shows_its_first_frame(page: Page, data: E2EData) -> None:
    data.add_pending_clip("dance", video=True)
    page.goto("/admin/pending-clips")
    expect_first_frame(page.locator("[data-clip-player]"))
    assert_accessible(page)
