"""Tests for the Stage's assets (#348): names and file formats, the resolver, the Assets page (upload, replace with a
confirmation, the same file offered instead of stored twice (#700), rename with a warning about scripts that use the
name, delete) and the migration that seeds the assets that came with the bot. Missing assets in runs: see
test_stage_elements and test_event_scripts."""

import hashlib
import re
import sqlite3
from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from html import unescape
from pathlib import Path
from types import SimpleNamespace
from typing import Final

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k import constants
from chatbot2k.admin_navigation import ADMIN_NAV_GROUPS
from chatbot2k.alerts.service import AlertService
from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE
from chatbot2k.database.engine import Database
from chatbot2k.database.tables import Script
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.routes import admin
from chatbot2k.routes import commands
from chatbot2k.routes import moderation
from chatbot2k.routes import viewer
from chatbot2k.stage.asset_hashes import hash_unhashed_assets
from chatbot2k.stage.assets import MAX_ASSET_SIZE_BYTES
from chatbot2k.stage.assets import Asset
from chatbot2k.stage.assets import AssetKind
from chatbot2k.stage.assets import DatabaseAssets
from chatbot2k.stage.assets import DetectedFile
from chatbot2k.stage.assets import asset_name_error
from chatbot2k.stage.assets import detect_asset_file
from chatbot2k.stage.assets import seed_bundled_assets
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from test.html_helpers import find_all_by_test_id
from test.html_helpers import find_by_test_id
from test.test_alerts_service import counting_ids
from test.test_alerts_service import create
from test.test_alerts_service import edit
from test.test_alerts_service import otherwise
from test.web_access_fakes import grant_all_to_broadcaster

_BROADCASTER: Final = UserInfo(id="1", login="streamer", display_name="Streamer")
_HTMX: Final = {"HX-Request": "true"}
_STATIC: Final = Path(__file__).resolve().parents[2] / "static"
_PNG: Final = b"\x89PNG\r\n\x1a\n" + b"\0" * 64
_WEBM: Final = b"\x1a\x45\xdf\xa3\x42\x82\x84webm" + b"\0" * 64
_TTF: Final = b"\x00\x01\x00\x00\x00" + b"\0" * 64
_WOFF2: Final = b"wOF2\x00\x01\x00\x00" + b"\0" * 64
_WAV: Final = (_STATIC / "stage" / "chime.wav").read_bytes()
_GIF: Final = (_STATIC / "stage" / "sparkle.gif").read_bytes()
# Another file than the bundled sparkle (bytes after a GIF's end don't change it).
_OTHER_GIF: Final = _GIF + b"other"


# --- Names, formats, the resolver -------------------------------------------------------------------------------------


def test_the_kind_comes_from_the_contents() -> None:
    assert detect_asset_file(_PNG) == DetectedFile(AssetKind.IMAGE, "png")
    assert detect_asset_file(_GIF) == DetectedFile(AssetKind.GIF, "gif")
    assert detect_asset_file(_WEBM) == DetectedFile(AssetKind.VIDEO, "webm")
    assert detect_asset_file(_WAV) == DetectedFile(AssetKind.SOUND, "wav")
    assert detect_asset_file(_TTF) == DetectedFile(AssetKind.FONT, "ttf")
    assert detect_asset_file(_WOFF2) == DetectedFile(AssetKind.FONT, "woff2")
    assert detect_asset_file(b"%PDF-1.4" + b"\0" * 64) is None
    assert detect_asset_file(b"wOFF\x00\x01\x00\x00" + b"\0" * 64) is None


def test_the_size_limits_per_kind() -> None:
    megabyte: Final = 1024 * 1024
    assert MAX_ASSET_SIZE_BYTES == {
        AssetKind.IMAGE: 10 * megabyte,
        AssetKind.GIF: 10 * megabyte,
        AssetKind.SOUND: 25 * megabyte,
        AssetKind.VIDEO: 100 * megabyte,
        AssetKind.FONT: 5 * megabyte,
    }


@pytest.mark.parametrize(
    ("name", "error"),
    [
        ("fanfare", None),
        ("big-boom_2", None),
        ("", "Enter a name."),
        ("Fanfare", "lowercase"),
        ("-boom", "starting with"),
        ("a" * 41, "up to 40"),
        ("sans", "built-in font"),
    ],
)
def test_asset_names(name: str, error: str | None) -> None:
    result: Final = asset_name_error(name)
    if error is None:
        assert result is None
    else:
        assert result is not None and error in result


@pytest.fixture
def assets_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory: Final = tmp_path / "stage-assets"
    monkeypatch.setattr(constants, "STAGE_ASSETS_DIRECTORY", directory)
    return directory


@pytest.fixture
def database(tmp_path: Path, assets_directory: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    seed_bundled_assets(database, assets_directory)
    yield database


def test_the_resolver_finds_the_uploaded_assets(database: Database) -> None:
    assets: Final = DatabaseAssets(database)
    assert [asset.name for asset in assets.all()] == ["chime", "pop", "sparkle"]
    assert [asset.name for asset in assets.sounds()] == ["chime", "pop"]
    assert (
        assets.find_by_name(" Chime ")
        == assets.find("as_chime")
        == Asset(
            id="as_chime",
            name="chime",
            kind=AssetKind.SOUND,
            url="/static/soundboard/stage-assets/chime.wav",
            description="A bright two-note chime",
            length_ms=1300,
        )
    )
    assert assets.find("nope") is None
    assert assets.find("chime") is None  # By ID only (#704).


# --- The Assets page --------------------------------------------------------------------------------------------------


@pytest.fixture
def client(database: Database) -> TestClient:
    app = FastAPI()
    app.include_router(commands.router)
    app.include_router(admin.router)
    app.include_router(moderation.router)
    app.include_router(viewer.router)
    app.dependency_overrides[get_app_state] = lambda: SimpleNamespace(database=database)
    app.dependency_overrides[get_broadcaster_user] = lambda: _BROADCASTER
    grant_all_to_broadcaster(app)
    app.dependency_overrides[get_common_context] = lambda: CommonContext(
        bot_name="TestBot",
        author_name="Tester",
        copyright_year=2026,
        current_user=_BROADCASTER,
        profile_image_url=None,
        is_broadcaster=True,
        pending_clips_count=0,
        unread_notifications_count=0,
        total_notifications_count=0,
    )
    return TestClient(app, follow_redirects=False)


def _upload(client: TestClient, name: str, contents: bytes, filename: str = "file.bin", **data: str) -> str:
    response: Final = client.post(
        "/admin/assets/upload",
        data={"name": name, **data},
        files={"file": (filename, contents, "application/octet-stream")},
        headers=_HTMX,
    )
    return f"{response.status_code} {unescape(response.text)}"


def test_the_menu_has_an_assets_entry() -> None:
    entries: Final = [entry for group in ADMIN_NAV_GROUPS for entry in group.entries if entry.page == "assets"]
    assert [(entry.label, entry.route_name) for entry in entries] == [("Assets", "admin_assets")]


def test_the_page_lists_the_assets_with_previews(client: TestClient) -> None:
    html: Final = client.get("/admin/assets").text
    cards: Final = find_all_by_test_id(html, "asset")
    assert [card["data-search"] for card in cards] == [
        "chime sound a bright two-note chime",
        "pop sound a short pop",
        "sparkle gif a small animated sparkle",
    ]
    assert 'src="/static/soundboard/stage-assets/sparkle.gif"' in html
    limits: Final = re.sub(r"<[^>]+>", "", html)
    assert "Video: WEBM, up to 100 MB" in limits
    assert "Font: TTF, OTF, WOFF2, up to 5 MB" in limits


def test_uploading_an_asset(client: TestClient, database: Database, assets_directory: Path) -> None:
    result: Final = _upload(client, " Logo ", _PNG, "logo.png")
    assert result.startswith("200 ")
    assert "hx-swap-oob" in result
    row: Final = database.get_stage_asset_by_name("logo")
    assert row is not None
    assert (row.kind, row.size_bytes) == ("image", len(_PNG))
    assert row.filename.endswith(".png")
    assert (assets_directory / row.filename).read_bytes() == _PNG


@pytest.mark.parametrize(
    ("name", "contents", "message"),
    [
        ("", _PNG, "Enter a name."),
        ("doc", b"%PDF-1.4" + b"\0" * 64, "This file format isn't supported."),
        ("big", _TTF + b"\0" * MAX_ASSET_SIZE_BYTES[AssetKind.FONT], "Font files can be at most 5 MB"),
    ],
)
def test_uploads_that_are_rejected(
    client: TestClient, database: Database, name: str, contents: bytes, message: str
) -> None:
    result: Final = _upload(client, name, contents)
    assert result.startswith("422 ")
    assert message in result
    assert len(database.get_stage_assets()) == 3


def test_replacing_an_asset_needs_a_confirmation(
    client: TestClient, database: Database, assets_directory: Path
) -> None:
    asked: Final = _upload(client, "chime", _OTHER_GIF)
    assert asked.startswith("422 ")
    assert "'chime' already exists" in asked
    assert 'name="replace" value="chime"' in asked
    assert database.get_stage_asset_by_name("chime").kind == "sound"  # type: ignore[union-attr]

    # A confirmation for another name doesn't count.
    assert _upload(client, "chime", _OTHER_GIF, replace="pop").startswith("422 ")

    assert _upload(client, "chime", _OTHER_GIF, replace="chime").startswith("200 ")
    row: Final = database.get_stage_asset_by_name("chime")
    assert row is not None
    assert row.kind == "gif"
    # The description stays; the old file is gone; the hash is the new file's.
    assert row.description == "A bright two-note chime"
    assert not (assets_directory / "chime.wav").exists()
    assert (assets_directory / row.filename).read_bytes() == _OTHER_GIF
    assert row.sha256 == hashlib.sha256(_OTHER_GIF).hexdigest()


def test_uploads_are_hashed(client: TestClient, database: Database) -> None:
    """#700: every asset knows its file's SHA-256, the bundled ones included."""
    assert _upload(client, "logo", _PNG, "logo.png").startswith("200 ")
    logo: Final = database.get_stage_asset_by_name("logo")
    assert logo is not None and logo.sha256 == hashlib.sha256(_PNG).hexdigest()
    sparkle: Final = database.get_stage_asset_by_name("sparkle")
    assert sparkle is not None and sparkle.sha256 == hashlib.sha256(_GIF).hexdigest()


@pytest.mark.parametrize("name", ["party", "sparkle"])
def test_the_same_file_is_offered_instead_of_stored_again(
    client: TestClient, database: Database, assets_directory: Path, name: str
) -> None:
    """#700: uploading a file that's already an asset (under another name or its own) stores nothing and offers the
    existing asset, before asking whether to replace an asset with the same name."""
    files_before: Final = sorted(path.name for path in assets_directory.iterdir())
    result: Final = _upload(client, name, _GIF, replace=name)
    assert result.startswith("422 ")
    find_by_test_id(result, "asset-duplicate-question")
    assert "This file already exists as “sparkle”." in result
    assert "asset-replace-question" not in result
    # On the Assets page, "Use it" opens the existing asset.
    assert 'hx-get="/admin/assets/as_sparkle/edit"' in result
    assert "use_existing" not in result
    assert [row.name for row in database.get_stage_assets()] == ["chime", "pop", "sparkle"]
    assert sorted(path.name for path in assets_directory.iterdir()) == files_before

    response: Final = client.post(
        "/admin/assets/upload", data={"name": name}, files={"file": ("a.gif", _GIF, "application/octet-stream")}
    )
    assert response.status_code == 409
    assert "This file already exists as 'sparkle'." in response.text


def test_assets_from_before_are_hashed_once(database: Database, assets_directory: Path) -> None:
    """#700: assets uploaded before hashes were stored get theirs at startup; one without its file stays without."""
    (assets_directory / "old.png").write_bytes(_PNG)
    database.put_stage_asset(name="old", kind="image", filename="old.png", size_bytes=1, uploaded_at=datetime.now(UTC))
    database.put_stage_asset(
        name="lost", kind="image", filename="lost.png", size_bytes=1, uploaded_at=datetime.now(UTC)
    )
    assert [row.name for row in database.get_unhashed_stage_assets()] == ["lost", "old"]

    assert hash_unhashed_assets(database, assets_directory) == 1
    old: Final = database.get_stage_asset_by_name("old")
    assert old is not None and old.sha256 == hashlib.sha256(_PNG).hexdigest()
    assert database.find_stage_asset_by_sha256(hashlib.sha256(_PNG).hexdigest()) == old
    assert [row.name for row in database.get_unhashed_stage_assets()] == ["lost"]
    assert hash_unhashed_assets(database, assets_directory) == 0

    # A hash for a file the asset no longer has (replaced meanwhile) isn't stored.
    database.set_stage_asset_sha256(asset_id=old.id, filename="other.png", sha256="0" * 64)
    assert database.get_stage_asset_by_name("old") == old


def _add_script(database: Database, name: str, source_code: str) -> None:
    with database._session() as session:  # type: ignore[reportPrivateUsage]
        session.add(Script(name=name, source_code=source_code))
        session.commit()


def test_the_editor_shows_what_uses_an_asset(client: TestClient, database: Database) -> None:
    _add_script(database, "follow-alert", 'sound.play("as_chime" /* chime */);')
    _add_script(database, "by-name", 'let _ = parse<Asset>("chime");')
    _add_script(database, "other", 'chat.send("chimes");')
    html: Final = unescape(client.get("/admin/assets/as_chime/edit", headers=_HTMX).text)
    assert "Used by the script 'by-name', the script 'follow-alert'." in html
    assert "the script 'other'" not in html
    assert 'data-testid="asset-id">as_chime</code>' in html
    sparkle: Final = unescape(client.get("/admin/assets/as_sparkle/edit", headers=_HTMX).text)
    assert "Used by the template 'alert'." in sparkle


def test_renaming_an_asset_needs_no_confirmation(client: TestClient, database: Database) -> None:
    """Everything refers to the asset by its ID (#704), so renaming breaks nothing."""
    _add_script(database, "follow-alert", 'sound.play("as_chime");')
    done: Final = client.post(
        "/admin/assets/as_chime/update", data={"name": "ding", "description": "Ding"}, headers=_HTMX
    )
    assert done.status_code == 200
    assert database.get_stage_asset_by_name("chime") is None
    renamed: Final = database.get_stage_asset("as_chime")
    assert renamed is not None
    assert (renamed.name, renamed.kind, renamed.filename, renamed.description) == ("ding", "sound", "chime.wav", "Ding")


def test_renaming_an_unused_asset_and_name_errors(client: TestClient, database: Database) -> None:
    taken: Final = client.post("/admin/assets/as_pop/update", data={"name": "chime"}, headers=_HTMX)
    assert taken.status_code == 422
    assert "'chime' already exists" in unescape(taken.text)
    assert client.post("/admin/assets/as_pop/update", data={"name": "boop"}, headers=_HTMX).status_code == 200
    assert database.get_stage_asset_by_name("boop") is not None
    assert client.post("/admin/assets/pop/update", data={"name": "x"}, headers=_HTMX).status_code == 404


def test_deleting_an_asset(client: TestClient, database: Database, assets_directory: Path) -> None:
    html: Final = unescape(client.get("/admin/assets/as_sparkle/edit", headers=_HTMX).text)
    assert "Used by the template 'alert': the overlay skips it from now on" in html
    assert client.post("/admin/assets/as_sparkle/delete", headers=_HTMX).status_code == 200
    assert database.get_stage_asset_by_name("sparkle") is None
    assert not (assets_directory / "sparkle.gif").exists()
    assert client.post("/admin/assets/as_sparkle/delete", headers=_HTMX).status_code == 404


def test_every_asset_has_a_delete_button_with_the_same_confirmation(client: TestClient) -> None:
    """#703: the list's 🗑 button loads the confirmation the sheet has."""
    page: Final = client.get("/admin/assets").text
    buttons: Final = find_all_by_test_id(page, "asset-delete")
    assert len(buttons) == 3
    assert 'hx-get="/admin/assets/as_sparkle/delete-confirmation"' in page
    assert 'id="asset-delete-confirmation"' in page
    confirmation: Final = unescape(client.get("/admin/assets/as_sparkle/delete-confirmation", headers=_HTMX).text)
    assert "Delete “sparkle”?" in confirmation
    assert "Used by the template 'alert': the overlay skips it from now on" in confirmation
    assert 'hx-post="/admin/assets/as_sparkle/delete"' in confirmation
    sheet: Final = unescape(client.get("/admin/assets/as_sparkle/edit", headers=_HTMX).text)
    assert "Delete “sparkle”?" in sheet
    assert client.get("/admin/assets/as_nope/delete-confirmation", headers=_HTMX).status_code == 404


def test_deleting_an_asset_that_alerts_use(client: TestClient, database: Database) -> None:
    """#703: the confirmation lists the alerts with their variants and items; confirming takes it out of them."""
    context: Final = counting_ids()
    service: Final = AlertService(database, context=lambda: context)
    alert: Final = create(service, "Cheers")
    fallback: Final = otherwise(service, alert)
    edit(service, alert, "add_sound", variant=fallback, asset="as_chime", name="Ding")
    edit(service, alert, "add_element", variant=fallback, kind="text", props={"text": "{user} cheered"})
    _add_script(database, "by-id", 'sound.play("as_chime");')

    confirmation: Final = unescape(client.get("/admin/assets/as_chime/delete-confirmation", headers=_HTMX).text)
    assert "Delete “chime” and remove it from these alerts?" in confirmation
    assert len(find_all_by_test_id(confirmation, "asset-delete-alert")) == 1
    assert "Cheers Otherwise: Ding (sound)" in " ".join(re.sub(r"<[^>]+>", " ", confirmation).split())
    assert "Used by the script 'by-id': the overlay skips it from now on" in confirmation
    assert "Delete and remove" in confirmation
    sheet: Final = unescape(client.get("/admin/assets/as_chime/edit", headers=_HTMX).text)
    assert "Used by the alert 'Cheers', the script 'by-id'." in sheet

    deleted: Final = client.post("/admin/assets/as_chime/delete", headers=_HTMX)
    assert deleted.status_code == 200
    assert "'chime' deleted and removed from 1 alert." in unescape(deleted.headers["HX-Trigger"])
    assert database.get_stage_asset("as_chime") is None
    draft, _ = service.draft(alert)
    assert draft.otherwise.audio == []
    assert len(draft.otherwise.scene.elements) == 1


# --- The migration ----------------------------------------------------------------------------------------------------

_BEFORE: Final = "f4c1d8a7b302"
_REVISION: Final = "f2a6c8e1d4b9"
_MIGRATIONS: Final = Path(__file__).resolve().parents[2] / "migrations"


@pytest.fixture
def migration_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    monkeypatch.setenv(DATABASE_FILE_ENV_VARIABLE, str(tmp_path / "migrated.sqlite"))
    config: Final = Config()
    config.set_main_option("script_location", str(_MIGRATIONS))
    return config


def test_the_migration_seeds_the_bundled_assets(
    migration_config: Config, tmp_path: Path, assets_directory: Path
) -> None:
    command.upgrade(migration_config, _BEFORE)
    command.upgrade(migration_config, _REVISION)
    connection: Final = sqlite3.connect(tmp_path / "migrated.sqlite")
    try:
        rows: Final = connection.execute(
            "SELECT name, kind, filename, size_bytes, description FROM stageasset ORDER BY name"
        ).fetchall()
        assert rows == [
            ("chime", "sound", "chime.wav", len(_WAV), "A bright two-note chime"),
            ("pop", "sound", "pop.wav", (_STATIC / "stage" / "pop.wav").stat().st_size, "A short pop"),
            ("sparkle", "gif", "sparkle.gif", len(_GIF), "A small animated sparkle"),
        ]
        assert (assets_directory / "chime.wav").read_bytes() == _WAV
        assert "warnings" in {row[1] for row in connection.execute("PRAGMA table_info(twitcheventscriptrun)")}
    finally:
        connection.close()

    command.downgrade(migration_config, _BEFORE)
    check: Final = sqlite3.connect(tmp_path / "migrated.sqlite")
    try:
        tables: Final = {row[0] for row in check.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "stageasset" not in tables
    finally:
        check.close()
