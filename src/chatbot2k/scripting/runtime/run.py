"""The state of one run of compiled code, and the interfaces it uses: built-ins and stores.

**Calling convention of built-ins** (implemented in PR 12/13): a namespace function or free built-in is registered by
its qualified name (`"chat.send"`, `"log"`), a method by its receiver's type name and its name (`("List", "map")`),
and `parse<T>` as `"parse"` (called with the target type before the text). The implementation is called as
`f(run, *arguments)` (a method with the receiver first), with every parameter filled in (the compiler supplies omitted
defaults). It may be a plain function or an `async def` (waiting built-ins must be; methods are plain or generator
functions, see below). A lambda argument arrives as a plain Python callable `f(*arguments) -> value` that counts its
own steps. A built-in fails the run by raising `ScriptFailure(message)`; the compiled code adds the position.
Built-ins that create or visit many elements count them with `run.count(n)`.

**Higher-order methods** (those taking lambdas: `map`, `filter`, `fold`, `sort_by`, …) are generator functions that
`yield` after every `HIGHER_ORDER_YIELD_ELEMENTS` elements (or comparisons) and `return` their result. Called from
async code, the compiled code lets the rest of the bot run at each `yield` (`run_with_pauses`), so a long
lambda-heavy call doesn't block the event loop; in synchronous code (lambdas, constant initializers) it ignores them
(`run_to_end`). A method whose implementation depends on the receiver's type (e.g. `sum` of an empty `List<Float>` is
`0.0`) is registered as a `PerType`, which the compiler asks once for the implementation of the receiver's type.
"""

import asyncio
import inspect
from collections.abc import Callable
from collections.abc import Generator
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from typing import TYPE_CHECKING
from typing import Final
from typing import NoReturn
from typing import Optional
from typing import Protocol
from typing import TypeGuard
from typing import final

from chatbot2k.script_runs.budget import DEFAULT_MAX_STEPS
from chatbot2k.script_runs.budget import ExecutionBudget
from chatbot2k.script_runs.budget import step_budget_exceeded_message
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.source import Span

if TYPE_CHECKING:
    from chatbot2k.scripting.compiler.program import CompiledScript

# How deeply functions and lambdas may call each other (§7.3).
MAX_CALL_DEPTH: Final = 100
# Steps between two yields to the event loop at yield points (§7.3). Tuned with `tools/script-bench/` (see its README):
# compiled code takes well below 1 µs per step, so 200 steps block the event loop for about 0.1 ms, and yielding more
# often costs measurable time (about 2 µs per yield). The old engine's interval (`ExecutionBudget.yield_interval`) is
# much shorter because its steps are about 30 times as slow; it doesn't apply here.
YIELD_INTERVAL_STEPS: Final = 200

# How many elements (or comparisons) a higher-order method handles between two pauses when called from async code
# (#518, decided 2026-12-27). To be tuned with the benchmark of `tools/script-bench/` (PR 11).
HIGHER_ORDER_YIELD_ELEMENTS: Final = 100

type Native = Callable[..., object]


@final
class PerType:
    """A method implementation that depends on the receiver's type, chosen once when compiling (a plain function)."""

    __slots__ = ("select",)

    def __init__(self, select: Callable[[Type], Native]) -> None:
        self.select: Final = select


def pauses(native: object) -> TypeGuard[Callable[..., Generator[None, None, object]]]:
    """Whether a built-in is a higher-order method that pauses (a generator function, see above)."""
    return inspect.isgeneratorfunction(native)


def run_to_end(native: Callable[..., Generator[None, None, object]]) -> Native:
    """A pausing method for synchronous code: its pauses are ignored."""

    def run(*arguments: object) -> object:
        steps: Final = native(*arguments)
        while True:
            try:
                next(steps)
            except StopIteration as stop:
                return stop.value

    return run


def run_with_pauses(native: Callable[..., Generator[None, None, object]]) -> Native:
    """A pausing method for async code: the rest of the bot runs at each pause."""

    async def run(run_: "Run", *arguments: object) -> object:
        steps: Final = native(run_, *arguments)
        while True:
            try:
                next(steps)
            except StopIteration as stop:
                return stop.value
            await run_.pause()

    return run


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Natives:
    """The implementations of built-ins, bound when a script is compiled."""

    functions: Mapping[str, Native] = field(default_factory=dict[str, Native])
    methods: Mapping[tuple[str, str], Native | PerType] = field(default_factory=dict[tuple[str, str], Native | PerType])


class Stores(Protocol):
    """The run's access to the script's stores (`chatbot2k.scripting.stores`). Synchronous, so a read-change-write
    without waiting in between is atomic. `user` is the `User` value for a `per User` store, `None` otherwise."""

    def get(self, name: str, user: Optional[object]) -> object: ...

    def set(self, name: str, user: Optional[object], value: object) -> None: ...

    def reset(self, name: str, user: Optional[object]) -> None:
        """Back to the initial value; a per-user entry is removed."""
        ...

    def entries(self, name: str) -> list[tuple[object, object]]:
        """The entries of a per-user store: `(user, value)`."""
        ...

    def version(self, name: str) -> int:
        """Changes whenever the store is written (by any run)."""
        ...

    def library(self, script: "CompiledScript") -> "Stores":
        """The stores of a library that the run's code uses (§5.5), in the same way (e.g. a test run's private
        copy)."""
        ...


@final
class NoStores:
    """For code that can't use stores (constant initializers)."""

    def get(self, name: str, user: Optional[object]) -> object:
        raise AssertionError(f"store `{name}` read without stores")

    def set(self, name: str, user: Optional[object], value: object) -> None:
        raise AssertionError(f"store `{name}` written without stores")

    def reset(self, name: str, user: Optional[object]) -> None:
        raise AssertionError(f"store `{name}` reset without stores")

    def entries(self, name: str) -> list[tuple[object, object]]:
        raise AssertionError(f"store `{name}` read without stores")

    def version(self, name: str) -> int:
        raise AssertionError(f"store `{name}` read without stores")

    def library(self, script: "CompiledScript") -> Stores:
        raise AssertionError(f"the stores of `{script.name}` used without stores")


@final
class Run:
    """What one run has used up (steps, call depth) and what it can use (stores, the budget and effects of the shared
    run infrastructure). Steps count down in `left`; the compiled code checks them inline, for speed."""

    __slots__ = (
        "budget",
        "context",
        "depth",
        "generation",
        "interval",
        "left",
        "max_depth",
        "max_steps",
        "no_yield",
        "spawns",
        "stores",
        "yield_at",
    )

    def __init__(
        self,
        *,
        budget: Optional[ExecutionBudget] = None,
        stores: Optional[Stores] = None,
        max_call_depth: int = MAX_CALL_DEPTH,
        yield_interval: int = YIELD_INTERVAL_STEPS,
        context: object = None,
        depth: int = 0,
        generation: int = 0,
    ) -> None:
        self.budget: Final = budget
        self.max_steps: Final = DEFAULT_MAX_STEPS if budget is None else budget.max_steps
        self.interval: Final = yield_interval
        self.left = self.max_steps
        self.yield_at = self.left - self.interval  # The next yield to the event loop, when `left` reaches it.
        # Called runs (`scripts.<name>`) start at their caller's call depth plus one, so call chains count against it.
        self.depth = depth
        self.generation: Final = generation  # 0 unless spawned: one more than the run that spawned it (§5.7).
        self.spawns = 0  # How many runs this run has spawned.
        self.max_depth: Final = max_call_depth
        self.stores: Final[Stores] = NoStores() if stores is None else stores
        self.context: Final = context  # For built-ins: e.g. the effects of the run (PR 13).
        self.no_yield = False  # While set, `pause()` doesn't let the rest of the bot run (§5.6 rule 1).

    @property
    def steps(self) -> int:
        return self.max_steps - self.left

    def out_of_steps(self, span: Optional[Span]) -> NoReturn:
        raise ScriptFailure(step_budget_exceeded_message(self.max_steps), span)

    def too_deep(self, span: Span) -> NoReturn:
        raise ScriptFailure(
            f"Functions called each other more than {self.max_depth} levels deep. Is there an endless recursion?",
            span,
        )

    def count(self, steps: int) -> None:
        """Counts steps of a built-in (elements created or visited, comparisons)."""
        self.left -= steps
        if self.left < 0:
            self.out_of_steps(None)

    async def pause(self) -> None:
        """Lets the rest of the bot run; called at yield points when `left` has reached `yield_at`."""
        self.yield_at = self.left - self.interval
        if not self.no_yield:
            await asyncio.sleep(0)
