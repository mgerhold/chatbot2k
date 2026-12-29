"""What a script run may use up (steps, time spent waiting) and the cap on runs that compute at the same time. The
steps and the call depth are counted by the run itself (`chatbot2k.scripting.runtime.run.Run`)."""

import asyncio
import time
from collections import deque
from collections.abc import AsyncGenerator
from collections.abc import Callable
from contextlib import asynccontextmanager
from typing import Final
from typing import Optional
from typing import final

# The defaults below were tuned with the benchmark in `tools/script-bench/` (see its README): with 200 concurrent
# scripts, the event loop lag stays well below 20 ms (p99).

# How many steps a script run may take, unless configured otherwise (General Settings).
DEFAULT_MAX_STEPS: Final = 200_000
# How many script runs may run at the same time; further runs wait in a queue (see `ScriptRunLimiter`).
DEFAULT_MAX_RUNNING_SCRIPTS: Final = 3


@final
class ScriptRunLimiter:
    """
    Lets at most `max_running` script runs run at the same time; further runs wait for a slot (first come, first
    served).

    A run that waits for an effect (e.g. for its TTS to be played) gives its slot back meanwhile (see
    `ExecutionBudget.waiting`): waiting costs almost nothing, so it doesn't count against the cap. Not bound to an
    event loop.
    """

    def __init__(self, max_running: int) -> None:
        if max_running < 1:
            raise ValueError("At least one script must be able to run.")
        self.max_running: Final = max_running
        self._running = 0
        self._waiting = 0
        self._queue: Final[deque[asyncio.Future[None]]] = deque()

    @property
    def running_count(self) -> int:
        """Runs that hold a slot."""
        return self._running

    @property
    def queued_count(self) -> int:
        """Runs that wait for a slot."""
        return sum(1 for future in self._queue if not future.done())

    @property
    def waiting_count(self) -> int:
        """Runs that wait for an effect, without a slot."""
        return self._waiting

    async def acquire(self) -> None:
        if self._running < self.max_running and not self._queue:
            self._running += 1
            return
        future: Final = asyncio.get_running_loop().create_future()
        self._queue.append(future)
        try:
            await future
        except asyncio.CancelledError:
            if future.done() and not future.cancelled():
                # The slot was handed over just before the cancellation.
                self.release()
            raise

    def release(self) -> None:
        # Hand the slot over to the next run in the queue, if there is one.
        while self._queue:
            future = self._queue.popleft()
            if not future.done():
                future.set_result(None)
                return
        self._running -= 1

    def pause(self) -> None:
        """A run that holds a slot starts waiting for an effect: it gives its slot back."""
        self._waiting += 1
        self.release()

    async def resume(self) -> None:
        """A run that waited for an effect (see `pause`) wants to run again: it waits for a slot."""
        self._waiting -= 1
        await self.acquire()


# Shared by all script runs of the bot (see `chatbot2k.script_runs.runs.supervise_run`).
DEFAULT_SCRIPT_RUN_LIMITER: Final = ScriptRunLimiter(DEFAULT_MAX_RUNNING_SCRIPTS)


def step_budget_exceeded_message(max_steps: int) -> str:
    return (
        f"The script took more than {max_steps:,} steps and was stopped. "
        + "Does it contain an endless recursion or a very large list?"
    )


@final
class ExecutionBudget:
    """
    Keeps track of what a script run (with the scripts it calls) may use up and has used up: the steps it may take
    (`max_steps`, counted by the run) and the time it has been waiting for effects (e.g. for its TTS to be played).

    The script timeout only applies to the time the script runs by itself. Waiting for effects
    has its own, much larger limit, since a long TTS queue can take minutes.
    """

    def __init__(
        self,
        *,
        max_steps: int = DEFAULT_MAX_STEPS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_steps: Final = max_steps
        self._clock: Final = clock
        self._waited_seconds = 0.0
        self._waiting_since: Optional[float] = None
        # The limiter whose slot this run holds while it runs (see `running`).
        self._limiter: Optional[ScriptRunLimiter] = None
        self._holds_slot = False
        # Set whenever waiting starts or ends, so that a supervisor can re-check its deadlines.
        self.changed: Final = asyncio.Event()

    @property
    def is_waiting(self) -> bool:
        return self._waiting_since is not None

    def waited_seconds(self) -> float:
        ongoing: Final = 0.0 if self._waiting_since is None else self._clock() - self._waiting_since
        return self._waited_seconds + ongoing

    @asynccontextmanager
    async def running(self, limiter: ScriptRunLimiter) -> AsyncGenerator[None]:
        """Holds a slot of `limiter` while the run runs. Waiting for the slot counts as waiting (see `waiting`)."""
        if self._limiter is not None:
            raise AssertionError("A script run can't hold two slots.")
        async with self.waiting():
            await limiter.acquire()
        self._limiter = limiter
        self._holds_slot = True
        try:
            yield
        finally:
            if self._holds_slot:
                limiter.release()
            self._holds_slot = False
            self._limiter = None

    @asynccontextmanager
    async def waiting(self) -> AsyncGenerator[None]:
        """Around waiting for an effect. A run that holds a slot (see `running`) gives it back meanwhile."""
        if self._waiting_since is not None:
            raise AssertionError("A script can't wait for two effects at the same time.")
        self._waiting_since = self._clock()
        self.changed.set()
        limiter: Final = self._limiter if self._holds_slot else None
        if limiter is not None:
            limiter.pause()
            self._holds_slot = False
        try:
            yield
        finally:
            try:
                if limiter is not None:
                    # Waiting for the slot again still counts as waiting.
                    await limiter.resume()
                    self._holds_slot = True
            finally:
                self._waited_seconds += self._clock() - self._waiting_since
                self._waiting_since = None
                self.changed.set()
