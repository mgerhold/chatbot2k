"""End-to-end tests for the reward scripts (/admin/reward-scripts, the Scripts page filtered to rewards): channel point
rewards that run a script."""

import re
from datetime import UTC
from datetime import datetime
from typing import Final

from playwright.sync_api import Locator
from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.database.tables import RewardRedemption
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.server import E2EAppState

_SCRIPT: Final = "PRINT 'redeem_fulfill'();"


def _connect_channel(page: Page) -> None:
    # Twitch's consent page sends the browser straight back (see `E2ETwitchOAuth`).
    page.goto("/admin/twitch-channel/connect")
    expect(page).to_have_url("/admin/twitch-channel?result=connected")


def _new_reward(page: Page) -> Locator:
    """Opens the editor page of a new reward (#436) from the list."""
    page.get_by_role("link", name="Add reward").first.click()
    expect(page).to_have_url(re.compile(r"/admin/reward-scripts/new$"))
    expect(page.get_by_role("heading", name="Add reward")).to_be_visible()
    return page.get_by_test_id("reward-script-editor")


def test_the_channel_must_be_connected_first(page: Page, data: E2EData) -> None:
    page.goto("/admin/reward-scripts")

    # The Scripts page, filtered to the scripts with a reward trigger (#337).
    expect(page.get_by_role("heading", name="Scripts", level=1)).to_be_visible()
    filters = page.get_by_role("navigation", name="Filter by trigger")
    expect(filters.get_by_role("link", name="Rewards")).to_have_attribute("aria-current", "page")
    expect(page.get_by_text("Connect your Twitch channel first")).to_be_visible()
    expect(page.get_by_role("button", name="Add reward")).to_be_disabled()
    assert_accessible(page)

    page.get_by_role("link", name="Connect your channel").click()
    expect(page).to_have_url("/admin/twitch-channel")


def test_add_edit_and_delete(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    _connect_channel(page)
    page.goto("/admin/reward-scripts")
    expect(page.get_by_text("No reward scripts yet")).to_be_visible()
    expect(page.get_by_test_id("reward-count")).to_contain_text("0 of 50 custom rewards")
    assert_accessible(page)

    sheet = _new_reward(page)
    # New rewards start with an example script.
    expect(sheet.get_by_label("Script", exact=True)).to_have_value(re.compile(r"tts\.say"))
    sheet.get_by_label("Title").fill("Hydrate!")
    sheet.get_by_label("Cost (channel points)").fill("100")
    sheet.get_by_label("Script", exact=True).fill("PRINT 'hello';")
    assert_accessible(page)

    # A script that doesn't decide is refused; nothing is created.
    sheet.get_by_role("button", name="Add reward").click()
    expect(sheet.get_by_text("A reward script must call")).to_be_visible()
    assert e2e_state.twitch_rewards.rewards == {}

    sheet.get_by_label("Script", exact=True).fill(_SCRIPT)
    sheet.get_by_role("button", name="Add reward").click()
    # Adding goes on with the reward's page.
    expect(page).to_have_url(re.compile(r"/admin/reward-scripts/[^/]+/edit$"))
    expect(page.get_by_role("status").filter(has_text="“Hydrate!” created on Twitch.")).to_be_visible()
    (reward,) = e2e_state.twitch_rewards.rewards.values()
    assert (reward.title, reward.cost, reward.is_enabled) == ("Hydrate!", 100, False)

    expect(page.get_by_role("heading", name="Edit “Hydrate!”")).to_be_visible()
    editor = page.get_by_test_id("reward-script-editor")
    expect(editor.get_by_label("Script", exact=True)).to_have_value(_SCRIPT)
    editor.get_by_label("Cost (channel points)").fill("250")
    editor.get_by_label("Paused").check()
    assert_accessible(page)
    editor.get_by_role("button", name="Save reward").click()
    expect(page.get_by_role("status").filter(has_text="“Hydrate!” saved.")).to_be_visible()
    (reward,) = e2e_state.twitch_rewards.rewards.values()
    assert (reward.cost, reward.is_paused) == (250, True)

    # Back to the list (saved: no warning).
    page.get_by_test_id("script-editor-back").click()
    expect(page).to_have_url(re.compile(r"/admin/scripts\?trigger=reward$"))
    card = page.get_by_test_id("reward-script")
    expect(card).to_have_count(1)
    expect(card).to_contain_text("250 points")

    page.get_by_role("link", name="Edit Hydrate!").click()
    editor.get_by_role("button", name="Delete").click()
    confirm = page.get_by_role("dialog", name="Delete “Hydrate!”?")
    confirm.get_by_role("button", name="Delete").click()
    # Deleting goes back to the list.
    expect(page).to_have_url(re.compile(r"/admin/scripts\?trigger=reward$"))
    expect(page.get_by_role("status").filter(has_text="“Hydrate!” deleted, also on Twitch.")).to_be_visible()
    expect(page.get_by_text("No reward scripts yet")).to_be_visible()
    assert e2e_state.twitch_rewards.rewards == {}
    assert data.database.get_reward_scripts() == []


def test_the_limits_can_be_reset_to_no_limit(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    """#468: each limit has a "No limit" button; saving switches the limits off on Twitch too."""
    _connect_channel(page)
    page.goto("/admin/reward-scripts")
    sheet = _new_reward(page)
    sheet.get_by_label("Title").fill("Hydrate!")
    sheet.get_by_label("Cost (channel points)").fill("100")
    sheet.get_by_label("Script", exact=True).fill(_SCRIPT)
    sheet.get_by_label("Cooldown", exact=True).fill("30")
    sheet.get_by_label("Per stream", exact=True).fill("10")
    sheet.get_by_label("Per viewer", exact=True).fill("2")
    sheet.get_by_role("button", name="Add reward").click()
    expect(page).to_have_url(re.compile(r"/admin/reward-scripts/[^/]+/edit$"))
    (reward,) = e2e_state.twitch_rewards.rewards.values()
    assert (reward.global_cooldown_seconds, reward.max_per_stream, reward.max_per_user_per_stream) == (30, 10, 2)

    editor = page.get_by_test_id("reward-script-editor")
    expect(editor).not_to_have_attribute("data-dirty", "true")
    for label in ("Cooldown", "Per stream", "Per viewer"):
        editor.get_by_role("button", name=f"No limit: {label}").click()
        expect(editor.get_by_label(label, exact=True)).to_have_value("")
    # The form has unsaved changes now.
    expect(editor).to_have_attribute("data-dirty", "true")
    assert_accessible(page)
    editor.get_by_role("button", name="Save reward").click()
    expect(page.get_by_role("status").filter(has_text="“Hydrate!” saved.")).to_be_visible()

    (reward,) = e2e_state.twitch_rewards.rewards.values()
    assert (reward.global_cooldown_seconds, reward.max_per_stream, reward.max_per_user_per_stream) == (None, None, None)
    (stored,) = data.database.get_reward_scripts()
    assert (stored.global_cooldown_seconds, stored.max_per_stream, stored.max_per_user_per_stream) == (None, None, None)


def test_changes_on_twitch_can_be_taken_over(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    _connect_channel(page)
    page.goto("/admin/reward-scripts")
    sheet = _new_reward(page)
    sheet.get_by_label("Title").fill("Hydrate!")
    sheet.get_by_label("Cost (channel points)").fill("100")
    sheet.get_by_label("Script", exact=True).fill(_SCRIPT)
    sheet.get_by_role("button", name="Add reward").click()
    expect(page.get_by_role("heading", name="Edit “Hydrate!”")).to_be_visible()

    (reward_id,) = e2e_state.twitch_rewards.rewards
    e2e_state.twitch_rewards.change_on_twitch(reward_id, cost=500)
    page.goto("/admin/reward-scripts")
    card = page.get_by_test_id("reward-script")
    expect(card).to_contain_text("Changed on Twitch")
    expect(card).to_contain_text("Changed in the Twitch dashboard: Cost.")
    assert_accessible(page)

    card.get_by_role("button", name="Use Twitch's settings").click()
    expect(page.get_by_role("status").filter(has_text="Took over the settings")).to_be_visible()
    expect(card).to_contain_text("500 points")
    expect(card).not_to_contain_text("Changed on Twitch")


def test_recent_redemptions_are_listed(page: Page, data: E2EData) -> None:
    for redemption_id, status, reason, error in (
        ("redemption-1", "fulfilled", None, None),
        ("redemption-2", "refunded", "Sorry, that did not work (rejected).", "Twitch didn't accept the outcome yet."),
    ):
        data.database.add_reward_redemption(
            RewardRedemption(
                id=redemption_id,
                twitch_reward_id="reward-1",
                reward_script_id=None,
                reward_title="Read my message",
                cost=500,
                user_id="7",
                user_login="viewer",
                user_display_name="Viewer",
                user_input="Hello stream!",
                redeemed_at=datetime(2026, 12, 20, 12, int(redemption_id[-1]), tzinfo=UTC),
                status=status,
                reason=reason,
                error=error,
            )
        )
    page.goto("/admin/reward-scripts")

    redemptions = page.get_by_test_id("redemption")
    expect(redemptions).to_have_count(2)
    # The newest first.
    expect(redemptions.first).to_have_attribute("data-status", "refunded")
    expect(redemptions.first).to_contain_text("Refunded: Sorry, that did not work (rejected).")
    expect(redemptions.first).to_contain_text("Twitch didn't accept the outcome yet.")
    expect(redemptions.last).to_contain_text("Fulfilled")
    expect(redemptions.last).to_contain_text("“Hello stream!”")
    assert_accessible(page)


def test_fake_redeem_in_the_editor(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    # The migrations add this setting; the test database starts without it.
    data.database.store_configuration_setting(ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT, "5")
    _connect_channel(page)
    page.goto("/admin/reward-scripts")
    sheet = _new_reward(page)
    sheet.get_by_label("Title").fill("Read my message")
    sheet.get_by_label("Cost (channel points)").fill("500")
    sheet.get_by_label("Viewers enter a text").check()

    # The example script reads the text out: it is synthesized, and can be played here.
    tests = sheet.get_by_test_id("fake-redeem")
    tests.get_by_label("Viewer", exact=True).fill("Alice")
    tests.get_by_label("Viewer's text").fill("Hello stream!")
    tests.get_by_role("button", name="Redeem (test)").click()
    result = tests.get_by_test_id("fake-redeem-result")
    entries = result.get_by_test_id("fake-redeem-entry")
    expect(entries).to_have_count(4)
    expect(entries.last).to_have_attribute("data-kind", "fulfilled")
    expect(result.get_by_text("“Alice says: Hello stream!”")).to_be_visible()
    expect(result.get_by_role("button", name="Play the text")).to_be_visible()
    assert_accessible(page)

    # The unsaved script is tested, problems and all; nothing was created on Twitch.
    sheet.get_by_label("Script", exact=True).fill("PRINT 'hello';")
    tests.get_by_role("button", name="Redeem (test)").click()
    expect(result.get_by_text("The fake redeem can't run")).to_be_visible()
    expect(result.get_by_text("A reward script must call")).to_be_visible()
    assert e2e_state.twitch_rewards.rewards == {}

    # On stream (#467): the script's chat message is sent; nothing happens on Twitch.
    sheet.get_by_label("Script", exact=True).fill("PRINT 'chat_send'('Hi ' + redeem.user());\nredeem.fulfill();")
    tests.get_by_label("On stream: for real").check()
    tests.get_by_role("button", name="Redeem (test)").click()
    expect(result).to_contain_text("The bot isn't running")
    e2e_state.use_event_script_handler()
    tests.get_by_role("button", name="Redeem (test)").click()
    expect(result).to_contain_text("Would be fulfilled on Twitch")
    expect(result).to_contain_text("The script sent a chat message")
    assert e2e_state.sent_chat_messages == ["Hi Alice"]
    assert e2e_state.twitch_rewards.rewards == {}
    assert data.database.get_recent_reward_redemptions(limit=10) == []


def test_tts_can_be_turned_off_and_on(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    _connect_channel(page)
    page.goto("/admin/reward-scripts")
    sheet = _new_reward(page)
    sheet.get_by_label("Title").fill("Read my message")
    sheet.get_by_label("Cost (channel points)").fill("100")
    # The example script reads the viewer's text out.
    sheet.get_by_role("button", name="Add reward").click()
    expect(page.get_by_role("heading", name="Edit “Read my message”")).to_be_visible()
    (reward_id,) = e2e_state.twitch_rewards.rewards
    # The broadcaster shows the reward to viewers.
    e2e_state.twitch_rewards.change_on_twitch(reward_id, is_enabled=True)
    page.goto("/admin/reward-scripts")
    card = page.get_by_test_id("reward-script")
    expect(card).to_contain_text("Reads texts out")
    expect(card).to_contain_text("Visible")
    controls = page.get_by_test_id("tts-controls")
    expect(controls.get_by_role("switch", name="Read texts out")).to_be_checked()
    assert_accessible(page)

    controls.get_by_role("switch", name="Read texts out").uncheck()
    expect(page.get_by_role("status").filter(has_text="TTS is off.")).to_be_visible()
    expect(card).to_contain_text("Paused while TTS is off")
    assert e2e_state.twitch_rewards.rewards[reward_id].is_paused
    page.reload()
    expect(controls.get_by_role("switch", name="Read texts out")).not_to_be_checked()
    expect(controls).to_contain_text("Off: the rewards that read texts out are paused")

    expect(controls.get_by_role("link", name="Open the TTS queue")).to_have_attribute("href", "/moderation/tts")

    controls.get_by_role("switch", name="Read texts out").check()
    expect(page.get_by_role("status").filter(has_text="TTS is on.")).to_be_visible()
    expect(card).to_contain_text("Visible")
    assert not e2e_state.twitch_rewards.rewards[reward_id].is_paused


def test_switching_a_reward_script_off_pauses_the_reward(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    _connect_channel(page)
    page.goto("/admin/reward-scripts")
    sheet = _new_reward(page)
    sheet.get_by_label("Title").fill("Hydrate!")
    sheet.get_by_label("Cost (channel points)").fill("100")
    sheet.get_by_label("Script", exact=True).fill(_SCRIPT)
    sheet.get_by_role("button", name="Add reward").click()
    expect(page.get_by_role("heading", name="Edit “Hydrate!”")).to_be_visible()
    (reward_id,) = e2e_state.twitch_rewards.rewards
    e2e_state.twitch_rewards.change_on_twitch(reward_id, is_enabled=True)
    page.goto("/admin/reward-scripts")
    card = page.get_by_test_id("reward-script")
    expect(card).to_contain_text("Visible")

    card.get_by_role("switch", name="Active: Hydrate!").uncheck()
    expect(page.get_by_role("status").filter(has_text="Its reward is paused on Twitch.")).to_be_visible()
    expect(card).to_contain_text("Off: the reward is paused on Twitch")
    expect(card).to_contain_text("Paused while switched off")
    assert e2e_state.twitch_rewards.rewards[reward_id].is_paused
    assert e2e_state.twitch_rewards.rewards[reward_id].is_enabled
    assert_accessible(page)

    card.get_by_role("switch", name="Active: Hydrate!").check()
    expect(page.get_by_role("status").filter(has_text="“Hydrate!” is switched on.")).to_be_visible()
    expect(card).to_contain_text("Visible")
    assert not e2e_state.twitch_rewards.rewards[reward_id].is_paused
