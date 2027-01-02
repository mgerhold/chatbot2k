"""Tests for "test on stream" of alerts (#349, A9): the operation `test_on_stream` plays the script generated in memory
from the draft (or the published version) for a fake event with the bot's live effects (here a fake that records
them), including the chat and Discord messages (#684). Nothing is written, and nothing reaches the real chat."""

import asyncio
from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import Any
from typing import Final
from typing import cast

import pytest
from sqlmodel import SQLModel

from chatbot2k.alerts.operations import OPERATIONS
from chatbot2k.alerts.operations import AlertPermission
from chatbot2k.alerts.operations import OperationError
from chatbot2k.alerts.operations import OperationKind
from chatbot2k.alerts.publish import AlertPublisher
from chatbot2k.alerts.service import AlertService
from chatbot2k.alerts.service import OperationRequest
from chatbot2k.alerts.service import PermissionDenied
from chatbot2k.alerts.test_on_stream import NEEDS_THE_BOT
from chatbot2k.alerts.test_on_stream import AlertStreamTester
from chatbot2k.alerts.test_on_stream import StreamTestEffects
from chatbot2k.database.engine import Database
from chatbot2k.script_runs.effects import DiscordMessage
from chatbot2k.script_runs.effects import DiscordSendOutcome
from chatbot2k.script_runs.effects import Effects
from chatbot2k.script_runs.preview_effects import ChatMessageEffect
from chatbot2k.script_runs.preview_effects import DiscordMessageEffect
from chatbot2k.script_runs.preview_effects import PrepareSpeechEffect
from chatbot2k.script_runs.preview_effects import PreviewEffects
from chatbot2k.script_runs.virtual_time import virtual_time
from chatbot2k.stage.script_effects import OverlayShowEffect
from chatbot2k.tts.player import TtsPlayer
from chatbot2k.tts.player import TtsRequestInfo
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from test.scripting.test_language_version import _AppState  # pyright: ignore[reportPrivateUsage]
from test.test_alerts_preview import _cheers  # pyright: ignore[reportPrivateUsage]
from test.test_alerts_preview import _FakeTts  # pyright: ignore[reportPrivateUsage]
from test.test_alerts_service import BROADCASTER
from test.test_alerts_service import MODERATOR
from test.test_alerts_service import counting_ids
from test.test_alerts_service import edit

_NOW: Final = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
_EVENT: Final = {"user": "Ada", "bits": "50", "message": "Hello there"}
_BIG_EVENT: Final = {"user": "Ada", "bits": "500", "message": "Hello there"}


class FakeLive:
    """The bot's live effects, recorded instead of executed: what reached the overlay, TTS, the chat and Discord."""

    def __init__(self, *, is_overlay_connected: bool = True) -> None:
        self.is_overlay_connected: Final = is_overlay_connected
        self.effects: list[PreviewEffects] = []
        self.infos: list[TtsRequestInfo] = []

    def __call__(self, info: TtsRequestInfo) -> Effects:
        self.infos.append(info)
        effects: Final = PreviewEffects(
            tts_player=cast(TtsPlayer, _FakeTts()), is_overlay_connected=self.is_overlay_connected
        )
        self.effects.append(effects)
        return effects


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    database.store_configuration_setting(ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT, "5")
    yield database


@pytest.fixture
def live() -> FakeLive:
    return FakeLive()


def _service(database: Database, tester: AlertStreamTester) -> AlertService:
    context: Final = counting_ids()
    return AlertService(
        database,
        context=lambda: context,
        now=lambda: _NOW,
        publisher=AlertPublisher(_AppState(database)),
        tester=tester,
    )


@pytest.fixture
def service(database: Database, live: FakeLive) -> AlertService:
    return _service(database, AlertStreamTester(_AppState(database), live_effects=live))


def _test(service: AlertService, alert: str, **args: object) -> dict[str, Any]:
    # On a virtual clock, so that the alert's hold doesn't take real seconds here.
    with virtual_time():
        result: Final = asyncio.run(
            service.test_on_stream(BROADCASTER, OperationRequest(op="test_on_stream", alert=alert, args=args))
        )
    data: Final[object] = result.data
    assert isinstance(data, dict)
    return cast(dict[str, Any], data)


def test_the_operation_needs_its_own_permission() -> None:
    operation: Final = OPERATIONS["test_on_stream"]
    assert operation.permission is AlertPermission.TEST_ON_STREAM
    assert operation.kind is OperationKind.TEST_ON_STREAM
    assert not operation.takes_revision


def test_the_draft_plays_on_the_overlay_and_sends_the_chat_message(
    service: AlertService, live: FakeLive, database: Database
) -> None:
    alert, _, fallback = _cheers(service)
    scripts_before: Final = [(script.name, script.source_code) for script in database.get_scripts()]
    data: Final = _test(service, alert, event=_EVENT)
    assert data["variant"] == fallback
    assert data["source"] == "draft"
    assert data["revision"] == service.draft(alert)[1]
    assert data["is_overlay_connected"] is True
    assert data["shown"] == ["alert-cheers-otherwise"]
    assert data["chat"] == ["Thanks, Ada!"]
    assert data["error"] is None
    # The overlay got the element, and the chat (the bot's live effects) got the message.
    [effects] = live.effects
    assert [effect.template for effect in effects.recorded if isinstance(effect, OverlayShowEffect)] == [
        "alert-cheers-otherwise"
    ]
    assert [effect.text for effect in effects.recorded if isinstance(effect, ChatMessageEffect)] == ["Thanks, Ada!"]
    assert live.infos[0].user_display_name == "Ada"
    assert live.infos[0].reward_title == "Cheers (test)"
    # Nothing was written: no script, no templates.
    assert [(script.name, script.source_code) for script in database.get_scripts()] == scripts_before
    assert database.get_stored_templates() == []


def test_tts_is_read_out_for_real(service: AlertService, live: FakeLive) -> None:
    alert, big, _ = _cheers(service)
    data: Final = _test(service, alert, event=_BIG_EVENT)
    assert data["variant"] == big
    assert data["tts"] == [{"text": "Ada says: Hello there", "outcome": "played"}]
    # Prepared for the scene (#683), which plays it on the overlay.
    assert [effect.text for effect in live.effects[0].recorded if isinstance(effect, PrepareSpeechEffect)] == [
        "Ada says: Hello there"
    ]


def test_the_published_version_plays_if_asked_for(service: AlertService) -> None:
    alert, _, fallback = _cheers(service)
    with pytest.raises(OperationError, match="never been published"):
        _test(service, alert, event=_EVENT, source="published")
    edit(service, alert, "publish")
    edit(service, alert, "set_chat_message", variant=fallback, text="Changed, {user}!")
    assert _test(service, alert, event=_EVENT)["chat"] == ["Changed, Ada!"]
    published: Final = _test(service, alert, event=_EVENT, source="published")
    assert published["chat"] == ["Thanks, Ada!"]
    assert published["revision"] is None


def test_without_an_overlay_the_result_says_so(database: Database) -> None:
    service: Final = _service(
        database, AlertStreamTester(_AppState(database), live_effects=FakeLive(is_overlay_connected=False))
    )
    alert, _, _ = _cheers(service)
    assert _test(service, alert, event=_EVENT)["is_overlay_connected"] is False


def test_a_wrong_event_field_is_refused(service: AlertService) -> None:
    alert, _, _ = _cheers(service)
    with pytest.raises(OperationError, match="(?i)bits"):
        _test(service, alert, event={"user": "Ada", "bits": "many"})


def test_only_who_may_test_on_stream_can(service: AlertService) -> None:
    alert, _, _ = _cheers(service)
    with pytest.raises(PermissionDenied):
        asyncio.run(service.test_on_stream(MODERATOR, OperationRequest(op="test_on_stream", alert=alert, args={})))


def test_it_doesnt_go_through_execute_or_preview(service: AlertService) -> None:
    alert, _, _ = _cheers(service)
    with pytest.raises(OperationError, match="test_on_stream"):
        service.execute(BROADCASTER, OperationRequest(op="test_on_stream", alert=alert))
    with pytest.raises(OperationError, match="isn't a test on stream"):
        asyncio.run(service.test_on_stream(BROADCASTER, OperationRequest(op="preview", alert=alert)))


def test_it_needs_the_running_bot(database: Database) -> None:
    service: Final = _service(database, AlertStreamTester(_AppState(database)))
    alert, _, _ = _cheers(service)
    with pytest.raises(OperationError, match=NEEDS_THE_BOT):
        _test(service, alert, event=_EVENT)


def test_discord_messages_are_sent_with_the_live_effects() -> None:
    """A Discord message goes to the bot's live effects, too, with their outcome, and counts toward the limit that chat
    and Discord messages share."""
    live: Final = FakeLive()
    effects: Final = StreamTestEffects(
        live(TtsRequestInfo(redemption_id="test", user_display_name="Ada", reward_title="Cheers (test)"))
    )
    sent: Final = DiscordMessage.of("stream-alerts", 42, "Ada cheered!")
    unknown: Final = DiscordMessage.of("nowhere", None, "Ada cheered!")
    assert asyncio.run(effects.send_discord_message(sent)) is DiscordSendOutcome.SENT
    assert asyncio.run(effects.send_discord_message(unknown)) is DiscordSendOutcome.UNKNOWN_CHANNEL
    assert [
        (effect.message.channel, effect.outcome)
        for effect in live.effects[0].recorded
        if isinstance(effect, DiscordMessageEffect)
    ] == [("stream-alerts", DiscordSendOutcome.SENT), ("nowhere", DiscordSendOutcome.UNKNOWN_CHANNEL)]
    assert [
        (effect.message.channel, effect.outcome)
        for effect in effects.recorded
        if isinstance(effect, DiscordMessageEffect)
    ] == [
        ("stream-alerts", DiscordSendOutcome.SENT),
        ("nowhere", DiscordSendOutcome.UNKNOWN_CHANNEL),
    ]
