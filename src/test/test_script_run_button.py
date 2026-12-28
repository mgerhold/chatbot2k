"""The Run button of new-language scripts (#491, PR 20; spec §5.3): its dialog picks one of the saved script's triggers
and fills its fields, and the confirmed run goes through the script's lane with the real stored values and effects, as
the broadcaster (`run.caller()`) with the origin `RunButton`, recorded in the Event Log. Only fakes: the bot's effects
are recorded, nothing reaches Twitch or Discord."""

import asyncio
import json
from collections.abc import Coroutine
from datetime import UTC
from datetime import datetime
from html import unescape
from typing import Any
from typing import Final
from typing import override

import pytest
from fastapi.testclient import TestClient

from chatbot2k.database.engine import Database
from chatbot2k.database.tables import TwitchEventRecord
from chatbot2k.event_log import RUN_BUTTON_KIND
from chatbot2k.event_log import describe
from chatbot2k.event_log import kind_label
from chatbot2k.event_log import run_button_payload
from chatbot2k.routes.admin_event_log import get_event_script_handler
from chatbot2k.routes.admin_scripts import command_script_cards
from chatbot2k.script_runs.effects import Effects
from chatbot2k.script_runs.preview_effects import PreviewEffects
from chatbot2k.script_versions import save_v3_script
from chatbot2k.scripting.catalogue.triggers import TriggerKind as V3TriggerKind
from chatbot2k.tts.player import TtsRequestInfo
from chatbot2k.utils.changes import ChangeSignal
from test import test_admin_scripts_v3 as editors
from test.html_helpers import find_all_by_test_id
from test.html_helpers import find_by_test_id
from test.scripting.test_language_version import _AppState as _BaseAppState  # pyright: ignore[reportPrivateUsage]

database = editors.database
flag = editors.flag
twitch = editors.twitch
client = editors.client

_HTMX: Final = {"HX-Request": "true"}


class _AppState(_BaseAppState):
    """With the Event Log's change signal."""

    def __init__(self, database: Database) -> None:
        super().__init__(database)
        self._changes: Final = ChangeSignal()

    @property
    @override
    def twitch_event_changes(self) -> ChangeSignal:
        return self._changes


@pytest.fixture
def app_state(database: Database) -> _AppState:
    return _AppState(database)


class _FakeHandler:
    """The bot's handler as the Run button uses it: its effects are recorded, its background work is kept for the
    test to run."""

    def __init__(self) -> None:
        self.effects: Final[list[PreviewEffects]] = []
        self.work: Final[list[Coroutine[Any, Any, None]]] = []

    def live_effects_for(self, info: TtsRequestInfo) -> Effects:
        effects: Final = PreviewEffects()
        self.effects.append(effects)
        return effects

    def run_in_background(self, work: Coroutine[Any, Any, None]) -> None:
        self.work.append(work)

    def finish(self) -> None:
        for work in self.work:
            asyncio.run(work)


@pytest.fixture
def handler(client: TestClient) -> _FakeHandler:
    fake: Final = _FakeHandler()
    client.app.dependency_overrides[get_event_script_handler] = lambda: fake  # type: ignore[reportAttributeAccessIssue]
    return fake


def _command_script(app_state: _AppState, name: str, source: str) -> None:
    app_state.database.add_script(command=name, source_code="", script_json="", stores=[])
    save_v3_script(app_state, name, source, [V3TriggerKind.COMMAND])


COUNTER: Final = """\
store count: Int = 41;

function main(amount: Int) {
    count += amount;
    log("{run.caller():?} {run.origin():?}");
    chat.send("Count: {count}");
}
"""


def test_the_dialog_offers_the_saved_scripts_triggers_and_asks_first(client: TestClient, app_state: _AppState) -> None:
    _command_script(app_state, "counter", COUNTER)
    response: Final = client.get("/admin/scripts/v3/run", params={"name": "counter"}, headers=_HTMX)
    assert response.status_code == 200, response.text
    html: Final = unescape(response.text)
    assert "Run “counter” now?" in html and "This acts on stream" in html
    assert find_by_test_id(response.text, "v3-run-fields")["data-kind"] == "command"
    assert '<option value="command"' in html and '<option value="called"' not in html
    # The broadcaster runs it: no sender fields.
    assert 'name="sender_name"' not in html and 'name="command_arguments"' in html
    assert find_all_by_test_id(response.text, "confirm-script-run")


def test_a_switched_off_script_cant_run(client: TestClient, app_state: _AppState) -> None:
    _command_script(app_state, "counter", COUNTER)
    app_state.database.set_script_switched_off("counter", True)
    html: Final = unescape(client.get("/admin/scripts/v3/run", params={"name": "counter"}, headers=_HTMX).text)
    assert "The script is switched off." in html
    assert 'data-testid="confirm-script-run"' not in html


def test_running_needs_the_bot(client: TestClient, app_state: _AppState) -> None:
    _command_script(app_state, "counter", COUNTER)
    response: Final = client.post(
        "/admin/scripts/v3/run", data={"script_name": "counter", "test_trigger": "command"}, headers=_HTMX
    )
    assert response.status_code == 503


def test_the_run_acts_for_real_as_the_broadcaster_and_is_logged(
    client: TestClient, app_state: _AppState, handler: _FakeHandler
) -> None:
    _command_script(app_state, "counter", COUNTER)
    response: Final = client.post(
        "/admin/scripts/v3/run",
        data={"script_name": "counter", "test_trigger": "command", "command_arguments": "2"},
        headers=_HTMX,
    )
    assert response.status_code == 200, response.text
    assert "is running" in unescape(response.headers["HX-Trigger"])
    (record,) = app_state.database.get_twitch_events_by_user(user_id="1")
    assert (record.kind, record.outcome, record.user_login) == (RUN_BUTTON_KIND, "running", "streamer")
    assert describe(record) == "Streamer ran “counter” as “Chat command” with the Run button"

    handler.finish()
    (effects,) = handler.effects
    assert [effect.text for effect in effects.recorded] == ["Count: 43"]  # type: ignore[reportAttributeAccessIssue]
    row: Final = app_state.database.get_script_store(script_name="counter", store_name="count")
    assert row is not None and '"value":43' in row.value_json  # The real stored value.
    finished: Final = app_state.database.get_twitch_event(record.message_id)
    assert finished is not None and finished.outcome == "ran"
    (run,) = app_state.database.get_event_script_runs([record.message_id])
    assert run.script_name == "counter" and run.error is None and run.finished_at is not None
    assert run.output is not None and "level: Level::Broadcaster" in run.output and "RunOrigin::RunButton" in run.output
    assert 'login: "streamer"' in run.output
    # Not a Twitch event: not in the daily statistics.
    assert app_state.database.get_twitch_event_daily_statistics() == []


def test_a_reward_scripts_decision_is_listed_but_does_nothing(
    client: TestClient, app_state: _AppState, handler: _FakeHandler
) -> None:
    source: Final = """\
function main(trigger: Trigger) ~> Decision {
    let Trigger::Reward(redemption) = trigger;
    log("{redemption.user.name}: {redemption.input}");
    Decision::Refund("No.")
}
"""
    added: Final = client.post(
        "/admin/reward-scripts/add",
        data=editors._REWARD_FIELDS  # pyright: ignore[reportPrivateUsage]
        | {
            "source_code": source,
            "language": "3",
            "v3_settings": "1",
            "permission": "viewer",
            "is_user_input_required": "on",
        },
        headers=_HTMX,
    )
    assert added.status_code == 204, added.text
    (reward_script,) = app_state.database.get_reward_scripts()
    dialog: Final = unescape(
        client.get("/admin/scripts/v3/run", params={"name": reward_script.script_name}, headers=_HTMX).text
    )
    assert "does nothing" in dialog and 'name="fake_review"' not in dialog
    missing_text: Final = client.post(
        "/admin/scripts/v3/run",
        data={"script_name": reward_script.script_name, "test_trigger": "reward", "fake_user": "Viewer"},
        headers=_HTMX,
    )
    assert missing_text.status_code == 422
    response: Final = client.post(
        "/admin/scripts/v3/run",
        data={
            "script_name": reward_script.script_name,
            "test_trigger": "reward",
            "fake_user": "Viewer",
            "fake_text": "Hi",
        },
        headers=_HTMX,
    )
    assert response.status_code == 200, response.text
    handler.finish()
    (record,) = app_state.database.get_twitch_events_by_user(user_id="1")
    (run,) = app_state.database.get_event_script_runs([record.message_id])
    assert run.output is not None
    assert "Viewer: Hi" in run.output
    assert "Decision: refund (No.). Not applied: the Run button has no real redemption." in run.output
    assert not twitch_refunds(app_state)


def twitch_refunds(app_state: _AppState) -> list[object]:
    """Nothing about a redemption is recorded: there is none."""
    events: Final = app_state.database.get_twitch_events_by_user(user_id="1")
    return [record for record in events if record.kind == "redemption"]


def test_the_editor_and_the_scripts_page_have_the_run_button(client: TestClient, app_state: _AppState) -> None:
    _command_script(app_state, "counter", COUNTER)
    editor: Final = client.get("/admin/scripts/command/edit", params={"name": "counter"}).text
    assert len(find_all_by_test_id(editor, "script-run-button")) == 1
    assert 'id="script-run-dialog"' in editor
    # The Scripts page's card (the page itself needs the channel connection for the rewards).
    (card,) = command_script_cards(app_state)
    assert card.can_run
    # A new script has no Run button: it isn't saved yet.
    assert find_all_by_test_id(client.get("/admin/scripts/command/new?language=3").text, "script-run-button") == []


def test_the_run_button_records_describe_the_run() -> None:
    record: Final = TwitchEventRecord(
        message_id="run-button-1",
        kind=RUN_BUTTON_KIND,
        occurred_at=datetime.now(UTC),
        raw_payload=run_button_payload(script="alert", trigger="Twitch event: raid"),
        user_display_name="Streamer",
    )
    assert describe(record) == "Streamer ran “alert” as “Twitch event: raid” with the Run button"
    assert kind_label(RUN_BUTTON_KIND) == "Run button"
    assert json.loads(record.raw_payload) == {"script": "alert", "trigger": "Twitch event: raid"}
