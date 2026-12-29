"""Tests for the event scripts (#340): the event functions with the fields of every kind of event, their static checks,
and the handler that runs the scripts for incoming Twitch events (late events, several scripts, the outcome in the
event log)."""

import asyncio
import json
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from typing import Final
from typing import Optional
from typing import override

import pytest
from sqlmodel import SQLModel

from chatbot2k.app_state import AppState
from chatbot2k.database.engine import Database
from chatbot2k.database.tables import TwitchEventScriptRun
from chatbot2k.event_log import EventLog
from chatbot2k.event_scripts import INTERRUPTED_ERROR
from chatbot2k.event_scripts import LATE_TOLERANCE
from chatbot2k.event_scripts import EventScriptHandler
from chatbot2k.event_scripts import EventScriptsOutcome
from chatbot2k.event_scripts import ReplayError
from chatbot2k.moderation.checks import TermAction
from chatbot2k.moderation.checks import TermMatch
from chatbot2k.moderation.text_moderation import add_term
from chatbot2k.script_runs.budget import ExecutionBudget
from chatbot2k.script_runs.effects import Effects
from chatbot2k.script_runs.effects import TtsSayOutcome
from chatbot2k.script_runs.errors import ExecutionError
from chatbot2k.script_runs.preview_effects import ChatMessageEffect
from chatbot2k.script_runs.preview_effects import PreviewEffects
from chatbot2k.script_runs.preview_effects import TtsEffect
from chatbot2k.script_runs.runs import EventScriptResult
from chatbot2k.script_versions import save_v3_script
from chatbot2k.scripting.catalogue.triggers import TriggerKind as V3TriggerKind
from chatbot2k.scripting_engine.analysis import check_script
from chatbot2k.scripting_engine.environment import ExecutionEnvironment
from chatbot2k.scripting_engine.event_data import EVENT_FIELDS
from chatbot2k.scripting_engine.event_data import event_fields
from chatbot2k.scripting_engine.lexer import Lexer
from chatbot2k.scripting_engine.parser import Parser
from chatbot2k.scripting_engine.runner import run_event_script
from chatbot2k.scripting_engine.runner import run_script
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.scripting_engine.types.ast import Script
from chatbot2k.tts.player import TtsRequestInfo
from chatbot2k.twitch_events.dispatcher import TwitchEventDispatcher
from chatbot2k.twitch_events.models import CheerEvent
from chatbot2k.twitch_events.models import FollowEvent
from chatbot2k.twitch_events.models import GiftSubsEvent
from chatbot2k.twitch_events.models import HypeTrainBeginEvent
from chatbot2k.twitch_events.models import HypeTrainContribution
from chatbot2k.twitch_events.models import HypeTrainEndEvent
from chatbot2k.twitch_events.models import HypeTrainProgressEvent
from chatbot2k.twitch_events.models import RaidEvent
from chatbot2k.twitch_events.models import ResubMessageEvent
from chatbot2k.twitch_events.models import StreamOfflineEvent
from chatbot2k.twitch_events.models import StreamOnlineEvent
from chatbot2k.twitch_events.models import SubscribeEvent
from chatbot2k.twitch_events.models import TwitchEvent
from chatbot2k.twitch_events.models import TwitchEventKind
from chatbot2k.twitch_events.models import TwitchUser
from chatbot2k.twitch_events.parsing import parse_notification
from chatbot2k.utils.changes import ChangeSignal
from test.mock_store import MockStore
from test.test_execution import _app_state  # type: ignore[reportPrivateUsage]

_NOW: Final = datetime(2026, 12, 21, 18, 0, 0, tzinfo=UTC)
_BROADCASTER: Final = TwitchUser(user_id="1337", login="cool_user", display_name="Cool_User")
_VIEWER: Final = TwitchUser(user_id="1234", login="cool_viewer", display_name="Cool_Viewer")
_RAIDER: Final = TwitchUser(user_id="555", login="raider", display_name="Raider")
_LATER: Final = _NOW + timedelta(minutes=5)


def _follow(message_id: str = "follow-1", *, at: datetime = _NOW) -> FollowEvent:
    return FollowEvent(message_id=message_id, timestamp=at, broadcaster=_BROADCASTER, user=_VIEWER, followed_at=at)


def _resub(message: str = "Love the stream https://example.com !!!!!!") -> ResubMessageEvent:
    return ResubMessageEvent(
        message_id="resub-1",
        timestamp=_NOW,
        broadcaster=_BROADCASTER,
        user=_VIEWER,
        tier=2,
        message=message,
        cumulative_months=14,
        streak_months=None,
        duration_months=3,
    )


def _anonymous_gift() -> GiftSubsEvent:
    return GiftSubsEvent(
        message_id="gift-1",
        timestamp=_NOW,
        broadcaster=_BROADCASTER,
        user=None,
        total=5,
        tier=1,
        is_anonymous=True,
        cumulative_total=None,
    )


def _cheer() -> CheerEvent:
    return CheerEvent(
        message_id="cheer-1",
        timestamp=_NOW,
        broadcaster=_BROADCASTER,
        user=_VIEWER,
        bits=250,
        message="Cheer250 hype!",
        is_anonymous=False,
    )


def _hype_train_fields() -> dict[str, object]:
    return {
        "timestamp": _NOW,
        "broadcaster": _BROADCASTER,
        "hype_train_id": "train-1",
        "level": 3,
        "total": 4200,
        "top_contributions": (HypeTrainContribution(user=_VIEWER, type="bits", total=1000),),
        "started_at": _NOW - timedelta(minutes=4),
        "train_type": "golden_kappa",
        "is_shared_train": True,
    }


def _every_kind() -> list[TwitchEvent]:
    """One event of every kind."""
    return [
        _follow(),
        SubscribeEvent(
            message_id="sub-1", timestamp=_NOW, broadcaster=_BROADCASTER, user=_VIEWER, tier=1, is_gift=True
        ),
        _resub(),
        _anonymous_gift(),
        _cheer(),
        RaidEvent(message_id="raid-1", timestamp=_NOW, broadcaster=_BROADCASTER, user=_RAIDER, viewers=42),
        HypeTrainBeginEvent(
            message_id="hype-begin-1",
            **_hype_train_fields(),  # type: ignore[arg-type]
            progress=200,
            goal=1800,
            expires_at=_NOW + timedelta(minutes=5),
            all_time_high_level=4,
            all_time_high_total=9000,
        ),
        HypeTrainProgressEvent(
            message_id="hype-progress-1",
            **_hype_train_fields(),  # type: ignore[arg-type]
            progress=300,
            goal=1800,
            expires_at=_NOW + timedelta(minutes=5),
        ),
        HypeTrainEndEvent(
            message_id="hype-end-1",
            **_hype_train_fields(),  # type: ignore[arg-type]
            ended_at=_NOW,
            cooldown_ends_at=_NOW + timedelta(hours=1),
        ),
        StreamOnlineEvent(
            message_id="online-1",
            timestamp=_NOW,
            broadcaster=_BROADCASTER,
            stream_id="stream-1",
            stream_type="live",
            started_at=_NOW - timedelta(seconds=10),
        ),
        StreamOfflineEvent(message_id="offline-1", timestamp=_NOW, broadcaster=_BROADCASTER),
    ]


def _parse(source: str, name: str = "alert") -> Script:
    return Parser(name, Lexer(source).tokenize()).parse()


async def _no_scripts(script_name: str, *args: str, environment: ExecutionEnvironment) -> str:
    raise ExecutionError(f"Script '{script_name}' not found.")


async def _run(
    source: str,
    event: TwitchEvent,
    *,
    effects: Optional[Effects] = None,
    app_state: Optional[AppState] = None,
) -> EventScriptResult:
    return await run_event_script(
        _parse(source),
        event=event,
        effects=PreviewEffects() if effects is None else effects,
        persistent_store=MockStore(),
        call_script=_no_scripts,
        app_state=_app_state() if app_state is None else app_state,
        timeout_seconds=5.0,
    )


# --- The event functions ---


def test_every_kind_has_a_value_for_every_field() -> None:
    kinds: Final = set[TwitchEventKind]()
    for event in _every_kind():
        fields = event_fields(event)
        assert fields.keys() == EVENT_FIELDS.keys()
        assert fields["kind"] == event.kind.value
        # The fields that don't apply to the kind hold the field's empty value.
        for name, field in EVENT_FIELDS.items():
            assert type(fields[name]) is type(field.empty), name
            if event.kind not in field.kinds:
                assert fields[name] == field.empty, (event.kind, name)
        kinds.add(event.kind)
    assert kinds == set(TwitchEventKind)


@pytest.mark.asyncio
async def test_the_event_functions_read_a_follow() -> None:
    result: Final = await _run(
        "PRINT 'event_type'() + '|' + 'event_user'() + '|' + 'event_user_login'() + '|' + 'trigger'() + '|';"
        + "PRINT 'event_field'('user_id') + '|' + 'event_field'('months') + '|' + 'event_field'('message') + '|';"
        + "PRINT 'event_field'('is_gift') + '|' + 'event_field'('timestamp');",
        _follow(),
    )
    assert result == EventScriptResult(
        output=f"follow|Cool_Viewer|cool_viewer|event:follow|1234|0||false|{int(_NOW.timestamp())}", error=None
    )


@pytest.mark.asyncio
async def test_a_resub_has_the_months_the_tier_and_the_message() -> None:
    result: Final = await _run(
        "PRINT 'event_field'('months') + '|' + 'event_field'('amount') + '|' + 'event_field'('streak_months') + '|';"
        + "PRINT 'event_field'('duration_months') + '|' + 'event_field'('tier') + '|';"
        + "PRINT 'event_field'('message') + '|' + 'event_field'('message_raw') + '|';"
        + "PRINT $'event_field'('months') >= 12 ? 'veteran' : 'new';",
        _resub(),
    )
    assert result.error is None
    assert result.output == "14|14|0|3|2|Love the stream !|Love the stream https://example.com !!!!!!|veteran"


@pytest.mark.asyncio
async def test_an_anonymous_gift_has_no_user() -> None:
    result: Final = await _run(
        "PRINT '[' + 'event_user'() + ']|' + 'event_field'('is_anonymous') + '|' + 'event_field'('gift_count') + '|';"
        + "PRINT 'event_field'('amount') + '|' + 'event_field'('cumulative_gift_count');",
        _anonymous_gift(),
    )
    assert result == EventScriptResult(output="[]|true|5|5|0", error=None)


@pytest.mark.asyncio
async def test_cheers_raids_hype_trains_and_stream_online_have_their_fields() -> None:
    events: Final = {event.kind: event for event in _every_kind()}
    cheer: Final = await _run(
        "PRINT 'event_field'('bits') + '|' + 'event_field'('amount') + '|' + 'event_field'('message');",
        events[TwitchEventKind.CHEER],
    )
    assert cheer.output == "250|250|hype!"
    raid: Final = await _run(
        "PRINT 'event_user'() + '|' + 'event_field'('viewers') + '|' + 'event_field'('amount');",
        events[TwitchEventKind.RAID],
    )
    assert raid.output == "Raider|42|42"
    begin: Final = await _run(
        "PRINT 'event_field'('level') + '|' + 'event_field'('points') + '|' + 'event_field'('progress') + '|';"
        + "PRINT 'event_field'('goal') + '|' + 'event_field'('all_time_high_level') + '|';"
        + "PRINT 'event_field'('all_time_high_points') + '|' + 'event_field'('train_type') + '|';"
        + "PRINT 'event_field'('is_shared_train') + '|' + 'event_user'();",
        events[TwitchEventKind.HYPE_TRAIN_BEGIN],
    )
    assert begin.output == "3|4200|200|1800|4|9000|golden_kappa|true|"
    end: Final = await _run(
        "PRINT 'event_field'('cooldown_ends_at') + '|' + 'event_field'('progress');",
        events[TwitchEventKind.HYPE_TRAIN_END],
    )
    assert end.output == f"{int((_NOW + timedelta(hours=1)).timestamp())}|0"
    online: Final = await _run(
        "PRINT 'event_field'('stream_type') + '|' + 'event_field'('started_at');",
        events[TwitchEventKind.STREAM_ONLINE],
    )
    assert online.output == f"live|{int((_NOW - timedelta(seconds=10)).timestamp())}"


@pytest.mark.asyncio
async def test_an_unknown_field_fails_with_the_list_of_fields() -> None:
    result: Final = await _run("LET name = 'mon' + 'ths'; PRINT 'event_field'(name + 'x');", _follow())
    assert result.output is None
    assert result.error is not None
    assert "Events have no field 'monthsx'" in result.error
    assert "months" in result.error
    assert result.error_line == 1


@pytest.mark.asyncio
async def test_the_event_functions_fail_outside_of_event_scripts() -> None:
    # E.g. called with a computed name, which the static check doesn't see.
    with pytest.raises(ExecutionError, match="only available in event scripts"):
        await run_script(
            _parse("PRINT ('event_' + 'type')();"),
            arguments=[],
            environment=ExecutionEnvironment(
                persistent_store=MockStore(), effects=PreviewEffects(), budget=ExecutionBudget()
            ),
            call_script=_no_scripts,
            app_state=_app_state(),
            timeout_seconds=5.0,
        )


@pytest.mark.asyncio
async def test_the_viewer_text_of_an_event_is_checked_before_it_is_read_out() -> None:
    app_state: Final = _app_state()
    add_term(app_state.database, "fuck", match=TermMatch.WORD, action=TermAction.BLOCK)
    effects: Final = PreviewEffects()
    result: Final = await _run(
        "PRINT 'tts_say'('event_user'() + ' says: ' + 'event_field'('message')) + '|';"
        + "PRINT 'tts_say'('Thanks for ' + 'event_field'('months') + ' months!');",
        _resub("f u c k this"),
        effects=effects,
        app_state=app_state,
    )
    assert result == EventScriptResult(output="blocked|played", error=None)
    assert [(effect.text, effect.outcome) for effect in effects.recorded if isinstance(effect, TtsEffect)] == [
        ("Cool_Viewer says: f u c k this", TtsSayOutcome.BLOCKED),
        ("Thanks for 14 months!", TtsSayOutcome.PLAYED),
    ]


# --- The static checks ---


@pytest.mark.parametrize(
    "source",
    ["PRINT 'event_type'();", "PRINT 'event_user'();", "PRINT 'event_user_login'();", "PRINT 'event_field'('bits');"],
)
def test_event_functions_are_only_allowed_in_event_scripts(source: str) -> None:
    name: Final = source.split("'")[1]
    script: Final = _parse(source)
    assert check_script(script, TriggerKind.EVENT) == []
    assert check_script(script, TriggerKind.COMMAND) == [f"'{name}' can only be used in event scripts."]
    assert check_script(_parse(source + " PRINT 'redeem_fulfill'();"), TriggerKind.REWARD) == [
        f"'{name}' can only be used in event scripts."
    ]
    assert check_script(script, [TriggerKind.EVENT, TriggerKind.COMMAND]) == [
        f"'{name}' can only be used in event scripts, and this script also has other triggers (command)."
    ]


def test_event_scripts_can_read_texts_out_but_command_scripts_cannot() -> None:
    script: Final = _parse("PRINT 'tts_say'('event_user'());")
    assert check_script(script, TriggerKind.EVENT) == []
    assert check_script(_parse("PRINT 'tts_say'('hi');"), TriggerKind.COMMAND) == [
        "'tts_say' can only be used in event scripts and reward scripts."
    ]
    # Reward-only functions stay reward-only.
    assert check_script(_parse("PRINT 'redeem_user'();"), TriggerKind.EVENT) == [
        "'redeem_user' can only be used in reward scripts."
    ]


def test_unknown_fields_and_parameters_are_found_when_saving() -> None:
    assert check_script(_parse("PRINT 'event_field'('month');"), TriggerKind.EVENT) == [
        f"Events have no field 'month'. The fields are: {', '.join(EVENT_FIELDS)}."
    ]
    assert check_script(_parse("PARAMS name; PRINT name;"), TriggerKind.EVENT) == [
        "An event script gets no arguments, so it can't have PARAMS."
    ]


# --- The handler ---


_WAIT: Final = "(waits)"


def _v3(body: str, *, declarations: str = "") -> str:
    """An event script in the new language: `body` is the code of `main(trigger: Trigger)`."""
    parameter: Final = "trigger: Trigger" if "trigger" in body else ""
    return f"{declarations}function main({parameter}) {{\n{body}\n}}\n"


def _log(text: str) -> str:
    return _v3(f'    log("{text}");')


def _send(text: str) -> str:
    return _v3(f'    chat.send("{text}");')


_WELCOME: Final = _v3(
    '    let Trigger::Follow(event) = trigger;\n    chat.send("Welcome, {event.user.name}!");\n    log("done");'
)
# Sends `_WAIT`, which waits until the test releases it (`_WaitingEffects`), then logs "done".
_WAITS: Final = _v3(f'    chat.send("{_WAIT}");\n    log("done");')


class _WaitingEffects(PreviewEffects):  # pyright: ignore[reportGeneralTypeIssues]
    """Records the effects; sending the chat message `_WAIT` waits until `release` is set, like a script that waits
    for its TTS."""

    def __init__(self, release: asyncio.Event) -> None:
        super().__init__()
        self._release: Final = release

    @override
    async def send_chat_message(self, text: str) -> None:
        if text == _WAIT:
            await self._release.wait()
        await super().send_chat_message(text)


class _Setup:
    """A handler with recorded effects, a database and a clock."""

    def __init__(
        self,
        database: Database,
        *,
        now: datetime = _NOW,
        cheermote_prefixes: Optional[Callable[[], Awaitable[frozenset[str]]]] = None,
    ) -> None:
        self.database = database
        self.now = now
        self.effects: dict[str, PreviewEffects] = {}
        self.changes = ChangeSignal()
        self.app_state = _app_state(database)
        self.event_log = EventLog(database=database, changes=self.changes, now=lambda: self.now)
        # Released by the test, to see that the handler doesn't wait for the scripts.
        self.release = asyncio.Event()
        self.release.set()

        def make_effects(info: TtsRequestInfo) -> Effects:
            effects: Final = _WaitingEffects(self.release)
            self.effects[f"{info.redemption_id}/{info.reward_title}"] = effects
            return effects

        async def call_script(script_name: str, *args: str, environment: ExecutionEnvironment) -> str:
            await self.release.wait()
            return ""

        self.handler = EventScriptHandler(
            app_state=self.app_state,
            database=database,
            event_log=self.event_log,
            make_effects=make_effects,
            call_script=call_script,
            timeout_seconds=lambda: 5.0,
            now=lambda: self.now,
            changes=self.changes,
            cheermote_prefixes=cheermote_prefixes,
        )

    async def add(self, name: str, source: str, *kinds: TwitchEventKind) -> None:
        """Adds an event script in the new language (since the switch-over, #530, the only one that runs)."""
        self.database.add_event_script(
            name=name, source_code="", script_json="", stores=[], event_kinds=[kind.value for kind in kinds]
        )
        save_v3_script(self.app_state, name, source, [V3TriggerKind(kind.value) for kind in kinds])

    def chat(self, message_id: str, script_name: str) -> list[str]:
        effects: Final = self.effects.get(f"{message_id}/{script_name}")
        if effects is None:
            return []
        return [effect.text for effect in effects.recorded if isinstance(effect, ChatMessageEffect)]

    def outcome(self, message_id: str) -> Optional[str]:
        record: Final = self.database.get_twitch_event(message_id)
        assert record is not None
        return record.outcome

    def runs(self, message_id: str) -> list[TwitchEventScriptRun]:
        return self.database.get_event_script_runs([message_id])


_EVENTUALLY_TIMEOUT_SECONDS: Final = 10.0


async def _eventually(condition: Callable[[], bool], message: str) -> None:
    """Waits until the condition holds: the scripts run in the background, and on a slow machine (e.g. CI with
    coverage) they can take a while."""
    deadline: Final = asyncio.get_running_loop().time() + _EVENTUALLY_TIMEOUT_SECONDS
    while not condition():
        assert asyncio.get_running_loop().time() < deadline, message
        await asyncio.sleep(0.01)


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


@pytest.fixture
def setup(database: Database) -> _Setup:
    return _Setup(database)


@pytest.mark.asyncio
async def test_an_event_runs_its_script_with_real_effects(setup: _Setup) -> None:
    await setup.add("follow_alert", _WELCOME, TwitchEventKind.FOLLOW)
    dispatcher: Final = TwitchEventDispatcher()
    setup.handler.subscribe(dispatcher)

    await dispatcher.publish(_follow())
    await setup.handler.wait_until_idle()

    assert setup.chat("follow-1", "follow_alert") == ["Welcome, Cool_Viewer!"]
    assert setup.outcome("follow-1") == EventScriptsOutcome.RAN
    runs: Final = setup.runs("follow-1")
    assert [(run.script_name, run.output, run.error, run.finished_at is not None) for run in runs] == [
        ("follow_alert", "done", None, True)
    ]


@pytest.mark.asyncio
async def test_a_run_with_a_missing_asset_ends_with_warnings(setup: _Setup) -> None:
    # The asset is deleted after the script was saved (saving checks the names of the assets).
    setup.database.put_stage_asset(name="fanfare", kind="sound", filename="fanfare.wav", size_bytes=1, uploaded_at=_NOW)
    await setup.add("follow_alert", _v3('    sound.play("fanfare");\n    log("done");'), TwitchEventKind.FOLLOW)
    setup.database.remove_stage_asset("fanfare")

    await setup.handler.handle(_follow())
    await setup.handler.wait_until_idle()

    assert setup.outcome("follow-1") == EventScriptsOutcome.RAN
    (run,) = setup.runs("follow-1")
    assert (run.output, run.error) == ("done", None)
    assert run.warnings == "`sound.play`: the asset 'fanfare' doesn't exist, so no sound plays."


@pytest.mark.asyncio
async def test_every_script_of_the_kind_runs_and_others_do_not(setup: _Setup) -> None:
    alert: Final = _v3(
        '    match trigger {\n        Trigger::Follow(_) => chat.send("Alert: follow"),\n'
        + '        Trigger::Cheer(_) => chat.send("Alert: cheer"),\n    }'
    )
    await setup.add("alert", alert, TwitchEventKind.FOLLOW, TwitchEventKind.CHEER)
    counter: Final = _v3('    follows += 1;\n    log("{follows}");', declarations="store follows: Int = 0;\n")
    await setup.add("counter", counter, TwitchEventKind.FOLLOW)
    await setup.add("raid_alert", _send("Raid!"), TwitchEventKind.RAID)

    await setup.handler.handle(_follow())
    await setup.handler.handle(_follow("follow-2"))
    await setup.handler.handle(_cheer())
    await setup.handler.wait_until_idle()

    assert setup.chat("follow-1", "alert") == ["Alert: follow"]
    assert setup.chat("cheer-1", "alert") == ["Alert: cheer"]
    assert [run.script_name for run in setup.runs("follow-1")] == ["alert", "counter"]
    assert [run.output for run in setup.runs("follow-2")] == [None, "2"]
    assert [run.script_name for run in setup.runs("cheer-1")] == ["alert"]
    assert not any(key.endswith("/raid_alert") for key in setup.effects)
    store: Final = setup.database.get_script_store(script_name="counter", store_name="follows")
    assert store is not None
    assert json.loads(store.value_json) == {"type": "Int", "value": 2}


@pytest.mark.asyncio
async def test_the_handler_returns_before_the_scripts_finish(setup: _Setup) -> None:
    # A script that waits (e.g. for its TTS) doesn't hold up the dispatcher, or the other scripts.
    await setup.add("slow", _WAITS, TwitchEventKind.FOLLOW)
    await setup.add("quick", _send("quick"), TwitchEventKind.FOLLOW)
    setup.release.clear()

    await setup.handler.handle(_follow())
    # The quick script finishes on its own.
    await _eventually(
        lambda: any(run.script_name == "quick" and run.finished_at is not None for run in setup.runs("follow-1")),
        "The quick script didn't finish",
    )

    assert setup.outcome("follow-1") == EventScriptsOutcome.RUNNING
    assert setup.chat("follow-1", "quick") == ["quick"]
    assert {run.script_name: run.finished_at is None for run in setup.runs("follow-1")} == {
        "slow": True,
        "quick": False,
    }
    setup.release.set()
    await setup.handler.wait_until_idle()
    assert setup.outcome("follow-1") == EventScriptsOutcome.RAN


@pytest.mark.asyncio
async def test_late_events_are_recorded_but_run_no_scripts(setup: _Setup) -> None:
    await setup.add("alert", _send("Hi!"), TwitchEventKind.FOLLOW)
    setup.now = _NOW + LATE_TOLERANCE + timedelta(seconds=1)

    await setup.handler.handle(_follow())
    await setup.handler.handle(_follow("follow-2", at=setup.now - LATE_TOLERANCE))
    await setup.handler.wait_until_idle()

    assert setup.outcome("follow-1") == EventScriptsOutcome.SKIPPED_LATE
    assert setup.runs("follow-1") == []
    assert setup.chat("follow-1", "alert") == []
    # Within the tolerance, it still runs.
    assert setup.outcome("follow-2") == EventScriptsOutcome.RAN


@pytest.mark.asyncio
async def test_late_events_without_scripts_are_marked_too(setup: _Setup) -> None:
    setup.now = _LATER
    await setup.handler.handle(_follow())
    assert setup.outcome("follow-1") == EventScriptsOutcome.SKIPPED_LATE
    # Timely events without a script have no outcome.
    setup.now = _NOW
    await setup.handler.handle(_follow("follow-2"))
    assert setup.outcome("follow-2") is None


@pytest.mark.asyncio
async def test_a_redelivered_event_runs_no_scripts_again(setup: _Setup, database: Database) -> None:
    await setup.add("alert", _send("Hi!"), TwitchEventKind.FOLLOW)
    await setup.handler.handle(_follow())
    await setup.handler.wait_until_idle()

    # After a restart (a new handler, and a dispatcher that doesn't know the message ID), Twitch sends it again.
    restarted: Final = _Setup(database)
    await restarted.handler.handle(_follow())
    await restarted.handler.wait_until_idle()

    assert len(setup.runs("follow-1")) == 1
    assert restarted.effects == {}
    assert setup.outcome("follow-1") == EventScriptsOutcome.RAN


@pytest.mark.asyncio
async def test_a_failing_script_is_recorded_with_its_error_and_line(setup: _Setup) -> None:
    await setup.add("broken", _v3('    let zero = 0;\n    log("{1 / zero}");'), TwitchEventKind.CHEER)
    await setup.add("fine", _log("fine"), TwitchEventKind.CHEER)

    await setup.handler.handle(_cheer())
    await setup.handler.wait_until_idle()

    assert setup.outcome("cheer-1") == EventScriptsOutcome.FAILED
    runs: Final = {run.script_name: run for run in setup.runs("cheer-1")}
    assert runs["broken"].output is None
    assert runs["broken"].error is not None
    assert runs["broken"].error_line == 3  # The division, below `function main() {`.
    assert runs["fine"].output == "fine"


@pytest.mark.asyncio
async def test_runs_interrupted_by_a_restart_are_marked_as_failed(setup: _Setup, database: Database) -> None:
    await setup.add("slow", _WAITS, TwitchEventKind.FOLLOW)
    setup.release.clear()
    running: Final = asyncio.create_task(setup.handler.run())
    await setup.handler.handle(_follow())
    await _eventually(lambda: len(setup.runs("follow-1")) == 1, "The script didn't start")
    assert setup.outcome("follow-1") == EventScriptsOutcome.RUNNING

    # The bot stops while the script waits: the run never finishes.
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert setup.runs("follow-1")[0].finished_at is None

    # When it starts again, the run is marked as failed, but not the runs of the new start.
    restarted: Final = _Setup(database, now=_LATER)
    await restarted.handler.handle(_follow("follow-2", at=_LATER))
    restarting: Final = asyncio.create_task(restarted.handler.run())
    await _eventually(
        lambda: restarted.outcome("follow-1") == EventScriptsOutcome.FAILED and len(restarted.runs("follow-2")) == 1,
        "The interrupted run wasn't marked as failed, or the new one didn't start",
    )
    restarting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await restarting

    assert restarted.outcome("follow-1") == EventScriptsOutcome.FAILED
    run: Final = restarted.runs("follow-1")[0]
    assert run.finished_at is not None
    assert run.error == INTERRUPTED_ERROR
    assert restarted.runs("follow-2")[0].error != INTERRUPTED_ERROR


@pytest.mark.asyncio
async def test_deleting_an_event_deletes_its_runs(setup: _Setup, database: Database) -> None:
    await setup.add("alert", _log("hi"), TwitchEventKind.FOLLOW)
    await setup.handler.handle(_follow())
    await setup.handler.wait_until_idle()
    assert len(setup.runs("follow-1")) == 1

    assert database.delete_twitch_events_by_user(user_id=_VIEWER.user_id) == 1
    assert setup.runs("follow-1") == []


def _cheer_with(message: str) -> CheerEvent:
    return replace(_cheer(), message=message)


_CHEER_SCRIPT: Final = _v3(
    '    let Trigger::Cheer(event) = trigger;\n    chat.send("[{event.message}]|{event.message_raw}");'
)


@pytest.mark.asyncio
async def test_a_cheer_message_loses_the_channels_own_cheermotes_but_the_raw_text_and_the_record_keep_them(
    database: Database,
) -> None:
    calls: list[str] = []

    async def cheermote_prefixes() -> frozenset[str]:
        calls.append("get")
        return frozenset({"cheer", "myprefix"})

    setup: Final = _Setup(database, cheermote_prefixes=cheermote_prefixes)
    await setup.add("cheer_alert", _CHEER_SCRIPT, TwitchEventKind.CHEER)
    await setup.add("follow_alert", _log("done"), TwitchEventKind.FOLLOW)
    message: Final = "MyPrefix1000 great stream cheer50"

    await setup.handler.handle(_cheer_with(message))
    await setup.handler.handle(_follow())
    await setup.handler.wait_until_idle()

    assert setup.chat("cheer-1", "cheer_alert") == [f"[great stream]|{message}"]
    record: Final = database.get_twitch_event("cheer-1")
    assert record is not None
    assert record.user_message == message
    # Only cheers ask for the prefixes.
    assert calls == ["get"]


@pytest.mark.asyncio
async def test_a_cheer_message_loses_the_default_cheermotes_if_getting_the_prefixes_fails(database: Database) -> None:
    async def cheermote_prefixes() -> frozenset[str]:
        raise RuntimeError("Twitch can't be reached")

    setup: Final = _Setup(database, cheermote_prefixes=cheermote_prefixes)
    await setup.add("cheer_alert", _CHEER_SCRIPT, TwitchEventKind.CHEER)

    await setup.handler.handle(_cheer_with("Cheer100 Kappa5 hi myprefix10"))
    await setup.handler.wait_until_idle()

    assert setup.chat("cheer-1", "cheer_alert") == ["[hi myprefix10]|Cheer100 Kappa5 hi myprefix10"]
    assert setup.outcome("cheer-1") == EventScriptsOutcome.RAN


# --- Replays from the Event Log (#343) ---


def _parsed_follow(message_id: str = "follow-1", *, at: datetime = _NOW) -> TwitchEvent:
    """A follow with Twitch's payload, as the event log stores it (replays parse it again)."""
    return parse_notification(
        subscription_type="channel.follow",
        subscription_version="2",
        message_id=message_id,
        timestamp=at,
        event={
            "user_id": _VIEWER.user_id,
            "user_login": _VIEWER.login,
            "user_name": _VIEWER.display_name,
            "broadcaster_user_id": _BROADCASTER.user_id,
            "broadcaster_user_login": _BROADCASTER.login,
            "broadcaster_user_name": _BROADCASTER.display_name,
            "followed_at": at.isoformat(),
        },
    )


@pytest.mark.asyncio
async def test_a_late_event_can_be_replayed(setup: _Setup) -> None:
    await setup.add("alert", _WELCOME, TwitchEventKind.FOLLOW)
    setup.now = _LATER
    await setup.handler.handle(_parsed_follow())
    assert setup.outcome("follow-1") == EventScriptsOutcome.SKIPPED_LATE

    assert setup.handler.replay("follow-1")
    await setup.handler.wait_until_idle()

    assert setup.chat("follow-1", "alert") == ["Welcome, Cool_Viewer!"]
    assert setup.outcome("follow-1") == EventScriptsOutcome.RAN
    assert [(run.script_name, run.output) for run in setup.runs("follow-1")] == [("alert", "done")]


@pytest.mark.asyncio
async def test_a_replay_adds_runs_with_the_scripts_as_they_are_now(setup: _Setup) -> None:
    await setup.add("alert", _log("first"), TwitchEventKind.FOLLOW)
    await setup.handler.handle(_parsed_follow())
    await setup.handler.wait_until_idle()
    await setup.add("counter", _log("second"), TwitchEventKind.FOLLOW)

    assert setup.handler.replay("follow-1")
    await setup.handler.wait_until_idle()

    assert sorted((run.script_name, run.output) for run in setup.runs("follow-1")) == [
        ("alert", "first"),
        ("alert", "first"),
        ("counter", "second"),
    ]


@pytest.mark.asyncio
async def test_the_runs_of_a_replay_are_marked_with_its_time(setup: _Setup) -> None:
    await setup.add("alert", _log("hi"), TwitchEventKind.FOLLOW)
    await setup.handler.handle(_parsed_follow())
    await setup.handler.wait_until_idle()
    setup.now = _LATER

    assert setup.handler.replay("follow-1")
    await setup.handler.wait_until_idle()

    replayed_at: Final = [
        None if run.replayed_at is None else run.replayed_at.replace(tzinfo=UTC) for run in setup.runs("follow-1")
    ]
    assert replayed_at == [None, _LATER]


@pytest.mark.asyncio
async def test_a_replay_without_scripts_runs_nothing(setup: _Setup) -> None:
    await setup.handler.handle(_parsed_follow())

    assert not setup.handler.replay("follow-1")
    assert setup.outcome("follow-1") is None


@pytest.mark.asyncio
async def test_events_that_are_missing_running_or_unreadable_are_not_replayed(setup: _Setup) -> None:
    await setup.add("alert", _log("x"), TwitchEventKind.FOLLOW)
    with pytest.raises(ReplayError, match="isn't in the Event Log"):
        setup.handler.replay("unknown")

    setup.release.clear()
    await setup.add("waits", _WAITS, TwitchEventKind.FOLLOW)
    await setup.handler.handle(_parsed_follow())
    with pytest.raises(ReplayError, match="still running"):
        setup.handler.replay("follow-1")
    setup.release.set()
    await setup.handler.wait_until_idle()

    # Stored without Twitch's payload.
    await setup.handler.handle(_follow("follow-2"))
    await setup.handler.wait_until_idle()
    with pytest.raises(ReplayError, match="can't be read again"):
        setup.handler.replay("follow-2")


# --- Lanes (#342) ---


@pytest.mark.asyncio
async def test_queued_event_scripts_wait_for_each_other_in_their_lane(setup: _Setup) -> None:
    alert: Final = _v3(
        f'    let Trigger::Follow(event) = trigger;\n    chat.send("{_WAIT}");\n'
        + '    chat.send("Alert: {event.user.name}");'
    )
    await setup.add("alert", alert, TwitchEventKind.FOLLOW)
    setup.database.set_script_run_settings("alert", run_mode="queue", lane="alerts")
    await setup.add("confetti", _send("Confetti"), TwitchEventKind.FOLLOW)
    setup.release.clear()

    await setup.handler.handle(_follow())
    await setup.handler.handle(_follow("follow-2"))
    await _eventually(
        lambda: len(setup.app_state.lanes.view("alerts").waiting) == 1, "The second alert didn't wait in its lane"
    )

    # The script without a lane runs at once, also for the second event.
    await _eventually(lambda: setup.chat("follow-2", "confetti") == ["Confetti"], "Confetti didn't run")
    running: Final = setup.app_state.lanes.view("alerts").running
    assert running is not None
    assert running.origin.trigger == "Event: follow"
    setup.release.set()
    await setup.handler.wait_until_idle()

    assert setup.chat("follow-1", "alert") == [_WAIT, "Alert: Cool_Viewer"]
    assert setup.chat("follow-2", "alert") == [_WAIT, "Alert: Cool_Viewer"]
    assert setup.outcome("follow-2") == EventScriptsOutcome.RAN


@pytest.mark.asyncio
async def test_an_event_script_dropped_from_its_busy_lane_shows_why_in_the_event_log(setup: _Setup) -> None:
    await setup.add("alert", _WAITS, TwitchEventKind.FOLLOW)
    setup.database.set_script_run_settings("alert", run_mode="drop_if_busy", lane="alerts")
    setup.release.clear()

    await setup.handler.handle(_follow())
    await _eventually(lambda: setup.app_state.lanes.is_busy("alerts"), "The first alert didn't start")
    await setup.handler.handle(_follow("follow-2"))
    await _eventually(
        lambda: all(run.finished_at is not None for run in setup.runs("follow-2")) and bool(setup.runs("follow-2")),
        "The second alert wasn't dropped",
    )
    setup.release.set()
    await setup.handler.wait_until_idle()

    assert [run.output for run in setup.runs("follow-1")] == ["done"]
    assert [(run.output, run.error) for run in setup.runs("follow-2")] == [
        (None, "Dropped: the lane “alerts” was busy.")
    ]
    assert setup.outcome("follow-2") == EventScriptsOutcome.FAILED
