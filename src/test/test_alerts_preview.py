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
from chatbot2k.alerts.publish import ALERTS_FLAG_NEEDED
from chatbot2k.alerts.publish import AlertPublisher
from chatbot2k.alerts.service import AlertService
from chatbot2k.alerts.service import OperationRequest
from chatbot2k.alerts.service import OperationResult
from chatbot2k.alerts.service import PermissionDenied
from chatbot2k.config import ALERTS_ENV_VARIABLE
from chatbot2k.config import SCRIPTING_V3_ENV_VARIABLE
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


@pytest.fixture(autouse=True)
def flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(SCRIPTING_V3_ENV_VARIABLE, "1")
    monkeypatch.setenv(ALERTS_ENV_VARIABLE, "1")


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
    message; "Big" (from 100 bits) is a copy that holds until TTS has read the message, at least 4 s. Returns the
    alert's, the "Big" variant's and the "Otherwise" variant's IDs."""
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
    edit(service, alert, "set_hold", variant=big, hold={"mode": "until_tts", "min_ms": 4000})
    tts_settings: Final = {"text": "{user} says: {message}", "only_with_message": True}
    edit(service, alert, "set_tts", variant=big, tts=tts_settings)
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


def test_a_fixed_hold_shows_for_intro_and_hold_then_hides(service: AlertService) -> None:
    alert, _, fallback = _cheers(service)
    data: Final = _data(_preview(service, alert, event=_EVENT, seed=7))
    # Shown at 0 with the chat message; `overlay.wait(card, 4s)` waits for the intro (500 ms) and the hold.
    assert _kinds(data) == [(0, "element_show"), (0, "chat"), (4500, "element_hide")]
    show: Final = data["events"][0]
    assert _text_of(show) == "Ada cheered 50 bits"
    assert show["element_show"]["template"] == "alert-cheers-otherwise"
    assert data["events"][1]["chat"] == {"text": "Thanks, Ada!", "is_reply": False}
    # The hide leaves with the element's exit; the scene lasts until the nodes' exit motion (400 ms) is over.
    assert data["events"][2]["element_hide"]["id"] == show["element_show"]["id"]
    assert data["duration_ms"] == 4900
    assert data["variant"] == fallback
    assert data["seed"] == 7
    assert data["error"] is None
    assert 'overlay.show_texts("alert-cheers-otherwise"' in data["code"]


def test_the_hold_until_tts_ends_follows_the_synthesized_length(service: AlertService, tts: _FakeTts) -> None:
    alert, big, _ = _cheers(service)
    data: Final = _data(_preview(service, alert, event=_BIG_EVENT))
    assert tts.texts == ["Ada says: Hello there"]
    # TTS (6 s) is longer than intro + minimum (4.5 s): the hide comes when it has been read out.
    assert _kinds(data) == [(0, "element_show"), (0, "tts"), (6000, "element_hide")]
    assert data["events"][1]["tts"]["chunks"] == [
        {"text": "Ada says: Hello there", "audio_url": "/tts/audio/fake.wav", "duration_ms": 6000}
    ]
    assert data["duration_ms"] == 6400
    assert data["variant"] == big
    assert isinstance(data["seed"], int)


def test_the_same_seed_gives_the_same_scene(service: AlertService) -> None:
    alert, _, _ = _cheers(service)
    first: Final = _data(_preview(service, alert, event=_EVENT, seed=1234))
    second: Final = _data(_preview(service, alert, event=_EVENT, seed=1234))
    other: Final = _data(_preview(service, alert, event=_EVENT, seed=1235))
    assert first["events"] == second["events"]
    assert first["events"][0]["element_show"]["seed"] != other["events"][0]["element_show"]["seed"]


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
    assert _text_of(_data(draft)["events"][0]) == "New: Ada"
    assert _data(draft)["revision"] == service.draft(alert)[1]
    published: Final = _data(_preview(service, alert, event=_EVENT, source="published"))
    assert _text_of(published["events"][0]) == "Ada cheered 50 bits"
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


def test_a_preview_needs_its_permission_and_the_developer_flag(
    service: AlertService, monkeypatch: pytest.MonkeyPatch
) -> None:
    alert, _, _ = _cheers(service)
    with pytest.raises(PermissionDenied, match="alerts.preview"):
        _preview(service, alert, actor=MODERATOR, event=_EVENT)
    with pytest.raises(OperationError, match="AlertService.preview"):
        service.execute(BROADCASTER, OperationRequest(op="preview", alert=alert, args={"event": _EVENT}))
    with pytest.raises(OperationError, match="isn't a preview"):
        asyncio.run(service.preview(BROADCASTER, OperationRequest(op="list_alerts")))
    monkeypatch.delenv(ALERTS_ENV_VARIABLE)
    with pytest.raises(OperationError) as refused:
        _preview(service, alert, event=_EVENT)
    assert str(refused.value) == ALERTS_FLAG_NEEDED


def test_previews_are_refused_without_a_previewer(database: Database) -> None:
    service: Final = AlertService(database, context=counting_ids, now=lambda: _NOW)
    alert: Final = create(service)
    with pytest.raises(OperationError, match="code generation"):
        _preview(service, alert, event=_EVENT)


def test_the_preview_operation_has_a_schema() -> None:
    schema: Final = OPERATIONS["preview"].input_schema()
    assert schema["required"] == ["alert"]
    assert set(schema["properties"]) == {"alert", "event", "seed", "source"}
