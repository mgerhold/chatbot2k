"""`random.*` (spec §6.3.8): the random numbers come from the run's host."""

from typing import Any
from typing import Final

from chatbot2k.scripting.builtins.host import host_of
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.runtime.run import Native
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.values import NONE
from chatbot2k.scripting.runtime.values import wrap


def _int(run: Run, low: int, high: int) -> int:
    """Both bounds inclusive; `min > max` fails the run (§7.5)."""
    if low > high:
        raise ScriptFailure(f"`random.int` needs `min` ≤ `max`, got {low} and {high}")
    return host_of(run).random.randint(low, high)


def _float(run: Run, low: float, high: float) -> float:
    return host_of(run).random.uniform(low, high)


def _choice(run: Run, items: tuple[Any, ...]) -> Any:  # noqa: ANN401
    return wrap(host_of(run).random.choice(items)) if items else NONE


def _shuffle(run: Run, items: tuple[Any, ...]) -> tuple[Any, ...]:
    run.count(len(items))
    shuffled: Final = list(items)
    host_of(run).random.shuffle(shuffled)
    return tuple(shuffled)


def _chance(run: Run, p: float) -> bool:
    """`true` with probability `p`; below 0 it's never, above 1 always."""
    return host_of(run).random.random() < p


FUNCTIONS: Final[dict[str, Native]] = {
    "random.int": _int,
    "random.float": _float,
    "random.choice": _choice,
    "random.shuffle": _shuffle,
    "random.chance": _chance,
}
