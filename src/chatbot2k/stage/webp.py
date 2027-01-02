"""Animated WebPs (#702): a WebP with a `VP8X` header whose animation flag is set, and its frames in `ANMF` chunks.
They're animated images like GIFs (asset kind `AssetKind.GIF`): the overlay decodes their frames in the browser
(frontend/overlay/webp.js), and their length is the sum of the frame durations (`chatbot2k.stage.asset_lengths`).

The container (RIFF): "RIFF", the size, "WEBP", then chunks (a four-character code, a little-endian size, the payload,
padded to an even size). `VP8X` comes first; bit 1 of its first byte is the animation flag. Each `ANMF` payload starts
with the frame's x and y offsets, width - 1 and height - 1 (3 bytes each) and its duration in milliseconds (3 bytes).
"""

from typing import Final
from typing import Optional

# Browsers show a frame of at most 10 ms for 100 ms (as with GIFs).
_MAX_TOO_SHORT_MS: Final = 10
_DEFAULT_DURATION_MS: Final = 100
_ANIMATION_FLAG: Final = 0x02


def _chunks(contents: bytes) -> Optional[list[tuple[bytes, bytes]]]:
    """The chunks of a WebP file (code, payload), or `None` if it isn't one. A truncated last chunk is left out."""
    if len(contents) < 12 or contents[:4] != b"RIFF" or contents[8:12] != b"WEBP":
        return None
    chunks: Final[list[tuple[bytes, bytes]]] = []
    position = 12
    while position + 8 <= len(contents):
        code = contents[position : position + 4]
        size = int.from_bytes(contents[position + 4 : position + 8], "little")
        start = position + 8
        if start + size > len(contents):
            break
        chunks.append((code, contents[start : start + size]))
        position = start + size + (size & 1)
    return chunks


def webp_frame_durations_ms(contents: bytes) -> Optional[list[int]]:
    """How long each frame of an animated WebP shows, in milliseconds (with the browsers' minimum applied). `None` if
    it isn't an animated WebP (a still WebP, another format, or no frames)."""
    chunks: Final = _chunks(contents)
    if not chunks:
        return None
    code, header = chunks[0]
    if code != b"VP8X" or not header or not header[0] & _ANIMATION_FLAG:
        return None
    durations: Final = [
        duration if duration > _MAX_TOO_SHORT_MS else _DEFAULT_DURATION_MS
        for code, payload in chunks
        if code == b"ANMF" and len(payload) >= 16
        for duration in [int.from_bytes(payload[12:15], "little")]
    ]
    return durations or None


def is_animated_webp(contents: bytes) -> bool:
    return webp_frame_durations_ms(contents) is not None


def webp_length_ms(contents: bytes) -> Optional[int]:
    """The length of one loop of an animated WebP. `None` if it isn't one or has a single frame (it's still then)."""
    durations: Final = webp_frame_durations_ms(contents)
    if durations is None or len(durations) < 2:
        return None
    return sum(durations)
