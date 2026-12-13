from typing import Final
from typing import Optional

import filetype  # type: ignore[reportMissingTypeStubs]
from fastapi import HTTPException
from fastapi import UploadFile

_ALLOWED_MIME_TYPES: Final[dict[str, str]] = {
    "audio/mpeg": ".mp3",
    "audio/x-wav": ".wav",
    "audio/wav": ".wav",
    "audio/ogg": ".ogg",
    "audio/flac": ".flac",
    "audio/aac": ".aac",
    "audio/mp4": ".m4a",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
}

MAX_CLIP_UPLOAD_SIZE_BYTES: Final = 25 * 1024 * 1024
MAX_CLIP_UPLOAD_SIZE_MEGABYTES: Final = MAX_CLIP_UPLOAD_SIZE_BYTES // (1024 * 1024)

_ALLOWED_FILE_EXTENSIONS: Final = tuple(dict.fromkeys(_ALLOWED_MIME_TYPES.values()))

# The value of the `accept` attribute of file inputs for uploading clips (lets the browser's file picker only offer
# formats that are accepted by the server).
CLIP_UPLOAD_ACCEPT_ATTRIBUTE: Final = ",".join((*_ALLOWED_FILE_EXTENSIONS, *_ALLOWED_MIME_TYPES))

# Human-readable list of the accepted formats, e.g. "MP3, WAV, OGG".
CLIP_UPLOAD_ACCEPTED_FORMATS: Final = ", ".join(
    extension.removeprefix(".").upper() for extension in _ALLOWED_FILE_EXTENSIONS
)


async def read_uploaded_clip(file: UploadFile) -> bytes:
    """Read the contents of an uploaded clip, rejecting files larger than `MAX_CLIP_UPLOAD_SIZE_BYTES`.

    Raises:
        HTTPException: With status 413 if the file is too large, or 500 if it cannot be read.
    """
    too_large_error: Final = HTTPException(
        status_code=413,
        detail=f"File is too large (maximum {MAX_CLIP_UPLOAD_SIZE_MEGABYTES} MB).",
    )
    if file.size is not None and file.size > MAX_CLIP_UPLOAD_SIZE_BYTES:
        raise too_large_error
    try:
        # Read at most one byte more than allowed to detect oversized files without reading them completely.
        contents: Final = await file.read(MAX_CLIP_UPLOAD_SIZE_BYTES + 1)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to read file: {e}") from e
    if len(contents) > MAX_CLIP_UPLOAD_SIZE_BYTES:
        raise too_large_error
    return contents


async def get_file_extension_by_mime_type(file_contents: bytes) -> Optional[str]:
    """Detect the MIME type of file contents and return the appropriate file extension.

    Args:
        file_contents: The raw bytes of the file to analyze

    Returns:
        The file extension (including leading dot) if the MIME type is allowed, None otherwise
    """
    kind: Final = filetype.guess(file_contents)  # type: ignore[reportUnknownMemberType]
    if kind is None or kind.mime not in _ALLOWED_MIME_TYPES:
        return None

    mime: Final = kind.mime  # type: ignore[reportUnknownMemberType]
    if not isinstance(mime, str):
        raise AssertionError

    return _ALLOWED_MIME_TYPES[mime]
