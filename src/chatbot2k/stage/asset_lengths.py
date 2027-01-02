"""How long an asset plays (#683): a sound's and a video's length, and the length of one loop of a GIF (the sum of its
frame delays). Measured on upload and stored with the asset (`StageAsset.length_ms`), so that scripts can look it up at
run time (e.g. to start text to speech after a sound ends, or to end a GIF after three loops).

- Sounds: `mutagen` reads the length from the file's headers (MP3, WAV, OGG, FLAC, AAC, M4A). If it can't, `ffprobe`
  is asked as well.
- GIFs: the frame delays are read from the file (a small parser below). Like browsers do, a delay of 0 or 10 ms counts
  as 100 ms. A GIF with a single frame has no length.
- Animated WebPs (#702): the sum of the frame durations of their `ANMF` chunks (`chatbot2k.stage.webp`), the same way.
- Videos: `ffprobe` (from ffmpeg, installed in the Docker image). Without it, videos have no length.

Images and fonts have no length. `None` means "no length known": scripts then treat the asset as unmeasured.
"""

import json
import logging
import shutil
import subprocess  # noqa: S404 (runs ffprobe with a fixed argument list, no shell)
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Final
from typing import Optional

from chatbot2k.stage.assets import AssetKind
from chatbot2k.stage.webp import is_animated_webp
from chatbot2k.stage.webp import webp_length_ms

if TYPE_CHECKING:
    from chatbot2k.database.engine import Database

logger: Final = logging.getLogger(__name__)

# Browsers play GIF frames with a delay of at most 10 ms (0 or 1 hundredths of a second) at 100 ms.
_GIF_MIN_DELAY_HUNDREDTHS: Final = 2
_GIF_DEFAULT_DELAY_HUNDREDTHS: Final = 10

_FFPROBE_TIMEOUT_SECONDS: Final = 20

# Runs `ffprobe` with the given arguments and returns its standard output (`None` if it isn't installed or fails).
type FfprobeRunner = Callable[[list[str]], Optional[str]]


def _run_ffprobe(arguments: list[str]) -> Optional[str]:
    executable: Final = shutil.which("ffprobe")
    if executable is None:
        logger.warning("ffprobe isn't installed, so video lengths can't be measured.")
        return None
    try:
        completed: Final = subprocess.run(  # noqa: S603 (no shell; the path is ours)
            [executable, *arguments],
            capture_output=True,
            text=True,
            timeout=_FFPROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        logger.exception("Running ffprobe failed.")
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout


def _seconds_to_ms(seconds: float) -> Optional[int]:
    if seconds != seconds or seconds <= 0 or seconds == float("inf"):  # NaN, zero, negative or infinite
        return None
    return round(seconds * 1000)


def ffprobe_length_ms(path: Path, run: FfprobeRunner = _run_ffprobe) -> Optional[int]:
    """The length of a video or sound file by `ffprobe`: the container's duration, else the longest stream's."""
    output: Final = run(
        [
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=duration",
            "-of",
            "json",
            str(path),
        ]
    )
    if output is None:
        return None
    try:
        data: Final = json.loads(output)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    candidates: Final[list[object]] = []
    format_section: Final = data.get("format")  # type: ignore[reportUnknownMemberType]
    if isinstance(format_section, dict):
        candidates.append(format_section.get("duration"))  # type: ignore[reportUnknownMemberType]
    streams: Final = data.get("streams")  # type: ignore[reportUnknownMemberType]
    stream_durations: Final[list[object]] = []
    if isinstance(streams, list):
        for stream in streams:  # type: ignore[reportUnknownVariableType]
            if isinstance(stream, dict):
                stream_durations.append(stream.get("duration"))  # type: ignore[reportUnknownMemberType]
    for value in candidates:
        length = _parse_seconds(value)
        if length is not None:
            return length
    lengths: Final = [length for value in stream_durations if (length := _parse_seconds(value)) is not None]
    return max(lengths) if lengths else None


def _parse_seconds(value: object) -> Optional[int]:
    if not isinstance(value, (str, int, float)):
        return None
    try:
        return _seconds_to_ms(float(value))
    except ValueError:
        return None


def sound_length_ms(path: Path, run: FfprobeRunner = _run_ffprobe) -> Optional[int]:
    """The length of a sound file (mutagen, else ffprobe)."""
    audio: object = None
    try:
        import mutagen  # noqa: PLC0415 (only needed here)

        audio = mutagen.File(path)  # type: ignore[reportPrivateImportUsage]
    except Exception:
        logger.debug(f"mutagen couldn't read '{path.name}'.")
    if audio is not None:
        length: Final = _parse_seconds(getattr(getattr(audio, "info", None), "length", None))
        if length is not None:
            return length
    return ffprobe_length_ms(path, run)


def gif_frame_delays_ms(contents: bytes) -> Optional[list[int]]:
    """The delay of each frame of a GIF, in milliseconds (with the browsers' minimum applied). `None` if it isn't a
    GIF or it's broken."""
    if len(contents) < 13 or contents[:6] not in (b"GIF87a", b"GIF89a"):
        return None
    position = 13
    flags: Final = contents[10]
    if flags & 0x80:
        position += 3 * (2 ** ((flags & 0x07) + 1))
    delays: Final[list[int]] = []
    pending_delay: Optional[int] = None
    try:
        while position < len(contents):
            block = contents[position]
            if block == 0x3B:  # Trailer.
                break
            if block == 0x21:  # Extension.
                label = contents[position + 1]
                position += 2
                if label == 0xF9 and contents[position] >= 4:  # Graphic Control Extension.
                    pending_delay = contents[position + 2] | (contents[position + 3] << 8)
                position = _skip_sub_blocks(contents, position)
            elif block == 0x2C:  # Image descriptor.
                image_flags = contents[position + 9]
                position += 10
                if image_flags & 0x80:
                    position += 3 * (2 ** ((image_flags & 0x07) + 1))
                position += 1  # LZW minimum code size.
                position = _skip_sub_blocks(contents, position)
                hundredths = pending_delay if pending_delay is not None else 0
                if hundredths < _GIF_MIN_DELAY_HUNDREDTHS:
                    hundredths = _GIF_DEFAULT_DELAY_HUNDREDTHS
                delays.append(hundredths * 10)
                pending_delay = None
            else:
                return None
    except IndexError:
        # A truncated file: count the frames read so far.
        pass
    return delays


def _skip_sub_blocks(contents: bytes, position: int) -> int:
    while True:
        size = contents[position]
        position += 1
        if size == 0:
            return position
        position += size


def gif_length_ms(contents: bytes) -> Optional[int]:
    """The length of one loop of an animated GIF. `None` for a still (one frame) or broken GIF."""
    delays: Final = gif_frame_delays_ms(contents)
    if delays is None or len(delays) < 2:
        return None
    return sum(delays)


def measure_asset_length_ms(path: Path, kind: AssetKind, run: FfprobeRunner = _run_ffprobe) -> Optional[int]:
    """How long the asset file at `path` plays, in milliseconds (`None`: no length, or it couldn't be measured)."""
    try:
        match kind:
            case AssetKind.SOUND:
                return sound_length_ms(path, run)
            case AssetKind.VIDEO:
                return ffprobe_length_ms(path, run)
            case AssetKind.GIF:
                contents = path.read_bytes()
                return webp_length_ms(contents) if is_animated_webp(contents) else gif_length_ms(contents)
            case AssetKind.IMAGE | AssetKind.FONT:
                return None
    except OSError:
        logger.exception(f"Measuring the asset file '{path.name}' failed.")
        return None


def has_length(kind: AssetKind) -> bool:
    """Whether assets of this kind are measured."""
    return kind in (AssetKind.SOUND, AssetKind.VIDEO, AssetKind.GIF)


def format_length(length_ms: Optional[int]) -> str:
    """E.g. "2.1 s" or "1:05.0" (empty if unknown)."""
    if length_ms is None:
        return ""
    seconds: Final = length_ms / 1000
    if seconds < 60:
        return f"{seconds:.1f} s"
    minutes: Final = int(seconds // 60)
    return f"{minutes}:{seconds - minutes * 60:04.1f}"


def reclassify_animated_webps(database: "Database", directory: Path) -> int:
    """Makes the WebPs uploaded as images that are animated into animated images, measured (#702; at startup: before
    #702 every WebP was an image). Returns how many."""
    count = 0
    for row in database.get_stage_assets():
        if row.kind != AssetKind.IMAGE.value or not row.filename.lower().endswith(".webp"):
            continue
        try:
            contents = (directory / row.filename).read_bytes()
        except OSError:
            logger.warning(f"The file of the asset '{row.name}' couldn't be read.")
            continue
        if not is_animated_webp(contents):
            continue
        database.set_stage_asset_kind(
            asset_id=row.id, filename=row.filename, kind=AssetKind.GIF.value, length_ms=webp_length_ms(contents)
        )
        count += 1
    if count:
        logger.info(f"{count} WebP asset(s) are animated: they're animated images now.")
    return count


def measure_unmeasured_assets(database: "Database", directory: Path) -> int:
    """Measures the assets that were uploaded before lengths were measured (once; at startup). Returns how many."""
    count = 0
    for row in database.get_unmeasured_stage_assets():
        try:
            kind = AssetKind(row.kind)
        except ValueError:
            continue
        length_ms = measure_asset_length_ms(directory / row.filename, kind) if has_length(kind) else None
        database.set_stage_asset_length(asset_id=row.id, filename=row.filename, length_ms=length_ms)
        count += 1
    if count:
        logger.info(f"Measured the length of {count} asset(s).")
    return count
