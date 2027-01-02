"""Tests for the lengths of assets (#683): sounds, GIF loops and videos are measured on upload and stored with the
asset; assets from before are measured once at startup; the Assets page shows the length."""

import io
import json
import shutil
import struct
import subprocess  # noqa: S404 (makes a test video with ffmpeg)
import wave
from datetime import UTC
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Final
from typing import Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k import constants
from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.routes import admin
from chatbot2k.routes import commands
from chatbot2k.routes import moderation
from chatbot2k.routes import viewer
from chatbot2k.stage.asset_lengths import ffprobe_length_ms
from chatbot2k.stage.asset_lengths import format_length
from chatbot2k.stage.asset_lengths import gif_frame_delays_ms
from chatbot2k.stage.asset_lengths import gif_length_ms
from chatbot2k.stage.asset_lengths import measure_asset_length_ms
from chatbot2k.stage.asset_lengths import measure_unmeasured_assets
from chatbot2k.stage.assets import AssetKind
from chatbot2k.stage.assets import DatabaseAssets
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from test.html_helpers import find_all_by_test_id
from test.web_access_fakes import grant_all_to_broadcaster

_BROADCASTER: Final = UserInfo(id="1", login="streamer", display_name="Streamer")


def _wav(milliseconds: int, rate: int = 8000) -> bytes:
    buffer: Final = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(b"\0\0" * (rate * milliseconds // 1000))
    return buffer.getvalue()


def _gif(delays_hundredths: list[int]) -> bytes:
    """A 1x1 GIF with one frame per delay."""
    header: Final = b"GIF89a" + struct.pack("<HH", 1, 1) + bytes([0x80, 0, 0]) + b"\0\0\0\xff\xff\xff"
    frames: Final = b"".join(
        b"\x21\xf9\x04\x00"
        + struct.pack("<H", delay)
        + b"\x00\x00"
        + b"\x2c"
        + struct.pack("<HHHH", 0, 0, 1, 1)
        + b"\x00"
        + b"\x02\x02\x44\x01\x00"
        for delay in delays_hundredths
    )
    return header + frames + b"\x3b"


# --- Measuring ------------------------------------------------------------------------------------------------------


def test_gif_frame_delays_use_the_browsers_minimum() -> None:
    assert gif_frame_delays_ms(_gif([5, 0, 1, 20])) == [50, 100, 100, 200]
    assert gif_length_ms(_gif([5, 0, 1, 20])) == 450


def test_a_still_or_broken_gif_has_no_length() -> None:
    assert gif_length_ms(_gif([10])) is None
    assert gif_length_ms(b"not a gif") is None
    # Truncated: the frames read so far count.
    assert gif_frame_delays_ms(_gif([10, 10, 10])[:-12]) == [100, 100]


def test_the_sound_length_comes_from_the_file(tmp_path: Path) -> None:
    path: Final = tmp_path / "beep.wav"
    path.write_bytes(_wav(1500))
    assert measure_asset_length_ms(path, AssetKind.SOUND) == 1500


def test_images_and_fonts_have_no_length(tmp_path: Path) -> None:
    path: Final = tmp_path / "x.png"
    path.write_bytes(b"\x89PNG")
    assert measure_asset_length_ms(path, AssetKind.IMAGE) is None
    assert measure_asset_length_ms(path, AssetKind.FONT) is None


def test_the_video_length_comes_from_ffprobe(tmp_path: Path) -> None:
    calls: Final[list[list[str]]] = []

    def run(arguments: list[str]) -> Optional[str]:
        calls.append(arguments)
        return json.dumps({"format": {"duration": "3.250000"}, "streams": [{"duration": "3.2"}]})

    assert measure_asset_length_ms(tmp_path / "clip.webm", AssetKind.VIDEO, run) == 3250
    assert calls[0][-1] == str(tmp_path / "clip.webm")


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        # WebM files written by browsers often have no duration in the container: the longest stream counts.
        (json.dumps({"format": {}, "streams": [{"duration": "1.5"}, {"duration": "2.0"}]}), 2000),
        (json.dumps({"format": {"duration": "N/A"}, "streams": []}), None),
        ("not json", None),
        (None, None),
    ],
)
def test_ffprobe_output_without_a_duration(output: Optional[str], expected: Optional[int]) -> None:
    assert ffprobe_length_ms(Path("clip.webm"), lambda _: output) == expected


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_a_real_video_is_measured(tmp_path: Path) -> None:
    path: Final = tmp_path / "clip.webm"
    ffmpeg: Final = shutil.which("ffmpeg")
    assert ffmpeg is not None
    subprocess.run(  # noqa: S603 (fixed arguments)
        [ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=16x16:d=1.2", "-c:v", "libvpx", str(path)],
        check=True,
    )
    length: Final = measure_asset_length_ms(path, AssetKind.VIDEO)
    assert length is not None and abs(length - 1200) <= 50


def test_lengths_are_formatted() -> None:
    assert format_length(None) == ""
    assert format_length(2100) == "2.1 s"
    assert format_length(65_000) == "1:05.0"


# --- Stored with the asset ------------------------------------------------------------------------------------------


@pytest.fixture
def database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Database:
    monkeypatch.setattr(constants, "STAGE_ASSETS_DIRECTORY", tmp_path / "stage-assets")
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    return database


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


def test_an_upload_is_measured_and_the_page_shows_the_length(client: TestClient, database: Database) -> None:
    response: Final = client.post(
        "/admin/assets/upload",
        data={"name": "beep"},
        files={"file": ("beep.wav", _wav(2100), "application/octet-stream")},
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    row: Final = database.get_stage_asset_by_name("beep")
    assert row is not None and (row.length_ms, row.length_measured) == (2100, True)
    found: Final = DatabaseAssets(database).find(row.id)
    assert found is not None and found.length_ms == 2100
    html: Final = client.get("/admin/assets").text
    assert len(find_all_by_test_id(html, "asset-length")) == 1
    assert 'data-testid="asset-length">2.1 s<' in html


def test_assets_from_before_are_measured_once(database: Database, tmp_path: Path) -> None:
    directory: Final = tmp_path / "files"
    directory.mkdir()
    (directory / "a.gif").write_bytes(_gif([10, 10, 10]))
    (directory / "b.png").write_bytes(b"\x89PNG")
    for name, kind, filename in [("anim", "gif", "a.gif"), ("logo", "image", "b.png")]:
        database.put_stage_asset(name=name, kind=kind, filename=filename, size_bytes=1, uploaded_at=datetime.now(UTC))
    # As if uploaded before lengths were measured.
    for row in database.get_stage_assets():
        database.set_stage_asset_length(asset_id=row.id, filename=row.filename, length_ms=None)
    with database._session() as session:  # type: ignore[reportPrivateUsage]
        for row in database.get_stage_assets():
            row.length_measured = False
            session.add(row)
        session.commit()

    assert measure_unmeasured_assets(database, directory) == 2
    anim: Final = database.get_stage_asset_by_name("anim")
    logo: Final = database.get_stage_asset_by_name("logo")
    assert anim is not None and (anim.length_ms, anim.length_measured) == (300, True)
    assert logo is not None and (logo.length_ms, logo.length_measured) == (None, True)
    assert measure_unmeasured_assets(database, directory) == 0


def test_a_replaced_asset_keeps_its_new_length(database: Database) -> None:
    database.put_stage_asset(
        name="beep", kind="sound", filename="new.wav", size_bytes=1, uploaded_at=datetime.now(UTC), length_ms=900
    )
    beep: Final = database.get_stage_asset_by_name("beep")
    assert beep is not None
    database.set_stage_asset_length(asset_id=beep.id, filename="old.wav", length_ms=100)
    row: Final = database.get_stage_asset_by_name("beep")
    assert row is not None and row.length_ms == 900
