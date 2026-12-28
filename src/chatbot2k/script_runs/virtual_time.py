"""Virtual time for preview test runs (#349, alert editor A6).

A preview doesn't wait (spec §7.7), but the alert editor plays back what the script would do, so every effect needs
the time it would happen at. A preview therefore runs on a **virtual clock**: it starts at 0, and the waits a live run
would do advance it instead of sleeping:

- `time.wait` by its duration, `overlay.wait` by what's left of the element's intro and duration, `tts.say` by the
  length of the synthesized audio, and `chat.wait`/`chat.collect`/a `signal.wait` that finds nothing by their timeout
  (a live run would have waited that long);
- `time.now()` is the moment the preview started plus the virtual time, so `time.since` agrees with the waits.

The clock is in a context variable, so the effects (`PreviewEffects`) read it without being told by every caller. A
run started on its own (`spawn`, a script call nobody waits for) runs alongside its spawner: it gets a clock of its own
that starts at the spawner's time (`forked_context`), so its waits don't move the spawner's clock. A called script that
its caller waits for shares the caller's clock (the caller waits as long as it runs).

Without a clock (live runs, on-stream tests), effects are at 0 and nothing advances.
"""

import time
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import Context
from contextvars import ContextVar
from contextvars import copy_context
from typing import Final
from typing import Optional
from typing import final


@final
class VirtualClock:
    """The virtual time of one run (ms since the preview started), and the real time the preview started at."""

    def __init__(self, *, started_at_ms: int, ms: int = 0) -> None:
        self.started_at_ms: Final = started_at_ms
        self.ms = ms

    def advance(self, ms: float) -> None:
        self.ms += max(0, round(ms))

    def fork(self) -> "VirtualClock":
        return VirtualClock(started_at_ms=self.started_at_ms, ms=self.ms)


_clock: Final[ContextVar[Optional[VirtualClock]]] = ContextVar("virtual_clock", default=None)


@contextmanager
def virtual_time(*, started_at_ms: Optional[int] = None) -> Generator[VirtualClock]:
    """Runs what's inside (a preview test run) on a new virtual clock at 0."""
    clock: Final = VirtualClock(started_at_ms=int(time.time() * 1000) if started_at_ms is None else started_at_ms)
    token: Final = _clock.set(clock)
    try:
        yield clock
    finally:
        _clock.reset(token)


def current_clock() -> Optional[VirtualClock]:
    return _clock.get()


def virtual_now_ms() -> int:
    """The virtual time of the current run (0 without a clock)."""
    clock: Final = _clock.get()
    return 0 if clock is None else clock.ms


def advance(ms: float) -> None:
    """A wait of the current run (does nothing without a clock)."""
    clock: Final = _clock.get()
    if clock is not None:
        clock.advance(ms)


def forked_context() -> Context:
    """The context for a run started on its own: with a clock of its own from the current time on (if there is one)."""
    context: Final = copy_context()
    clock: Final = _clock.get()
    if clock is not None:
        context.run(_clock.set, clock.fork())
    return context
