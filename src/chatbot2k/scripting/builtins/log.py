"""`log(text)` (spec §6.3.13): a line of the run's log, never in chat."""

from typing import Final

from chatbot2k.scripting.builtins.host import host_of
from chatbot2k.scripting.runtime.run import Native
from chatbot2k.scripting.runtime.run import Run


def _log(run: Run, text: str) -> None:
    host_of(run).log(text)


FUNCTIONS: Final[dict[str, Native]] = {"log": _log}
