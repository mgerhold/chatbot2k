"""`run.*` (spec §6.3.11): who started the run tree and how."""

from typing import Final

from chatbot2k.scripting.builtins.host import host_of
from chatbot2k.scripting.catalogue.records import BUILTIN_ENUMS
from chatbot2k.scripting.runtime.run import Native
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.values import EnumValue
from chatbot2k.scripting.runtime.values import optional_value
from chatbot2k.scripting.runtime.values import variant_value


def _caller(run: Run) -> object:
    """The chatter, the redeeming user, the event's user (`none` without one), or the broadcaster (Run button and
    daemons); called and spawned runs inherit it (the host of their run tree knows it)."""
    return optional_value(host_of(run).caller)


def _origin(run: Run) -> EnumValue:
    return variant_value(BUILTIN_ENUMS["RunOrigin"], host_of(run).origin.value)


FUNCTIONS: Final[dict[str, Native]] = {"run.caller": _caller, "run.origin": _origin}
