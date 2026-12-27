"""A fake host for running compiled scripts in tests: the real pure built-ins (PR 12) with a fake clock, seeded random
numbers and recorded output, stub effects (until PR 13), stores in a dict, and helpers that parse, check, compile and
run a source."""

import asyncio
from collections.abc import Sequence
from random import Random
from typing import Any
from typing import Final
from typing import Optional

from chatbot2k.moderation.checks import Verdict
from chatbot2k.scripting.builtins import pure_natives
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.script import check_script
from chatbot2k.scripting.compiler.program import CompiledScript
from chatbot2k.scripting.compiler.program import CompileResult
from chatbot2k.scripting.compiler.program import compile_script
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.runtime.run import Native
from chatbot2k.scripting.runtime.run import Natives
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.values import Timestamp
from chatbot2k.tts.types import TtsLanguage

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
    """The host of test runs (see `chatbot2k.scripting.builtins.host`): records what the built-ins did."""

    def __init__(self, *, seed: int = 0) -> None:
        self.output: Final[list[str]] = []  # `log`, `chat.send` and `chat.reply`, in order.
        self.waited: Final[list[int]] = []  # The milliseconds of each `time.wait`.
        self.now = NOW.ms
        self.random: Final = Random(seed)  # noqa: S311 (not for security)
        self.verdicts: Final[dict[str, Verdict]] = {}  # `text.check`: allowed unless listed.
        self.languages: Final[dict[str, TtsLanguage]] = {}  # `text.language`: English unless listed.
        self.names: Final[dict[str, set[str]]] = {}  # The managed names by name type (`"Asset"`, …).

    def now_ms(self) -> int:
        return self.now

    def log(self, text: str) -> None:
        self.output.append(text)

    def check_text(self, text: str) -> Verdict:
        return self.verdicts.get(text, Verdict.ALLOWED)

    def detect_language(self, text: str) -> TtsLanguage:
        return self.languages.get(text, TtsLanguage.ENGLISH)

    def name_exists(self, kind: str, name: str) -> bool:
        return name in self.names.get(kind, set())

    async def wait(self, ms: int) -> None:
        self.waited.append(ms)
        await asyncio.sleep(0)

    def natives(self, extra: Optional[dict[str, Native]] = None) -> Natives:
        """The real built-ins of PR 12, plus stubs of `chat.send` and `chat.reply` (until PR 13)."""

        def say(_run: Run, text: str) -> None:
            self.output.append(text)

        return pure_natives({"chat.send": say, "chat.reply": say, **(extra or {})})

    def run(self, **kwargs: Any) -> Run:  # noqa: ANN401
        """A `Run` with this host."""
        return Run(context=self, **kwargs)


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
    host_: Final = host or FakeHost()
    script: Final = compiled_script(source, host_, extra=extra)
    state: Final = run_state or host_.run(stores=stores or FakeStores(dict(script.store_initial_values)))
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
