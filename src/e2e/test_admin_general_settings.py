"""End-to-end tests for the admin's General Settings (/admin/general-settings)."""

from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from e2e.helpers import E2EData
from e2e.helpers import assert_accessible


def test_unsaved_changes_errors_and_saving(page: Page, data: E2EData) -> None:
    data.database.store_configuration_setting(ConfigurationSettingKind.BOT_NAME, "OldBot")
    data.database.store_configuration_setting(ConfigurationSettingKind.AUTHOR_NAME, "Me")
    data.database.store_configuration_setting(ConfigurationSettingKind.TIMEZONE, "Europe/Berlin")
    data.database.store_configuration_setting(ConfigurationSettingKind.LOCALE, "en_US.UTF-8")
    page.goto("/admin/general-settings")
    status = page.get_by_test_id("settings-actions").locator("[data-settings-status]")
    expect(status).to_have_text("No unsaved changes")
    assert_accessible(page)

    page.get_by_label("Bot name").fill("NewBot")
    expect(status).to_have_text("Unsaved changes")
    page.get_by_label("Bot name").fill("OldBot")
    expect(status).to_have_text("No unsaved changes")

    page.get_by_label("Bot name").fill("NewBot")
    page.get_by_label("Time zone").fill("Atlantis")
    page.get_by_role("button", name="Save settings").click()
    expect(page.get_by_text("Choose a time zone from the list, e.g. Europe/Berlin.")).to_be_visible()
    expect(page.get_by_label("Time zone")).to_be_focused()
    expect(page.get_by_label("Bot name")).to_have_value("NewBot")
    expect(status).to_have_text("Unsaved changes")
    assert_accessible(page)
    assert data.database.retrieve_configuration_setting(ConfigurationSettingKind.BOT_NAME) == "OldBot"

    page.get_by_label("Time zone").fill("America/Chicago")
    page.get_by_role("button", name="Save settings").click()
    expect(page.get_by_role("status").filter(has_text="Settings saved.")).to_be_visible()
    expect(status).to_have_text("No unsaved changes")
    assert data.database.retrieve_configuration_setting(ConfigurationSettingKind.BOT_NAME) == "NewBot"
    assert data.database.retrieve_configuration_setting(ConfigurationSettingKind.TIMEZONE) == "America/Chicago"


def test_moderators_skip_review_switch(page: Page, data: E2EData) -> None:
    data.database.store_configuration_setting(ConfigurationSettingKind.BOT_NAME, "Bot")
    data.database.store_configuration_setting(ConfigurationSettingKind.AUTHOR_NAME, "Me")
    data.database.store_configuration_setting(ConfigurationSettingKind.TIMEZONE, "Europe/Berlin")
    data.database.store_configuration_setting(ConfigurationSettingKind.LOCALE, "en_US.UTF-8")
    page.goto("/admin/general-settings")
    switch = page.get_by_role("switch", name="Moderators skip review")
    status = page.get_by_test_id("settings-actions").locator("[data-settings-status]")
    expect(switch).not_to_be_checked()

    switch.check()
    expect(status).to_have_text("Unsaved changes")
    assert_accessible(page)
    page.get_by_role("button", name="Save settings").click()

    expect(page.get_by_role("status").filter(has_text="Settings saved.")).to_be_visible()
    expect(page.get_by_role("switch", name="Moderators skip review")).to_be_checked()
    assert (
        data.database.retrieve_configuration_setting(ConfigurationSettingKind.MODERATORS_SKIP_CLIP_APPROVAL) == "true"
    )
