"""End-to-end tests for the text moderation (#303): the admin page with the terms (/admin/text-moderation) and the
moderators' review section of the TTS queue page (/moderation/tts)."""

import asyncio
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Final

from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.channel_connection import REQUESTED_SCOPES
from chatbot2k.database.tables import RewardRedemption
from chatbot2k.moderation.reviews import ReviewDecision
from chatbot2k.redemptions import RedemptionStatus
from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.helpers import expect_htmx_settled
from e2e.server import E2EAppState


def test_import_try_and_manage_terms(page: Page, data: E2EData) -> None:
    page.goto("/admin/text-moderation")
    expect(page.get_by_role("heading", name="Text Moderation", level=1)).to_be_visible()
    expect(page.get_by_text("No terms yet")).to_be_visible()
    assert_accessible(page)

    # English and German are preselected.
    imports = page.get_by_test_id("moderation-import")
    expect(imports.get_by_label("English")).to_be_checked()
    expect(imports.get_by_label("Russian")).not_to_be_checked()
    imports.get_by_role("button", name="Import").click()
    expect(page.get_by_role("status").filter(has_text="terms added.")).to_be_visible()
    expect(page.get_by_test_id("moderation-term-count")).to_contain_text("showing the first 200")
    expect(imports.get_by_text("on the list").first).to_be_visible()

    tried = page.get_by_test_id("moderation-try")
    tried.get_by_label("Text").fill("f u c k this")
    tried.get_by_role("button", name="Check text").click()
    expect(page.get_by_test_id("moderation-try-result")).to_have_attribute("data-verdict", "blocked")
    expect(page.get_by_test_id("moderation-try-result")).to_contain_text("spelled out")
    assert_accessible(page)

    adding = page.get_by_test_id("moderation-add-term")
    adding.get_by_label("Term").fill("Spoiler")
    adding.get_by_label("Action").select_option(label="Ask a moderator")
    adding.get_by_role("button", name="Add term").click()
    expect(page.get_by_role("status").filter(has_text="“Spoiler” added.")).to_be_visible()

    page.get_by_label("Search terms").fill("spoil")
    term = page.get_by_test_id("moderation-term")
    expect(term).to_have_count(1)
    expect(term).to_have_attribute("data-action", "review")
    expect_htmx_settled(page)  # The search just swapped the list in: its selects only save after that.
    term.get_by_label("Action").select_option(label="Block")
    expect(page.get_by_role("status").filter(has_text="“Spoiler” saved.")).to_be_visible()
    assert any((row.term, row.action) == ("Spoiler", "block") for row in data.database.get_moderation_terms())

    term.get_by_role("button", name="Remove “Spoiler”").click()
    expect(page.get_by_text("No matching terms")).to_be_visible()


def test_import_the_blocked_terms_from_twitch(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    page.goto("/admin/text-moderation")
    twitch = page.get_by_test_id("moderation-twitch")
    # Not connected yet: the page says where to connect.
    expect(twitch.get_by_test_id("moderation-automod")).to_contain_text("Off")
    twitch.get_by_role("link", name="Connect it on the Twitch Channel page").click()

    e2e_state.channel_oauth.scopes = frozenset(scope.value for scope in REQUESTED_SCOPES)
    page.get_by_role("link", name="Connect with Twitch").click()
    expect(page).to_have_url("/admin/twitch-channel?result=connected")
    e2e_state.twitch_moderation.terms = ["darn", "*heck*"]

    page.goto("/admin/text-moderation")
    expect(twitch.get_by_test_id("moderation-automod")).to_contain_text("On")
    assert_accessible(page)
    twitch.get_by_role("button", name="Import from Twitch").click()

    expect(page.get_by_role("status").filter(has_text="Imported 2 blocked terms from Twitch")).to_be_visible()
    expect(twitch.get_by_test_id("moderation-twitch-terms")).to_contain_text("2 imported from Twitch")
    darn = page.get_by_test_id("moderation-term").and_(page.locator('[data-term="darn"]'))
    expect(darn).to_contain_text("Twitch")
    expect(darn).to_have_attribute("data-action", "block")
    assert {term.term for term in data.database.get_moderation_terms() if term.is_from_twitch} == {"darn", "heck"}


def _held(data: E2EData) -> None:
    data.database.add_reward_redemption(
        RewardRedemption(
            id="redemption-1",
            twitch_reward_id="reward-1",
            reward_script_id="script-1",
            reward_title="Read my message",
            cost=500,
            user_id="7",
            user_login="viewer",
            user_display_name="Viewer",
            user_input="No spoiler please",
            redeemed_at=datetime.now(UTC),
            status=RedemptionStatus.HELD,
            review_text="No spoiler please",
            review_reason="“spoiler” (contains: “spoiler”)",
            review_deadline=datetime.now(UTC) + timedelta(minutes=9, seconds=30),
        )
    )


def test_a_moderator_allows_a_held_redemption(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    page.goto("/moderation/tts")
    expect(page.get_by_text("Nothing to decide")).to_be_visible()

    _held(data)
    assert e2e_state.server_loop is not None
    decision: Final = asyncio.run_coroutine_threadsafe(
        e2e_state.review_board.wait("redemption-1", timeout_seconds=30), e2e_state.server_loop
    )
    # The page updates live: the redemption shows up without a reload.
    review = page.get_by_test_id("review")
    expect(review).to_contain_text("No spoiler please")
    expect(review).to_contain_text("9 min left")
    assert_accessible(page)

    review.get_by_role("button", name="Allow").click()
    expect(page.get_by_role("status").filter(has_text="Allowed: the reward script runs now.")).to_be_visible()
    assert decision.result(timeout=5) == ReviewDecision.ALLOWED
