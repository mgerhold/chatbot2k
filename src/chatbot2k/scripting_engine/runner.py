"""Runs scripts of this engine with time limits and the concurrency cap, reward scripts for a redemption, and event
scripts for a Twitch event (supervised by `chatbot2k.script_runs.runs`)."""

from collections.abc import Sequence
from typing import Final
from typing import Optional

from chatbot2k.app_state import AppState
from chatbot2k.lanes import LaneTicket
from chatbot2k.script_runs.budget import DEFAULT_MAX_STEPS
from chatbot2k.script_runs.budget import DEFAULT_SCRIPT_RUN_LIMITER
from chatbot2k.script_runs.budget import ExecutionBudget
from chatbot2k.script_runs.budget import ExecutionTrace
from chatbot2k.script_runs.budget import ScriptRunLimiter
from chatbot2k.script_runs.effects import Effects
from chatbot2k.script_runs.redemptions import Redemption
from chatbot2k.script_runs.runs import DEFAULT_MAX_WAITING_SECONDS
from chatbot2k.script_runs.runs import EventScriptResult
from chatbot2k.script_runs.runs import RewardScriptResult
from chatbot2k.script_runs.runs import run_in_lane
from chatbot2k.script_runs.runs import supervise_run
from chatbot2k.script_runs.stores import BasicPersistentStore
from chatbot2k.scripting_engine.environment import ExecutionEnvironment
from chatbot2k.scripting_engine.environment import RedemptionContext
from chatbot2k.scripting_engine.event_data import EventContext
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.scripting_engine.types.ast import Script
from chatbot2k.scripting_engine.types.script_caller import ScriptCaller
from chatbot2k.scripting_engine.types.value import Value
from chatbot2k.twitch_events.cheermotes import DEFAULT_CHEERMOTE_PREFIXES
from chatbot2k.twitch_events.models import TwitchEvent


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
    """Runs the script and returns its output, with the limits of `chatbot2k.script_runs.runs.supervise_run`."""

    async def execute() -> Optional[str]:
        return await script.execute(arguments, environment=environment, call_script=call_script, app_state=app_state)

    return await supervise_run(
        execute,
        budget=environment.budget,
        effects=environment.effects,
        timeout_seconds=timeout_seconds,
        max_waiting_seconds=max_waiting_seconds,
        limiter=limiter,
    )


async def run_reward_script(
    script: Script,
    *,
    redemption: Redemption,
    effects: Effects,
    persistent_store: BasicPersistentStore[Value],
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

    outcome: Final = await run_in_lane(run, trace=trace, lane=lane)
    return RewardScriptResult(
        output=outcome.output,
        decision=context.decision,
        error=outcome.error,
        error_line=outcome.error_line,
        dropped=outcome.dropped,
    )


def event_trigger(event: TwitchEvent) -> str:
    """What `'trigger'()` returns in a script that runs for the event, e.g. "event:follow"."""
    return f"{TriggerKind.EVENT.value}:{event.kind.value}"


async def run_event_script(
    script: Script,
    *,
    event: TwitchEvent,
    effects: Effects,
    persistent_store: BasicPersistentStore[Value],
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

    outcome: Final = await run_in_lane(run, trace=trace, lane=lane)
    return EventScriptResult(
        output=outcome.output, error=outcome.error, error_line=outcome.error_line, dropped=outcome.dropped
    )
