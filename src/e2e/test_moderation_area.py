"""End-to-end tests for the moderator area (#320): a moderator (here logged in with Discord, linked to their Twitch
account) finds it in the account menu, uses the live controls and reviews clips; what they did shows up with their
name; the broadcaster's pages stay closed to them."""

import pytest
from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.types.user_info import DiscordUserInfo
from chatbot2k.types.user_info import LoginPlatform
from chatbot2k.types.user_info import UserInfo
from chatbot2k.types.user_info import Viewer
from e2e.helpers import E2EData
from e2e.helpers import Viewport
from e2e.helpers import assert_accessible
from e2e.helpers import dismiss_toasts
from e2e.server import E2EAppState
from test.roles_fakes import discord_member


@pytest.fixture
def moderator(e2e_state: E2EAppState, data: E2EData) -> None:
    """Signed in as a moderator (after `data`, which resets the state)."""
    e2e_state.viewer = Viewer(
        logged_in_with=LoginPlatform.DISCORD,
        twitch=UserInfo(id="7", login="a_mod", display_name="A_Mod"),
        discord=DiscordUserInfo(id="70", username="a_mod", display_name="A Mod"),
    )
    e2e_state.is_viewer_a_moderator = True


@pytest.mark.usefixtures("moderator")
def test_a_moderator_finds_the_area_and_uses_it(page: Page, data: E2EData, viewport: Viewport) -> None:
    data.add_pending_clip("airhorn")
    page.goto("/")
    page.get_by_test_id("account-button").click()
    menu = page.locator("#account-menu")
    expect(menu.get_by_role("link", name="Admin", exact=True)).to_have_count(0)
    # With the number of clips to review.
    expect(menu.get_by_test_id("moderation-menu-item")).to_have_accessible_name("Moderation 1 pending")
    menu.get_by_test_id("moderation-menu-item").click()

    expect(page).to_have_url("/moderation/")
    expect(page.get_by_role("heading", name="Moderation", level=1)).to_be_visible()
    expect(page.get_by_test_id("moderation-pending-clips")).to_contain_text("1 clip to review")
    assert_accessible(page)

    page.get_by_role("switch", name="Soundboard").click()
    expect(page.get_by_test_id("soundboard-status")).to_contain_text("Disabled")
    page.get_by_role("switch", name="Text-to-speech").click()
    expect(page.get_by_role("status").filter(has_text="TTS is off.")).to_be_visible()
    dismiss_toasts(page)

    navigation = page.get_by_role(
        "navigation", name="Moderation" if viewport.is_mobile else "Moderator sections", exact=True
    )
    navigation.get_by_role("link", name="Clips" if viewport.is_mobile else "Pending Clips").click()
    expect(page).to_have_url("/moderation/pending-clips")
    expect(page.get_by_text("Moderators / Clip review")).to_be_visible()
    page.get_by_test_id("pending-clip").get_by_role("button", name="Approve").click()
    expect(page.get_by_test_id("pending-clip")).to_have_count(0)
    assert [command.name for command in data.database.get_soundboard_commands()] == ["airhorn"]

    navigation.get_by_role("link", name="Dashboard").click()
    activities = page.get_by_test_id("moderator-activity")
    expect(activities).to_have_count(3)
    expect(activities.nth(0)).to_contain_text("A_Mod approved the clip !airhorn")
    expect(activities.nth(1)).to_contain_text("A_Mod turned TTS off")
    expect(activities.nth(2)).to_contain_text("A_Mod turned the soundboard off")
    assert_accessible(page)


@pytest.mark.usefixtures("moderator")
def test_the_broadcasters_pages_stay_closed(page: Page, expected_console_errors: list[str]) -> None:
    expected_console_errors.append("status of 403")
    response = page.goto("/admin/")
    assert response is not None and response.status == 403
    response = page.goto("/admin/pending-clips")
    assert response is not None and response.status == 403


@pytest.mark.usefixtures("data")
def test_the_broadcaster_finds_the_area_too(page: Page, viewport: Viewport) -> None:
    page.goto("/admin/")
    if viewport.is_mobile:
        page.get_by_role("navigation", name="Admin", exact=True).get_by_role("button", name="More").click()
        page.get_by_role("dialog", name="Admin menu").get_by_role("link", name="Moderation", exact=True).click()
    else:
        page.get_by_test_id("account-button").click()
        page.locator("#account-menu").get_by_role("link", name="Moderation", exact=True).click()

    expect(page).to_have_url("/moderation/")
    if not viewport.is_mobile:
        # Back to the admin area from the sidebar.
        page.get_by_role("navigation", name="Moderator sections").get_by_role("link", name="Admin").click()
        expect(page).to_have_url("/admin/")


@pytest.mark.usefixtures("data")
def test_a_discord_moderator_without_twitch_gets_in(
    page: Page, e2e_state: E2EAppState, expected_console_errors: list[str]
) -> None:
    """#505, decision 16: an administrator of the Discord server is in the Moderators role, also when logged in with
    Discord alone (no Twitch account). What they do is shown with their Discord name."""
    e2e_state.viewer = Viewer(
        logged_in_with=LoginPlatform.DISCORD,
        twitch=None,
        discord=DiscordUserInfo(id="80", username="discord_mod", display_name="Discord Mod"),
    )
    e2e_state.discord_members.members["80"] = discord_member(administrator=True)

    page.goto("/")
    page.get_by_test_id("account-button").click()
    page.locator("#account-menu").get_by_test_id("moderation-menu-item").click()

    expect(page).to_have_url("/moderation/")
    page.get_by_role("switch", name="Soundboard").click()
    expect(page.get_by_test_id("soundboard-status")).to_contain_text("Disabled")
    page.reload()
    expect(page.get_by_test_id("moderator-activity")).to_contain_text("Discord Mod turned the soundboard off")
    assert e2e_state.helix.calls == []  # Nothing asked Twitch.

    expected_console_errors.append("status of 403")
    response = page.goto("/admin/")
    assert response is not None and response.status == 403


@pytest.mark.usefixtures("data")
def test_other_discord_logins_dont_get_in(
    page: Page, e2e_state: E2EAppState, expected_console_errors: list[str]
) -> None:
    e2e_state.viewer = Viewer(
        logged_in_with=LoginPlatform.DISCORD,
        twitch=None,
        discord=DiscordUserInfo(id="81", username="someone", display_name="Someone"),
    )
    e2e_state.discord_members.members["81"] = discord_member()

    page.goto("/")
    page.get_by_test_id("account-button").click()
    expect(page.locator("#account-menu").get_by_test_id("moderation-menu-item")).to_have_count(0)
    expected_console_errors.append("status of 403")
    response = page.goto("/moderation/")
    assert response is not None and response.status == 403
