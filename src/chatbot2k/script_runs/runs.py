"""Supervises script runs, whichever engine executes them: the script timeout and the waiting budget, the lane a run
goes through (#342, see `chatbot2k.lanes`), and the results of reward and event script runs."""

import asyncio
import time
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Coroutine
from contextlib import suppress
from dataclasses import dataclass
from enum import StrEnum
from typing import Any
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.lanes import DropReason
from chatbot2k.lanes import LaneDroppedError
from chatbot2k.lanes import LaneTicket
from chatbot2k.script_runs.budget import DEFAULT_SCRIPT_RUN_LIMITER
from chatbot2k.script_runs.budget import ExecutionBudget
from chatbot2k.script_runs.budget import ExecutionTrace
from chatbot2k.script_runs.budget import ScriptRunLimiter
from chatbot2k.script_runs.effects import Effects
from chatbot2k.script_runs.redemptions import RedemptionDecision

# Waiting for effects (e.g. a long TTS queue) may take this long in total per script run.
DEFAULT_MAX_WAITING_SECONDS: Final = 15 * 60


@final
class ScriptTimeoutKind(StrEnum):
    # The script ran longer than the script timeout by itself.
    RUNNING = "running"
    # The script waited longer than allowed for its effects.
    WAITING = "waiting"


@final
class ScriptTimeoutError(Exception):
    def __init__(self, kind: ScriptTimeoutKind, limit_seconds: float) -> None:
        self.kind: Final = kind
        self.limit_seconds: Final = limit_seconds
        match kind:
            case ScriptTimeoutKind.RUNNING:
                message = f"exceeded {limit_seconds:g}s"
            case ScriptTimeoutKind.WAITING:
                message = f"waited for longer than {limit_seconds:g}s"
        super().__init__(message)


async def supervise_run(
    execute: Callable[[], Awaitable[Optional[str]]],
    *,
    budget: ExecutionBudget,
    effects: Effects,
    timeout_seconds: float,
    max_waiting_seconds: float = DEFAULT_MAX_WAITING_SECONDS,
    limiter: ScriptRunLimiter = DEFAULT_SCRIPT_RUN_LIMITER,
) -> Optional[str]:
    """
    Runs `execute` (which executes the script with `budget` and `effects`) and returns the script's output.

    `timeout_seconds` only counts the time the script runs by itself; time spent waiting for effects
    (see `ExecutionBudget`) counts against `max_waiting_seconds` instead. Raises `ScriptTimeoutError`
    when either limit is exceeded, and whatever the script raises otherwise (e.g. an `ExecutionError` when it
    takes too many steps).

    The run waits for a slot of `limiter` before it starts, and gives the slot back while it waits for effects.
    Waiting for a slot counts as waiting, too. When the run has ended, `effects.end_run()` is called.
    """
    clock: Final = time.monotonic
    started_at: Final = clock()

    async def execute_with_slot() -> Optional[str]:
        async with budget.running(limiter):
            return await execute()

    task: Final = asyncio.create_task(execute_with_slot())
    try:
        while True:
            budget.changed.clear()
            waited = budget.waited_seconds()
            if budget.is_waiting:
                remaining = max_waiting_seconds - waited
                exceeded = ScriptTimeoutError(ScriptTimeoutKind.WAITING, max_waiting_seconds)
            else:
                remaining = timeout_seconds - (clock() - started_at - waited)
                exceeded = ScriptTimeoutError(ScriptTimeoutKind.RUNNING, timeout_seconds)
            if remaining <= 0:
                raise exceeded
            # Wake up when the script finishes, its deadline passes, or it starts/stops waiting.
            changed = asyncio.create_task(budget.changed.wait())
            done, _ = await asyncio.wait({task, changed}, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
            changed.cancel()
            if task in done:
                return task.result()
    finally:
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        # E.g. the run's elements on the overlay leave (scripts it called share its effects).
        await effects.end_run()


@final
@dataclass(frozen=True)
class RunOutcome:
    """How a script run went (see `run_in_lane`)."""

    output: Optional[str]
    # The error message if the script failed or timed out.
    error: Optional[str]
    # The line of the script that ran when it failed or timed out, if known.
    error_line: Optional[int] = None
    # Why the run was dropped from its lane (or cancelled, if the lane was cleared while it ran), see `chatbot2k.lanes`.
    dropped: Optional[DropReason] = None


async def run_in_lane(
    run: Callable[[], Coroutine[Any, Any, Optional[str]]],
    *,
    trace: ExecutionTrace,
    lane: Optional[LaneTicket] = None,
) -> RunOutcome:
    """Runs `run` (e.g. a call of `supervise_run`) and returns how it went: errors are returned, not raised. With
    `lane`, the run goes through the script's lane (#342); without, it starts at once (e.g. test runs)."""
    try:
        output: Final = await (run() if lane is None else lane.run(run))
    except LaneDroppedError as error:
        return RunOutcome(
            output=None, error=str(error), error_line=trace.line if error.started else None, dropped=error.reason
        )
    except ScriptTimeoutError as error:
        return RunOutcome(output=None, error=f"Timed out: {error}", error_line=trace.line)
    except Exception as error:
        return RunOutcome(output=None, error=str(error), error_line=trace.line)
    return RunOutcome(output=output, error=None)


@final
@dataclass(frozen=True)
class RewardScriptResult:
    output: Optional[str]
    # `None` if the script failed before deciding. The caller should then refund the redemption.
    decision: Optional[RedemptionDecision]
    # The error message if the script failed or timed out.
    error: Optional[str]
    # The line of the reward script that ran when it failed or timed out, if known.
    error_line: Optional[int] = None
    # Why the run was dropped from its lane (or cancelled, if the lane was cleared while it ran), see `chatbot2k.lanes`.
    dropped: Optional[DropReason] = None


@final
@dataclass(frozen=True)
class EventScriptResult:
    output: Optional[str]
    # The error message if the script failed or timed out.
    error: Optional[str]
    # The line of the event script that ran when it failed or timed out, if known.
    error_line: Optional[int] = None
    # Why the run was dropped from its lane (or cancelled, if the lane was cleared while it ran), see `chatbot2k.lanes`.
    dropped: Optional[DropReason] = None
