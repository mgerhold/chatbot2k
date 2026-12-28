"""`signal.*` (spec §5.7, §6.3.7): through the run's host, which knows the run tree's signals
(`chatbot2k.scripting.runtime.signals`)."""

from typing import Final

from chatbot2k.scripting.builtins.host import host_of
from chatbot2k.scripting.builtins.host import waiting
from chatbot2k.scripting.runtime.run import Native
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.values import Duration
from chatbot2k.scripting.runtime.values import SignalValue


def _send(run: Run, signal: SignalValue) -> None:
    """Wakes every run waiting for the signal right now; nobody waiting: the signal is lost."""
    host_of(run).send_signal(signal)


async def _wait(run: Run, signal: SignalValue, timeout: Duration) -> bool:
    """`False` on timeout (a negative timeout counts as 0). The time counts as waiting, not against the timeout."""
    async with waiting(run):
        return await host_of(run).wait_signal(signal, max(timeout.ms, 0))


FUNCTIONS: Final[dict[str, Native]] = {"signal.send": _send, "signal.wait": _wait}
