"""Smoke test of the script benchmark (`tools/script-bench/`, #517): every scenario runs and computes what it should,
and the load measurement works with a tiny load."""

import asyncio
import importlib.util
from pathlib import Path
from types import ModuleType
from typing import Any
from typing import Final

import pytest

_ROOT: Final = Path(__file__).resolve().parents[2]


def _bench() -> ModuleType:
    spec: Final = importlib.util.spec_from_file_location("script_bench", _ROOT / "tools" / "script-bench" / "bench.py")
    assert spec is not None and spec.loader is not None
    module: Final = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BENCH: Final[Any] = _bench()


def _loop_total() -> int:
    total = 0
    for i in range(1000):
        total += i if (i * 7) % 3 == 0 else -1
    return total


# What each scenario logs, computed in Python.
_EXPECTED: Final = {
    "eased": "x",
    "heavy": str(sum((i * 7919) % 1000 for i in range(1000))),
    "loop": str(_loop_total()),
    "strings": "".join(f"item {i}, " for i in range(300)),
}


@pytest.mark.parametrize("name", sorted(BENCH.SCENARIOS))
def test_every_scenario_computes_what_it_should(name: str) -> None:
    run: Final = BENCH.make_runner(BENCH.SCENARIOS[name], BENCH.Options())
    assert asyncio.run(run()) == _EXPECTED[name]


def test_the_benchmark_runs_with_a_tiny_load(capsys: pytest.CaptureFixture[str]) -> None:
    BENCH.main(["--scenario", "all", "--k", "2", "--runs", "1", "--pause-ms", "0", "--repetitions", "1"])
    printed: Final = capsys.readouterr().out
    for name in BENCH.SCENARIOS:
        assert f"## Scenario '{name}'" in printed
    assert "| 2 | 2 |" in printed
    assert "One run takes" in printed


def test_the_yield_interval_can_be_chosen() -> None:
    BENCH.main(["--scenario", "loop", "--k", "--repetitions", "1", "--yield-interval", "50"])
