import time
from collections.abc import Callable
from typing import Final
from typing import NamedTuple
from typing import Optional
from typing import final
from uuid import uuid4


@final
class _Entry(NamedTuple):
    wav: bytes
    expires_at: float


@final
class TtsAudioStore:
    """
    Keeps synthesized audio in memory until the overlay has fetched it.

    Entries expire after a while instead of being deleted after playback, so that every connected
    overlay (e.g. OBS and a browser preview) can fetch the file, even with some delay.
    """

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._entries: Final[dict[str, _Entry]] = {}
        self._clock: Final = clock

    def add(self, wav: bytes, *, keep_for_seconds: float) -> str:
        """Stores the audio and returns its id (unguessable, since the overlay route is public)."""
        self._remove_expired()
        audio_id: Final = uuid4().hex
        self._entries[audio_id] = _Entry(wav=wav, expires_at=self._clock() + keep_for_seconds)
        return audio_id

    def get(self, audio_id: str) -> Optional[bytes]:
        self._remove_expired()
        entry: Final = self._entries.get(audio_id)
        return None if entry is None else entry.wav

    def __len__(self) -> int:
        self._remove_expired()
        return len(self._entries)

    def _remove_expired(self) -> None:
        now: Final = self._clock()
        for audio_id in [i for i, entry in self._entries.items() if entry.expires_at <= now]:
            del self._entries[audio_id]
