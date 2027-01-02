"""End-to-end tests for the Assets page (/admin/assets, #348): upload with previews, replacing an asset only after a
confirmation, uploading by dropping a file on the page (#694), the same file offered instead of stored twice (#700),
an animated WebP as an animated image (#702), renaming with a warning about scripts that use the name, deleting, and an
alert whose asset is gone still showing on the overlay (without it)."""

import re
import struct
import time
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Final
from typing import cast

from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k import constants
from chatbot2k.alerts.publish import AlertPublisher
from chatbot2k.alerts.service import AlertService
from chatbot2k.alerts.service import OperationRequest
from chatbot2k.alerts.service import load_document
from chatbot2k.app_state import AppState
from e2e.alert_editor import BROADCASTER
from e2e.alert_editor import FollowAlert
from e2e.helpers import REPOSITORY_ROOT
from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.overlay import OverlayPage
from e2e.server import E2EAppState

_VIDEO: Final = Path(__file__).resolve().parent / "assets" / "test-video.webm"
_ANIMATED_WEBP: Final = Path(__file__).resolve().parent / "assets" / "animated.webp"
_FONT: Final = REPOSITORY_ROOT / "static" / "fonts" / "ibm-plex-mono-latin-400-normal.woff2"


def _png(width: int = 2, height: int = 2) -> bytes:
    """A small, valid PNG (opaque purple)."""

    def chunk(kind: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload))

    rows: Final = b"".join(b"\x00" + b"\x8b\x5c\xf6" * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


def _upload(page: Page, name: str, filename: str, contents: bytes, mime: str) -> None:
    form: Final = page.get_by_test_id("asset-upload-form")
    form.get_by_label("Name").fill(name)
    form.locator("input[type=file]").set_input_files({"name": filename, "mimeType": mime, "buffer": contents})
    form.get_by_role("button", name="Upload", exact=True).click()


def _wait_until(condition: Callable[[], bool], message: str) -> None:
    deadline: Final = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline, message
        time.sleep(0.05)


def test_upload_preview_rename_and_delete(page: Page, data: E2EData) -> None:
    page.goto("/admin/assets")
    expect(page.get_by_role("heading", name="Assets", level=1)).to_be_visible()
    # The assets that came with the bot, seeded by the migration.
    expect(page.get_by_test_id("asset")).to_have_count(3)
    assert_accessible(page)

    _upload(page, "logo", "logo.png", _png(), "image/png")
    expect(page.get_by_role("status").filter(has_text="'logo' uploaded.")).to_be_visible()
    expect(page.get_by_test_id("asset")).to_have_count(4)
    logo: Final = data.database.get_stage_asset_by_name("logo")
    assert logo is not None and logo.kind == "image"
    # The form is empty again.
    expect(page.get_by_test_id("asset-upload-form").get_by_label("Name")).to_have_value("")

    _upload(page, "intro", "intro.webm", _VIDEO.read_bytes(), "video/webm")
    expect(page.get_by_role("status").filter(has_text="'intro' uploaded.")).to_be_visible()
    _upload(page, "plex", "plex.woff2", _FONT.read_bytes(), "font/woff2")
    expect(page.get_by_role("status").filter(has_text="'plex' uploaded.")).to_be_visible()

    # Previews: the image, the video in a player, the font as a sample.
    page.get_by_role("button", name="Edit the asset logo").click()
    sheet = page.get_by_role("dialog", name="logo")
    expect(sheet.get_by_role("img", name="Preview of logo")).to_be_visible()
    assert sheet.get_by_role("img", name="Preview of logo").evaluate("(image) => image.naturalWidth") == 2
    assert_accessible(page)
    sheet.get_by_role("button", name="Cancel").click()
    page.get_by_role("button", name="Edit the asset intro").click()
    expect(page.get_by_role("dialog", name="intro").get_by_role("button", name="Play intro")).to_be_visible()
    page.get_by_role("dialog", name="intro").get_by_role("button", name="Cancel").click()
    page.get_by_role("button", name="Edit the asset plex").click()
    expect(page.get_by_role("dialog", name="plex").get_by_text("The quick brown fox")).to_be_visible()
    page.wait_for_function("document.fonts.check('16px asset-plex')")
    page.get_by_role("dialog", name="plex").get_by_role("button", name="Cancel").click()

    # A file of no supported format.
    _upload(page, "notes", "notes.txt", b"just some text", "text/plain")
    expect(page.get_by_test_id("asset-upload-errors")).to_contain_text("This file format isn't supported.")
    assert data.database.get_stage_asset_by_name("notes") is None

    # Renaming needs no confirmation (#704): the script refers to the asset by its ID, which the sheet shows.
    data.database.add_script(command="ding", source_code='sound.play("as_pop");', stores=[])
    page.reload()
    page.get_by_role("button", name="Edit the asset pop").click()
    sheet = page.get_by_role("dialog", name="pop")
    expect(sheet.get_by_test_id("asset-users")).to_contain_text("Used by the script 'ding'")
    expect(sheet.get_by_test_id("asset-id")).to_have_text("as_pop")
    sheet.get_by_label("Name").fill("boop")
    sheet.get_by_role("button", name="Save asset").click()
    expect(page.get_by_role("status").filter(has_text="Renamed to 'boop'.")).to_be_visible()
    expect(page.get_by_role("dialog")).to_have_count(0)
    assert data.database.get_stage_asset_by_name("pop") is None
    boop: Final = data.database.get_stage_asset_by_name("boop")
    assert boop is not None and boop.id == "as_pop"

    # Deleting: the confirmation says what uses it.
    page.get_by_role("button", name="Edit the asset logo").click()
    page.get_by_role("dialog", name="logo").get_by_role("button", name="Delete").click()
    confirm = page.get_by_role("dialog", name="Delete “logo”?")
    expect(confirm).to_contain_text("The file is deleted for good.")
    confirm.get_by_role("button", name="Delete").click()
    expect(page.get_by_role("status").filter(has_text="'logo' deleted.")).to_be_visible()
    expect(page.get_by_test_id("asset")).to_have_count(5)
    assert data.database.get_stage_asset_by_name("logo") is None
    assert not (constants.STAGE_ASSETS_DIRECTORY / logo.filename).exists()


def test_the_delete_button_removes_the_asset_from_the_alerts(page: Page, e2e_state: E2EAppState) -> None:
    """#703: the 🗑 button of an asset asks first, listing the alerts (and variants) that use it; confirming takes it
    out of them, also out of the published version and its script."""
    alert: Final = FollowAlert(e2e_state.database)
    service: Final = AlertService(e2e_state.database, publisher=AlertPublisher(cast(AppState, e2e_state)))
    service.execute(
        BROADCASTER, OperationRequest(op="publish", alert=alert.id, base_revision=alert.revision(), args={})
    )
    row = e2e_state.database.get_stage_alert(alert.id)
    assert row is not None and row.script_name is not None

    page.goto("/admin/assets")
    page.get_by_role("button", name="Delete the asset chime").click()
    confirm: Final = page.get_by_role("dialog", name="Delete “chime” and remove it from these alerts?")
    expect(confirm.get_by_test_id("asset-delete-alert")).to_have_count(1)
    expect(confirm.get_by_test_id("asset-delete-alert")).to_contain_text("Follows")
    expect(confirm.get_by_test_id("asset-delete-alert")).to_contain_text("Otherwise:")
    expect(confirm).to_contain_text("The file is deleted for good.")
    assert_accessible(page)

    # Cancel keeps it.
    confirm.get_by_role("button", name="Cancel").click()
    expect(confirm).to_be_hidden()
    assert e2e_state.database.get_stage_asset("as_chime") is not None

    page.get_by_role("button", name="Delete the asset chime").click()
    confirm.get_by_role("button", name="Delete and remove").click()
    expect(page.get_by_role("status").filter(has_text="'chime' deleted and removed from 1 alert.")).to_be_visible()
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(page.get_by_test_id("asset").filter(has_text="chime")).to_have_count(0)
    assert e2e_state.database.get_stage_asset("as_chime") is None
    row = e2e_state.database.get_stage_alert(alert.id)
    assert row is not None and row.published_json is not None and row.script_name is not None
    assert row.published_revision == row.draft_revision
    assert load_document(row.published_json).otherwise.audio == []
    assert alert.document().otherwise.audio == []
    script: Final = e2e_state.database.get_script(row.script_name)
    assert script is not None and "as_chime" not in script.source_code


def test_replacing_an_asset_needs_a_confirmation(page: Page, data: E2EData) -> None:
    page.goto("/admin/assets")
    _upload(page, "chime", "chime.png", _png(), "image/png")
    question: Final = page.get_by_test_id("asset-replace-question")
    expect(question).to_contain_text("'chime' already exists")
    expect(question).to_contain_text("deletes the old file for good")
    chime = data.database.get_stage_asset_by_name("chime")
    assert chime is not None and chime.kind == "sound"
    assert_accessible(page)

    # The chosen file is still in the form: confirming sends it again.
    question.get_by_role("button", name="Replace 'chime'").click()
    expect(page.get_by_role("status").filter(has_text="'chime' replaced.")).to_be_visible()
    expect(question).to_have_count(0)
    chime = data.database.get_stage_asset_by_name("chime")
    assert chime is not None and chime.kind == "image"
    assert not (constants.STAGE_ASSETS_DIRECTORY / "chime.wav").exists()
    expect(page.get_by_test_id("asset")).to_have_count(3)


_DROP_SCRIPT: Final = """([type, files]) => {
    const transfer = new DataTransfer();
    for (const [name, mime, bytes] of files) {
        transfer.items.add(new File([new Uint8Array(bytes)], name, { type: mime }));
    }
    const target = document.querySelector('[data-testid="asset-limits"]');
    target.dispatchEvent(new DragEvent(type, { dataTransfer: transfer, bubbles: true, cancelable: true }));
}"""


def _drag(page: Page, event_type: str, *files: tuple[str, str, bytes]) -> None:
    """Sends a drag event with these files (name, MIME type, contents) to the page, as the browser does."""
    page.evaluate(_DROP_SCRIPT, [event_type, [[name, mime, list(contents)] for name, mime, contents in files]])


def test_a_file_dropped_on_the_page_fills_the_upload_form(page: Page, data: E2EData) -> None:
    """#694: a file dropped anywhere on the page goes into the upload form, named from its file name; the page is
    highlighted while a file is dragged over it. Of several files, only the first is used, with a note."""
    page.goto("/admin/assets")
    zone: Final = page.get_by_test_id("asset-drop-zone")
    form: Final = page.get_by_test_id("asset-upload-form")
    logo: Final = ("Big Logo!.png", "image/png", _png())

    _drag(page, "dragover", logo)
    expect(zone).to_have_class(re.compile(r"\bis-file-over\b"))
    page.evaluate("document.dispatchEvent(new DragEvent('dragleave', { bubbles: true }))")
    expect(zone).not_to_have_class(re.compile(r"\bis-file-over\b"))

    _drag(page, "dragover", logo)
    _drag(page, "drop", logo, ("other.png", "image/png", _png(3, 3)))
    expect(zone).not_to_have_class(re.compile(r"\bis-file-over\b"))
    expect(form.get_by_label("Name")).to_have_value("big_logo")
    expect(form.get_by_label("Name")).to_be_focused()
    expect(form.get_by_test_id("asset-drop-note")).to_contain_text("the other file was ignored")
    assert form.locator("input[type=file]").evaluate("(input) => input.files[0].name") == "Big Logo!.png"
    assert_accessible(page)

    # A name that was typed stays.
    form.get_by_label("Name").fill("logo")
    _drag(page, "drop", ("again.png", "image/png", _png(4, 4)))
    expect(form.get_by_label("Name")).to_have_value("logo")
    expect(form.get_by_test_id("asset-drop-note")).to_be_hidden()
    form.get_by_role("button", name="Upload", exact=True).click()
    expect(page.get_by_role("status").filter(has_text="'logo' uploaded.")).to_be_visible()
    logo_row: Final = data.database.get_stage_asset_by_name("logo")
    assert logo_row is not None
    assert (constants.STAGE_ASSETS_DIRECTORY / logo_row.filename).read_bytes() == _png(4, 4)


def test_the_same_file_is_offered_instead_of_stored_again(page: Page, data: E2EData) -> None:
    """#700: uploading a file that's already an asset stores nothing; "Use it" opens the existing asset, "Cancel"
    empties the form."""
    page.goto("/admin/assets")
    sparkle: Final = (REPOSITORY_ROOT / "static" / "stage" / "sparkle.gif").read_bytes()
    _upload(page, "twinkle", "twinkle.gif", sparkle, "image/gif")
    question: Final = page.get_by_test_id("asset-duplicate-question")
    expect(question).to_contain_text("This file already exists as “sparkle”.")
    assert_accessible(page)
    assert data.database.get_stage_asset_by_name("twinkle") is None
    expect(page.get_by_test_id("asset")).to_have_count(3)

    question.get_by_role("button", name="Cancel").click()
    expect(question).to_have_count(0)
    expect(page.get_by_test_id("asset-upload-form").get_by_label("Name")).to_have_value("")

    _upload(page, "twinkle", "twinkle.gif", sparkle, "image/gif")
    question.get_by_role("button", name="Use it").click()
    expect(page.get_by_role("dialog", name="sparkle")).to_be_visible()
    expect(page.get_by_test_id("asset-upload-form").get_by_label("Name")).to_have_value("")
    assert data.database.get_stage_asset_by_name("twinkle") is None


def test_an_animated_webp_is_an_animated_image(page: Page, data: E2EData) -> None:
    """#702: an uploaded animated WebP is an animated image (like a GIF), with the length of its frames."""
    page.goto("/admin/assets")
    _upload(page, "knight", "knight.webp", _ANIMATED_WEBP.read_bytes(), "image/webp")
    expect(page.get_by_role("status").filter(has_text="'knight' uploaded.")).to_be_visible()
    card: Final = page.get_by_test_id("asset").filter(has_text="knight")
    expect(card).to_contain_text("Animated image · WEBP")
    expect(card.get_by_test_id("asset-length")).to_have_text("0.3 s")
    knight: Final = data.database.get_stage_asset_by_name("knight")
    assert knight is not None and (knight.kind, knight.length_ms) == ("gif", 300)


def test_an_alert_without_its_gif_still_shows(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    """The overlay skips a missing asset; the rest of the alert shows (#348)."""
    data.database.remove_stage_asset("as_sparkle")
    overlay: Final = OverlayPage(page.context.new_page())
    before: Final = set(e2e_state.overlay_event_queues)
    overlay.goto(e2e_state)
    _wait_until(lambda: bool(set(e2e_state.overlay_event_queues) - before), "The overlay didn't connect")
    overlay.wait_for_function("(() => { const s = window.overlayStage.status(); return s.renderer || s.error; })()")

    page.goto("/admin/stage")
    page.get_by_test_id("test-template").select_option("alert")
    page.get_by_label("Text", exact=True).fill("Thanks!")
    page.get_by_role("button", name="Show on the overlay").click()
    expect(page.get_by_text("The asset 'as_sparkle' doesn't exist: the overlay skips it.")).to_be_visible()
    overlay.wait_for_function(
        "(() => { const e = window.overlayStage.elements(); return e.length === 1 && e[0].ready; })()",
        polling=100,
        timeout=5000,
    )
