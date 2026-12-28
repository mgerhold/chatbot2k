"""Running the event scripts (#340): when a Twitch event comes in, every script with a trigger for its kind runs in the
background, with real effects (chat messages, TTS), like a reward script for a redemption.

`EventScriptHandler.handle` gets every event from the dispatcher (`AppState.twitch_events`). It records the event in the
event log (`chatbot2k.event_log`) first, and stores what the scripts did with it there: the outcome of the event
(`EventScriptsOutcome`) and, per script, a `TwitchEventScriptRun` with the script's output or its error and line.

**Late events never run scripts** (decided in #340): an alert for a follow from minutes ago would only confuse the
stream. An event is late if Twitch sent it more than `LATE_TOLERANCE` ago, which only absorbs normal delivery delays.
Twitch delivers an event again if it isn't sure that it arrived, also after the bot restarted: deliveries of an event
that was recorded before never run scripts (most of them don't even reach the dispatcher, see
`MonitoredStreamsManager`), and a delivery of an event the bot missed carries Twitch's time of the event, so it is late.
Late events are recorded as "skipped (late)"; they can be run again by hand (#343) with `EventScriptHandler.replay`
(the Replay button of the Event Log), which records the new runs with the event like the first ones, marked with the
time of the replay (#418).

Scripts the broadcaster switched off (#431, `Script.is_switched_off`) don't run, also not for a replay: the event log
shows the event without a run of them.

New-language scripts (#491, see `chatbot2k.script_versions`) run with `run_v3_script()`, and only with the developer
flag `CHATBOT2K_SCRIPTING_V3`; without it, they don't run (like switched-off ones). Their `log` lines are the run's
output in the event log.
"""

import asyncio
import logging
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Coroutine
from contextlib import suppress
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from enum import StrEnum
from typing import Any
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.app_state import AppState
from chatbot2k.command_handlers.loader import make_script_caller
from chatbot2k.command_handlers.script_command_handler import script_max_steps
from chatbot2k.command_handlers.script_command_handler import script_timeout_seconds
from chatbot2k.config import is_scripting_v3_enabled
from chatbot2k.database.engine import Database
from chatbot2k.database.engine import EventScript
from chatbot2k.database.tables import Script as ScriptRow
from chatbot2k.database.tables import TwitchEventScriptRun
from chatbot2k.discord_messages import discord_sender
from chatbot2k.event_log import EventLog
from chatbot2k.lanes import LaneTicket
from chatbot2k.lanes import lane_ticket
from chatbot2k.script_runs.budget import DEFAULT_MAX_STEPS
from chatbot2k.script_runs.effects import Effects
from chatbot2k.script_runs.live_effects import LiveEffects
from chatbot2k.script_runs.runs import EventScriptResult
from chatbot2k.script_versions import compiled_v3_script
from chatbot2k.script_versions import disabled_message
from chatbot2k.script_versions import is_new_language
from chatbot2k.scripting_engine.database_persistent_store import DatabasePersistentStore
from chatbot2k.scripting_engine.runner import run_event_script
from chatbot2k.scripting_engine.types.ast import Script
from chatbot2k.scripting_engine.types.script_caller import ScriptCaller
from chatbot2k.stage.script_effects import LiveStageEffects
from chatbot2k.tts.player import TtsRequestInfo
from chatbot2k.twitch_events.cheermotes import DEFAULT_CHEERMOTE_PREFIXES
from chatbot2k.twitch_events.cheermotes import CheermotePrefixes
from chatbot2k.twitch_events.cheermotes import fetch_channel_cheermote_prefixes
from chatbot2k.twitch_events.dispatcher import TwitchEventDispatcher
from chatbot2k.twitch_events.models import CheerEvent
from chatbot2k.twitch_events.models import TwitchEvent
from chatbot2k.twitch_events.parsing import InvalidEventError
from chatbot2k.twitch_events.parsing import parse_stored_event
from chatbot2k.utils.changes import ChangeSignal

logger: Final = logging.getLogger(__name__)

# An event that Twitch sent longer ago than this doesn't run scripts (see the module's documentation). A constant, not
# a setting: it only absorbs normal delivery delays.
LATE_TOLERANCE: Final = timedelta(seconds=30)
# The error of a run that didn't finish because the bot stopped.
INTERRUPTED_ERROR: Final = "The bot stopped while the script was running."


@final
class EventScriptsOutcome(StrEnum):
    """What the event scripts did with an event, as the event log shows it (`TwitchEventRecord.outcome`)."""

    # Twitch sent the event too long ago (or again, after the bot restarted): no script ran.
    SKIPPED_LATE = "skipped (late)"
    RUNNING = "running"
    # Every script ran without an error.
    RAN = "ran"
    # At least one script failed or timed out.
    FAILED = "failed"


@final
class ReplayError(Exception):
    """The event can't be replayed (the message says why, for the broadcaster)."""


def active_event_scripts(database: Database, event_kind: str) -> list[EventScript]:
    """The scripts that run for an event of the kind: those with a trigger for it, unless they are switched off (#431)
    or written in the new language without the developer flag. Scripts that don't compile anymore run (and fail, so
    that the event log shows why)."""
    v3_enabled: Final = is_scripting_v3_enabled()
    return [
        script
        for script in database.get_event_scripts(event_kind)
        if not script.script.is_switched_off and (v3_enabled or not is_new_language(script.script))
    ]


@final
class EventScriptHandler:
    def __init__(
        self,
        *,
        app_state: AppState,
        database: Database,
        event_log: EventLog,
        # The effects of one script run: chat messages, TTS, Discord and the overlay. The info says where the texts read
        # out come from (for the moderators' view of the TTS queue).
        make_effects: Callable[[TtsRequestInfo], Effects],
        call_script: ScriptCaller,
        timeout_seconds: Callable[[], float],
        # How many steps an event script may take (General Settings).
        max_steps: Callable[[], int] = lambda: DEFAULT_MAX_STEPS,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        # Notified whenever a run starts or ends (for the live list of the Event Log page).
        changes: Optional[ChangeSignal] = None,
        # The cheermote prefixes removed from the `message` of cheers (asked once per cheer; see `CheermotePrefixes`).
        cheermote_prefixes: Optional[Callable[[], Awaitable[frozenset[str]]]] = None,
    ) -> None:
        self._app_state: Final = app_state
        self._database: Final = database
        self._event_log: Final = event_log
        self._make_effects: Final = make_effects
        self._call_script: Final = call_script
        self._timeout_seconds: Final = timeout_seconds
        self._max_steps: Final = max_steps
        self._now: Final = now
        self._changes: Final = changes or ChangeSignal()
        self._cheermote_prefixes: Final = cheermote_prefixes
        # Runs that started before this are left over from the last time the bot ran (see `run`).
        self._created_at: Final = now()
        self._tasks: Final[set[asyncio.Task[None]]] = set()

    def subscribe(self, dispatcher: TwitchEventDispatcher) -> Callable[[], None]:
        """Handles every event the dispatcher passes on. Returns a function that ends the subscription."""
        return dispatcher.subscribe(TwitchEvent, self.handle)

    async def handle(self, event: TwitchEvent) -> None:
        """Records the event, and runs its scripts in the background unless it is late. Returns quickly, as dispatcher
        handlers have to."""
        if not await self._event_log.record(event):
            # Twitch delivered it again (e.g. after a restart): it was handled when it came in first.
            logger.info(f"Not running event scripts for the Twitch event {event.message_id}: it was recorded before.")
            return
        if self.is_late(event):
            logger.info(
                f"Not running event scripts for the late Twitch event {event.message_id} ({event.kind}), sent at "
                + f"{event.timestamp.isoformat()}."
            )
            self._set_outcome(event, EventScriptsOutcome.SKIPPED_LATE)
            return
        self.start(event)

    def is_late(self, event: TwitchEvent) -> bool:
        return self._now() - event.timestamp > LATE_TOLERANCE

    def start(self, event: TwitchEvent, *, replayed_at: Optional[datetime] = None) -> bool:
        """Runs the scripts of the event's kind in the background, whether the event is late or not (e.g. for a replay
        by hand, #343, which passes when it started: its runs are marked with it). The event must be recorded in the
        event log. Returns whether any script reacts to the event. Switched-off scripts (#431) don't run and get no run
        in the event log."""
        scripts: Final = active_event_scripts(self._database, event.kind.value)
        if not scripts:
            return False
        self._set_outcome(event, EventScriptsOutcome.RUNNING)
        task: Final = asyncio.create_task(self._run_scripts(event, scripts, replayed_at=replayed_at))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return True

    def replay(self, message_id: str) -> bool:
        """Runs the scripts of a recorded event again, with real effects (#343): the scripts that react to its kind
        now, whether it was late or not. Returns whether any script reacts to it. Raises `ReplayError`."""
        record: Final = self._database.get_twitch_event(message_id)
        if record is None:
            raise ReplayError("The event isn't in the Event Log anymore.")
        if record.outcome == EventScriptsOutcome.RUNNING:
            raise ReplayError("The event's scripts are still running. Wait until they have finished.")
        try:
            event: Final = parse_stored_event(
                kind=record.kind,
                message_id=record.message_id,
                timestamp=record.occurred_at.replace(tzinfo=record.occurred_at.tzinfo or UTC),
                raw_payload=record.raw_payload,
            )
        except InvalidEventError as e:
            raise ReplayError(f"The event can't be read again: {e}") from e
        logger.info(f"Replaying the Twitch event {message_id} ({record.kind}).")
        return self.start(event, replayed_at=self._now())

    def live_effects(self, event: TwitchEvent, script_name: str) -> Effects:
        """The real effects (chat messages, TTS) of a run of the script for the event, as the handler's runs get them
        (e.g. for a test run on stream, `chatbot2k.fake_events`)."""
        return self._make_effects(_tts_info(event, script_name))

    def run_in_background(self, work: Coroutine[Any, Any, None]) -> None:
        """Runs `work` in the background like the event scripts (e.g. a run of the Run button): cancelled when the bot
        stops, waited for by `wait_until_idle`."""
        task: Final = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def live_effects_for(self, info: TtsRequestInfo) -> Effects:
        """The bot's real effects for a test run on stream of a chat command or reward script (#467): chat messages are
        sent to the Twitch chat, like those of event scripts. `info` says where the texts read out come from."""
        return self._make_effects(info)

    async def wait_until_idle(self) -> None:
        """Waits until the started scripts have finished (for tests)."""
        while self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    async def run(self) -> None:
        """Marks the runs that the bot's last stop interrupted as failed. Cancels the running scripts when cancelled:
        their runs stay unfinished until the next start."""
        try:
            try:
                for message_id in self._database.finish_unfinished_event_script_runs(
                    started_before=self._created_at, finished_at=self._now(), error=INTERRUPTED_ERROR
                ):
                    self._database.set_twitch_event_outcome(message_id, EventScriptsOutcome.FAILED)
                self._changes.notify()
            except Exception:
                logger.exception("Marking the interrupted event script runs failed.")
            await asyncio.Event().wait()
        finally:
            for task in self._tasks:
                task.cancel()
            with suppress(asyncio.CancelledError):
                await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _run_scripts(
        self, event: TwitchEvent, scripts: list[EventScript], *, replayed_at: Optional[datetime]
    ) -> None:
        cheermote_prefixes: Final = await self._get_cheermote_prefixes(event)
        # The scripts run independently (#337): one waiting for its TTS doesn't hold up the others.
        succeeded: Final = await asyncio.gather(
            *(self._run_script(event, script, cheermote_prefixes, replayed_at=replayed_at) for script in scripts)
        )
        self._set_outcome(event, EventScriptsOutcome.RAN if all(succeeded) else EventScriptsOutcome.FAILED)

    async def _get_cheermote_prefixes(self, event: TwitchEvent) -> frozenset[str]:
        if not isinstance(event, CheerEvent) or self._cheermote_prefixes is None:
            return DEFAULT_CHEERMOTE_PREFIXES
        try:
            return await self._cheermote_prefixes()
        except Exception:
            # `CheermotePrefixes.get` doesn't fail, but the scripts must run whatever this does.
            logger.exception("Getting the cheermote prefixes failed.")
            return DEFAULT_CHEERMOTE_PREFIXES

    async def _run_script(
        self,
        event: TwitchEvent,
        event_script: EventScript,
        cheermote_prefixes: frozenset[str],
        *,
        replayed_at: Optional[datetime],
    ) -> bool:
        """Runs one script for the event and records how it ended. Returns whether it ran without an error."""
        name: Final = event_script.script.name
        run: Final = self._database.add_event_script_run(
            TwitchEventScriptRun(
                message_id=event.message_id, script_name=name, started_at=self._now(), replayed_at=replayed_at
            )
        )
        self._changes.notify()
        compile_error: Final = event_script.script.compile_error
        effects: Final = self._make_effects(_tts_info(event, name))

        def lane() -> LaneTicket:
            return lane_ticket(
                self._app_state.lanes,
                self._database,
                name,
                trigger=f"Event: {event.kind.value}",
                user=None if event.user is None else event.user.display_name,
            )

        try:
            if compile_error is not None:
                # Disabled after a change of the language (see `chatbot2k.script_versions`).
                result = EventScriptResult(output=None, error=disabled_message(name, compile_error))
            elif is_new_language(event_script.script):
                result = await self._run_v3_script(event_script.script, event, effects, cheermote_prefixes, lane())
            else:
                result = await run_event_script(
                    Script.model_validate_json(event_script.script.script_json),
                    event=event,
                    effects=effects,
                    persistent_store=DatabasePersistentStore(self._database),
                    call_script=self._call_script,
                    app_state=self._app_state,
                    timeout_seconds=self._timeout_seconds(),
                    max_steps=self._max_steps(),
                    cheermote_prefixes=cheermote_prefixes,
                    lane=lane(),
                )
        except Exception as e:
            logger.exception(f"Running the event script “{name}” failed.")
            result = EventScriptResult(output=None, error=str(e))
        if result.error is not None:
            logger.warning(f"The event script “{name}” failed for the Twitch event {event.message_id}: {result.error}")
        if run.id is not None:
            self._database.finish_event_script_run(
                run.id,
                finished_at=self._now(),
                output=result.output or None,
                error=result.error,
                error_line=result.error_line,
                warnings="\n".join(effects.stage.warnings) or None,
            )
        self._changes.notify()
        return result.error is None

    async def _run_v3_script(
        self,
        script: ScriptRow,
        event: TwitchEvent,
        effects: Effects,
        cheermote_prefixes: frozenset[str],
        lane: LaneTicket,
    ) -> EventScriptResult:
        # Imported here: the new engine imports much of the bot, which imports this module.
        from chatbot2k.scripting.runtime.runs import ChatTargets  # noqa: PLC0415
        from chatbot2k.scripting.runtime.runs import EventStart  # noqa: PLC0415
        from chatbot2k.scripting.runtime.runs import run_v3_script  # noqa: PLC0415

        compiled: Final = compiled_v3_script(self._app_state, script)
        if isinstance(compiled, str):
            return EventScriptResult(output=None, error=disabled_message(script.name, compiled))
        result: Final = await run_v3_script(
            self._app_state,
            compiled,
            EventStart(event=event, cheermote_prefixes=cheermote_prefixes),
            targets=ChatTargets(send=effects.send_chat_message),
            effects=effects,
            lane=lane,
            timeout_seconds=self._timeout_seconds(),
            max_steps=self._max_steps(),
        )
        return EventScriptResult(
            output="\n".join(result.log) or None,
            error=result.error,
            error_line=result.error_line,
            dropped=result.dropped,
        )

    def _set_outcome(self, event: TwitchEvent, outcome: EventScriptsOutcome) -> None:
        if self._database.set_twitch_event_outcome(event.message_id, outcome):
            self._changes.notify()


def _tts_info(event: TwitchEvent, script_name: str) -> TtsRequestInfo:
    """For the moderators' view of the TTS queue: who caused the event, and which script reads the text out."""
    return TtsRequestInfo(
        redemption_id=event.message_id,
        user_display_name="Anonymous" if event.user is None else event.user.display_name,
        reward_title=script_name,
    )


def create_event_script_handler(
    app_state: AppState, *, event_log: EventLog, send_chat_message: Callable[[str], Awaitable[None]]
) -> EventScriptHandler:
    """The handler as the bot uses it: real chat messages and TTS."""

    def make_effects(info: TtsRequestInfo) -> Effects:
        return LiveEffects(
            send_chat_message=send_chat_message,
            tts_player=app_state.tts_player,
            send_discord_message=discord_sender(app_state),
            tts_info=info,
            stage=LiveStageEffects(app_state),
        )

    cheermote_prefixes: Final = CheermotePrefixes(
        lambda: fetch_channel_cheermote_prefixes(app_state.channel_connection)
    )
    return EventScriptHandler(
        app_state=app_state,
        database=app_state.database,
        event_log=event_log,
        make_effects=make_effects,
        call_script=make_script_caller(app_state),
        timeout_seconds=lambda: script_timeout_seconds(app_state.database),
        max_steps=lambda: script_max_steps(app_state.database),
        changes=app_state.twitch_event_changes,
        cheermote_prefixes=cheermote_prefixes.get,
    )
