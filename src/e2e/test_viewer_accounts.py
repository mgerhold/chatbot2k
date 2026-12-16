"""End-to-end tests for the viewer's connected accounts page (/viewer/accounts) and the account menu's hints."""

from datetime import UTC
from datetime import datetime
from typing import Final

from playwright.sync_api import Locator
from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.types.user_info import DiscordUserInfo
from chatbot2k.types.user_info import LoginPlatform
from chatbot2k.types.user_info import Viewer
from e2e.helpers import E2EData
from e2e.helpers import Viewport
from e2e.helpers import assert_accessible
from e2e.server import BROADCASTER
from e2e.server import E2EAppState

_DISCORD: Final = DiscordUserInfo(id="900", username="streamer_dc", display_name="Streamer on Discord")


def _link(data: E2EData) -> None:
    data.database.add_account_link(
        twitch_user_id=BROADCASTER.id,
        twitch_login=BROADCASTER.login,
        twitch_display_name=BROADCASTER.display_name,
        discord_user_id=_DISCORD.id,
        discord_username=_DISCORD.username,
        discord_display_name=_DISCORD.display_name,
        linked_at=datetime.now(UTC),
    )


def _sign_in_with_discord(e2e_state: E2EAppState, data: E2EData, *, linked: bool) -> None:
    data.database.add_or_update_discord_login(
        discord_user_id=_DISCORD.id,
        username=_DISCORD.username,
        display_name=_DISCORD.display_name,
        logged_in_at=datetime.now(UTC),
    )
    e2e_state.viewer = Viewer(
        logged_in_with=LoginPlatform.DISCORD, twitch=BROADCASTER if linked else None, discord=_DISCORD
    )


def _viewer_navigation(page: Page, viewport: Viewport) -> Locator:
    """The viewer navigation that is visible: the bottom navigation on phones, the sidebar on large screens."""
    return page.get_by_role("navigation", name="Viewer area" if viewport.is_mobile else "Viewer sections", exact=True)


def test_account_menu_leads_to_connecting_discord(page: Page, data: E2EData, viewport: Viewport) -> None:
    page.goto("/viewer/profile")

    page.get_by_test_id("account-button").click()
    page.get_by_role("link", name="Connect Discord").click()

    expect(page).to_have_url("/viewer/accounts")
    expect(page.get_by_role("heading", name="Connected accounts")).to_be_visible()
    expect(page.get_by_test_id("account-twitch")).to_contain_text("You're logged in with it")
    expect(page.get_by_role("link", name="Connect Discord")).to_have_attribute("href", "/auth/discord/login?link=1")
    label = "Accounts" if viewport.is_mobile else "Connected accounts"
    expect(_viewer_navigation(page, viewport).get_by_role("link", name=label)).to_have_attribute("aria-current", "page")
    assert_accessible(page)


def test_discord_login_can_connect_twitch(
    page: Page, data: E2EData, e2e_state: E2EAppState, viewport: Viewport
) -> None:
    _sign_in_with_discord(e2e_state, data, linked=False)
    page.goto("/viewer/accounts")

    expect(page.get_by_test_id("account-discord")).to_contain_text("You're logged in with it")
    expect(page.get_by_role("link", name="Connect Twitch")).to_have_attribute("href", "/auth/twitch/login?link=1")
    navigation = _viewer_navigation(page, viewport)
    expect(navigation.get_by_role("link")).to_have_count(2)
    expect(navigation.get_by_role("link", name="Privacy")).to_be_visible()
    page.get_by_test_id("account-button").click()
    expect(page.get_by_test_id("connect-account")).to_have_text("Connect Twitch")
    assert_accessible(page)


def test_disconnect_accounts(page: Page, data: E2EData) -> None:
    _link(data)
    page.goto("/viewer/accounts")
    discord = page.get_by_test_id("account-discord")
    expect(discord).to_contain_text("Streamer on Discord (streamer_dc) · Connected")
    expect(page.get_by_test_id("connect-account")).to_have_count(0)

    discord.get_by_role("button", name="Disconnect").click()
    dialog = page.get_by_role("dialog", name="Disconnect your accounts?")
    expect(dialog).to_be_visible()
    assert_accessible(page)
    dialog.get_by_role("button", name="Disconnect").click()

    expect(page.get_by_test_id("accounts-notice")).to_contain_text("Accounts disconnected")
    expect(discord.get_by_role("link", name="Connect Discord")).to_be_visible()
    assert data.database.get_account_link(twitch_user_id=BROADCASTER.id) is None


def test_broadcaster_with_a_discord_login_is_told_the_admin_area_needs_twitch(
    page: Page, data: E2EData, e2e_state: E2EAppState
) -> None:
    _link(data)
    _sign_in_with_discord(e2e_state, data, linked=True)
    page.goto("/viewer/accounts")

    expect(page.get_by_test_id("accounts-admin-note")).to_be_visible()
    page.get_by_test_id("account-button").click()
    hint = page.get_by_test_id("admin-needs-twitch")
    expect(hint).to_contain_text("Log in with Twitch to open it")
    expect(hint).to_have_attribute("href", "/auth/twitch/login?next=/admin/")
    expect(page.get_by_role("link", name="Admin", exact=True)).to_have_count(0)
    assert_accessible(page)
