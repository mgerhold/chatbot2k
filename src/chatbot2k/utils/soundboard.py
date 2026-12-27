from datetime import UTC
from datetime import datetime
from datetime import tzinfo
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

# The longest note an uploader can add to a clip suggestion (#125), like the rejection reason.
MAX_CLIP_NOTE_LENGTH: Final = 500


def normalize_clip_note(note: str) -> Optional[str]:
    """The note as stored: without surrounding whitespace and with Windows line breaks unified (`None` if empty)."""
    stripped: Final = note.replace("\r\n", "\n").strip()
    return stripped or None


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


def get_clip_media(filename: str) -> ClipMedia:
    extension: Final = PurePosixPath(filename.split("?", maxsplit=1)[0]).suffix.lower()
    file_format: Final = extension.removeprefix(".").upper()
    if extension in _PLAYABLE_AUDIO_EXTENSIONS:
        return ClipMedia(media="audio", format=file_format, playable=True)
    if extension in _PLAYABLE_VIDEO_EXTENSIONS:
        return ClipMedia(media="video", format=file_format, playable=True)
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
        note=clip.note,
        uploader_twitch_login=clip.uploader_twitch_login,
        uploader_twitch_display_name=clip.uploader_twitch_display_name,
        media=clip_media.media,
        format=clip_media.format,
        playable=clip_media.playable,
    )
