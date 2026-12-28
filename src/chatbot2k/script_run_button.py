"""The Run button of new-language scripts (#491, spec §5.3): the editor's header and each card of the Scripts page run
the **saved** script for real, as one of its triggers would.

The dialog picks one of the script's trigger kinds and fills its payload with the fields of the Test section
(`chatbot2k.script_test_runs.V3Test`, prefilled with defaults). After the confirmation ("This acts on stream"), the run
goes through the script's lane and run mode like a live trigger, with the real stored values and the bot's real effects;
`run.caller()` is the broadcaster and `run.origin()` is `RunOrigin::RunButton`. A reward script's decision is listed,
but does nothing: there is no real redemption to fulfil or refund.

Each run is recorded in the Event Log (`chatbot2k.event_log.RUN_BUTTON_KIND`, not counted in the daily statistics),
with the script's run: its `log` lines, its error and its warnings, like the runs of a replayed event.
"""

import logging
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from typing import Final
from typing import Optional
from uuid import uuid4

from chatbot2k.app_state import AppState
from chatbot2k.database.tables import TwitchEventRecord
from chatbot2k.database.tables import TwitchEventScriptRun
from chatbot2k.event_log import RUN_BUTTON_KIND
from chatbot2k.event_log import run_button_payload
from chatbot2k.event_scripts import EventScriptHandler
from chatbot2k.event_scripts import EventScriptsOutcome
from chatbot2k.lanes import lane_ticket
from chatbot2k.script_test_runs import V3Test
from chatbot2k.script_test_runs import kind_label
from chatbot2k.script_test_runs import prepare_test
from chatbot2k.scripting.builtins.host import Origin
from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.builtins.users import user_value
from chatbot2k.scripting.runtime.runs import ChatTargets
from chatbot2k.scripting.runtime.runs import V3Script
from chatbot2k.scripting.runtime.runs import run_v3_script
from chatbot2k.scripting.runtime.values import UserValue
from chatbot2k.tts.player import TtsRequestInfo

logger: Final = logging.getLogger(__name__)

# The trigger of the lane's run origin (the Lanes page shows who started a run).
RUN_BUTTON_TRIGGER: Final = "Run button"


def broadcaster_value(user_id: str, login: str, display_name: str) -> UserValue:
    """The broadcaster's `User` (`run.caller()` of the Run button's runs), from the logged-in broadcaster."""
    return user_value(Platform.TWITCH, user_id, login, display_name, "Broadcaster")


def start_run_button(
    app_state: AppState,
    script: V3Script,
    test: V3Test,
    *,
    broadcaster: UserValue,
    handler: EventScriptHandler,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> str | list[str]:
    """Records the run in the Event Log and starts it in the background (`handler`). Returns the Event Log's message
    ID of the run, or the problems of the dialog's fields."""
    started: Final = prepare_test(app_state, script, test)
    if isinstance(started, list):
        return started
    start: Final = started.start
    if start is None:
        return ["The viewer's text doesn't pass the reward's text checks, so the script wouldn't run."]
    login: Final = str(broadcaster[3])
    display_name: Final = str(broadcaster[4])
    message_id: Final = f"run-button-{uuid4()}"
    database: Final = app_state.database
    database.add_twitch_event(
        TwitchEventRecord(
            message_id=message_id,
            kind=RUN_BUTTON_KIND,
            occurred_at=now(),
            raw_payload=run_button_payload(script=script.name, trigger=kind_label(test.kind)),
            user_id=str(broadcaster[2]),
            user_login=login,
            user_display_name=display_name,
            outcome=EventScriptsOutcome.RUNNING,
        ),
        counted=False,
    )
    run_row: Final = database.add_event_script_run(
        TwitchEventScriptRun(message_id=message_id, script_name=script.name, started_at=now())
    )
    app_state.twitch_event_changes.notify()
    logger.info(f"Running the script {script.name!r} with the Run button ({test.kind.value}).")
    effects: Final = handler.live_effects_for(
        TtsRequestInfo(
            redemption_id=message_id, user_display_name=started.tts_user or display_name, reward_title=script.name
        )
    )

    async def run() -> None:
        output: list[str] = []
        error: Optional[str] = None
        error_line: Optional[int] = None
        warnings: list[str] = []
        try:
            result = await run_v3_script(
                app_state,
                script,
                start,
                targets=ChatTargets(send=effects.send_chat_message),
                effects=effects,
                origin=Origin.RUN_BUTTON,
                lane=lane_ticket(app_state.lanes, database, script.name, trigger=RUN_BUTTON_TRIGGER, user=display_name),
                approved_texts=started.approved_texts,
                caller=broadcaster,
            )
            output.extend(result.log)
            warnings.extend(result.warnings)
            error, error_line = result.error, result.error_line
            if not result.ran:
                error = result.refused or "The script didn't run."
            if result.decision is not None:
                reason = "" if result.decision.reason is None else f" ({result.decision.reason})"
                output.append(
                    f"Decision: {result.decision.kind.value}{reason}. Not applied: the Run button has no real "
                    + "redemption."
                )
        except Exception as e:  # A bug of the engine or the bot: the run must still end in the Event Log.
            logger.exception(f"The Run button's run of {script.name!r} failed.")
            error = str(e)
        warnings.extend(effects.stage.warnings)
        if run_row.id is not None:
            database.finish_event_script_run(
                run_row.id,
                finished_at=now(),
                output="\n".join(output) or None,
                error=error,
                error_line=error_line,
                warnings="\n".join(warnings) or None,
            )
        database.set_twitch_event_outcome(
            message_id, EventScriptsOutcome.RAN if error is None else EventScriptsOutcome.FAILED
        )
        app_state.twitch_event_changes.notify()

    handler.run_in_background(run())
    return message_id
