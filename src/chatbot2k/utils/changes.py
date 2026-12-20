import asyncio
from contextlib import suppress
from typing import Final
from typing import final


@final
class ChangeSignal:
    """Tells waiting tasks that something changed (e.g. the TTS queue), so live pages can load the new state. Waiters
    only learn *that* something changed, not what."""

    def __init__(self) -> None:
        self._version = 0
        self._changed = asyncio.Event()

    @property
    def version(self) -> int:
        """Increases with every change."""
        return self._version

    def notify(self) -> None:
        self._version += 1
        self._changed.set()
        self._changed = asyncio.Event()

    async def wait(self, *, since: int, timeout_seconds: float) -> int:
        """Waits until the version differs from `since`, or the time is up. Returns the current version."""
        if self._version != since:
            return self._version
        changed = self._changed
        with suppress(TimeoutError):
            await asyncio.wait_for(changed.wait(), timeout=timeout_seconds)
        return self._version


async def wait_for_any(signals: list[tuple[ChangeSignal, int]], *, timeout_seconds: float) -> bool:
    """Waits until one of the signals changed since its version, or the time is up. Returns whether one changed."""
    if any(signal.version != since for signal, since in signals):
        return True
    waiting: Final = [
        asyncio.create_task(signal.wait(since=since, timeout_seconds=timeout_seconds)) for signal, since in signals
    ]
    try:
        await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in waiting:
            task.cancel()
    return any(signal.version != since for signal, since in signals)
