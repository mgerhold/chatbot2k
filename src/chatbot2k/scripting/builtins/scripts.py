"""`scripts.<name>(…)` and `scripts.call(name)` (spec §5.8, §6.3.7): another script's run, through the run's host
(`chatbot2k.scripting.runtime.scripts_calls` in the bot). The caller waits for it (the time counts as waiting, and the
run gives its slot of the concurrency cap back meanwhile) and gets a `RunResult`. A called run counts against the call
depth: it starts one level deeper than its caller."""

from typing import Final

from chatbot2k.scripting.builtins.host import host_of
from chatbot2k.scripting.builtins.host import waiting
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.runtime.run import Native
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.values import EnumValue


async def call_script(run: Run, name: str, arguments: tuple[object, ...], *, computed: bool = False) -> EnumValue:
    """Runs the script `name` with the arguments and waits for its `RunResult`."""
    if run.depth >= run.max_depth:
        raise ScriptFailure(
            f"Scripts and functions called each other more than {run.max_depth} levels deep. "
            + "Is there an endless chain of calls?"
        )
    async with waiting(run):
        return await host_of(run).call_script(run, name, arguments, computed=computed)


async def _call(run: Run, name: str) -> EnumValue:
    """A script by a computed name; only scripts whose `main` takes no command arguments."""
    return await call_script(run, name, (), computed=True)


FUNCTIONS: Final[dict[str, Native]] = {"scripts.call": _call}
