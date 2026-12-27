"""A fake host for running compiled scripts in tests: a few stub built-ins (the real ones come with PR 12/13), stores in
a dict, and helpers that parse, check, compile and run a source."""

import asyncio
from collections.abc import Callable
from collections.abc import Sequence
from typing import Any
from typing import Final
from typing import Optional

from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.script import check_script
from chatbot2k.scripting.checker.types import INT
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.compiler.program import CompiledScript
from chatbot2k.scripting.compiler.program import CompileResult
from chatbot2k.scripting.compiler.program import compile_script
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.runtime.run import Native
from chatbot2k.scripting.runtime.run import Natives
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.values import NONE
from chatbot2k.scripting.runtime.values import Timestamp
from chatbot2k.scripting.runtime.values import optional_value

NOW: Final = Timestamp(1_766_671_387_000)  # 2025-12-25 14:03:07 UTC


class FakeStores:
    def __init__(self, initial: dict[str, object]) -> None:
        self.values: Final[dict[str, object]] = dict(initial)
        self.per_user: Final[dict[tuple[str, object], object]] = {}
        self.initial: Final = initial

    def get(self, name: str, user: Optional[object]) -> object:
        if user is None:
            return self.values[name]
        return self.per_user.get((name, user), self.initial[name])

    def set(self, name: str, user: Optional[object], value: object) -> None:
        if user is None:
            self.values[name] = value
        else:
            self.per_user[(name, user)] = value


class FakeHost:
    """Records what the stub built-ins did."""

    def __init__(self) -> None:
        self.output: Final[list[str]] = []  # `log`, `chat.send` and `chat.reply`, in order.
        self.waited: Final[list[int]] = []  # The milliseconds of each `time.wait`.

    def natives(self, extra: Optional[dict[str, Native]] = None) -> Natives:
        def say(_run: Run, text: str) -> None:
            self.output.append(text)

        async def wait(_run: Run, duration: Any) -> None:  # noqa: ANN401
            self.waited.append(duration.ms)
            await asyncio.sleep(0)

        def parse_value(_run: Run, type_: Type, text: str) -> object:
            if type_ != INT:
                raise NotImplementedError
            try:
                return int(text.strip())
            except ValueError:
                return NONE

        def now(_run: Run) -> Timestamp:
            return NOW

        functions: Final[dict[str, Native]] = {
            "log": say,
            "chat.send": say,
            "chat.reply": say,
            "time.now": now,
            "time.wait": wait,
            "parse": parse_value,
            **(extra or {}),
        }
        return Natives(functions=functions, methods=METHODS)


def _map(run: Run, items: tuple[object, ...], function: Callable[[object], object]) -> tuple[object, ...]:
    run.count(len(items))
    return tuple(function(item) for item in items)


def _fold(run: Run, items: tuple[object, ...], initial: object, function: Callable[[object, object], object]) -> object:
    run.count(len(items))
    result = initial
    for item in items:
        result = function(result, item)
    return result


def _sum(_run: Run, items: tuple[int, ...]) -> int:
    return sum(items)


def _is_empty(_run: Run, items: tuple[object, ...]) -> bool:
    return not items


def _length(_run: Run, items: tuple[object, ...]) -> int:
    return len(items)


def _first(_run: Run, items: tuple[object, ...]) -> object:
    return optional_value(items[0]) if items else NONE


def _clamp(_run: Run, n: int, low: int, high: int) -> int:
    return max(low, min(high, n))


def _upper(_run: Run, text: str) -> str:
    return text.upper()


def _split(_run: Run, text: str, separator: str) -> tuple[str, ...]:
    return tuple(text.split(separator))


METHODS: Final[dict[tuple[str, str], Native]] = {
    ("List", "map"): _map,
    ("List", "fold"): _fold,
    ("List", "sum"): _sum,
    ("List", "is_empty"): _is_empty,
    ("List", "length"): _length,
    ("List", "first"): _first,
    ("Int", "clamp"): _clamp,
    ("String", "upper"): _upper,
    ("String", "split"): _split,
}


def compiled(
    source: str,
    kinds: Optional[list[TriggerKind]] = None,
    host: Optional[FakeHost] = None,
    extra: Optional[dict[str, Native]] = None,
) -> CompileResult:
    """Parses, checks (both must succeed) and compiles `source`, by default as a command script."""
    parsed: Final = parse(source)
    if parsed.diagnostics:
        raise AssertionError(parsed.diagnostics)
    context: Final = CheckContext.for_triggers([TriggerKind.COMMAND] if kinds is None else kinds)
    check: Final = check_script(parsed.script, context)
    if check.diagnostics:
        raise AssertionError(check.diagnostics)
    return compile_script("test", parsed.script, check, (host or FakeHost()).natives(extra))


def compiled_script(source: str, host: Optional[FakeHost] = None, **kwargs: Any) -> CompiledScript:  # noqa: ANN401
    result: Final = compiled(source, host=host, **kwargs)
    if result.script is None:
        raise AssertionError(result.diagnostics)
    return result.script


def run(  # noqa: PLR0913
    source: str,
    arguments: Sequence[object] = (),
    *,
    function: str = "main",
    host: Optional[FakeHost] = None,
    run_state: Optional[Run] = None,
    stores: Optional[FakeStores] = None,
    extra: Optional[dict[str, Native]] = None,
) -> object:
    """Runs `function` of `source` and returns its value."""
    script: Final = compiled_script(source, host, extra=extra)
    state: Final = run_state or Run(stores=stores or FakeStores(dict(script.store_initial_values)))
    return asyncio.run(script.run(state, arguments, function))


def output(source: str, arguments: Sequence[object] = (), **kwargs: Any) -> list[str]:  # noqa: ANN401
    """What `main` of `source` logged and sent."""
    host: Final = FakeHost()
    run(source, arguments, host=host, **kwargs)
    return host.output


def failure(source: str, arguments: Sequence[object] = (), **kwargs: Any) -> ScriptFailure:  # noqa: ANN401
    """The error that fails the run of `source`."""
    try:
        run(source, arguments, **kwargs)
    except ScriptFailure as error:
        return error
    raise AssertionError("the run didn't fail")
