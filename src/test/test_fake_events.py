"""Tests for fake Twitch events (#343): building them from the editor's fields, and running an event script for one as
a preview or on stream."""

import asyncio
from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import Final
from typing import Optional

import pytest
from sqlmodel import SQLModel

from chatbot2k import fake_events
from chatbot2k.database.engine import Database
from chatbot2k.fake_events import FAKE_EVENT_FIELDS
from chatbot2k.fake_events import FakeEventBusyError
from chatbot2k.fake_events import FakeEventError
from chatbot2k.fake_events import FieldInput
from chatbot2k.fake_events import fake_event_defaults
from chatbot2k.fake_events import make_fake_event
from chatbot2k.fake_events import run_fake_event
from chatbot2k.fake_redeems import EntryKind
from chatbot2k.fake_redeems import RecordingEffects
from chatbot2k.fake_redeems import TimelineEntry
from chatbot2k.scripting_engine.compiler import CompiledScript
from chatbot2k.scripting_engine.compiler import CompileError
from chatbot2k.scripting_engine.compiler import carry_over_store_values
from chatbot2k.scripting_engine.compiler import compile_script
from chatbot2k.scripting_engine.database_persistent_store import DatabasePersistentStore
from chatbot2k.scripting_engine.effects import ChatMessageEffect
from chatbot2k.scripting_engine.effects import PreviewEffects
from chatbot2k.scripting_engine.effects import TtsEffect
from chatbot2k.scripting_engine.environment import TtsSayOutcome
from chatbot2k.scripting_engine.event_data import EVENT_FIELDS
from chatbot2k.scripting_engine.event_data import event_fields
from chatbot2k.scripting_engine.event_data import format_field
from chatbot2k.scripting_engine.stores import StoreKey
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.scripting_engine.types.value import NumberValue
from chatbot2k.stage.animations import AnimationPhase
from chatbot2k.stage.animations import parse_animation
from chatbot2k.stage.assets import Asset
from chatbot2k.stage.assets import AssetKind
from chatbot2k.stage.script_effects import ElementRequest
from chatbot2k.stage.templates import require_template
from chatbot2k.twitch_events.models import CheerEvent
from chatbot2k.twitch_events.models import GiftSubsEvent
from chatbot2k.twitch_events.models import ResubMessageEvent
from chatbot2k.twitch_events.models import TwitchEventKind
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from test.test_execution import _app_state  # type: ignore[reportPrivateUsage]
from test.tts_fakes import RecordingPlayer

_NOW: Final = datetime(2026, 12, 21, 20, 0, tzinfo=UTC)


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    database.store_configuration_setting(ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT, "5")
    yield database


def test_the_fields_are_event_fields_of_their_kind() -> None:
    assert set(FAKE_EVENT_FIELDS) == set(TwitchEventKind)
    for kind, fields in FAKE_EVENT_FIELDS.items():
        assert len({field.name for field in fields}) == len(fields), kind
        for field in fields:
            assert field.name in EVENT_FIELDS, field.name
            assert kind in EVENT_FIELDS[field.name].kinds, (kind, field.name)
            if field.input == FieldInput.CHOICE:
                assert field.default in {value for value, _ in field.choices}


@pytest.mark.parametrize("kind", list(TwitchEventKind))
def test_every_kind_can_be_faked_with_the_defaults(kind: TwitchEventKind) -> None:
    event: Final = make_fake_event(kind, fake_event_defaults(kind), broadcaster_login="Streamer", now=_NOW)

    assert event.kind == kind
    assert event.message_id.startswith("fake-")
    assert event.timestamp == _NOW
    # The script sees the entered values.
    fields: Final = event_fields(event)
    for field in FAKE_EVENT_FIELDS[kind]:
        if field.input == FieldInput.CHECKBOX:
            assert fields[field.name] is (field.default == "on"), field.name
        elif field.default:
            # The message as written (`message` is cleaned, e.g. without cheermotes).
            name = "message_raw" if field.name == "message" else field.name
            assert format_field(fields[name]) == field.default, field.name


def test_the_entered_values_make_the_event() -> None:
    event: Final = make_fake_event(
        TwitchEventKind.RESUB_MESSAGE,
        {
            "user": "  Some   Viewer ",
            "tier": "3",
            "months": "24",
            "streak_months": "",
            "duration_months": "6",
            "message": "Hello\r\nthere ",
        },
        broadcaster_login="Streamer",
    )

    assert isinstance(event, ResubMessageEvent)
    assert event.user is not None
    assert (event.user.display_name, event.user.login) == ("Some Viewer", "some viewer")
    assert (event.tier, event.cumulative_months, event.streak_months, event.duration_months) == (3, 24, None, 6)
    assert event.message == "Hello\nthere"


def test_missing_fields_get_their_defaults() -> None:
    event: Final = make_fake_event(TwitchEventKind.CHEER, {"bits": "50"}, broadcaster_login="Streamer")

    assert isinstance(event, CheerEvent)
    assert event.user is not None
    assert (event.user.display_name, event.bits, event.message, event.is_anonymous) == ("TestViewer", 50, "", False)


def test_anonymous_gifts_have_no_user() -> None:
    event: Final = make_fake_event(
        TwitchEventKind.GIFT_SUBS,
        {"user": "Gifter", "is_anonymous": "on", "tier": "1", "gift_count": "10", "cumulative_gift_count": "100"},
        broadcaster_login="Streamer",
    )

    assert isinstance(event, GiftSubsEvent)
    assert (event.user, event.is_anonymous, event.total, event.cumulative_total) == (None, True, 10, None)


def test_problems_are_reported_per_field() -> None:
    with pytest.raises(FakeEventError) as error:
        make_fake_event(
            TwitchEventKind.RESUB_MESSAGE,
            {
                "user": "x" * 26,
                "tier": "4",
                "months": "0",
                "streak_months": "many",
                "duration_months": "",
                "message": "y" * 501,
            },
            broadcaster_login="Streamer",
        )

    assert error.value.errors == [
        "Viewer: use at most 25 characters.",
        "Tier: choose one of the options.",
        "Viewer's text: use at most 500 characters.",
        "Months in total: enter a number from 1 to 10,000,000.",
        "Months in a row: enter a whole number.",
        "Months paid for at once: enter a number.",
    ]


async def _compile(app_state: object, source: str, name: str = "alert") -> CompiledScript:
    compiled: Final = await compile_script(name, source, TriggerKind.EVENT, app_state)  # type: ignore[arg-type]
    assert not isinstance(compiled, CompileError), compiled
    return compiled


def _kinds(timeline: list[TimelineEntry]) -> list[EntryKind]:
    return [entry.kind for entry in timeline]


_ALERT: Final = (
    "STORE count = 0; count = count + 1; "
    + "PRINT 'chat_send'('Thanks, ' + 'event_user'() + ' (' + 'event_field'('bits') + ')'); "
    + "PRINT 'tts_say'('event_field'('message')); PRINT count;"
)


@pytest.mark.asyncio
async def test_a_preview_lists_the_effects_and_changes_nothing(database: Database) -> None:
    recording: Final = RecordingPlayer()
    app_state: Final = _app_state(database, recording.player)
    compiled: Final = await _compile(app_state, _ALERT)
    database.add_event_script(
        name="alert",
        source_code=_ALERT,
        script_json=compiled.script_json,
        stores=compiled.stores,
        event_kinds=["cheer"],
    )
    store: Final = DatabasePersistentStore(database)
    store.store_values({StoreKey("alert", "count"): NumberValue(value=41)})
    event: Final = make_fake_event(
        TwitchEventKind.CHEER,
        {"user": "Alice", "bits": "100", "message": "Great stream"},
        broadcaster_login="Streamer",
    )

    timeline: Final = await run_fake_event(
        app_state,
        compiled=compiled,
        stores=carry_over_store_values(database.get_script_stores("alert"), compiled),
        event=event,
    )

    assert _kinds(timeline) == [
        EntryKind.EVENT,
        EntryKind.CHAT_MESSAGE,
        EntryKind.TTS,
        EntryKind.STORE_CHANGES,
        EntryKind.OUTPUT,
        EntryKind.FINISHED,
    ]
    assert timeline[0].title == "Alice cheered 100 bits"
    assert timeline[0].text == "Great stream"
    assert timeline[1].text == "Thanks, Alice (100)"
    assert timeline[2].title == "Read out"
    assert timeline[3].store_changes[0].before == "41"
    assert timeline[3].store_changes[0].after == "42"
    # Nothing happened on stream, and the stored value stays.
    assert recording.overlay == []
    assert store.read_values({StoreKey("alert", "count")}) == {StoreKey("alert", "count"): NumberValue(value=41)}


@pytest.mark.asyncio
async def test_on_stream_the_effects_happen_and_the_stored_values_stay(database: Database) -> None:
    app_state: Final = _app_state(database)
    compiled: Final = await _compile(app_state, _ALERT)
    live: Final = PreviewEffects(tts_outcome=TtsSayOutcome.PLAYED)
    event: Final = make_fake_event(
        TwitchEventKind.CHEER,
        {"user": "Alice", "bits": "100", "message": "Great stream"},
        broadcaster_login="Streamer",
    )

    timeline: Final = await run_fake_event(
        app_state, compiled=compiled, stores=compiled.stores, event=event, live_effects=live
    )

    assert live.recorded == [
        ChatMessageEffect(text="Thanks, Alice (100)"),
        TtsEffect(text="Great stream", language=None, outcome=TtsSayOutcome.PLAYED),
    ]
    assert [(entry.kind, entry.title) for entry in timeline[1:3]] == [
        (EntryKind.CHAT_MESSAGE, "The script sent a chat message"),
        (EntryKind.TTS, "Read out on stream"),
    ]
    assert "for real" in (timeline[0].detail or "")
    assert DatabasePersistentStore(database).read_values({StoreKey("alert", "count")}) == {}


@pytest.mark.asyncio
async def test_errors_are_shown_with_their_line(database: Database) -> None:
    app_state: Final = _app_state(database, RecordingPlayer().player)
    compiled: Final = await _compile(app_state, "PRINT 'x';\nPRINT 1 / 0;")
    event: Final = make_fake_event(TwitchEventKind.FOLLOW, {}, broadcaster_login="Streamer")

    timeline: Final = await run_fake_event(app_state, compiled=compiled, stores=[], event=event)

    assert timeline[-1].kind == EntryKind.ERROR
    assert timeline[-1].title == "The script failed (line 2)"


@pytest.mark.asyncio
async def test_texts_with_a_blocked_term_are_not_read_out_on_stream_either() -> None:
    live: Final = PreviewEffects()
    effects: Final = RecordingEffects(live)

    await effects.skip_say("bad", None, TtsSayOutcome.BLOCKED, "Blocked term: bad")
    outcome: Final = await effects.say("good", None)

    assert outcome == TtsSayOutcome.PLAYED
    entries: Final = [fake_events.live_effect_entry(effect) for effect in effects.recorded]
    assert [entry.title for entry in entries] == ["Not read out: blocked term", "Read out on stream"]


@pytest.mark.asyncio
async def test_overlay_effects_happen_through_the_live_effects_on_stream_and_are_listed() -> None:
    live: Final = PreviewEffects()
    effects: Final = RecordingEffects(live)
    template: Final = require_template("alert")
    request: Final = ElementRequest(
        template=template,
        root=template.root,
        text="Hi",
        enter=parse_animation("pop", AnimationPhase.ENTER),
        exit=parse_animation("fade", AnimationPhase.EXIT),
        layer_id=None,
    )

    handle: Final = await effects.stage.show(request)
    sound: Final = Asset(name="chime", kind=AssetKind.SOUND, url="/static/soundboard/stage-assets/chime.wav")
    await effects.stage.play_sound(sound)
    await effects.end_run()

    # The live effects did it (here a preview, which records it), and the timeline lists it.
    assert [type(effect).__name__ for effect in live.recorded] == [
        "OverlayShowEffect",
        "SoundEffect",
        "OverlayHideEffect",
    ]
    entries: Final = [fake_events.live_effect_entry(effect) for effect in effects.recorded]
    assert [entry.title for entry in entries] == [
        "Shown on the overlay: the template 'alert'",
        f"Played on the overlay: the sound '{sound.name}'",
    ]
    assert handle == "preview-1"


@pytest.mark.asyncio
async def test_only_one_fake_event_runs_at_a_time(database: Database) -> None:
    app_state: Final = _app_state(database, RecordingPlayer().player)
    compiled: Final = await _compile(app_state, "PRINT 'x';")
    event: Final = make_fake_event(TwitchEventKind.FOLLOW, {}, broadcaster_login="Streamer")
    lock: Final = fake_events._running  # type: ignore[reportPrivateUsage]
    await lock.acquire()
    try:
        with pytest.raises(FakeEventBusyError):
            await run_fake_event(app_state, compiled=compiled, stores=[], event=event)
    finally:
        lock.release()
    finished: Optional[list[TimelineEntry]] = await asyncio.wait_for(
        run_fake_event(app_state, compiled=compiled, stores=[], event=event), timeout=5
    )
    assert finished is not None


@pytest.mark.parametrize("on_stream", [False, True])
@pytest.mark.asyncio
async def test_a_fake_event_reports_the_simulated_trigger(database: Database, on_stream: bool) -> None:
    app_state: Final = _app_state(database, RecordingPlayer().player)
    compiled: Final = await _compile(app_state, "PRINT 'trigger'() + ' ' + 'event_user'();")
    event: Final = make_fake_event(TwitchEventKind.FOLLOW, {"user": "Bob"}, broadcaster_login="Streamer")

    timeline: Final = await run_fake_event(
        app_state, compiled=compiled, stores=[], event=event, live_effects=PreviewEffects() if on_stream else None
    )

    (output,) = [entry for entry in timeline if entry.kind == EntryKind.OUTPUT]
    assert output.text == "event:follow Bob"
