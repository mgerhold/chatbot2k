"""End-to-end tests for the admin soundboard (/admin/soundboard)."""

from playwright.sync_api import Locator
from playwright.sync_api import Page
from playwright.sync_api import expect

from e2e.helpers import E2EData
from e2e.helpers import Viewport
from e2e.helpers import assert_accessible
from e2e.helpers import assert_video_plays_in_row
from e2e.helpers import expect_first_frame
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
    save = editor.get_by_role("button", name="Save name")

    name.fill("gong")
    expect(save).to_be_disabled()
    name.fill("bonkers")
    save.click()

    expect(page.get_by_role("status").filter(has_text="Renamed to !bonkers.")).to_be_visible()
    expect(page.get_by_role("button", name="Edit !bonkers")).to_be_attached()
    expect(page.get_by_role("button", name="Edit !bonk", exact=True)).to_have_count(0)
    assert _command_names(data) == ["bonkers", "gong"]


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
    data.add_clip("dance", video=True)
    page.goto("/admin/soundboard")
    player = _open_editor(page, "dance").locator("[data-clip-player]")
    expect_first_frame(player)

    # Clicking the frame plays the clip.
    player.locator("[data-clip-poster]").click()
    expect(player.get_by_role("button", name="Pause !dance")).to_be_visible()
    expect(player.locator("[data-clip-video-slot] > video")).to_be_visible()
    expect(player.get_by_role("button", name="Fullscreen")).to_be_visible()


_VIDEO_BACKGROUND = "player => getComputedStyle(player.querySelector('.clip-player-video')).backgroundImage"


def test_transparent_videos_show_a_checkerboard(page: Page, data: E2EData) -> None:
    data.add_clip("dance", video=True)
    data.add_clip("ghost", transparent=True)
    page.goto("/admin/soundboard")
    opaque = _visible_rows(page).filter(has_text="!dance").locator("[data-clip-player]")
    transparent = _visible_rows(page).filter(has_text="!ghost").locator("[data-clip-player]")

    expect_first_frame(transparent)
    assert "conic-gradient" in transparent.evaluate(_VIDEO_BACKGROUND)
    assert opaque.evaluate(_VIDEO_BACKGROUND) == "none"
    # The editor says so, too.
    editor = _open_editor(page, "ghost")
    expect(editor.locator(".clip-player-heading")).to_contain_text("Transparent video")
