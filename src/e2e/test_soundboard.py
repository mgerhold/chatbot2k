"""End-to-end tests for the admin soundboard (/admin/soundboard)."""

import re

from playwright.sync_api import Locator
from playwright.sync_api import Page
from playwright.sync_api import expect

from e2e.helpers import E2EData
from e2e.helpers import Viewport
from e2e.helpers import assert_accessible
from e2e.helpers import assert_video_plays_in_row
from e2e.helpers import silent_wav
from e2e.server import BROADCASTER


def _command_names(data: E2EData) -> list[str]:
    return sorted(command.name for command in data.database.get_soundboard_commands())


def _visible_rows(page: Page) -> Locator:
    return page.locator("[data-testid=soundboard-clip]:visible")


def _upload_form(page: Page, viewport: Viewport) -> Locator:
    """The inline upload form on desktop; on phones, the upload sheet (opened first)."""
    if viewport.is_mobile:
        page.get_by_role("button", name="Upload clip").click()
        return page.locator("#upload-sheet-form")
    return page.locator("#upload-inline-form")


def _open_editor(page: Page, command: str) -> Locator:
    page.get_by_role("button", name=f"Edit !{command}").click()
    editor = page.get_by_test_id("clip-editor")
    expect(editor.get_by_label("Command name")).to_have_value(command)
    return editor


def test_search_filters_the_library(page: Page, data: E2EData) -> None:
    data.add_clip("airhorn", uploader="NightOwl")
    data.add_clip("bonk")
    data.add_clip("gong")
    page.goto("/admin/soundboard")
    assert_accessible(page)
    search = page.get_by_role("searchbox", name="Search clips")

    expect(_visible_rows(page)).to_have_count(3)
    search.fill("bo")
    expect(_visible_rows(page)).to_have_count(1)
    search.fill("nightowl")
    expect(_visible_rows(page)).to_have_count(1)
    expect(_visible_rows(page)).to_contain_text("!airhorn")
    search.fill("zzz")
    expect(_visible_rows(page)).to_have_count(0)
    expect(page.locator("[data-library-no-results]")).to_be_visible()


def test_upload_adds_the_clip(page: Page, viewport: Viewport, data: E2EData) -> None:
    data.add_clip("bonk")
    page.goto("/admin/soundboard")
    form = _upload_form(page, viewport)

    form.get_by_label("Command name").fill("!airhorn")
    form.locator("input[type=file]").set_input_files(
        files=[{"name": "airhorn.wav", "mimeType": "audio/wav", "buffer": silent_wav()}]
    )
    form.get_by_role("button", name="Upload clip").click()

    expect(page.get_by_role("status").filter(has_text="!airhorn uploaded")).to_be_visible()
    expect(_visible_rows(page).first).to_contain_text("!airhorn")
    expect(page.locator("[data-clip-count]")).to_have_text("2 clips")
    assert _command_names(data) == ["airhorn", "bonk"]
    # The broadcaster's name is shown with the clip, unless they uncheck "Show my name as the uploader".
    expect(_visible_rows(page).first).to_contain_text(BROADCASTER.display_name)


def test_upload_can_leave_out_the_broadcasters_name(page: Page, viewport: Viewport, data: E2EData) -> None:
    page.goto("/admin/soundboard")
    form = _upload_form(page, viewport)
    checkbox = form.get_by_label("Show my name as the uploader")
    expect(checkbox).to_be_checked()
    checkbox.uncheck()

    form.get_by_label("Command name").fill("airhorn")
    form.locator("input[type=file]").set_input_files(
        files=[{"name": "airhorn.wav", "mimeType": "audio/wav", "buffer": silent_wav()}]
    )
    form.get_by_role("button", name="Upload clip").click()

    expect(page.get_by_role("status").filter(has_text="!airhorn uploaded")).to_be_visible()
    expect(_visible_rows(page).first).to_contain_text("!airhorn")
    expect(_visible_rows(page).first).not_to_contain_text(BROADCASTER.display_name)
    [command] = data.database.get_soundboard_commands()
    assert command.uploader_twitch_display_name is None
    # The next upload starts with the name shown again.
    expect(page.locator(f"#upload-{'sheet' if viewport.is_mobile else 'inline'}-show-uploader")).to_be_checked()


def test_upload_with_a_taken_name_is_blocked(page: Page, viewport: Viewport, data: E2EData) -> None:
    data.add_clip("bonk")
    page.goto("/admin/soundboard")
    form = _upload_form(page, viewport)

    form.get_by_label("Command name").fill("BONK")
    expect(form.get_by_text("A command with this name already exists!")).to_be_visible()
    expect(form.get_by_role("button", name="Upload clip")).to_be_disabled()


def test_rename_updates_the_row(page: Page, data: E2EData) -> None:
    data.add_clip("bonk")
    data.add_clip("gong")
    page.goto("/admin/soundboard")
    editor = _open_editor(page, "bonk")
    name = editor.get_by_label("Command name")
    save = editor.get_by_role("button", name="Apply", exact=True)

    name.fill("gong")
    expect(save).to_be_disabled()
    name.fill("bonkers")
    save.click()

    expect(page.get_by_role("status").filter(has_text="!bonkers saved.")).to_be_visible()
    expect(page.get_by_role("button", name="Edit !bonkers")).to_be_attached()
    expect(page.get_by_role("button", name="Edit !bonk", exact=True)).to_have_count(0)
    assert _command_names(data) == ["bonkers", "gong"]


def test_closing_the_sheet_with_unsaved_changes_asks_first(page: Page, data: E2EData) -> None:
    """#475: the close button, Esc and the backdrop ask before they discard unsaved changes."""
    data.add_clip("bonk")
    page.goto("/admin/soundboard")
    editor = _open_editor(page, "bonk")
    sheet = page.get_by_role("dialog", name="Edit !bonk")
    discard = page.get_by_role("dialog", name="Discard unsaved changes?")

    # Without changes, it just closes.
    editor.get_by_role("button", name="Cancel").click()
    expect(sheet).to_be_hidden()
    expect(discard).to_be_hidden()

    editor = _open_editor(page, "bonk")
    editor.get_by_role("button", name="Decrease volume").click()
    sheet.get_by_role("button", name="Close").click()
    expect(discard).to_be_visible()
    assert_accessible(page)
    discard.get_by_role("button", name="Keep editing").click()
    expect(discard).to_be_hidden()
    expect(sheet).to_be_visible()

    page.keyboard.press("Escape")
    expect(discard).to_be_visible()
    discard.get_by_role("button", name="Discard changes").click()
    expect(sheet).to_be_hidden()
    assert data.database.get_soundboard_commands()[0].volume == 1.0

    # Saved: closing doesn't ask any more.
    editor = _open_editor(page, "bonk")
    editor.get_by_label("Command name").fill("bonkers")
    editor.get_by_role("button", name="Apply", exact=True).click()
    expect(page.get_by_role("status").filter(has_text="!bonkers saved.")).to_be_visible()
    page.get_by_role("dialog", name="Edit !bonkers").get_by_role("button", name="Close").click()
    expect(page.get_by_role("dialog", name="Edit !bonkers")).to_be_hidden()
    expect(discard).to_be_hidden()


def test_delete_asks_for_confirmation(page: Page, data: E2EData) -> None:
    data.add_clip("bonk")
    data.add_clip("gong")
    page.goto("/admin/soundboard")
    editor = _open_editor(page, "bonk")

    editor.get_by_role("button", name="Delete clip").click()
    dialog = page.get_by_role("dialog", name="Delete !bonk?")
    expect(dialog).to_be_visible()
    assert_accessible(page)
    dialog.get_by_role("button", name="Delete clip").click()

    expect(page.get_by_role("status").filter(has_text="!bonk deleted.")).to_be_visible()
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(_visible_rows(page)).to_have_count(1)
    expect(page.locator("[data-clip-count]")).to_have_text("1 clip")
    assert _command_names(data) == ["gong"]


def test_video_clip_shows_its_picture(page: Page, data: E2EData) -> None:
    data.add_clip("dance", video=True)
    page.goto("/admin/soundboard")
    assert_video_plays_in_row(page, _visible_rows(page), "!dance")


def test_editor_shows_the_first_frame_of_a_video_clip(page: Page, data: E2EData) -> None:
    """A video's editor shows one view for the preview and the placement (#457): the first frame in the placement
    frame, and the player plays the video there."""
    data.add_clip("dance", video=True)
    page.goto("/admin/soundboard")
    editor = _open_editor(page, "dance")
    still = editor.locator("[data-placement-crop] > .placement-video")
    expect(still).to_be_visible()
    still.evaluate(
        "(v) => v.readyState >= 2 || new Promise((r) => v.addEventListener('loadeddata', r, { once: true }))"
    )
    player = editor.locator("[data-clip-player]")

    player.get_by_role("button", name="Play !dance", exact=True).click()
    expect(player.get_by_role("button", name="Pause !dance")).to_be_visible()
    expect(editor.locator("[data-placement-crop] > video:not(.placement-video)")).to_be_visible()


def test_apply_keeps_the_sheet_open_and_ok_closes_it(page: Page, data: E2EData) -> None:
    """#485: Apply saves and keeps the sheet open, OK saves and closes it; a failed save keeps it open with the
    error."""
    data.add_clip("bonk")
    page.goto("/admin/soundboard")
    editor = _open_editor(page, "bonk")
    sheet = page.get_by_role("dialog", name="Edit !bonk")
    discard = page.get_by_role("dialog", name="Discard unsaved changes?")

    editor.get_by_role("button", name="Decrease volume").click()
    editor.get_by_role("button", name="Apply", exact=True).click()
    expect(page.get_by_role("status").filter(has_text="!bonk saved.")).to_be_visible()
    expect(sheet).to_be_visible()
    assert data.database.get_soundboard_commands()[0].volume < 1.0

    # A name that can't be used: OK keeps the sheet open, with the error and the unsaved name.
    editor.get_by_label("Command name").fill("bonk(")
    editor.get_by_role("button", name="OK", exact=True).click()
    expect(sheet.get_by_text("Name not saved")).to_be_visible()
    expect(sheet).to_be_visible()
    expect(editor.get_by_label("Command name")).to_have_value("bonk(")
    assert _command_names(data) == ["bonk"]

    editor.get_by_label("Command name").fill("bonkers")
    editor.get_by_role("button", name="OK", exact=True).click()
    expect(page.get_by_role("status").filter(has_text="!bonkers saved.")).to_be_visible()
    expect(page.get_by_role("dialog", name=re.compile("^Edit !"))).to_have_count(0)
    expect(discard).to_be_hidden()
    expect(page.get_by_role("button", name="Edit !bonkers")).to_be_attached()
    assert _command_names(data) == ["bonkers"]

    # Without a rename too.
    editor = _open_editor(page, "bonkers")
    editor.get_by_role("button", name="Increase volume").click()
    editor.get_by_role("button", name="OK", exact=True).click()
    expect(page.get_by_role("status").filter(has_text="!bonkers saved.").last).to_be_visible()
    expect(page.get_by_role("dialog", name="Edit !bonkers")).to_be_hidden()
    expect(discard).to_be_hidden()
