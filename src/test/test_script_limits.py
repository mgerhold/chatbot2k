"""Tests for the engine's protection against long or many concurrent scripts (#328): yielding inside loops, the step
budget, the call depth and the concurrency cap."""

import asyncio
import time
from typing import Final
from typing import Optional
from typing import final
from typing import override

import pytest

from chatbot2k.moderation.reviews import ReviewDecision
from chatbot2k.scripting_engine.environment import Effects
from chatbot2k.scripting_engine.environment import ExecutionBudget
from chatbot2k.scripting_engine.environment import ExecutionEnvironment
from chatbot2k.scripting_engine.environment import Redemption
from chatbot2k.scripting_engine.environment import RedemptionContext
from chatbot2k.scripting_engine.environment import ScriptRunLimiter
from chatbot2k.scripting_engine.environment import TtsSayOutcome
from chatbot2k.scripting_engine.environment import UnavailableEffects
from chatbot2k.scripting_engine.environment import step_budget_exceeded_message
from chatbot2k.scripting_engine.lexer import Lexer
from chatbot2k.scripting_engine.parser import Parser
from chatbot2k.scripting_engine.runner import run_script
from chatbot2k.scripting_engine.types.ast import Script
from chatbot2k.scripting_engine.types.execution_error import ExecutionError
from chatbot2k.tts.types import TtsLanguage
from test.mock_store import MockStore
from test.test_execution import _app_state  # type: ignore[reportPrivateUsage]

_REDEMPTION: Final = Redemption(
    redemption_id="redemption-1",
    reward_id="reward-1",
    reward_title="Read my message",
    cost=500,
    user_id="1234",
    user_login="some_viewer",
    user_display_name="Some_Viewer",
    user_input="Hello, stream!",
)


def _parse(source: str, name: str = "!command") -> Script:
    return Parser(name, Lexer(source).tokenize()).parse()


def _environment(budget: ExecutionBudget, effects: Optional[Effects] = None) -> ExecutionEnvironment:
    return ExecutionEnvironment(
        persistent_store=MockStore(),
        effects=UnavailableEffects() if effects is None else effects,
        budget=budget,
        # 'tts_say' is only available in reward scripts.
        redemption=RedemptionContext(_REDEMPTION),
    )


async def _calls_itself(script_name: str, *args: str, environment: ExecutionEnvironment) -> str:
    output: Final = await _parse("PRINT 'again'();", script_name).execute(
        list(args), environment=environment, call_script=_calls_itself, app_state=_app_state()
    )
    return "" if output is None else output


async def _execute(source: str, budget: ExecutionBudget) -> Optional[str]:
    return await _parse(source).execute(
        [], environment=_environment(budget), call_script=_calls_itself, app_state=_app_state()
    )


# region Yielding


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "source",
    [
        "LET xs = for 0..<200 as i yeet i * 2; PRINT 'done';",
        "PRINT fold 0..<200 as 0, acc, x with acc + x;",
        "LET xs = sort(for 0..<60 as i yeet (i * 37) % 60; a, b yeet a < b); PRINT 'done';",
    ],
    ids=["comprehension", "fold", "sort"],
)
async def test_loops_let_other_tasks_run(source: str) -> None:
    # The script is a single statement, so the yields between statements alone wouldn't let the ticker run.
    ticks = 0
    finished = False

    async def ticker() -> None:
        nonlocal ticks
        while not finished:
            ticks += 1
            await asyncio.sleep(0)

    ticker_task: Final = asyncio.create_task(ticker())
    await asyncio.sleep(0)
    ticks_before: Final = ticks
    await _execute(source, ExecutionBudget(yield_interval=10))
    finished = True
    await ticker_task
    assert ticks - ticks_before >= 10


@pytest.mark.asyncio
async def test_a_huge_yield_interval_does_not_yield() -> None:
    budget: Final = ExecutionBudget(yield_interval=1_000_000)
    ticks = 0

    async def ticker() -> None:
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0)

    ticker_task: Final = asyncio.create_task(ticker())
    await asyncio.sleep(0)
    ticks_before: Final = ticks
    await _execute("LET xs = for 0..<200 as i yeet i * 2; PRINT 'done';", budget)
    ticker_task.cancel()
    assert ticks == ticks_before


# endregion

# region Step budget


@pytest.mark.asyncio
async def test_steps_are_counted_deterministically() -> None:
    budget: Final = ExecutionBudget()
    # 2 statements, 10 elements of the range, 10 iterations of the comprehension, 3 elements of the second range and
    # 13 of the concatenation.
    output: Final = await _execute("LET xs = for 0..<10 as i yeet i; PRINT 'length'(xs + (1..=3));", budget)
    assert output == "13"
    assert budget.steps == 2 + 10 + 10 + 3 + 13


@pytest.mark.asyncio
async def test_a_huge_comprehension_ends_with_a_clear_error() -> None:
    with pytest.raises(ExecutionError) as error:
        await _execute(
            "LET xs = for 0..<100 as i yeet (for 0..<100 as j yeet i * j); PRINT 'done';",
            ExecutionBudget(max_steps=1_000),
        )
    assert str(error.value) == step_budget_exceeded_message(1_000)
    assert "1,000 steps" in str(error.value)


@pytest.mark.asyncio
async def test_a_huge_range_fails_before_it_is_created() -> None:
    started: Final = time.monotonic()
    with pytest.raises(ExecutionError, match="steps"):
        await _execute("PRINT 'length'(0..<1000000000);", ExecutionBudget(max_steps=1_000))
    assert time.monotonic() - started < 1.0


@pytest.mark.asyncio
async def test_doubling_a_list_ends_with_an_error() -> None:
    with pytest.raises(ExecutionError, match="steps"):
        await _execute("PRINT 'length'(fold 0..<64 as [1], acc, x with acc + acc);", ExecutionBudget(max_steps=10_000))


@pytest.mark.asyncio
async def test_the_default_sort_counts_its_elements() -> None:
    budget: Final = ExecutionBudget()
    output: Final = await _execute("PRINT sort([3, 1, 2, 1]);", budget)
    assert output == "[1, 1, 2, 3]"
    assert budget.steps == 1 + 4


@pytest.mark.asyncio
async def test_an_endless_recursion_ends_with_a_clear_error() -> None:
    with pytest.raises(ExecutionError, match="levels deep"):
        await _execute("PRINT 'again'();", ExecutionBudget())


@pytest.mark.asyncio
async def test_steps_of_called_scripts_count_against_the_caller() -> None:
    budget: Final = ExecutionBudget(max_call_depth=1_000_000, max_steps=50)
    with pytest.raises(ExecutionError, match="50 steps"):
        await _execute("PRINT 'again'();", budget)


@pytest.mark.asyncio
async def test_run_script_reports_the_step_budget() -> None:
    with pytest.raises(ExecutionError, match="steps"):
        await run_script(
            _parse("PRINT fold 0..<1000 as 0, acc, x with acc + x;"),
            arguments=[],
            environment=_environment(ExecutionBudget(max_steps=100)),
            call_script=_calls_itself,
            app_state=_app_state(),
            timeout_seconds=5.0,
        )


# endregion

# region Concurrency cap


@final
class _GatedEffects(Effects):
    """Sending a chat message counts as running and reading out counts as waiting; both wait for their gate."""

    def __init__(self) -> None:
        self.chat_gate: Final = asyncio.Event()
        self.say_gate: Final = asyncio.Event()
        self.chat_started: Final = asyncio.Event()
        self.say_started: Final = asyncio.Event()

    @override
    async def send_chat_message(self, text: str) -> None:
        self.chat_started.set()
        await self.chat_gate.wait()

    @override
    async def say(self, text: str, language: Optional[TtsLanguage]) -> TtsSayOutcome:
        self.say_started.set()
        await self.say_gate.wait()
        return TtsSayOutcome.PLAYED

    @override
    async def skip_say(self, text: str, language: Optional[TtsLanguage], outcome: TtsSayOutcome, reason: str) -> None:
        pass

    @override
    async def request_review(self, text: str) -> ReviewDecision:
        return ReviewDecision.ALLOWED


async def _run(source: str, limiter: ScriptRunLimiter, effects: Optional[Effects] = None) -> Optional[str]:
    return await run_script(
        _parse(source),
        arguments=[],
        environment=_environment(ExecutionBudget(), effects),
        call_script=_calls_itself,
        app_state=_app_state(),
        timeout_seconds=5.0,
        limiter=limiter,
    )


@pytest.mark.asyncio
async def test_runs_beyond_the_cap_wait_in_a_queue() -> None:
    limiter: Final = ScriptRunLimiter(1)
    effects: Final = _GatedEffects()
    first: Final = asyncio.create_task(_run("PRINT 'chat_send'('hi'); PRINT 'first';", limiter, effects))
    await asyncio.wait_for(effects.chat_started.wait(), timeout=1.0)
    second: Final = asyncio.create_task(_run("PRINT 'second';", limiter))
    await asyncio.sleep(0.05)
    assert not second.done()
    assert (limiter.running_count, limiter.queued_count) == (1, 1)

    effects.chat_gate.set()
    assert await first == "first"
    assert await second == "second"
    assert (limiter.running_count, limiter.queued_count, limiter.waiting_count) == (0, 0, 0)


@pytest.mark.asyncio
async def test_waiting_runs_do_not_count_against_the_cap() -> None:
    limiter: Final = ScriptRunLimiter(1)
    effects: Final = _GatedEffects()
    waiting: Final = asyncio.create_task(_run("PRINT 'tts_say'('hello');", limiter, effects))
    await asyncio.wait_for(effects.say_started.wait(), timeout=1.0)
    assert (limiter.running_count, limiter.waiting_count) == (0, 1)

    # The cap's only slot is free while the first run waits for its TTS.
    assert await asyncio.wait_for(_run("PRINT 'meanwhile';", limiter), timeout=1.0) == "meanwhile"

    effects.say_gate.set()
    assert await waiting == "played"
    assert (limiter.running_count, limiter.queued_count, limiter.waiting_count) == (0, 0, 0)


@pytest.mark.asyncio
async def test_at_most_max_running_runs_run_at_the_same_time() -> None:
    limiter: Final = ScriptRunLimiter(2)
    most_running = 0

    async def watch() -> None:
        nonlocal most_running
        while True:
            most_running = max(most_running, limiter.running_count)
            await asyncio.sleep(0)

    watcher: Final = asyncio.create_task(watch())
    outputs: Final = await asyncio.gather(
        *(_run("PRINT fold 0..<500 as 0, acc, x with acc + x;", limiter) for _ in range(6))
    )
    watcher.cancel()
    assert outputs == ["124750"] * 6
    assert most_running == 2
    assert limiter.running_count == 0


@pytest.mark.asyncio
async def test_a_cancelled_run_gives_its_slot_back() -> None:
    limiter: Final = ScriptRunLimiter(1)
    effects: Final = _GatedEffects()
    first: Final = asyncio.create_task(_run("PRINT 'chat_send'('hi');", limiter, effects))
    await asyncio.wait_for(effects.chat_started.wait(), timeout=1.0)
    queued: Final = asyncio.create_task(_run("PRINT 'queued';", limiter))
    await asyncio.sleep(0.01)
    queued.cancel()
    first.cancel()
    for task in (first, queued):
        with pytest.raises(asyncio.CancelledError):
            await task
    assert (limiter.running_count, limiter.queued_count) == (0, 0)
    assert await _run("PRINT 'next';", limiter) == "next"


# endregion
