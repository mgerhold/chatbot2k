"""Tests for the preview of alerts (#618, #349 A6): the operation `preview` runs the script generated in memory from the
draft (or the published version) for a fake event, on a virtual clock, and returns the timed scene: the overlay's
messages with their times (the hold, the intro, TTS and the outro decide them), the seed and the variant that played.
Nothing is written, and nothing reaches the overlay, the chat or Twitch."""

import asyncio
from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import Any
from typing import Final
from typing import Optional
from typing import cast

import pytest
from sqlmodel import SQLModel

from chatbot2k.alerts.operations import OPERATIONS
from chatbot2k.alerts.operations import Actor
from chatbot2k.alerts.operations import OperationError
from chatbot2k.alerts.preview import AlertPreviewer
from chatbot2k.alerts.publish import AlertPublisher
from chatbot2k.alerts.service import AlertService
from chatbot2k.alerts.service import OperationRequest
from chatbot2k.alerts.service import OperationResult
from chatbot2k.alerts.service import PermissionDenied
from chatbot2k.database.engine import Database
from chatbot2k.tts.player import TtsPlayer
from chatbot2k.tts.player import TtsPreview
from chatbot2k.tts.player import TtsPreviewChunk
from chatbot2k.tts.types import TtsLanguage
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from test.scripting.test_language_version import _AppState  # pyright: ignore[reportPrivateUsage]
from test.test_alerts_service import BROADCASTER
from test.test_alerts_service import MODERATOR
from test.test_alerts_service import counting_ids
from test.test_alerts_service import create
from test.test_alerts_service import edit
from test.test_alerts_service import otherwise

_NOW: Final = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
_TTS_SECONDS: Final = 6.0
_EVENT: Final = {"user": "Ada", "bits": "50", "message": "Hello there"}
_BIG_EVENT: Final = {"user": "Ada", "bits": "500", "message": "Hello there"}


class _FakeTts:
    """Synthesizes every text as one chunk of `_TTS_SECONDS`, without an engine."""

    def __init__(self) -> None:
        self.texts: list[str] = []

    async def preview(self, text: str, *, language: Optional[TtsLanguage] = None) -> TtsPreview:
        self.texts.append(text)
        chunk: Final = TtsPreviewChunk(text=text, audio_url="/tts/audio/fake.wav", duration_seconds=_TTS_SECONDS)
        return TtsPreview(
            language=language or TtsLanguage.ENGLISH,
            is_language_detected=language is None,
            chunks=[chunk],
            chunk_texts=[text],
            failed=False,
        )

    async def prepare(self, text: str, *, language: Optional[TtsLanguage] = None) -> TtsPreview:
        return await self.preview(text, language=language)

    @property
    def pause_between_chunks_ms(self) -> int:
        return 250

    def detect_language(self, text: str) -> TtsLanguage:
        del text
        return TtsLanguage.ENGLISH


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    database.store_configuration_setting(ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT, "5")
    yield database


@pytest.fixture
def app_state(database: Database) -> _AppState:
    return _AppState(database)


@pytest.fixture
def tts() -> _FakeTts:
    return _FakeTts()


@pytest.fixture
def service(database: Database, app_state: _AppState, tts: _FakeTts) -> AlertService:
    context: Final = counting_ids()
    return AlertService(
        database,
        context=lambda: context,
        now=lambda: _NOW,
        publisher=AlertPublisher(app_state),
        previewer=AlertPreviewer(app_state, tts_player=cast(TtsPlayer, tts)),
    )


def _cheers(service: AlertService) -> tuple[str, str, str]:
    """The alert "Cheers": "Otherwise" shows a text that fades in (500 ms) and out (400 ms), holds 4 s and sends a chat
    message; "Big" (from 100 bits) is a copy that reads the message out and holds until the last timed item (the TTS)
    ends, at least 4 s. Returns the alert's, the "Big" variant's and the "Otherwise" variant's IDs."""
    alert: Final = create(service)
    fallback: Final = otherwise(service, alert)
    added: Final = edit(
        service, alert, "add_element", variant=fallback, kind="text", props={"text": "{user} cheered {bits} bits"}
    )
    element: Final = added.created
    assert element is not None
    for phase, duration in (("enter", 500), ("exit", 400)):
        clip = {"preset": "fade", "at_ms": 0, "duration_ms": duration}
        edit(service, alert, "set_motion", variant=fallback, element=element, phase=phase, clip=clip)
    edit(service, alert, "set_hold", variant=fallback, hold={"mode": "fixed", "ms": 4000})
    edit(service, alert, "set_chat_message", variant=fallback, text="Thanks, {user}!")
    big: Final = edit(service, alert, "add_variant", copy_from=fallback, label="Big").created
    assert big is not None
    edit(service, alert, "set_conditions", variant=big, when=[{"field": "bits", "op": ">=", "value": 100}])
    edit(service, alert, "set_chat_message", variant=big, text=None)
    edit(service, alert, "set_hold", variant=big, hold={"mode": "until_last", "min_ms": 4000})
    edit(service, alert, "add_speech", variant=big, text="{user} says: {message}", only_with_message=True)
    return alert, big, fallback


def _preview(service: AlertService, alert: str, actor: Actor = BROADCASTER, **args: object) -> OperationResult:
    return asyncio.run(service.preview(actor, OperationRequest(op="preview", alert=alert, args=args)))


def _data(result: OperationResult) -> dict[str, Any]:
    data: Final[object] = result.data
    assert isinstance(data, dict)
    return cast(dict[str, Any], data)


def _kinds(data: dict[str, Any]) -> list[tuple[int, str]]:
    return [(event["t_ms"], next(key for key in event if key != "t_ms")) for event in data["events"]]


def _text_of(event: dict[str, Any]) -> str:
    return event["element_show"]["root"]["children"][0]["text"]


def _show(data: dict[str, Any]) -> dict[str, Any]:
    return next(event for event in data["events"] if "element_show" in event)


def test_a_fixed_hold_shows_for_intro_and_hold_then_hides(service: AlertService) -> None:
    alert, _, fallback = _cheers(service)
    data: Final = _data(_preview(service, alert, event=_EVENT, seed=7))
    # The chat message, then the scene: it hides itself after the intro (500 ms) and the hold (4 s).
    assert _kinds(data) == [(0, "chat"), (0, "element_show")]
    show: Final = data["events"][1]
    assert _text_of(show) == "Ada cheered 50 bits"
    assert show["element_show"]["template"] == "alert-cheers-otherwise"
    assert data["events"][0]["chat"] == {"text": "Thanks, Ada!", "is_reply": False}
    assert (show["element_show"]["hide_at_ms"], show["element_show"]["remove_at_ms"]) == (4500, 4900)
    # The scene lasts until the nodes' exit motion (400 ms) is over.
    assert data["duration_ms"] == 4900
    assert data["variant"] == fallback
    assert data["seed"] == 7
    assert data["error"] is None
    assert "overlay.play(Scene {" in data["code"]


def test_the_hold_until_the_last_item_ends_follows_the_synthesized_length(service: AlertService, tts: _FakeTts) -> None:
    alert, big, _ = _cheers(service)
    data: Final = _data(_preview(service, alert, event=_BIG_EVENT))
    assert tts.texts == ["Ada says: Hello there"]
    # The TTS is prepared first; it (6 s) is longer than intro + minimum (4.5 s): the outro starts when it ends.
    assert _kinds(data) == [(0, "prepared_speech"), (0, "element_show")]
    show: Final = data["events"][1]["element_show"]
    assert show["sounds"] == [
        {
            "asset": "speech",
            "src": "/tts/audio/fake.wav",
            "at_ms": 0,
            "volume": 1.0,
            "kind": "tts",
        }
    ]
    speech: Final = next(item for item in show["scene"]["items"] if item["kind"] == "speech")
    assert (speech["start_ms"], speech["end_ms"]) == (0, 6000)
    assert show["scene"]["outro_start_ms"] == 6000
    assert data["duration_ms"] == 6400
    assert data["variant"] == big
    assert isinstance(data["seed"], int)


def test_the_same_seed_gives_the_same_scene(service: AlertService) -> None:
    alert, _, _ = _cheers(service)
    first: Final = _data(_preview(service, alert, event=_EVENT, seed=1234))
    second: Final = _data(_preview(service, alert, event=_EVENT, seed=1234))
    other: Final = _data(_preview(service, alert, event=_EVENT, seed=1235))
    assert first["events"] == second["events"]
    assert _show(first)["element_show"]["seed"] != _show(other)["element_show"]["seed"]


def test_the_draft_is_previewed_unless_the_published_version_is_asked_for(
    service: AlertService, database: Database
) -> None:
    alert, _, fallback = _cheers(service)
    with pytest.raises(OperationError, match="never been published"):
        _preview(service, alert, event=_EVENT, source="published")
    edit(service, alert, "publish")
    templates_before: Final = sorted(template.name for template in database.get_stored_templates())
    scripts_before: Final = [(script.name, script.source_code) for script in database.get_scripts()]
    element: Final = service.draft(alert)[0].otherwise.scene.elements[0].id
    edit(service, alert, "set_text", variant=fallback, element=element, text="New: {user}")
    draft: Final = _preview(service, alert, event=_EVENT)
    assert _text_of(_show(_data(draft))) == "New: Ada"
    assert _data(draft)["revision"] == service.draft(alert)[1]
    published: Final = _data(_preview(service, alert, event=_EVENT, source="published"))
    assert _text_of(_show(published)) == "Ada cheered 50 bits"
    assert published["revision"] is None
    # Nothing was written.
    assert sorted(template.name for template in database.get_stored_templates()) == templates_before
    assert [(script.name, script.source_code) for script in database.get_scripts()] == scripts_before


def test_a_no_alert_variant_shows_nothing(service: AlertService) -> None:
    alert, big, _ = _cheers(service)
    edit(service, alert, "set_plays", variant=big, plays=False)
    data: Final = _data(_preview(service, alert, event=_BIG_EVENT))
    assert data["events"] == []
    assert data["variant"] is None
    assert data["duration_ms"] == 0


def test_the_fake_events_fields_are_checked(service: AlertService) -> None:
    alert, _, _ = _cheers(service)
    with pytest.raises(OperationError, match="Bits"):
        _preview(service, alert, event={"user": "Ada", "bits": "lots", "message": ""})


def test_a_preview_needs_its_permission(service: AlertService) -> None:
    alert, _, _ = _cheers(service)
    with pytest.raises(PermissionDenied, match="alerts.preview"):
        _preview(service, alert, actor=MODERATOR, event=_EVENT)
    with pytest.raises(OperationError, match="AlertService.preview"):
        service.execute(BROADCASTER, OperationRequest(op="preview", alert=alert, args={"event": _EVENT}))
    with pytest.raises(OperationError, match="isn't a preview"):
        asyncio.run(service.preview(BROADCASTER, OperationRequest(op="list_alerts")))


def test_previews_are_refused_without_a_previewer(database: Database) -> None:
    service: Final = AlertService(database, context=counting_ids, now=lambda: _NOW)
    alert: Final = create(service)
    with pytest.raises(OperationError, match="code generation"):
        _preview(service, alert, event=_EVENT)


def test_the_preview_operation_has_a_schema() -> None:
    schema: Final = OPERATIONS["preview"].input_schema()
    assert schema["required"] == ["alert"]
    assert set(schema["properties"]) == {"alert", "event", "seed", "source"}


def test_the_generated_script_computes_every_start_and_end(service: AlertService, database: Database) -> None:
    """The case of #683: a text fades in, a GIF that plays three times starts after the text has entered, a sound
    plays, the TTS starts 300 ms before the sound ends, and the outro starts when the last of them ends."""
    database.put_stage_asset(
        asset_id="as_party",
        name="party",
        kind="gif",
        filename="party.gif",
        size_bytes=1,
        uploaded_at=_NOW,
        length_ms=1_000,
    )
    database.put_stage_asset(
        asset_id="as_cheer",
        name="cheer",
        kind="sound",
        filename="cheer.wav",
        size_bytes=1,
        uploaded_at=_NOW,
        length_ms=2_100,
    )
    alert: Final = create(service)
    variant: Final = otherwise(service, alert)
    text: Final = edit(service, alert, "add_element", variant=variant, kind="text", props={"text": "{user}!"}).created
    gif: Final = edit(service, alert, "add_element", variant=variant, kind="gif", props={"asset": "as_party"}).created
    assert text is not None and gif is not None
    fade: Final = {"preset": "fade", "at_ms": 0, "duration_ms": 500}
    for element in (text, gif):
        for phase in ("enter", "exit"):
            edit(service, alert, "set_motion", variant=variant, element=element, phase=phase, clip=fade)
    edit(service, alert, "set_repeat", variant=variant, element=gif, repeat=3)
    after_text: Final = {"mode": "after", "item": text, "edge": "entered", "offset_ms": 200}
    edit(service, alert, "set_start", variant=variant, item=gif, start=after_text)
    sound: Final = edit(
        service, alert, "add_sound", variant=variant, asset="as_cheer", start={"mode": "at", "at_ms": 400}
    ).created
    assert sound is not None
    speech: Final = edit(service, alert, "add_speech", variant=variant, text="{user} says: {message}").created
    assert speech is not None
    edit(
        service,
        alert,
        "set_start",
        variant=variant,
        item=speech,
        start={"mode": "after", "item": sound, "offset_ms": -300},
    )
    edit(service, alert, "set_hold", variant=variant, hold={"mode": "until_last", "min_ms": 1000})

    data: Final = _data(_preview(service, alert, event=_EVENT))
    assert data["error"] is None, data
    show: Final = _show(data)["element_show"]
    times: Final = {item["rule"]: (item["start_ms"], item["end_ms"]) for item in show["scene"]["items"]}
    assert times == {
        text: (0, None),
        gif: (700, 3_700),
        sound: (400, 2_500),
        speech: (2_200, 8_200),
    }
    assert show["scene"]["outro_start_ms"] == 8_200
    # The text's exit (500 ms) after the outro starts.
    assert data["duration_ms"] == 8_700
    gif_node: Final = show["root"]["children"][1]
    assert (gif_node["loops"], gif_node["motion"]["start_ms"], gif_node["motion"]["end_ms"]) == (3, 700, 3_700)
