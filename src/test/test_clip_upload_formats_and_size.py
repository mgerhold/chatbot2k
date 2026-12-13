"""Tests for the size limit of uploaded clips and for the accepted formats offered by the upload forms."""

import asyncio
import io

import pytest
from fastapi import HTTPException
from fastapi import UploadFile
from starlette.datastructures import Headers

from chatbot2k.utils import mime_types
from chatbot2k.utils.mime_types import read_uploaded_clip


def _upload_file(contents: bytes, *, size: int | None) -> UploadFile:
    return UploadFile(io.BytesIO(contents), size=size, filename="clip.mp3", headers=Headers({}))


@pytest.mark.parametrize("declared_size", [None, 9])
def test_too_large_clips_are_rejected(monkeypatch: pytest.MonkeyPatch, declared_size: int | None) -> None:
    monkeypatch.setattr(mime_types, "MAX_CLIP_UPLOAD_SIZE_BYTES", 8)

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(read_uploaded_clip(_upload_file(b"123456789", size=declared_size)))

    assert exc_info.value.status_code == 413
    assert exc_info.value.detail == "File is too large (maximum 25 MB)."


def test_clips_up_to_the_size_limit_are_read_completely(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mime_types, "MAX_CLIP_UPLOAD_SIZE_BYTES", 8)

    assert asyncio.run(read_uploaded_clip(_upload_file(b"12345678", size=8))) == b"12345678"


def test_accept_attribute_matches_the_formats_accepted_by_the_server() -> None:
    accepted = mime_types.CLIP_UPLOAD_ACCEPT_ATTRIBUTE.split(",")

    for extension in (".mp3", ".wav", ".ogg", ".flac", ".aac", ".m4a", ".mp4", ".webm"):
        assert extension in accepted
    assert "audio/mpeg" in accepted
    assert "audio/*" not in accepted
    assert "video/*" not in accepted
    assert mime_types.CLIP_UPLOAD_ACCEPTED_FORMATS == "MP3, WAV, OGG, FLAC, AAC, M4A, MP4, WEBM"
