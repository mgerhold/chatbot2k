"""Signals of new-language scripts (spec §5.7, #334): `signal.send` wakes every run waiting for the signal right now
(`signal.wait`); a signal sent while nobody waits is lost. A signal is identified by its declaration
(`SignalValue`: the declaring script or library and the name), so two scripts share a signal only through a library.

The bot keeps one `Signals` for all live runs (`AppState.script_signals`). A preview test run tree has its own
(`preview=True`, §7.7): `signal.wait` doesn't wait there, it returns `true` if the signal was sent in the same test run
tree before, `false` otherwise.
"""

import asyncio
from typing import Final
from typing import final

from chatbot2k.scripting.runtime.values import SignalValue


@final
class Signals:
    def __init__(self, *, preview: bool = False) -> None:
        self.preview: Final = preview
        self._waiting: Final[dict[SignalValue, set[asyncio.Future[None]]]] = {}
        self._sent: Final[set[SignalValue]] = set()  # Preview: the signals sent so far.

    def send(self, signal: SignalValue) -> None:
        """Wakes every run waiting for `signal` right now."""
        if self.preview:
            self._sent.add(signal)
        for future in self._waiting.pop(signal, set()):
            if not future.done():
                future.set_result(None)

    async def wait(self, signal: SignalValue, timeout_ms: int) -> bool:
        """Waits for `signal`; `False` when `timeout_ms` passed first. In a preview, returns at once."""
        if self.preview:
            return signal in self._sent
        future: Final = asyncio.get_running_loop().create_future()
        waiting: Final = self._waiting.setdefault(signal, set())
        waiting.add(future)
        try:
            await asyncio.wait_for(future, timeout=max(timeout_ms, 0) / 1000)
        except TimeoutError:
            return False
        finally:
            waiting.discard(future)
            if not waiting and self._waiting.get(signal) is waiting:
                del self._waiting[signal]
        return True

    def waiting_count(self, signal: SignalValue) -> int:
        """How many runs wait for `signal` (for tests)."""
        return len(self._waiting.get(signal, ()))
