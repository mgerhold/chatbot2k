"""Runtime errors (spec §7.5): a bug in a script fails its run with a message that names the script, the line and
column, and the chain of function calls."""

from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting.source import Span


@final
class ScriptFailure(Exception):
    """Fails the run. Built-ins raise it without a position; the compiled code adds the position of the call and, as
    the error leaves each function, the call chain."""

    def __init__(self, message: str, span: Optional[Span] = None) -> None:
        super().__init__(message)
        self.message: Final = message
        self.span = span
        self.script: Optional[str] = None
        self.function: Optional[str] = None  # The function in which it happened (lambdas belong to their function).
        self.chain: Final[list[tuple[str, Span]]] = []  # The calls it left: (calling function, call), innermost first.

    def leaving(self, function: str, caller: str, call: Span) -> None:
        """The error leaves `function`, which `caller` called at `call`."""
        if self.function is None:
            self.function = function
        self.chain.append((caller, call))

    def __str__(self) -> str:
        where: Final[list[str]] = []
        if self.script is not None:
            where.append(f"script `{self.script}`")
        if self.span is not None:
            where.append(f"line {self.span.start.line}, column {self.span.start.column}")
        if self.function is not None:
            where.append(f"in `{self.function}`")
        where.extend(
            f"called from `{caller}` at line {call.start.line}, column {call.start.column}"
            for caller, call in self.chain
        )
        return f"{self.message} ({', '.join(where)})" if where else self.message
