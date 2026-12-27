"""The implementations of the built-ins (spec §6), per namespace. `pure_natives()` gives those of PR 12: the methods of
built-in types, `parse`, `log`, `time.*`, `random.*` and `text.check/clean/language`; the effects come with PR 13."""

from typing import Final
from typing import Optional

from chatbot2k.scripting.builtins import log
from chatbot2k.scripting.builtins import parse
from chatbot2k.scripting.builtins import random
from chatbot2k.scripting.builtins import text
from chatbot2k.scripting.builtins import time
from chatbot2k.scripting.builtins.methods import METHODS
from chatbot2k.scripting.runtime.run import Native
from chatbot2k.scripting.runtime.run import Natives

PURE_FUNCTIONS: Final[dict[str, Native]] = {
    **log.FUNCTIONS,
    **parse.FUNCTIONS,
    **time.FUNCTIONS,
    **random.FUNCTIONS,
    **text.FUNCTIONS,
}


def pure_natives(extra: Optional[dict[str, Native]] = None) -> Natives:
    """The built-ins of PR 12, plus `extra` namespace functions (e.g. effects)."""
    return Natives(functions={**PURE_FUNCTIONS, **(extra or {})}, methods=METHODS)
