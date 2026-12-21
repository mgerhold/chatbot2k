"""
Benchmark for the scripting engine under load (issue #328).

Runs K scripts at the same time and measures how late a ticker on the event loop wakes up
("event loop lag"). While a script blocks the event loop, nothing else of the bot runs: no chat,
no TTS, no overlay updates. See README.md next to this file.
"""

import argparse
import asyncio
import inspect
import statistics
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from typing import Final
from typing import cast

from chatbot2k.app_state import AppState
from chatbot2k.scripting_engine import runner
from chatbot2k.scripting_engine.environment import ExecutionBudget
from chatbot2k.scripting_engine.environment import ExecutionEnvironment
from chatbot2k.scripting_engine.environment import UnavailableEffects
from chatbot2k.scripting_engine.lexer import Lexer
from chatbot2k.scripting_engine.parser import Parser
from chatbot2k.scripting_engine.stores import AlwaysEmptyPersistentStore
from chatbot2k.scripting_engine.types.ast import Script

SCENARIOS: Final = {
    # 100 eased positions, e.g. for an animation: the script from the planning benchmark.
    "eased": "LET pos = for 0..<100 as i yeet 400 + 300 * (i / 100) * (i / 100) * (3 - 2 * (i / 100)); PRINT 'x';",
    # A larger computation: building, sorting with a comparison and folding 1,000 elements.
    "heavy": (
        "LET xs = for 0..<1000 as i yeet (i * 7919) % 1000; "
        + "LET sorted = sort(xs; a, b yeet a > b); "
        + "PRINT fold sorted as 0, acc, x with acc + x;"
    ),
}
TICK_SECONDS: Final = 0.016
LATE_SECONDS: Final = 0.020
APP_STATE: Final = cast(AppState, None)  # The scenarios don't need the app state.


async def _no_script_calls(script_name: str, *args: str, environment: ExecutionEnvironment) -> str:
    raise NotImplementedError


def _parse(source: str) -> Script:
    return Parser("!bench", Lexer(source).tokenize()).parse()


def _budget_options(yield_interval: int | None) -> dict[str, Any]:
    """Arguments for `ExecutionBudget()`, if this version of the engine yields every few steps."""
    if yield_interval is None:
        return {}
    if "yield_interval" not in inspect.signature(ExecutionBudget).parameters:
        raise SystemExit("This version of the engine has no yield interval (--yield-interval).")
    return {"yield_interval": yield_interval}


@dataclass(frozen=True)
class Options:
    run_script: dict[str, Any]
    budget: dict[str, Any]


async def _run(script: Script, options: Options) -> None:
    await runner.run_script(
        script,
        arguments=[],
        environment=ExecutionEnvironment(
            persistent_store=AlwaysEmptyPersistentStore(),
            effects=UnavailableEffects(),
            budget=ExecutionBudget(**options.budget),
        ),
        call_script=_no_script_calls,
        app_state=APP_STATE,
        timeout_seconds=600,
        **options.run_script,
    )


def _run_script_options(max_running: int | None) -> dict[str, Any]:
    """Extra arguments for `run_script()`, if this version of the engine has a concurrency cap."""
    if max_running is None:
        return {}
    limiter_type: Final = getattr(runner, "ScriptRunLimiter", None)
    if limiter_type is None or "limiter" not in inspect.signature(runner.run_script).parameters:
        raise SystemExit("This version of the engine has no concurrency cap (--max-running).")
    return {"limiter": limiter_type(max_running)}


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


async def _single_run_ms(script: Script, options: Options, repetitions: int) -> float:
    for _ in range(5):  # Warm up.
        await _run(script, options)
    durations: Final[list[float]] = []
    for _ in range(repetitions):
        started = time.perf_counter()
        await _run(script, options)
        durations.append(time.perf_counter() - started)
    return statistics.median(durations) * 1000


async def _load(script: Script, options: Options, *, k: int, runs: int, pause_seconds: float) -> LoadResult:
    lags: Final[list[float]] = []
    stop = asyncio.Event()

    async def ticker() -> None:
        while not stop.is_set():
            started = time.perf_counter()
            await asyncio.sleep(TICK_SECONDS)
            lags.append(time.perf_counter() - started - TICK_SECONDS)

    async def worker() -> None:
        for _ in range(runs):
            await _run(script, options)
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
    script: Final = _parse(SCENARIOS[arguments.scenario])
    options: Final = Options(
        run_script=_run_script_options(arguments.max_running), budget=_budget_options(arguments.yield_interval)
    )
    single_ms: Final = await _single_run_ms(script, options, arguments.repetitions)
    print(f"Scenario '{arguments.scenario}': one run takes {single_ms:.2f} ms (median of {arguments.repetitions}).")
    print()
    print("| K | runs | wall | lag p50 | lag p99 | lag max | ticks | ticks > 20 ms |")
    print("|---|---|---|---|---|---|---|---|")
    for k in arguments.k:
        result = await _load(script, options, k=k, runs=arguments.runs, pause_seconds=arguments.pause_ms / 1000)
        print(
            f"| {result.k} | {result.runs} | {result.wall_seconds:.2f} s | {result.lag_p50_ms:.1f} ms "
            + f"| {result.lag_p99_ms:.1f} ms | {result.lag_max_ms:.1f} ms | {result.samples} | {result.late_samples} |"
        )


def main() -> None:
    parser: Final = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--scenario", choices=sorted(SCENARIOS), default="eased")
    parser.add_argument(
        "--k", type=int, nargs="+", default=[10, 50, 200], help="numbers of concurrent scripts (default: 10 50 200)"
    )
    parser.add_argument("--runs", type=int, default=10, help="runs per concurrent script (default: 10)")
    parser.add_argument("--pause-ms", type=float, default=50, help="pause between the runs of a script (default: 50)")
    parser.add_argument("--repetitions", type=int, default=50, help="runs to time a single run (default: 50)")
    parser.add_argument("--max-running", type=int, default=None, help="concurrency cap instead of the engine's default")
    parser.add_argument(
        "--yield-interval", type=int, default=None, help="steps between yields instead of the engine's default"
    )
    asyncio.run(_main(parser.parse_args()))


if __name__ == "__main__":
    main()
