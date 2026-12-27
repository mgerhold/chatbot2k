"""`time.*` (spec §6.3.8): the clock comes from the run's host."""

from typing import Final

from chatbot2k.scripting.builtins.host import host_of
from chatbot2k.scripting.compiler.operators import checked_int
from chatbot2k.scripting.runtime.run import Native
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.values import Duration
from chatbot2k.scripting.runtime.values import Timestamp


def _now(run: Run) -> Timestamp:
    return Timestamp(host_of(run).now_ms())


def _since(run: Run, t: Timestamp) -> Duration:
    return Duration(host_of(run).now_ms() - t.ms)


async def _wait(run: Run, d: Duration) -> None:
    """Pauses the run; a negative duration counts as 0. The time counts as waiting, not against the timeout."""
    ms: Final = max(d.ms, 0)
    if run.budget is None:
        await host_of(run).wait(ms)
        return
    async with run.budget.waiting():
        await host_of(run).wait(ms)


def _from_unix(_run: Run, seconds: int) -> Timestamp:
    return Timestamp(checked_int(seconds * 1000, None))


FUNCTIONS: Final[dict[str, Native]] = {
    "time.now": _now,
    "time.since": _since,
    "time.wait": _wait,
    "time.from_unix": _from_unix,
}
