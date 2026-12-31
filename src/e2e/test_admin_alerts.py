"""End-to-end tests for the Alerts pages (#627, #349 A7) with the developer flag `CHATBOT2K_ALERTS` on: creating an
alert, editing it in the browser (an element and its text, a variant with a condition, the hold), trying it with fake
events (the test event runs the draft's script as a preview: nothing reaches the overlay or the chat), publishing it
and reading the generated code. Without the flag, the pages and the menu entry don't exist."""

import re
from typing import Final

import pytest
from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.config import ALERTS_ENV_VARIABLE
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.helpers import dismiss_toasts
from e2e.helpers import expect_htmx_settled
from e2e.server import E2EAppState


@pytest.fixture(autouse=True)
def flag(monkeypatch: pytest.MonkeyPatch, data: E2EData) -> None:
    """The developer flag is on (the e2e server runs in this process and reads it on every request), and the script
    timeout is set, as the migrations do in a real database: the editor runs a preview after every change (A8)."""
    monkeypatch.setenv(ALERTS_ENV_VARIABLE, "1")
    data.database.store_configuration_setting(ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT, "5")


def _status(page: Page, text: str) -> None:
    expect(page.get_by_test_id("alert-status")).to_contain_text(text)
    expect_htmx_settled(page)


def _preview(page: Page, bits: str) -> None:
    form: Final = page.get_by_test_id("alert-test-form")
    form.get_by_label("Viewer", exact=True).fill("Ada")
    form.get_by_label("Bits").fill(bits)
    form.get_by_role("button", name="Preview").click()


def test_create_edit_preview_and_publish_an_alert(page: Page, data: E2EData) -> None:
    page.goto("/admin/alerts")
    expect(page.get_by_role("heading", name="Alerts", level=1)).to_be_visible()
    expect(page.get_by_text("No alerts yet")).to_be_visible()
    assert_accessible(page)

    page.get_by_test_id("new-alert").click()
    dialog: Final = page.get_by_role("dialog", name="New alert")
    dialog.get_by_label("Name").fill("Cheers")
    dialog.get_by_label("Event").select_option("cheer")
    dialog.get_by_role("button", name="Create").click()
    expect(page.get_by_test_id("alert-name")).to_have_text("Cheers")
    expect(page).to_have_url(re.compile(r"/admin/alerts/al_[a-z0-9]+$"))
    dismiss_toasts(page)

    # A text in the "Otherwise" variant.
    page.get_by_test_id("alert-add-text").click()
    _status(page, "Added the text")
    text: Final = page.get_by_test_id("alert-element-props").get_by_label("Text")
    text.fill("{user} cheered {bits} bits!")
    text.blur()
    _status(page, "Changed text of 'Text'")

    # A text that uses a placeholder the event doesn't have is refused, and what was typed stays.
    text.fill("{user} cheered {months}")
    text.blur()
    expect(page.locator("#toast-region .toast").filter(has_text="months")).to_be_visible()
    expect(text).to_have_value("{user} cheered {months}")
    dismiss_toasts(page)
    page.reload()

    # A "Big" variant for 100 bits and more, as a copy of "Otherwise".
    page.get_by_test_id("alert-copy-variant").click()
    _status(page, "Added the variant")
    label: Final = page.get_by_test_id("alert-variant-card").get_by_label("Name")
    label.fill("Big")
    label.blur()
    _status(page, "Renamed the variant")
    conditions: Final = page.get_by_test_id("alert-conditions")
    conditions.get_by_label("New condition on").select_option("bits")
    page.get_by_test_id("alert-add-condition").click()
    _status(page, "Set the conditions of 'Big' to: bits >= 1")
    value: Final = page.get_by_label("Value of bits")
    value.fill("100")
    value.blur()
    _status(page, "bits >= 100")
    expect(page.get_by_test_id("alert-variant")).to_have_count(2)
    expect(page.get_by_test_id("alert-variant").first).to_contain_text("1. Big")
    assert_accessible(page)

    # Fake events: 500 bits play "Big", 50 bits "Otherwise".
    _preview(page, "500")
    result: Final = page.get_by_test_id("alert-preview-result")
    expect(result.get_by_test_id("alert-preview-variant")).to_have_text("Big")
    expect(result).to_contain_text("Ada cheered 500 bits!")
    _preview(page, "50")
    expect(result.get_by_test_id("alert-preview-variant")).to_have_text("Otherwise")
    expect(result).to_contain_text("Ada cheered 50 bits!")
    assert data.database.get_scripts() == []

    # Publish: the generated script is saved, and its code is shown.
    page.get_by_test_id("alert-publish").click()
    expect(page.get_by_test_id("alert-state")).to_contain_text("Live")
    script: Final = data.database.get_script("alert_cheers")
    assert script is not None
    dismiss_toasts(page)
    page.get_by_test_id("alert-code").locator("summary").click()
    code: Final = page.get_by_label("The generated code")
    expect(code).to_contain_text("let Trigger::Cheer(event) = trigger;")
    expect(code).to_contain_text("event.bits >= 100")

    # Undoing the last change (the condition's value) leaves the published version as it is.
    page.get_by_test_id("alert-undo").click()
    _status(page, "Undid the last change")
    expect(page.get_by_test_id("alert-state")).to_contain_text("Unpublished changes")

    page.goto("/admin/alerts")
    row: Final = page.get_by_test_id("alert-row")
    expect(row).to_have_count(1)
    expect(row).to_contain_text("Cheers")
    expect(row).to_contain_text("2 variants")
    expect(row.get_by_test_id("alert-status")).to_contain_text("Unpublished changes")


def test_without_the_flag_there_are_no_alert_pages(page: Page, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ALERTS_ENV_VARIABLE)
    page.goto("/admin/assets")
    expect(page.get_by_role("heading", name="Assets", level=1)).to_be_visible()
    expect(page.locator('a[href="/admin/alerts"]')).to_have_count(0)
    response: Final = page.request.get("/admin/alerts")
    assert response.status == 404


def test_a_text_is_switched_to_shrink_to_fit_its_box(page: Page) -> None:
    page.goto("/admin/alerts")
    page.get_by_test_id("new-alert").click()
    dialog: Final = page.get_by_role("dialog", name="New alert")
    dialog.get_by_label("Name").fill("Memes")
    dialog.get_by_label("Event").select_option("follow")
    dialog.get_by_role("button", name="Create").click()
    expect(page.get_by_test_id("alert-name")).to_have_text("Memes")
    dismiss_toasts(page)
    page.get_by_test_id("alert-add-text").click()
    _status(page, "Added the text")

    # Switching to "Shrink to fit" gives the text a box (#622).
    props: Final = page.get_by_test_id("alert-element-props")
    props.get_by_label("Fit").select_option("shrink")
    _status(page, "Changed fit, max_height, max_width of 'Text'")
    expect(props.get_by_label("Fit")).to_have_value("shrink")
    expect(props.get_by_label("Wrap width")).to_have_value("600")
    expect(props.get_by_label("Box height")).to_have_value("200")
    smallest: Final = props.get_by_label("Smallest size")
    smallest.fill("18")
    smallest.blur()
    _status(page, "Changed min_font_size of 'Text'")

    # A smallest size above the size is refused.
    smallest.fill("90")
    smallest.blur()
    expect(page.locator("#toast-region .toast").filter(has_text="can't be larger than the font size")).to_be_visible()
    dismiss_toasts(page)
    page.reload()
    expect(page.get_by_test_id("alert-element-props").get_by_label("Smallest size")).to_have_value("18")
    assert_accessible(page)


def test_test_on_stream_then_convert_to_script(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    """Test on stream (A9) plays the draft with the bot's effects but only lists the chat message; the published script
    has the "Alert" badge and opens read-only; "Convert to script" makes it an ordinary script."""
    page.goto("/admin/alerts")
    page.get_by_test_id("new-alert").click()
    dialog: Final = page.get_by_role("dialog", name="New alert")
    dialog.get_by_label("Name").fill("Cheers")
    dialog.get_by_label("Event").select_option("cheer")
    dialog.get_by_role("button", name="Create").click()
    expect(page.get_by_test_id("alert-name")).to_have_text("Cheers")
    dismiss_toasts(page)
    page.get_by_test_id("alert-add-text").click()
    _status(page, "Added the text")
    chat: Final = page.get_by_test_id("alert-chat").get_by_label("Message")
    chat.fill("Thanks, {user}!")
    chat.blur()
    _status(page, "chat message")
    seconds: Final = page.get_by_test_id("alert-hold").get_by_label("Seconds")
    seconds.fill("0")
    seconds.blur()
    _status(page, "hold")

    # Without the bot running, nothing can play on stream.
    form: Final = page.get_by_test_id("alert-test-form")
    form.get_by_label("Viewer", exact=True).fill("Ada")
    form.get_by_test_id("alert-test-on-stream").click()
    expect(page.locator("#toast-region .toast").filter(has_text="The bot isn't running")).to_be_visible()
    dismiss_toasts(page)

    e2e_state.use_event_script_handler()
    form.get_by_test_id("alert-test-on-stream").click()
    result: Final = page.get_by_test_id("alert-stream-test-result")
    expect(result.get_by_test_id("alert-stream-test-variant")).to_have_text("Cheers / Otherwise")
    expect(result.get_by_test_id("alert-stream-test-chat")).to_contain_text("Thanks, Ada!")
    expect(page.locator("#toast-region .toast").filter(has_text="The chat message was not sent.")).to_be_visible()
    assert e2e_state.sent_chat_messages == []
    assert data.database.get_recent_twitch_events(limit=10) == []
    assert data.database.get_scripts() == []
    dismiss_toasts(page)

    # Published, the script has the badge and opens read-only, with a link back to the alert.
    page.get_by_test_id("alert-publish").click()
    expect(page.get_by_test_id("alert-state")).to_contain_text("Live")
    page.goto("/admin/scripts?trigger=event")
    card: Final = page.get_by_test_id("event-script").filter(has_text="alert_cheers")
    expect(card).to_contain_text("Alert")
    page.goto("/admin/scripts/event/edit?name=alert_cheers")
    view: Final = page.get_by_test_id("alert-script")
    expect(view).to_contain_text("Generated from the alert Cheers")
    expect(page.get_by_label("The generated code")).to_contain_text("let Trigger::Cheer(event) = trigger;")
    assert_accessible(page)
    page.get_by_test_id("alert-script-edit").click()
    expect(page.get_by_test_id("alert-name")).to_have_text("Cheers")

    # Convert to script: after confirming, the script's editor opens and the alert is gone.
    page.get_by_test_id("alert-actions").click()
    page.get_by_test_id("alert-convert").click()
    convert: Final = page.get_by_test_id("alert-convert-form")
    expect(convert).to_contain_text("This can't be undone.")
    assert_accessible(page)
    convert.get_by_test_id("alert-convert-confirm").click()
    expect(page).to_have_url("/admin/scripts/event/edit?name=alert_cheers")
    expect(page.get_by_test_id("event-script-editor")).to_be_visible()
    assert data.database.get_stage_alerts() == []
    script: Final = data.database.get_script("alert_cheers")
    assert script is not None
    assert script.managed_by_alert_id is None
