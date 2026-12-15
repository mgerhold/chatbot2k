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
    editor.get_by_role("button", name="Replace", exact=True).click()
    expect(page.get_by_role("status").filter(has_text="Entrance sound for NightOwl replaced.")).to_be_visible()
    [new] = data.database.get_all_entry_sounds()
    assert new.filename != old.filename

    page.get_by_role("button", name="Edit the entrance sound of NightOwl").click()
    page.get_by_role("dialog", name="Edit entrance sound").get_by_role("button", name="Delete").click()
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
