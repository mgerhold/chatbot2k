"""End-to-end tests for the admin's Discord Channels page (/admin/discord-channels, #367): the names scripts post to
with 'discord_send'."""

from playwright.sync_api import Page
from playwright.sync_api import expect

from e2e.helpers import E2E_DISCORD_CHANNEL_ID_BASE
from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.server import E2EAppState

# The IDs of the text channels "general" and "stream-alerts" (see `conftest._discord_channel_options`).
_GENERAL_ID = E2E_DISCORD_CHANNEL_ID_BASE
_ALERTS_ID = E2E_DISCORD_CHANNEL_ID_BASE + 1


def _channels(data: E2EData) -> dict[str, tuple[int, str]]:
    return {
        channel.name: (channel.discord_channel_id, channel.discord_channel_name)
        for channel in data.database.get_discord_script_channels()
    }


def test_add_rename_and_delete(page: Page, data: E2EData) -> None:
    page.goto("/admin/discord-channels")
    expect(page.get_by_role("heading", name="Discord Channels", level=1)).to_be_visible()
    expect(page.get_by_text("No Discord channels yet")).to_be_visible()
    assert_accessible(page)

    page.get_by_role("button", name="Add channel").first.click()
    sheet = page.get_by_role("dialog", name="Add Discord channel")
    sheet.get_by_label("Name").fill("announcements")
    sheet.get_by_label("Discord channel").select_option(label="#stream-alerts")
    assert_accessible(page)
    sheet.get_by_role("button", name="Add channel").click()

    expect(page.get_by_role("status").filter(has_text="'announcements' added.")).to_be_visible()
    expect(page.get_by_role("dialog")).to_have_count(0)
    card = page.get_by_test_id("discord-channel")
    expect(card).to_have_count(1)
    expect(card).to_contain_text("announcements")
    expect(card).to_contain_text("to #stream-alerts")
    assert _channels(data) == {"announcements": (_ALERTS_ID, "stream-alerts")}

    # A name that is taken is shown in the sheet.
    page.get_by_role("button", name="Add channel").first.click()
    sheet = page.get_by_role("dialog", name="Add Discord channel")
    sheet.get_by_label("Name").fill("Announcements")
    sheet.get_by_label("Discord channel").select_option(label="#general")
    sheet.get_by_role("button", name="Add channel").click()
    expect(sheet.get_by_text("'announcements' already exists. Choose another name.")).to_be_visible()
    sheet.get_by_role("button", name="Cancel").click()

    # Renaming, and another Discord channel.
    page.get_by_role("button", name="Edit the Discord channel announcements").click()
    editor = page.get_by_role("dialog", name="Edit announcements")
    expect(editor.get_by_label("Discord channel")).to_have_value(str(_ALERTS_ID))
    editor.get_by_label("Name").fill("stream-summary")
    editor.get_by_label("Discord channel").select_option(label="#general")
    pings = editor.get_by_label("Allow @everyone/@here and role pings")
    expect(pings).not_to_be_checked()
    pings.check()
    editor.get_by_role("button", name="Save channel").click()
    expect(page.get_by_role("status").filter(has_text="Renamed to 'stream-summary'.")).to_be_visible()
    expect(card).to_contain_text("to #general · pings allowed")
    assert _channels(data) == {"stream-summary": (_GENERAL_ID, "general")}
    assert [channel.allow_pings for channel in data.database.get_discord_script_channels()] == [True]

    page.get_by_role("button", name="Edit the Discord channel stream-summary").click()
    page.get_by_role("dialog", name="Edit stream-summary").get_by_role("button", name="Delete").click()
    confirm = page.get_by_role("dialog", name="Delete stream-summary?")
    expect(confirm).to_contain_text("'unknown_channel'")
    confirm.get_by_role("button", name="Delete").click()
    expect(page.get_by_role("status").filter(has_text="'stream-summary' deleted.")).to_be_visible()
    expect(page.get_by_text("No Discord channels yet")).to_be_visible()
    assert _channels(data) == {}


def test_without_discord_the_channel_id_is_entered(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    e2e_state.discord_text_channels = None
    page.goto("/admin/discord-channels")

    page.get_by_role("button", name="Add channel").first.click()
    sheet = page.get_by_role("dialog", name="Add Discord channel")
    expect(sheet.get_by_text("Discord isn't reachable right now")).to_be_visible()
    sheet.get_by_label("Name").fill("log")
    sheet.get_by_label("Discord channel").fill("12345")
    sheet.get_by_role("button", name="Add channel").click()
    expect(sheet.get_by_text("Enter the channel's ID: 17 to 20 digits")).to_be_visible()
    assert_accessible(page)

    sheet.get_by_label("Discord channel").fill("123456789012345678")
    sheet.get_by_role("button", name="Add channel").click()
    expect(page.get_by_role("status").filter(has_text="'log' added.")).to_be_visible()
    expect(page.get_by_test_id("discord-channel")).to_contain_text("to Channel ID 123456789012345678")
    assert _channels(data) == {"log": (123456789012345678, "")}
