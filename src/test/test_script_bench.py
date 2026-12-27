"""Smoke test of the script benchmark (`tools/script-bench/`, #517): every scenario runs in both engines, gives the same
output in both, and the load measurement works with a tiny load."""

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


@pytest.mark.parametrize("name", sorted(BENCH.SCENARIOS))
def test_both_engines_compute_the_same(name: str) -> None:
    scenario: Final = BENCH.SCENARIOS[name]

    async def outputs() -> list[object]:
        return [await BENCH.make_runner(engine, scenario, BENCH.Options())() for engine in BENCH.ENGINES]

    old, v3 = asyncio.run(outputs())
    assert old == v3


def test_the_benchmark_runs_with_a_tiny_load(capsys: pytest.CaptureFixture[str]) -> None:
    BENCH.main(["--scenario", "all", "--k", "2", "--runs", "1", "--pause-ms", "0", "--repetitions", "1"])
    printed: Final = capsys.readouterr().out
    for name in BENCH.SCENARIOS:
        assert f"## Scenario '{name}'" in printed
    assert "| old | 2 | 2 |" in printed
    assert "| v3 | 2 | 2 |" in printed
    assert "as fast as `old`" in printed


def test_the_yield_interval_can_be_chosen() -> None:
    BENCH.main(["--scenario", "loop", "--engine", "v3", "--k", "--repetitions", "1", "--yield-interval", "50"])
