from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from datetime import tzinfo
from functools import lru_cache
from pathlib import PurePosixPath
from typing import Final
from typing import Literal
from typing import Optional
from typing import final

from babel.dates import format_date
from pydantic import BaseModel
from pydantic import ConfigDict

from chatbot2k.constants import RELATIVE_SOUNDBOARD_FILES_DIRECTORY
from chatbot2k.constants import SOUNDBOARD_FILES_DIRECTORY
from chatbot2k.database.tables import PendingSoundboardClip
from chatbot2k.types.template_contexts import PendingClip
from chatbot2k.types.template_contexts import SortOrder


def get_soundboard_clip_uploaded_at(filename: str) -> Optional[datetime]:
    """Returns the clip file's last-modified time as a proxy for its upload date."""
    try:
        return datetime.fromtimestamp((SOUNDBOARD_FILES_DIRECTORY / filename).stat().st_mtime, tz=UTC)
    except OSError:
        # The clip file is missing on disk even though the database row (or handler) exists.
        return None


def format_upload_date(uploaded_at: Optional[datetime], timezone: tzinfo, locale: str) -> Optional[str]:
    """A clip's upload date for display, e.g. "Jun 14, 2026" (in the configured time zone and locale)."""
    if uploaded_at is None:
        return None
    return format_date(uploaded_at.astimezone(timezone), format="medium", locale=locale)


def sort_order_to_reverse(order: SortOrder) -> bool:
    """Converts a `SortOrder` into the `reverse` argument expected by `sorted()`."""
    match order:
        case SortOrder.ASC:
            return False
        case SortOrder.DESC:
            return True


_PLAYABLE_AUDIO_EXTENSIONS: Final = frozenset({".mp3", ".wav", ".ogg", ".opus", ".flac", ".aac", ".m4a"})
_PLAYABLE_VIDEO_EXTENSIONS: Final = frozenset({".mp4", ".m4v", ".webm"})
# Older uploads may still use these. Browsers can't reliably play them, so they are offered for download instead.
_OTHER_VIDEO_EXTENSIONS: Final = frozenset({".mov", ".mkv"})


@final
class ClipMedia(BaseModel):
    """How the clip player shows a clip file."""

    model_config = ConfigDict(frozen=True)

    media: Literal["audio", "video"]
    # Shown in the player's heading, e.g. "MP3".
    format: str
    # Whether browsers can play the file. If not, the player offers to open the file instead.
    playable: bool
    # A video with an alpha channel (WebM): the player shows a checkerboard behind it instead of black.
    transparent: bool = False


# Matroska/WebM element IDs (https://www.matroska.org/technical/elements.html).
_EBML_SEGMENT: Final = 0x18538067
_EBML_TRACKS: Final = 0x1654AE6B
_EBML_TRACK_ENTRY: Final = 0xAE
_EBML_VIDEO: Final = 0xE0
_EBML_ALPHA_MODE: Final = 0x53C0
_EBML_CLUSTER: Final = 0x1F43B675
# The track descriptions come before the first frames; this is plenty for them.
_WEBM_HEADER_BYTES: Final = 64 * 1024


def _read_vint(data: bytes, position: int) -> tuple[int, int, int]:
    """Reads an EBML variable-length integer. Returns its raw value (with the length marker), its length in bytes and
    the position after it."""
    first: Final = data[position]  # Raises IndexError at the end of the data.
    length: Final = 9 - first.bit_length()
    if first == 0 or position + length > len(data):
        raise ValueError("Invalid EBML integer")
    value = first
    for byte in data[position + 1 : position + length]:
        value = (value << 8) | byte
    return value, length, position + length


def _ebml_children(data: bytes, start: int, end: int) -> Iterator[tuple[int, int, int]]:
    """The elements between `start` and `end`, as (ID, start of the content, end of the content)."""
    position = start
    while position < end:
        # Element IDs keep their length marker; sizes don't, and all ones mean "unknown" (up to the parent's end).
        element_id, _, position = _read_vint(data, position)
        raw_size, size_length, position = _read_vint(data, position)
        size = raw_size & ((1 << (7 * size_length)) - 1)
        content_end = end if size == (1 << (7 * size_length)) - 1 else min(position + size, end)
        yield element_id, position, content_end
        position = content_end


def webm_has_alpha_channel(header: bytes) -> bool:
    """Whether a WebM file (given by its first bytes) has a video track with an alpha channel (`AlphaMode` 1)."""
    try:
        for element_id, start, end in _ebml_children(header, 0, len(header)):
            if element_id != _EBML_SEGMENT:
                continue
            for child_id, child_start, child_end in _ebml_children(header, start, end):
                if child_id == _EBML_CLUSTER:
                    return False
                if child_id != _EBML_TRACKS:
                    continue
                for entry_id, entry_start, entry_end in _ebml_children(header, child_start, child_end):
                    if entry_id != _EBML_TRACK_ENTRY:
                        continue
                    for field_id, field_start, field_end in _ebml_children(header, entry_start, entry_end):
                        if field_id != _EBML_VIDEO:
                            continue
                        for video_id, video_start, video_end in _ebml_children(header, field_start, field_end):
                            if video_id == _EBML_ALPHA_MODE and int.from_bytes(header[video_start:video_end]) != 0:
                                return True
                return False
    except (IndexError, ValueError):
        # A truncated or broken file: show it like any other video.
        return False
    return False


@lru_cache(maxsize=4096)
def _is_transparent_webm(path: str, modified_ns: int, size: int) -> bool:
    """Cached per file version (path, modification time and size), since every page with clips asks for every clip."""
    del modified_ns, size
    try:
        with open(path, "rb") as file:
            return webm_has_alpha_channel(file.read(_WEBM_HEADER_BYTES))
    except OSError:
        return False


def _is_transparent_video(filename: str) -> bool:
    path: Final = SOUNDBOARD_FILES_DIRECTORY / PurePosixPath(filename).name
    try:
        stat: Final = path.stat()
    except OSError:
        return False
    return _is_transparent_webm(str(path), stat.st_mtime_ns, stat.st_size)


def get_clip_media(filename: str) -> ClipMedia:
    """How to show a clip file (in `SOUNDBOARD_FILES_DIRECTORY`): audio or video, its format, whether browsers can
    play it, and whether it's a video with transparency."""
    name: Final = filename.split("?", maxsplit=1)[0]
    extension: Final = PurePosixPath(name).suffix.lower()
    file_format: Final = extension.removeprefix(".").upper()
    if extension in _PLAYABLE_AUDIO_EXTENSIONS:
        return ClipMedia(media="audio", format=file_format, playable=True)
    if extension in _PLAYABLE_VIDEO_EXTENSIONS:
        transparent: Final = extension == ".webm" and _is_transparent_video(name)
        return ClipMedia(media="video", format=file_format, playable=True, transparent=transparent)
    return ClipMedia(
        media="video" if extension in _OTHER_VIDEO_EXTENSIONS else "audio", format=file_format, playable=False
    )


def to_pending_clip(clip: PendingSoundboardClip) -> PendingClip:
    """The template context of a pending clip from the database."""
    if clip.id is None:
        raise ValueError("Pending clip without an ID")
    clip_media: Final = get_clip_media(clip.filename)
    return PendingClip(
        id=clip.id,
        command=clip.name,
        clip_url=f"/{RELATIVE_SOUNDBOARD_FILES_DIRECTORY.as_posix()}/{clip.filename}",
        may_persist_uploader_info=clip.may_persist_uploader_info,
        uploader_twitch_login=clip.uploader_twitch_login,
        uploader_twitch_display_name=clip.uploader_twitch_display_name,
        media=clip_media.media,
        format=clip_media.format,
        playable=clip_media.playable,
        transparent=clip_media.transparent,
    )
