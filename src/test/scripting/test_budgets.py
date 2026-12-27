"""Budgets and limits of compiled scripts (spec §7.3): steps, yields, call depth, and the timeout of the shared run
supervision."""

import asyncio
from typing import Final

import pytest

from chatbot2k.script_runs.budget import ExecutionBudget
from chatbot2k.script_runs.budget import step_budget_exceeded_message
from chatbot2k.script_runs.effects import UnavailableEffects
from chatbot2k.script_runs.runs import ScriptTimeoutError
from chatbot2k.script_runs.runs import supervise_run
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.runtime.run import Run
from test.scripting.fake_host import FakeHost
from test.scripting.fake_host import compiled_script


def fake_run(**kwargs: object) -> Run:
    return FakeHost().run(**kwargs)


def steps_of(source: str, arguments: tuple[object, ...] = ()) -> int:
    state: Final = fake_run()
    asyncio.run(compiled_script(source).run(state, arguments))
    return state.steps


def test_steps_count_statements_iterations_and_calls() -> None:
    assert steps_of('function main() { let a = 1; let b = a + 1; log("{b}"); }') == 3
    # The `for` statement, 3 iterations, 3 statements in the body.
    assert steps_of('function main() { for _ in 0..<3 { log("x"); } }') == 7
    # Two statements in `main`, one call, one statement in `f`.
    assert steps_of('function f() { log("x"); }\nfunction main() { f(); log("y"); }') == 4
    # Each lambda call counts, besides the elements the built-in counts.
    assert steps_of('function main() { log("{[1, 2].map(|x| x + 1):?}"); }') == 1 + 2 + 2


def test_the_step_budget_ends_endless_loops() -> None:
    script: Final = compiled_script(
        "function main() {\n    let mutable i = 0;\n    while i >= 0 {\n        i += 1;\n    }\n}\n"
    )
    state: Final = fake_run(budget=ExecutionBudget(max_steps=1_000))
    with pytest.raises(ScriptFailure) as caught:
        asyncio.run(script.run(state))
    assert caught.value.message == step_budget_exceeded_message(1_000)
    assert caught.value.span is not None and caught.value.span.start.line in (3, 4)


def test_the_step_budget_ends_exponential_code_without_loops() -> None:
    source: Final = "\n".join(
        [
            "function f0() ~> Int { 1 }",
            *(f"function f{i}() ~> Int {{ f{i - 1}() + f{i - 1}() }}" for i in range(1, 30)),
            'function main() { log("{f29()}"); }',
        ]
    )
    script: Final = compiled_script(source)
    assert not script.functions["f29"].suspends  # No loops, no recursion: synchronous, but still bounded.
    with pytest.raises(ScriptFailure) as caught:
        asyncio.run(script.run(fake_run()))
    assert caught.value.message == step_budget_exceeded_message(200_000)


def test_loops_yield_to_the_event_loop() -> None:
    script: Final = compiled_script('function main() { for _ in 0..<1000 { log("x"); } }')
    ticks: list[int] = []

    async def main() -> None:
        async def ticker() -> None:
            while True:
                ticks.append(1)
                await asyncio.sleep(0)

        task = asyncio.create_task(ticker())
        await asyncio.sleep(0)
        ticks.clear()
        await script.run(fake_run(yield_interval=20))
        task.cancel()

    asyncio.run(main())
    assert len(ticks) >= 50  # 2,001 steps, a yield every 20.


def test_a_run_of_synchronous_code_yields_once_before_it_starts() -> None:
    # Without a yield point, runs started at the same moment would run back to back without a break (#517).
    script: Final = compiled_script('function main() { log("x"); }')
    assert not script.functions["main"].suspends
    order: list[str] = []

    async def main() -> None:
        async def other() -> None:
            order.append("other")

        task = asyncio.create_task(other())
        await script.run(fake_run())
        order.append("script")
        await task

    asyncio.run(main())
    assert order == ["other", "script"]


def test_the_timeout_of_the_run_supervision_stops_a_running_script() -> None:
    script: Final = compiled_script("function main() {\n    while true {}\n}\n")
    budget: Final = ExecutionBudget(max_steps=10**12)

    async def execute() -> None:
        await script.run(fake_run(budget=budget))

    async def supervised() -> None:
        await supervise_run(execute, budget=budget, effects=UnavailableEffects(), timeout_seconds=0.05)  # pyright: ignore[reportArgumentType]

    with pytest.raises(ScriptTimeoutError):
        asyncio.run(supervised())


_DOWN: Final = """\
function down(n: Int) ~> Int { if n == 0 { 0 } else { 1 + down(n - 1) } }
function main(n: Int) { log("{down(n)}"); }
"""


def test_call_depth() -> None:
    script: Final = compiled_script(_DOWN)
    asyncio.run(script.run(fake_run(), [99]))  # 100 nested calls.
    with pytest.raises(ScriptFailure) as caught:
        asyncio.run(script.run(fake_run(), [100]))
    assert caught.value.message == (
        "Functions called each other more than 100 levels deep. Is there an endless recursion?"
    )
    assert caught.value.function == "down"
    assert len(caught.value.chain) == 101


def test_endless_recursion_ends_with_the_call_depth() -> None:
    script: Final = compiled_script('function f(n: Int) ~> Int { f(n + 1) }\nfunction main() { log("{f(0)}"); }\n')
    with pytest.raises(ScriptFailure) as caught:
        asyncio.run(script.run(fake_run()))
    assert caught.value.message.startswith("Functions called each other more than 100 levels deep")


def test_lambdas_count_for_the_call_depth() -> None:
    source: Final = """\
function f(n: Int) ~> Int { if n == 0 { 0 } else { [n].map(|x| f(x - 1)).sum() } }
function main(n: Int) { log("{f(n)}"); }
"""
    script: Final = compiled_script(source)
    asyncio.run(script.run(fake_run(), [49]))  # 50 functions and 49 lambdas.
    with pytest.raises(ScriptFailure):
        asyncio.run(script.run(fake_run(), [51]))
