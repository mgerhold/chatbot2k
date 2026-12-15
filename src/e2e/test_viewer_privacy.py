"""End-to-end tests for the viewer's privacy page (/viewer/privacy)."""

import json
from pathlib import Path

from playwright.sync_api import Page
from playwright.sync_api import expect

from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.server import BROADCASTER


def test_shows_the_data_and_downloads_it(page: Page, data: E2EData, tmp_path: Path) -> None:
    data.database.upsert_user_profile(twitch_user_id=BROADCASTER.id, email="me@example.com")
    data.add_notification("Your clip “!bonk” has been approved!")
    data.add_pending_clip("boing", own=True)
    data.database.add_automatic_shoutout(twitch_user_id=BROADCASTER.id)
    page.goto("/viewer/privacy")

    expect(page.get_by_role("heading", name="Privacy", exact=True)).to_be_visible()
    expect(page.get_by_test_id("privacy-email")).to_contain_text("me@example.com")
    expect(page.get_by_test_id("privacy-notifications")).to_contain_text("1 notification,")
    expect(page.get_by_test_id("privacy-pending-clips")).to_contain_text("!boing")
    expect(page.get_by_test_id("privacy-broadcaster-entries")).to_contain_text("Automatic shoutout")
    expect(page.get_by_role("link", name="Privacy").first).to_have_attribute("aria-current", "page")
    assert_accessible(page)

    with page.expect_download() as download_info:
        page.get_by_role("link", name="Download as JSON").click()
    download = download_info.value
    assert download.suggested_filename == f"personal-data-{BROADCASTER.login}.json"
    target = tmp_path / download.suggested_filename
    download.save_as(target)
    exported = json.loads(target.read_text())
    assert exported["data"]["email"]["address"] == "me@example.com"
    assert [clip["command"] for clip in exported["data"]["pending_clips"]] == ["!boing"]


def test_delete_one_entry(page: Page, data: E2EData) -> None:
    data.add_pending_clip("boing", own=True)
    data.add_pending_clip("gong", own=True)
    page.goto("/viewer/privacy")
    clips = page.get_by_test_id("privacy-pending-clips")

    clips.get_by_role("button", name="Delete").first.click()
    dialog = page.get_by_role("dialog", name="Delete !boing?")
    expect(dialog).to_be_visible()
    assert_accessible(page)
    dialog.get_by_role("button", name="Delete").click()

    expect(page.get_by_test_id("privacy-notice")).to_contain_text("Clip suggestion deleted")
    expect(clips).not_to_contain_text("!boing")
    expect(clips).to_contain_text("!gong")


def test_remove_name_from_an_approved_clip(page: Page, data: E2EData) -> None:
    data.database.add_soundboard_command(
        name="yeet",
        filename="yeet.wav",
        uploader_twitch_id=BROADCASTER.id,
        uploader_twitch_login=BROADCASTER.login,
        uploader_twitch_display_name=BROADCASTER.display_name,
    )
    page.goto("/viewer/privacy")
    section = page.get_by_test_id("privacy-credited-clips")

    section.get_by_role("button", name="Remove name").click()
    page.get_by_role("dialog", name="Remove your name from !yeet?").get_by_role("button", name="Remove name").click()

    expect(page.get_by_test_id("privacy-notice")).to_contain_text("Name removed")
    expect(section).to_contain_text("No approved clip shows your name.")
    assert [command.name for command in data.database.get_soundboard_commands()] == ["yeet"]


def test_delete_everything(page: Page, data: E2EData) -> None:
    data.database.upsert_user_profile(twitch_user_id=BROADCASTER.id, email="me@example.com")
    data.add_notification("Hello")
    data.add_pending_clip("boing", own=True)
    data.add_entrance_sound(BROADCASTER.id)
    page.goto("/viewer/privacy")

    page.get_by_role("button", name="Delete everything").click()
    dialog = page.get_by_role("dialog", name="Delete everything?")
    expect(dialog).to_be_visible()
    confirm = dialog.get_by_role("button", name="Delete everything")
    expect(confirm).to_be_disabled()
    assert_accessible(page)

    name = dialog.get_by_label(f"Type {BROADCASTER.login} to confirm")
    name.fill("someone else")
    expect(confirm).to_be_disabled()
    name.fill(BROADCASTER.login.upper())
    expect(confirm).to_be_enabled()
    confirm.click()

    expect(page.get_by_role("heading", name="Your data has been deleted")).to_be_visible()
    assert_accessible(page)
    assert data.database.get_user_profile(twitch_user_id=BROADCASTER.id) is None
    assert data.database.get_notifications(twitch_user_id=BROADCASTER.id) == []
    assert data.database.get_pending_soundboard_clips_by_twitch_user_id(twitch_user_id=BROADCASTER.id) == []
    assert data.database.get_entrance_sound_by_twitch_user_id(twitch_user_id=BROADCASTER.id) is None


def test_delete_everything_dialog_starts_over_when_reopened(page: Page, data: E2EData) -> None:
    page.goto("/viewer/privacy")
    page.get_by_role("button", name="Delete everything").click()
    dialog = page.get_by_role("dialog", name="Delete everything?")
    dialog.get_by_label(f"Type {BROADCASTER.login} to confirm").fill(BROADCASTER.login)
    expect(dialog.get_by_role("button", name="Delete everything")).to_be_enabled()

    dialog.get_by_role("button", name="Cancel").click()
    page.get_by_role("button", name="Delete everything").click()

    expect(dialog.get_by_label(f"Type {BROADCASTER.login} to confirm")).to_have_value("")
    expect(dialog.get_by_role("button", name="Delete everything")).to_be_disabled()
