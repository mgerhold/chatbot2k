"""`lane.busy` and `stream.live` (spec §6.3.9)."""

from typing import Final

from chatbot2k.scripting.builtins.host import host_of
from chatbot2k.scripting.runtime.run import Native
from chatbot2k.scripting.runtime.run import Run


def _lane_busy(run: Run, name: str) -> bool:
    """A run is running or waiting in the lane (its own lane, too); lanes no script uses are never busy."""
    return host_of(run).lane_busy(name)


def _live(run: Run) -> bool:
    return host_of(run).stream_live()


FUNCTIONS: Final[dict[str, Native]] = {"lane.busy": _lane_busy, "stream.live": _live}
