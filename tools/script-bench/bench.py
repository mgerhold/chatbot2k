"""
Benchmark for the scripting engine under load (issues #328 and #517).

Runs K scripts at the same time and measures how late a ticker on the event loop wakes up
("event loop lag"). While a script blocks the event loop, nothing else of the bot runs: no chat,
no TTS, no overlay updates. See README.md next to this file.
"""

import argparse
import asyncio
import random
import statistics
import time
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from typing import Final
from typing import Optional

from chatbot2k.script_runs.budget import DEFAULT_SCRIPT_RUN_LIMITER
from chatbot2k.script_runs.budget import ExecutionBudget
from chatbot2k.script_runs.budget import ScriptRunLimiter
from chatbot2k.script_runs.effects import UnavailableEffects
from chatbot2k.script_runs.runs import supervise_run
from chatbot2k.scripting.builtins import pure_natives
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.script import check_script
from chatbot2k.scripting.compiler.program import compile_script
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.runtime.run import YIELD_INTERVAL_STEPS
from chatbot2k.scripting.runtime.run import Run


@dataclass(frozen=True)
class Scenario:
    description: str
    source: str


SCENARIOS: Final = {
    # 100 eased positions, e.g. for an animation: the script from the planning benchmark.
    "eased": Scenario(
        description="100 eased positions with `map`",
        source="""\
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
        source="""\
function main() {
    let xs = (0..<1000).to_list().map(|i| (i * 7919) % 1000);
    let sorted = xs.sort_by(|a, b| a > b);
    log("{sorted.fold(0, |acc, x| acc + x)}");
}
""",
    ),
    # A plain loop with arithmetic and a branch.
    "loop": Scenario(
        description="a loop of 1,000 iterations with arithmetic and a branch",
        source="""\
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
        source="""\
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
TICK_SECONDS: Final = 0.016
LATE_SECONDS: Final = 0.020
TIMEOUT_SECONDS: Final = 600

type Runner = Callable[[], Awaitable[object]]


@dataclass(frozen=True)
class Options:
    max_running: Optional[int] = None
    yield_interval: Optional[int] = None


class _Host:
    """The host of a benchmark run (see `chatbot2k.scripting.builtins.host`): it collects the output of `log`. The
    scenarios use no other host service."""

    def __init__(self) -> None:
        self.output: Final[list[str]] = []
        self.random: Final = random.Random(0)  # noqa: S311 (not for security)

    def now_ms(self) -> int:
        return int(time.time() * 1000)

    def log(self, text: str) -> None:
        self.output.append(text)

    def check_text(self, text: str) -> Any:  # noqa: ANN401
        raise NotImplementedError

    def detect_language(self, text: str) -> Any:  # noqa: ANN401
        raise NotImplementedError

    def name_exists(self, kind: str, name: str) -> bool:
        return False

    async def wait(self, ms: int) -> None:
        await asyncio.sleep(ms / 1000)


def make_runner(scenario: Scenario, options: Options) -> Runner:
    parsed: Final = parse(scenario.source)
    if parsed.diagnostics:
        raise SystemExit(f"The scenario doesn't parse: {parsed.diagnostics}")
    check: Final = check_script(parsed.script, CheckContext.for_triggers([TriggerKind.COMMAND]))
    if check.diagnostics:
        raise SystemExit(f"The scenario doesn't check: {check.diagnostics}")
    result: Final = compile_script("bench", parsed.script, check, pure_natives())
    script: Final = result.script
    if script is None:
        raise SystemExit(f"The scenario doesn't compile: {result.diagnostics}")
    limiter: Final = (
        DEFAULT_SCRIPT_RUN_LIMITER if options.max_running is None else ScriptRunLimiter(options.max_running)
    )
    yield_interval: Final = YIELD_INTERVAL_STEPS if options.yield_interval is None else options.yield_interval

    async def run() -> object:
        budget = ExecutionBudget()

        host = _Host()

        async def execute() -> str:
            await script.run(Run(budget=budget, yield_interval=yield_interval, context=host))
            return "".join(host.output)

        return await supervise_run(
            execute, budget=budget, effects=UnavailableEffects(), timeout_seconds=TIMEOUT_SECONDS, limiter=limiter
        )

    return run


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
        run = make_runner(scenario, options)
        ms = await single_run_ms(run, arguments.repetitions)
        print(f"One run takes {ms:.3f} ms (median of {arguments.repetitions}).")
        print()
        if not arguments.k:
            continue
        print("| K | runs | wall | lag p50 | lag p99 | lag max | ticks | ticks > 20 ms |")
        print("|---|---|---|---|---|---|---|---|")
        for k in arguments.k:
            result = await load(run, k=k, runs=arguments.runs, pause_seconds=arguments.pause_ms / 1000)
            print(
                f"| {result.k} | {result.runs} | {result.wall_seconds:.2f} s "
                + f"| {result.lag_p50_ms:.1f} ms | {result.lag_p99_ms:.1f} ms | {result.lag_max_ms:.1f} ms "
                + f"| {result.samples} | {result.late_samples} |"
            )
        print()


def main(argv: Optional[Sequence[str]] = None) -> None:
    parser: Final = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--scenario", choices=[*sorted(SCENARIOS), "all"], default="eased")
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
