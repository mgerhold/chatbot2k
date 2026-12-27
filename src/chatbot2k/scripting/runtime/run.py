"""The state of one run of compiled code, and the interfaces it uses: built-ins and stores.

**Calling convention of built-ins** (implemented in PR 12/13): a namespace function or free built-in is registered by
its qualified name (`"chat.send"`, `"log"`), a method by its receiver's type name and its name (`("List", "map")`),
and `parse<T>` as `"parse"` (called with the target type before the text). The implementation is called as
`f(run, *arguments)` (a method with the receiver first), with every parameter filled in (the compiler supplies omitted
defaults). It may be a plain function or an `async def` (waiting built-ins must be; methods are always plain
functions). A lambda argument arrives as a plain Python callable `f(*arguments) -> value` that counts its own steps.
A built-in fails the run by raising `ScriptFailure(message)`; the compiled code adds the position. Built-ins that
create or visit many elements count them with `run.count(n)`.
"""

import asyncio
from collections.abc import Callable
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from typing import Final
from typing import NoReturn
from typing import Optional
from typing import Protocol
from typing import final

from chatbot2k.script_runs.budget import DEFAULT_MAX_STEPS
from chatbot2k.script_runs.budget import ExecutionBudget
from chatbot2k.script_runs.budget import step_budget_exceeded_message
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.source import Span

# How deeply functions and lambdas may call each other (§7.3).
MAX_CALL_DEPTH: Final = 100
# Steps between two yields to the event loop at yield points (§7.3). Tuned with `tools/script-bench/` (see its README):
# compiled code takes well below 1 µs per step, so 200 steps block the event loop for about 0.1 ms, and yielding more
# often costs measurable time (about 2 µs per yield). The old engine's interval (`ExecutionBudget.yield_interval`) is
# much shorter because its steps are about 30 times as slow; it doesn't apply here.
YIELD_INTERVAL_STEPS: Final = 200

type Native = Callable[..., object]


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Natives:
    """The implementations of built-ins, bound when a script is compiled."""

    functions: Mapping[str, Native] = field(default_factory=dict[str, Native])
    methods: Mapping[tuple[str, str], Native] = field(default_factory=dict[tuple[str, str], Native])


class Stores(Protocol):
    """The run's access to the script's stores (PR 15 provides the real ones). Synchronous, so a read-change-write
    without waiting in between is atomic."""

    def get(self, name: str, user: Optional[object]) -> object: ...  # `user` only for a `per User` store.

    def set(self, name: str, user: Optional[object], value: object) -> None: ...


@final
class NoStores:
    """For code that can't use stores (constant initializers)."""

    def get(self, name: str, user: Optional[object]) -> object:
        raise AssertionError(f"store `{name}` read without stores")

    def set(self, name: str, user: Optional[object], value: object) -> None:
        raise AssertionError(f"store `{name}` written without stores")


@final
class Run:
    """What one run has used up (steps, call depth) and what it can use (stores, the budget and effects of the shared
    run infrastructure). Steps count down in `left`; the compiled code checks them inline, for speed."""

    __slots__ = ("budget", "context", "depth", "interval", "left", "max_depth", "max_steps", "stores", "yield_at")

    def __init__(
        self,
        *,
        budget: Optional[ExecutionBudget] = None,
        stores: Optional[Stores] = None,
        max_call_depth: int = MAX_CALL_DEPTH,
        yield_interval: int = YIELD_INTERVAL_STEPS,
        context: object = None,
    ) -> None:
        self.budget: Final = budget
        self.max_steps: Final = DEFAULT_MAX_STEPS if budget is None else budget.max_steps
        self.interval: Final = yield_interval
        self.left = self.max_steps
        self.yield_at = self.left - self.interval  # The next yield to the event loop, when `left` reaches it.
        self.depth = 0
        self.max_depth: Final = max_call_depth
        self.stores: Final[Stores] = NoStores() if stores is None else stores
        self.context: Final = context  # For built-ins: e.g. the effects of the run (PR 13).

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
        await asyncio.sleep(0)
