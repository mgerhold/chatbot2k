"""Tests for `get_clip_media()`: how the clip player shows a file, including videos with transparency (WebM files
whose video track has an alpha channel)."""

import shutil
from pathlib import Path
from typing import Final

import pytest

from chatbot2k.utils import soundboard as soundboard_utils
from chatbot2k.utils.soundboard import ClipMedia
from chatbot2k.utils.soundboard import get_clip_media
from chatbot2k.utils.soundboard import webm_has_alpha_channel

_ASSETS: Final = Path(__file__).resolve().parents[1] / "e2e" / "assets"
_TRANSPARENT_VIDEO: Final = _ASSETS / "transparent-video.webm"
_OPAQUE_VIDEO: Final = _ASSETS / "test-video.webm"


@pytest.fixture
def clips_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(soundboard_utils, "SOUNDBOARD_FILES_DIRECTORY", tmp_path)
    return tmp_path


def test_detects_the_alpha_channel_of_a_webm_video() -> None:
    assert webm_has_alpha_channel(_TRANSPARENT_VIDEO.read_bytes())
    assert not webm_has_alpha_channel(_OPAQUE_VIDEO.read_bytes())


@pytest.mark.parametrize(
    "header",
    [
        b"",
        b"\x00\x00\x00\x00",
        b"ID3 not a video",
        # Cut off in the middle of the track descriptions.
        _TRANSPARENT_VIDEO.read_bytes()[:200],
    ],
)
def test_broken_or_truncated_files_count_as_opaque(header: bytes) -> None:
    assert not webm_has_alpha_channel(header)


def test_transparent_webm_video(clips_directory: Path) -> None:
    shutil.copy(_TRANSPARENT_VIDEO, clips_directory / "dance.webm")

    assert get_clip_media("dance.webm") == ClipMedia(media="video", format="WEBM", playable=True, transparent=True)


def test_opaque_webm_video(clips_directory: Path) -> None:
    shutil.copy(_OPAQUE_VIDEO, clips_directory / "dance.webm")

    assert get_clip_media("dance.webm") == ClipMedia(media="video", format="WEBM", playable=True, transparent=False)


def test_a_replaced_file_is_checked_again(clips_directory: Path) -> None:
    clip: Final = clips_directory / "dance.webm"
    shutil.copy(_OPAQUE_VIDEO, clip)
    assert not get_clip_media("dance.webm").transparent

    shutil.copy(_TRANSPARENT_VIDEO, clip)
    assert get_clip_media("dance.webm").transparent


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("missing.webm", ClipMedia(media="video", format="WEBM", playable=True)),
        ("bonk.mp3", ClipMedia(media="audio", format="MP3", playable=True)),
        ("clip.mp4", ClipMedia(media="video", format="MP4", playable=True)),
        ("old.mov", ClipMedia(media="video", format="MOV", playable=False)),
    ],
)
def test_other_files(clips_directory: Path, filename: str, expected: ClipMedia) -> None:
    del clips_directory
    assert get_clip_media(filename) == expected
