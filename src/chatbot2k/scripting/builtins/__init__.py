"""The implementations of the built-ins (spec §6), per namespace. `pure_natives()` gives those of PR 12: the methods of
built-in types, `parse`, `log`, `time.*`, `random.*` and `text.check/clean/language`. `natives()` adds the effects of
PR 13 (`chat`, `discord`, `tts`, `text.review`, `overlay`, `sound`, `lane`, `stream`, `run`, `users`, and the `obs` and
`raid` placeholders), the `store.*` helpers of PR 15 and `signal.*` and `scripts.call` of PR 18 (`scripts.<name>(…)` and
`spawn` are compiled to calls of the host, see `scripts.call_script` and `chatbot2k.scripting.runtime.spawn`)."""

import functools
import inspect
from collections.abc import Awaitable
from collections.abc import Callable
from typing import Final
from typing import Optional

from chatbot2k.lanes import wait_for_lane_turn
from chatbot2k.scripting.builtins import chat
from chatbot2k.scripting.builtins import discord
from chatbot2k.scripting.builtins import log
from chatbot2k.scripting.builtins import overlay
from chatbot2k.scripting.builtins import parse
from chatbot2k.scripting.builtins import placeholders
from chatbot2k.scripting.builtins import random
from chatbot2k.scripting.builtins import run
from chatbot2k.scripting.builtins import scenes
from chatbot2k.scripting.builtins import scripts
from chatbot2k.scripting.builtins import signal
from chatbot2k.scripting.builtins import sound
from chatbot2k.scripting.builtins import store
from chatbot2k.scripting.builtins import stream
from chatbot2k.scripting.builtins import text
from chatbot2k.scripting.builtins import time
from chatbot2k.scripting.builtins import tts
from chatbot2k.scripting.builtins import users
from chatbot2k.scripting.builtins.attributes import script_natives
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

# Built-ins that suspend but may run before the run's turn in its lane (a run that prepares early, #683).
_BEFORE_TURN: Final = frozenset({"tts.prepare"})


def _after_turn(native: Callable[..., Awaitable[object]]) -> Native:
    """An effect that waits for the run's turn first (`wait_for_lane_turn`, #683)."""

    @functools.wraps(native)
    async def effect(*arguments: object) -> object:
        await wait_for_lane_turn()
        return await native(*arguments)

    return effect


def _gated(functions: dict[str, Native]) -> dict[str, Native]:
    """The effect built-ins, with those that suspend waiting for the run's turn first. A run that prepares early thus
    runs its plain code, the built-ins that don't suspend and `tts.prepare` before its turn; every other effect (which
    all suspend: `chat.send`, `overlay.play`, …) waits for the turn."""
    return {
        name: _after_turn(native) if inspect.iscoroutinefunction(native) and name not in _BEFORE_TURN else native
        for name, native in functions.items()
    }


EFFECT_FUNCTIONS: Final[dict[str, Native]] = _gated(
    {
        **chat.FUNCTIONS,
        **discord.FUNCTIONS,
        **tts.FUNCTIONS,
        **overlay.FUNCTIONS,
        **scenes.FUNCTIONS,
        **sound.FUNCTIONS,
        **stream.FUNCTIONS,
        **run.FUNCTIONS,
        **users.FUNCTIONS,
        **placeholders.FUNCTIONS,
        **store.FUNCTIONS,  # Not effects, but they write state the runs share.
        **signal.FUNCTIONS,
        **scripts.FUNCTIONS,
    }
)


def pure_natives(extra: Optional[dict[str, Native]] = None) -> Natives:
    """The built-ins of PR 12, plus `extra` namespace functions."""
    return Natives(functions={**PURE_FUNCTIONS, **(extra or {})}, methods=METHODS)


def natives(extra: Optional[dict[str, Native]] = None) -> Natives:
    """Every built-in implemented so far (with the user attributes, `User.has_role` and `User.is_broadcaster` of #505),
    plus `extra` namespace functions (tests: stand-ins)."""
    return script_natives(pure_natives({**EFFECT_FUNCTIONS, **(extra or {})}))
