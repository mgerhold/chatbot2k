"""Runs scripts with time limits and the concurrency cap, reward scripts for a redemption, and event scripts for a
Twitch event."""

import asyncio
import time
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from enum import StrEnum
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.app_state import AppState
from chatbot2k.lanes import DropReason
from chatbot2k.lanes import LaneDroppedError
from chatbot2k.lanes import LaneTicket
from chatbot2k.scripting_engine.environment import DEFAULT_MAX_STEPS
from chatbot2k.scripting_engine.environment import DEFAULT_SCRIPT_RUN_LIMITER
from chatbot2k.scripting_engine.environment import Effects
from chatbot2k.scripting_engine.environment import ExecutionBudget
from chatbot2k.scripting_engine.environment import ExecutionEnvironment
from chatbot2k.scripting_engine.environment import ExecutionTrace
from chatbot2k.scripting_engine.environment import Redemption
from chatbot2k.scripting_engine.environment import RedemptionContext
from chatbot2k.scripting_engine.environment import RedemptionDecision
from chatbot2k.scripting_engine.environment import ScriptRunLimiter
from chatbot2k.scripting_engine.event_data import EventContext
from chatbot2k.scripting_engine.stores import BasicPersistentStore
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.scripting_engine.types.ast import Script
from chatbot2k.scripting_engine.types.script_caller import ScriptCaller
from chatbot2k.twitch_events.cheermotes import DEFAULT_CHEERMOTE_PREFIXES
from chatbot2k.twitch_events.models import TwitchEvent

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


async def run_script(
    script: Script,
    *,
    arguments: list[str],
    environment: ExecutionEnvironment,
    call_script: ScriptCaller,
    app_state: AppState,
    timeout_seconds: float,
    max_waiting_seconds: float = DEFAULT_MAX_WAITING_SECONDS,
    limiter: ScriptRunLimiter = DEFAULT_SCRIPT_RUN_LIMITER,
) -> Optional[str]:
    """
    Runs the script and returns its output.

    `timeout_seconds` only counts the time the script runs by itself; time spent waiting for effects
    (see `ExecutionBudget`) counts against `max_waiting_seconds` instead. Raises `ScriptTimeoutError`
    when either limit is exceeded, and whatever the script raises otherwise (e.g. an `ExecutionError` when it
    takes too many steps).

    The run waits for a slot of `limiter` before it starts, and gives the slot back while it waits for effects.
    Waiting for a slot counts as waiting, too.
    """
    budget: Final = environment.budget
    clock: Final = time.monotonic
    started_at: Final = clock()

    async def execute() -> Optional[str]:
        async with budget.running(limiter):
            return await script.execute(
                arguments, environment=environment, call_script=call_script, app_state=app_state
            )

    task: Final = asyncio.create_task(execute())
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
        await environment.effects.end_run()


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


async def run_reward_script(
    script: Script,
    *,
    redemption: Redemption,
    effects: Effects,
    persistent_store: BasicPersistentStore,
    call_script: ScriptCaller,
    app_state: AppState,
    timeout_seconds: float,
    max_waiting_seconds: float = DEFAULT_MAX_WAITING_SECONDS,
    max_steps: int = DEFAULT_MAX_STEPS,
    approved_texts: Sequence[str] = (),
    lane: Optional[LaneTicket] = None,
) -> RewardScriptResult:
    """Runs a reward script for a redemption. Errors are returned in the result, not raised. `approved_texts` are texts
    a moderator allowed (e.g. the viewer's text), which the text checks skip. With `lane`, the run goes through the
    script's lane (#342); without, it starts at once (e.g. test runs)."""
    context: Final = RedemptionContext(redemption, approved_texts=approved_texts)
    trace: Final = ExecutionTrace(script.name)
    environment: Final = ExecutionEnvironment(
        persistent_store=persistent_store,
        effects=effects,
        budget=ExecutionBudget(max_steps=max_steps),
        redemption=context,
        trace=trace,
        trigger=TriggerKind.REWARD,
    )

    async def run() -> Optional[str]:
        return await run_script(
            script,
            arguments=[],
            environment=environment,
            call_script=call_script,
            app_state=app_state,
            timeout_seconds=timeout_seconds,
            max_waiting_seconds=max_waiting_seconds,
        )

    try:
        output: Final = await (run() if lane is None else lane.run(run))
    except LaneDroppedError as error:
        return RewardScriptResult(
            output=None,
            decision=context.decision,
            error=str(error),
            error_line=trace.line if error.started else None,
            dropped=error.reason,
        )
    except ScriptTimeoutError as error:
        return RewardScriptResult(
            output=None, decision=context.decision, error=f"Timed out: {error}", error_line=trace.line
        )
    except Exception as error:
        return RewardScriptResult(output=None, decision=context.decision, error=str(error), error_line=trace.line)
    return RewardScriptResult(output=output, decision=context.decision, error=None)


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


def event_trigger(event: TwitchEvent) -> str:
    """What `'trigger'()` returns in a script that runs for the event, e.g. "event:follow"."""
    return f"{TriggerKind.EVENT.value}:{event.kind.value}"


async def run_event_script(
    script: Script,
    *,
    event: TwitchEvent,
    effects: Effects,
    persistent_store: BasicPersistentStore,
    call_script: ScriptCaller,
    app_state: AppState,
    timeout_seconds: float,
    max_waiting_seconds: float = DEFAULT_MAX_WAITING_SECONDS,
    max_steps: int = DEFAULT_MAX_STEPS,
    cheermote_prefixes: frozenset[str] = DEFAULT_CHEERMOTE_PREFIXES,
    lane: Optional[LaneTicket] = None,
) -> EventScriptResult:
    """Runs an event script for a Twitch event. Errors are returned in the result, not raised. `cheermote_prefixes` are
    the cheermotes removed from the `message` field of cheers. With `lane`, the run goes through the script's lane
    (#342); without, it starts at once (e.g. test runs)."""
    trace: Final = ExecutionTrace(script.name)
    environment: Final = ExecutionEnvironment(
        persistent_store=persistent_store,
        effects=effects,
        budget=ExecutionBudget(max_steps=max_steps),
        event=EventContext(event, cheermote_prefixes=cheermote_prefixes),
        trace=trace,
        trigger=event_trigger(event),
    )

    async def run() -> Optional[str]:
        return await run_script(
            script,
            arguments=[],
            environment=environment,
            call_script=call_script,
            app_state=app_state,
            timeout_seconds=timeout_seconds,
            max_waiting_seconds=max_waiting_seconds,
        )

    try:
        output: Final = await (run() if lane is None else lane.run(run))
    except LaneDroppedError as error:
        return EventScriptResult(
            output=None, error=str(error), error_line=trace.line if error.started else None, dropped=error.reason
        )
    except ScriptTimeoutError as error:
        return EventScriptResult(output=None, error=f"Timed out: {error}", error_line=trace.line)
    except Exception as error:
        return EventScriptResult(output=None, error=str(error), error_line=trace.line)
    return EventScriptResult(output=output, error=None)
