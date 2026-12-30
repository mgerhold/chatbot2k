"""Tests for the protection against many concurrent script runs (#328): the concurrency cap and the time limits of
`supervise_run`. The step budget of the engine is tested in `test/scripting`."""

import asyncio
from collections.abc import Awaitable
from collections.abc import Callable
from typing import Final
from typing import Optional
from typing import final
from typing import override

import pytest

from chatbot2k.moderation.reviews import ReviewDecision
from chatbot2k.script_runs.budget import ExecutionBudget
from chatbot2k.script_runs.budget import ScriptRunLimiter
from chatbot2k.script_runs.effects import Effects
from chatbot2k.script_runs.effects import TtsSayOutcome
from chatbot2k.script_runs.effects import UnavailableEffects
from chatbot2k.script_runs.runs import ScriptTimeoutError
from chatbot2k.script_runs.runs import ScriptTimeoutKind
from chatbot2k.script_runs.runs import supervise_run
from chatbot2k.tts.types import TtsLanguage

# A run: what it does with its budget and effects, and its output.
type _Run = Callable[[ExecutionBudget, Effects], Awaitable[Optional[str]]]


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


def _output(output: str) -> _Run:
    async def run(budget: ExecutionBudget, effects: Effects) -> Optional[str]:
        return output

    return run


def _chat_then(output: str) -> _Run:
    """Sends a chat message (which counts as running), then ends with `output`."""

    async def run(budget: ExecutionBudget, effects: Effects) -> Optional[str]:
        await effects.send_chat_message("hi")
        return output

    return run


async def _say(budget: ExecutionBudget, effects: Effects) -> Optional[str]:
    """Reads out (which counts as waiting), as a script's 'tts_say' does."""
    async with budget.waiting():
        return await effects.say("hello", None)


async def _count(budget: ExecutionBudget, effects: Effects) -> Optional[str]:
    """Runs by itself for a while, letting other runs take turns."""
    total = 0
    for x in range(500):
        total += x
        await asyncio.sleep(0)
    return str(total)


async def _run(
    run: _Run,
    limiter: ScriptRunLimiter,
    effects: Optional[Effects] = None,
    *,
    timeout_seconds: float = 5.0,
    max_waiting_seconds: float = 5.0,
) -> Optional[str]:
    budget: Final = ExecutionBudget()
    used: Final = UnavailableEffects() if effects is None else effects
    return await supervise_run(
        lambda: run(budget, used),
        budget=budget,
        effects=used,
        timeout_seconds=timeout_seconds,
        max_waiting_seconds=max_waiting_seconds,
        limiter=limiter,
    )


@pytest.mark.asyncio
async def test_runs_beyond_the_cap_wait_in_a_queue() -> None:
    limiter: Final = ScriptRunLimiter(1)
    effects: Final = _GatedEffects()
    first: Final = asyncio.create_task(_run(_chat_then("first"), limiter, effects))
    await asyncio.wait_for(effects.chat_started.wait(), timeout=1.0)
    second: Final = asyncio.create_task(_run(_output("second"), limiter))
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
    waiting: Final = asyncio.create_task(_run(_say, limiter, effects))
    await asyncio.wait_for(effects.say_started.wait(), timeout=1.0)
    assert (limiter.running_count, limiter.waiting_count) == (0, 1)

    # The cap's only slot is free while the first run waits for its TTS.
    assert await asyncio.wait_for(_run(_output("meanwhile"), limiter), timeout=1.0) == "meanwhile"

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
    outputs: Final = await asyncio.gather(*(_run(_count, limiter) for _ in range(6)))
    watcher.cancel()
    assert outputs == ["124750"] * 6
    assert most_running == 2
    assert limiter.running_count == 0


@pytest.mark.asyncio
async def test_a_cancelled_run_gives_its_slot_back() -> None:
    limiter: Final = ScriptRunLimiter(1)
    effects: Final = _GatedEffects()
    first: Final = asyncio.create_task(_run(_chat_then("first"), limiter, effects))
    await asyncio.wait_for(effects.chat_started.wait(), timeout=1.0)
    queued: Final = asyncio.create_task(_run(_output("queued"), limiter))
    await asyncio.sleep(0.01)
    queued.cancel()
    first.cancel()
    for task in (first, queued):
        with pytest.raises(asyncio.CancelledError):
            await task
    assert (limiter.running_count, limiter.queued_count) == (0, 0)
    assert await _run(_output("next"), limiter) == "next"


@pytest.mark.asyncio
async def test_waiting_does_not_count_against_the_timeout() -> None:
    effects: Final = _GatedEffects()
    effects.say_gate.set()

    async def slow_say(budget: ExecutionBudget, effects: Effects) -> Optional[str]:
        async with budget.waiting():
            await asyncio.sleep(0.3)
        return "done"

    assert await _run(slow_say, ScriptRunLimiter(1), effects, timeout_seconds=0.1) == "done"


@pytest.mark.asyncio
async def test_waiting_too_long() -> None:
    effects: Final = _GatedEffects()
    with pytest.raises(ScriptTimeoutError) as error:
        await _run(_say, ScriptRunLimiter(1), effects, max_waiting_seconds=0.1)
    assert error.value.kind == ScriptTimeoutKind.WAITING
    assert str(error.value) == "waited for longer than 0.1s"


@pytest.mark.asyncio
async def test_running_too_long() -> None:
    effects: Final = _GatedEffects()
    with pytest.raises(ScriptTimeoutError) as error:
        await _run(_chat_then("never"), ScriptRunLimiter(1), effects, timeout_seconds=0.1)
    assert error.value.kind == ScriptTimeoutKind.RUNNING
    assert str(error.value) == "exceeded 0.1s"
