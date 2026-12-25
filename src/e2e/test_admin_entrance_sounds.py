"""End-to-end tests for the admin's entrance sounds (/admin/entrance-sounds)."""

from playwright.sync_api import Page
from playwright.sync_api import expect

from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.helpers import expect_first_frame
from e2e.helpers import silent_wav
from e2e.server import E2EAppState


def test_add_replace_and_delete(page: Page, data: E2EData) -> None:
    page.goto("/admin/entrance-sounds")
    expect(page.get_by_text("No entrance sounds yet")).to_be_visible()
    assert_accessible(page)

    page.get_by_role("button", name="Add sound").first.click()
    sheet = page.get_by_role("dialog", name="Add entrance sound")
    add = sheet.get_by_role("button", name="Add", exact=True)
    expect(add).to_be_disabled()
    sheet.get_by_label("Viewer").fill("nightowl")
    expect(sheet.locator("[data-twitch-lookup-status]")).to_have_text("Found: NightOwl · ID 200")
    expect(add).to_be_enabled()

    # Without a file, the server answers with an inline error.
    add.click()
    expect(sheet.get_by_text("Choose an audio or video file.")).to_be_visible()

    sheet.locator("input[type=file]").set_input_files(
        files=[{"name": "hello.wav", "mimeType": "audio/wav", "buffer": silent_wav()}]
    )
    assert_accessible(page)
    sheet.get_by_role("button", name="Add", exact=True).click()

    expect(page.get_by_role("status").filter(has_text="Entrance sound for NightOwl added.")).to_be_visible()
    card = page.get_by_test_id("entrance-sound")
    expect(card).to_contain_text("NightOwl")
    expect(card.get_by_role("button", name="Play entrance sound of NightOwl")).to_be_visible()
    [old] = data.database.get_all_entry_sounds()

    page.get_by_role("button", name="Edit the entrance sound of NightOwl").click()
    editor = page.get_by_role("dialog", name="Edit entrance sound")
    editor.locator("input[type=file]").set_input_files(
        files=[{"name": "new.wav", "mimeType": "audio/wav", "buffer": silent_wav()}]
    )
    editor.get_by_role("button", name="Apply", exact=True).click()
    expect(page.get_by_role("status").filter(has_text="Entrance sound for NightOwl saved.")).to_be_visible()
    [new] = data.database.get_all_entry_sounds()
    assert new.filename != old.filename

    # (The sheet stays open, for the new file, #475.)
    editor.get_by_role("button", name="Delete").click()
    page.get_by_role("dialog", name="Delete entrance sound?").get_by_role("button", name="Delete").click()
    expect(page.get_by_text("No entrance sounds yet")).to_be_visible()
    assert data.database.get_all_entry_sounds() == []


def test_reset_session_asks_first(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    page.goto("/admin/entrance-sounds")
    page.get_by_role("button", name="Reset session").click()
    dialog = page.get_by_role("dialog", name="Reset session?")
    dialog.get_by_role("button", name="Reset session").click()

    expect(page.get_by_role("status").filter(has_text="Entrance sounds can play again")).to_be_visible()
    expect(dialog).to_be_hidden()
    assert e2e_state.entrance_sound_handler.calls == ["reset_entrance_sounds_session"]


def test_video_entrance_sound_shows_a_thumbnail(page: Page, data: E2EData) -> None:
    data.add_entrance_sound("100", video=True)
    page.goto("/admin/entrance-sounds")
    player = page.get_by_test_id("entrance-sound").locator("[data-clip-player]")
    expect_first_frame(player)
    assert_accessible(page)

    # While it plays, the picture takes the whole width of the card.
    player.get_by_role("button", name="Play entrance sound of CoolViewer42").click()
    video = player.locator("[data-clip-video-slot] > video")
    expect(video).to_be_visible()
    box = video.bounding_box()
    assert box is not None and box["width"] > 200


def test_apply_keeps_the_sheet_open_and_ok_closes_it(page: Page, data: E2EData) -> None:
    """#485: Apply saves the placement and keeps the sheet open, OK saves and closes it; a failed save (a file that
    can't be used) keeps it open with the error."""
    data.add_entrance_sound("100", video=True)
    page.goto("/admin/entrance-sounds")
    page.get_by_role("button", name="Edit the entrance sound of CoolViewer42").click()
    sheet = page.get_by_role("dialog", name="Edit entrance sound")
    saved = page.get_by_role("status").filter(has_text="Entrance sound for CoolViewer42 saved.")
    x = sheet.get_by_label("X (px)", exact=True)

    x.fill("100")
    sheet.get_by_role("button", name="Apply", exact=True).click()
    expect(saved).to_be_visible()
    expect(sheet).to_be_visible()
    placement = data.database.get_clip_placement("entrance-100.webm", is_entrance_sound=True)
    assert placement is not None
    assert placement.x == 100

    x.fill("200")
    sheet.locator("input[type=file]").set_input_files(
        files=[{"name": "notes.txt", "mimeType": "text/plain", "buffer": b"not a clip"}]
    )
    sheet.get_by_role("button", name="OK", exact=True).click()
    expect(sheet.locator(".field-message-error")).to_be_visible()
    expect(sheet).to_be_visible()
    placement = data.database.get_clip_placement("entrance-100.webm", is_entrance_sound=True)
    assert placement is not None
    assert placement.x == 100

    sheet.locator("input[type=file]").set_input_files(files=[])
    sheet.get_by_label("X (px)", exact=True).fill("300")
    sheet.get_by_role("button", name="OK", exact=True).click()
    expect(sheet).to_be_hidden()
    expect(page.get_by_role("dialog", name="Discard unsaved changes?")).to_be_hidden()
    placement = data.database.get_clip_placement("entrance-100.webm", is_entrance_sound=True)
    assert placement is not None
    assert placement.x == 300
