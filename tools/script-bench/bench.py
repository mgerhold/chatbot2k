"""
Benchmark for the scripting engines under load (issues #328 and #517).

Runs K scripts at the same time and measures how late a ticker on the event loop wakes up
("event loop lag"). While a script blocks the event loop, nothing else of the bot runs: no chat,
no TTS, no overlay updates. Each scenario exists in the current language (engine `old`) and in the
new language (engine `v3`, the closure compiler of #491). See README.md next to this file.
"""

import argparse
import asyncio
import functools
import inspect
import statistics
import time
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from typing import Final
from typing import Optional
from typing import cast

from chatbot2k.app_state import AppState
from chatbot2k.script_runs.budget import ExecutionBudget
from chatbot2k.script_runs.effects import UnavailableEffects
from chatbot2k.script_runs.stores import AlwaysEmptyPersistentStore
from chatbot2k.scripting_engine import runner
from chatbot2k.scripting_engine.environment import ExecutionEnvironment
from chatbot2k.scripting_engine.lexer import Lexer
from chatbot2k.scripting_engine.parser import Parser


@dataclass(frozen=True)
class Scenario:
    description: str
    old: str  # In the current language.
    v3: str  # The same computation in the new language.


SCENARIOS: Final = {
    # 100 eased positions, e.g. for an animation: the script from the planning benchmark.
    "eased": Scenario(
        description="100 eased positions in a list comprehension / `map`",
        old="LET pos = for 0..<100 as i yeet 400 + 300 * (i / 100) * (i / 100) * (3 - 2 * (i / 100)); PRINT 'x';",
        v3="""\
function main() {
    let _ = (0..<100).to_list().map(|i| {
        let t = as<Float>(i) / 100.0;
        400.0 + 300.0 * t * t * (3.0 - 2.0 * t)
    });
    log("x");
}
""",
    ),
    # A larger computation: building, sorting with a comparison and folding 1,000 elements.
    "heavy": Scenario(
        description="builds 1,000 numbers, sorts them with a comparison and folds them",
        old=(
            "LET xs = for 0..<1000 as i yeet (i * 7919) % 1000; "
            + "LET sorted = sort(xs; a, b yeet a > b); "
            + "PRINT fold sorted as 0, acc, x with acc + x;"
        ),
        v3="""\
function main() {
    let xs = (0..<1000).to_list().map(|i| (i * 7919) % 1000);
    let sorted = xs.sort_by(|a, b| a > b);
    log("{sorted.fold(0, |acc, x| acc + x)}");
}
""",
    ),
    # A plain loop with arithmetic and a branch (the old language has no `for` statement, only `WHILE`).
    "loop": Scenario(
        description="a loop of 1,000 iterations with arithmetic and a branch",
        old=(
            "LET i = 0; LET total = 0; "
            + "WHILE i < 1000 { IF (i * 7) % 3 == 0 { total = total + i; } ELSE { total = total - 1; } i = i + 1; } "
            + "PRINT total;"
        ),
        v3="""\
function main() {
    let mutable total = 0;
    for i in 0..<1000 {
        if (i * 7) % 3 == 0 {
            total += i;
        } else {
            total -= 1;
        }
    }
    log("{total}");
}
""",
    ),
    # Building a text piece by piece in a loop.
    "strings": Scenario(
        description="builds a text of 300 parts in a loop",
        old="LET i = 0; LET s = ''; WHILE i < 300 { s = s + 'item ' + #i + ', '; i = i + 1; } PRINT s;",
        v3="""\
function main() {
    let mutable s = "";
    for i in 0..<300 {
        s += "item {i}, ";
    }
    log(s);
}
""",
    ),
}
ENGINES: Final = ("old", "v3")
TICK_SECONDS: Final = 0.016
LATE_SECONDS: Final = 0.020
TIMEOUT_SECONDS: Final = 600
APP_STATE: Final = cast(AppState, None)  # The scenarios don't need the app state.

type Runner = Callable[[], Awaitable[object]]


@dataclass(frozen=True)
class Options:
    max_running: Optional[int] = None
    yield_interval: Optional[int] = None


# The current engine.


async def _no_script_calls(script_name: str, *args: str, environment: ExecutionEnvironment) -> str:
    raise NotImplementedError


def _budget_options(yield_interval: Optional[int]) -> dict[str, Any]:
    """Arguments for `ExecutionBudget()`, if this version of the engine yields every few steps."""
    if yield_interval is None:
        return {}
    if "yield_interval" not in inspect.signature(ExecutionBudget).parameters:
        raise SystemExit("This version of the engine has no yield interval (--yield-interval).")
    return {"yield_interval": yield_interval}


def _run_script_options(max_running: Optional[int]) -> dict[str, Any]:
    """Extra arguments for `run_script()`, if this version of the engine has a concurrency cap."""
    if max_running is None:
        return {}
    limiter_type: Final = getattr(runner, "ScriptRunLimiter", None)
    if limiter_type is None or "limiter" not in inspect.signature(runner.run_script).parameters:
        raise SystemExit("This version of the engine has no concurrency cap (--max-running).")
    return {"limiter": limiter_type(max_running)}


def old_runner(source: str, options: Options) -> Runner:
    script: Final = Parser("!bench", Lexer(source).tokenize()).parse()
    budget_options: Final = _budget_options(options.yield_interval)
    run_script_options: Final = _run_script_options(options.max_running)

    async def run() -> object:
        return await runner.run_script(
            script,
            arguments=[],
            environment=ExecutionEnvironment(
                persistent_store=AlwaysEmptyPersistentStore(),
                effects=UnavailableEffects(),
                budget=ExecutionBudget(**budget_options),
            ),
            call_script=_no_script_calls,
            app_state=APP_STATE,
            timeout_seconds=TIMEOUT_SECONDS,
            **run_script_options,
        )

    return run


# The new engine (#491). Imported only when used, so that the benchmark also works with older versions.


def _v3_natives() -> object:
    """The built-ins the scenarios use. Until the real ones exist (#518), the benchmark brings its own, written like
    them: plain functions that count the elements they create or visit (and the comparisons of `sort_by`)."""
    from chatbot2k.scripting.runtime.run import Natives  # noqa: PLC0415
    from chatbot2k.scripting.runtime.run import Run  # noqa: PLC0415
    from chatbot2k.scripting.runtime.values import RangeValue  # noqa: PLC0415

    def log(run: Run, text: str) -> None:
        cast(list[str], run.context).append(text)  # Each run collects its output, like the old engine.

    def to_list(run: Run, range_: RangeValue) -> tuple[int, ...]:
        run.count(len(range_.range))
        return tuple(range_.range)

    def map_(run: Run, items: tuple[object, ...], function: Callable[[object], object]) -> tuple[object, ...]:
        run.count(len(items))
        return tuple(function(item) for item in items)

    def fold(
        run: Run, items: tuple[object, ...], initial: object, function: Callable[[object, object], object]
    ) -> object:
        run.count(len(items))
        result = initial
        for item in items:
            result = function(result, item)
        return result

    def sort_by(run: Run, items: tuple[object, ...], less: Callable[[object, object], bool]) -> tuple[object, ...]:
        def compare(a: object, b: object) -> int:
            run.count(1)
            return -1 if less(a, b) else 1 if less(b, a) else 0

        return tuple(sorted(items, key=functools.cmp_to_key(compare)))

    return Natives(
        functions={"log": log},
        methods={
            ("Range", "to_list"): to_list,
            ("List", "map"): map_,
            ("List", "fold"): fold,
            ("List", "sort_by"): sort_by,
        },
    )


def v3_runner(source: str, options: Options) -> Runner:
    from chatbot2k.script_runs.budget import DEFAULT_SCRIPT_RUN_LIMITER  # noqa: PLC0415
    from chatbot2k.script_runs.budget import ScriptRunLimiter  # noqa: PLC0415
    from chatbot2k.script_runs.runs import supervise_run  # noqa: PLC0415
    from chatbot2k.scripting.catalogue.triggers import TriggerKind  # noqa: PLC0415
    from chatbot2k.scripting.checker.declarations import CheckContext  # noqa: PLC0415
    from chatbot2k.scripting.checker.script import check_script  # noqa: PLC0415
    from chatbot2k.scripting.compiler.program import compile_script  # noqa: PLC0415
    from chatbot2k.scripting.parser import parse  # noqa: PLC0415
    from chatbot2k.scripting.runtime.run import YIELD_INTERVAL_STEPS  # noqa: PLC0415
    from chatbot2k.scripting.runtime.run import Natives  # noqa: PLC0415
    from chatbot2k.scripting.runtime.run import Run  # noqa: PLC0415

    parsed: Final = parse(source)
    if parsed.diagnostics:
        raise SystemExit(f"The scenario doesn't parse: {parsed.diagnostics}")
    check: Final = check_script(parsed.script, CheckContext.for_triggers([TriggerKind.COMMAND]))
    if check.diagnostics:
        raise SystemExit(f"The scenario doesn't check: {check.diagnostics}")
    result: Final = compile_script("bench", parsed.script, check, cast(Natives, _v3_natives()))
    script: Final = result.script
    if script is None:
        raise SystemExit(f"The scenario doesn't compile: {result.diagnostics}")
    limiter: Final = (
        DEFAULT_SCRIPT_RUN_LIMITER if options.max_running is None else ScriptRunLimiter(options.max_running)
    )
    yield_interval: Final = YIELD_INTERVAL_STEPS if options.yield_interval is None else options.yield_interval

    async def run() -> object:
        budget = ExecutionBudget()

        output: list[str] = []

        async def execute() -> str:
            await script.run(Run(budget=budget, yield_interval=yield_interval, context=output))
            return "".join(output)

        return await supervise_run(
            execute, budget=budget, effects=UnavailableEffects(), timeout_seconds=TIMEOUT_SECONDS, limiter=limiter
        )

    return run


RUNNERS: Final[dict[str, Callable[[str, Options], Runner]]] = {"old": old_runner, "v3": v3_runner}


def make_runner(engine: str, scenario: Scenario, options: Options) -> Runner:
    return RUNNERS[engine](scenario.old if engine == "old" else scenario.v3, options)


# Measuring.


def _percentile(sorted_values: Sequence[float], fraction: float) -> float:
    return sorted_values[min(len(sorted_values) - 1, int(len(sorted_values) * fraction))]


@dataclass(frozen=True)
class LoadResult:
    k: int
    wall_seconds: float
    runs: int
    lag_p50_ms: float
    lag_p99_ms: float
    lag_max_ms: float
    samples: int
    # Ticks that came more than 20 ms late (the target is a p99 below 20 ms).
    late_samples: int


async def single_run_ms(run: Runner, repetitions: int) -> float:
    """The median time of one run, without load."""
    for _ in range(min(5, repetitions)):  # Warm up.
        await run()
    durations: Final[list[float]] = []
    for _ in range(repetitions):
        started = time.perf_counter()
        await run()
        durations.append(time.perf_counter() - started)
    return statistics.median(durations) * 1000


async def load(run: Runner, *, k: int, runs: int, pause_seconds: float) -> LoadResult:
    """Runs `k` scripts at the same time, each `runs` times, and measures the event loop lag meanwhile."""
    lags: Final[list[float]] = []
    stop = asyncio.Event()

    async def ticker() -> None:
        while not stop.is_set():
            started = time.perf_counter()
            await asyncio.sleep(TICK_SECONDS)
            lags.append(time.perf_counter() - started - TICK_SECONDS)

    async def worker() -> None:
        for _ in range(runs):
            await run()
            await asyncio.sleep(pause_seconds)

    ticker_task: Final = asyncio.create_task(ticker())
    await asyncio.sleep(TICK_SECONDS * 3)
    started: Final = time.perf_counter()
    await asyncio.gather(*(worker() for _ in range(k)))
    wall: Final = time.perf_counter() - started
    stop.set()
    await ticker_task
    lags.sort()
    return LoadResult(
        k=k,
        wall_seconds=wall,
        runs=k * runs,
        lag_p50_ms=_percentile(lags, 0.5) * 1000,
        lag_p99_ms=_percentile(lags, 0.99) * 1000,
        lag_max_ms=lags[-1] * 1000,
        samples=len(lags),
        late_samples=sum(1 for lag in lags if lag > LATE_SECONDS),
    )


async def _main(arguments: argparse.Namespace) -> None:
    options: Final = Options(max_running=arguments.max_running, yield_interval=arguments.yield_interval)
    scenarios: Final = sorted(SCENARIOS) if arguments.scenario == "all" else [arguments.scenario]
    for name in scenarios:
        scenario = SCENARIOS[name]
        print(f"## Scenario '{name}': {scenario.description}")
        print()
        runners = {engine: make_runner(engine, scenario, options) for engine in arguments.engine}
        single = {engine: await single_run_ms(run, arguments.repetitions) for engine, run in runners.items()}
        for engine, ms in single.items():
            print(f"- `{engine}`: one run takes {ms:.3f} ms (median of {arguments.repetitions})")
        if len(single) == len(ENGINES):
            print(f"- `v3` is {single['old'] / single['v3']:.1f}x as fast as `old`")
        print()
        if not arguments.k:
            continue
        print("| engine | K | runs | wall | lag p50 | lag p99 | lag max | ticks | ticks > 20 ms |")
        print("|---|---|---|---|---|---|---|---|---|")
        for engine, run in runners.items():
            for k in arguments.k:
                result = await load(run, k=k, runs=arguments.runs, pause_seconds=arguments.pause_ms / 1000)
                print(
                    f"| {engine} | {result.k} | {result.runs} | {result.wall_seconds:.2f} s "
                    + f"| {result.lag_p50_ms:.1f} ms | {result.lag_p99_ms:.1f} ms | {result.lag_max_ms:.1f} ms "
                    + f"| {result.samples} | {result.late_samples} |"
                )
        print()


def main(argv: Optional[Sequence[str]] = None) -> None:
    parser: Final = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--scenario", choices=[*sorted(SCENARIOS), "all"], default="eased")
    parser.add_argument(
        "--engine", choices=ENGINES, nargs="+", default=list(ENGINES), help="engines to measure (default: old v3)"
    )
    parser.add_argument(
        "--k",
        type=int,
        nargs="*",
        default=[10, 50, 200],
        help="numbers of concurrent scripts (default: 10 50 200; none: only time single runs)",
    )
    parser.add_argument("--runs", type=int, default=10, help="runs per concurrent script (default: 10)")
    parser.add_argument("--pause-ms", type=float, default=50, help="pause between the runs of a script (default: 50)")
    parser.add_argument("--repetitions", type=int, default=50, help="runs to time a single run (default: 50)")
    parser.add_argument("--max-running", type=int, default=None, help="concurrency cap instead of the engine's default")
    parser.add_argument(
        "--yield-interval", type=int, default=None, help="steps between yields instead of the engine's default"
    )
    asyncio.run(_main(parser.parse_args(argv)))


if __name__ == "__main__":
    main()
