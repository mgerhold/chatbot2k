"""Tests for animated WebPs (#702): detected on upload as animated images (like GIFs), their length from the frame
durations, the WebPs uploaded before rechecked once at startup, and image elements that still show one."""

import shutil
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import Final

import pytest
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.stage.asset_lengths import measure_asset_length_ms
from chatbot2k.stage.asset_lengths import reclassify_animated_webps
from chatbot2k.stage.assets import KIND_LABELS
from chatbot2k.stage.assets import Asset
from chatbot2k.stage.assets import AssetKind
from chatbot2k.stage.assets import DetectedFile
from chatbot2k.stage.assets import StaticAssets
from chatbot2k.stage.assets import accepted_formats
from chatbot2k.stage.assets import asset_fits
from chatbot2k.stage.assets import detect_asset_file
from chatbot2k.stage.templates import GifNode
from chatbot2k.stage.templates import GroupNode
from chatbot2k.stage.templates import ImageNode
from chatbot2k.stage.templates import StageTemplate
from chatbot2k.stage.templates import fill_template
from chatbot2k.stage.webp import webp_frame_durations_ms
from chatbot2k.stage.webp import webp_length_ms

# A real animated WebP (32x32, red, green and blue for 100 ms each), also used by the e2e tests.
_ANIMATED_FILE: Final = Path(__file__).resolve().parents[1] / "e2e" / "assets" / "animated.webp"
# A still, lossless 1x1 WebP's image data.
_VP8L: Final = b"\x2f\x00\x00\x00\x00\x07\x10\x11\x11\x88\x88\xfe\x07\x00"


def _chunk(code: bytes, payload: bytes) -> bytes:
    return code + len(payload).to_bytes(4, "little") + payload + (b"\0" if len(payload) % 2 else b"")


def _riff(*chunks: bytes) -> bytes:
    body: Final = b"WEBP" + b"".join(chunks)
    return b"RIFF" + len(body).to_bytes(4, "little") + body


def _animated(durations_ms: list[int], *, flag: bool = True) -> bytes:
    """A 1x1 WebP with a frame per duration (the animation flag set unless `flag` is false)."""
    header: Final = bytes([0x12 if flag else 0x10, 0, 0, 0]) + (0).to_bytes(3, "little") * 2
    frames: Final = [
        _chunk(b"ANMF", (0).to_bytes(3, "little") * 4 + duration.to_bytes(3, "little") + b"\0" + _chunk(b"VP8L", _VP8L))
        for duration in durations_ms
    ]
    return _riff(_chunk(b"VP8X", header), _chunk(b"ANIM", b"\0\0\0\0\0\0"), *frames)


_STILL: Final = _riff(_chunk(b"VP8L", _VP8L))


def test_the_frame_durations_come_from_the_anmf_chunks() -> None:
    assert webp_frame_durations_ms(_animated([40, 250, 120])) == [40, 250, 120]
    assert webp_length_ms(_animated([40, 250, 120])) == 410
    # Like browsers (and GIFs): a frame of at most 10 ms shows for 100 ms.
    assert webp_frame_durations_ms(_animated([0, 10, 11])) == [100, 100, 11]
    assert webp_frame_durations_ms(_ANIMATED_FILE.read_bytes()) == [100, 100, 100]
    # One frame: animated, but without a length.
    assert webp_frame_durations_ms(_animated([500])) == [500]
    assert webp_length_ms(_animated([500])) is None


@pytest.mark.parametrize(
    "contents",
    [
        _STILL,
        _animated([100, 100], flag=False),
        _riff(_chunk(b"VP8X", b"\x02" + b"\0" * 9)),
        b"GIF89a" + b"\0" * 20,
        b"RIFF\0\0\0\0WAVE",
        b"",
    ],
)
def test_what_isnt_an_animated_webp(contents: bytes) -> None:
    assert webp_frame_durations_ms(contents) is None
    assert webp_length_ms(contents) is None


def test_a_truncated_file_counts_its_complete_frames() -> None:
    contents: Final = _animated([100, 200, 300])
    assert webp_frame_durations_ms(contents[:-10]) == [100, 200]


def test_an_animated_webp_is_an_animated_image(tmp_path: Path) -> None:
    assert detect_asset_file(_ANIMATED_FILE.read_bytes()) == DetectedFile(AssetKind.GIF, "webp")
    assert detect_asset_file(_animated([100, 100])) == DetectedFile(AssetKind.GIF, "webp")
    assert detect_asset_file(_STILL) == DetectedFile(AssetKind.IMAGE, "webp")
    assert KIND_LABELS[AssetKind.GIF] == "Animated image"
    assert accepted_formats(AssetKind.GIF) == "GIF, animated WEBP"
    assert accepted_formats(AssetKind.IMAGE) == "PNG, JPG, WEBP"
    path: Final = tmp_path / "knight.webp"
    path.write_bytes(_animated([100, 150]))
    assert measure_asset_length_ms(path, AssetKind.GIF) == 250


@pytest.fixture
def database(tmp_path: Path) -> Database:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    return database


def test_webps_from_before_are_rechecked_at_startup(database: Database, tmp_path: Path) -> None:
    directory: Final = tmp_path / "files"
    directory.mkdir()
    shutil.copyfile(_ANIMATED_FILE, directory / "a.webp")
    (directory / "b.webp").write_bytes(_STILL)
    (directory / "c.png").write_bytes(b"\x89PNG")
    for name, filename in [("knight", "a.webp"), ("still", "b.webp"), ("logo", "c.png"), ("lost", "d.webp")]:
        database.put_stage_asset(
            name=name, kind="image", filename=filename, size_bytes=1, uploaded_at=datetime.now(UTC)
        )

    assert reclassify_animated_webps(database, directory) == 1
    knight: Final = database.get_stage_asset_by_name("knight")
    assert knight is not None and (knight.kind, knight.length_ms, knight.length_measured) == ("gif", 300, True)
    assert [row.kind for row in database.get_stage_assets() if row.name != "knight"] == ["image"] * 3
    assert reclassify_animated_webps(database, directory) == 0


def test_an_image_element_still_shows_an_animated_webp() -> None:
    """Before #702, an animated WebP was an image: image elements that use one keep showing it (its first frame)."""
    knight: Final = Asset(id="as_knight", name="knight", kind=AssetKind.GIF, url="/files/knight.webp")
    sparkle: Final = Asset(id="as_sparkle", name="sparkle", kind=AssetKind.GIF, url="/files/sparkle.gif")
    assert asset_fits(knight, AssetKind.GIF)
    assert asset_fits(knight, AssetKind.IMAGE)
    assert not asset_fits(sparkle, AssetKind.IMAGE)
    assets: Final = StaticAssets((knight, sparkle))
    template: Final = StageTemplate(
        name="test",
        root=GroupNode(
            children=[ImageNode(asset="as_knight"), GifNode(asset="as_knight"), ImageNode(asset="as_sparkle")],
        ),
    )
    filled: Final = fill_template(template, "", assets)
    assert filled.warnings == ("The asset 'sparkle' is a gif, not a image: the overlay skips it.",)
    root: Final = filled.root
    assert isinstance(root, GroupNode)
    assert [getattr(child, "src", None) for child in root.children] == ["/files/knight.webp"] * 2 + [None]
