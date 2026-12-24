"""Tests for fake redeems (#302): running a reward script from the editor without anything happening on stream."""

from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Iterator
from pathlib import Path
from typing import Final
from typing import Optional
from typing import final
from typing import get_args
from typing import override

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k import fake_redeems
from chatbot2k.app_state import AppState
from chatbot2k.database.engine import Database
from chatbot2k.database.engine import ScriptStoreData
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_moderator_user
from chatbot2k.fake_redeems import EntryKind
from chatbot2k.fake_redeems import FakeRedeem
from chatbot2k.fake_redeems import FakeRedeemBusyError
from chatbot2k.fake_redeems import TimelineEntry
from chatbot2k.fake_redeems import Tone
from chatbot2k.fake_redeems import effect_entry
from chatbot2k.fake_redeems import run_fake_redeem
from chatbot2k.models.tts_event import TtsEvent
from chatbot2k.models.tts_event import TtsOverlayEvent
from chatbot2k.moderation.checks import TermAction
from chatbot2k.moderation.checks import TermMatch
from chatbot2k.moderation.input_check import TextChecks
from chatbot2k.moderation.reviews import ReviewDecision
from chatbot2k.moderation.text_moderation import add_term
from chatbot2k.redemptions import REASON_BLOCKED
from chatbot2k.redemptions import REASON_FAILED
from chatbot2k.redemptions import REASON_NOT_REVIEWED
from chatbot2k.redemptions import REASON_REFUSED
from chatbot2k.redemptions import reason_too_long
from chatbot2k.routes import admin
from chatbot2k.routes import admin_event_log
from chatbot2k.routes import moderation
from chatbot2k.scripting_engine.analysis import ScriptKind
from chatbot2k.scripting_engine.compiler import CompiledScript
from chatbot2k.scripting_engine.compiler import compile_script
from chatbot2k.scripting_engine.effects import PreviewEffects
from chatbot2k.scripting_engine.effects import RecordedEffect
from chatbot2k.scripting_engine.environment import DiscordMessage
from chatbot2k.scripting_engine.environment import Effects
from chatbot2k.scripting_engine.environment import TtsSayOutcome
from chatbot2k.stage.animations import AnimationPhase
from chatbot2k.stage.animations import parse_animation
from chatbot2k.stage.assets import Asset
from chatbot2k.stage.assets import AssetKind
from chatbot2k.stage.script_effects import ElementRequest
from chatbot2k.stage.script_effects import StageEffect
from chatbot2k.stage.script_effects import StageEffects
from chatbot2k.stage.templates import require_template
from chatbot2k.translation_key import TranslationKey
from chatbot2k.tts.audio_store import TtsAudioStore
from chatbot2k.tts.engine import TtsEngine
from chatbot2k.tts.language_detection import LanguageDetector
from chatbot2k.tts.player import TtsPlayer
from chatbot2k.tts.player import TtsRequestInfo
from chatbot2k.tts.types import SynthesizedAudio
from chatbot2k.tts.types import TtsLanguage
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from chatbot2k.types.user_info import UserInfo
from test.html_helpers import find_all_by_test_id
from test.test_execution import _app_state  # type: ignore[reportPrivateUsage]

_READ_OUT: Final = """LET result = 'tts_say'('redeem_user'() + ' says: ' + 'redeem_input'());
PRINT result == 'played' ? 'redeem_fulfill'() : 'redeem_refund'('Sorry (' + result + ').');"""
_LONG_TEXT: Final = (
    "Hello everyone in the stream, how are you all doing? I hope you all enjoy the stream today, everyone."
)
_HTMX: Final = {"HX-Request": "true"}
_CHECKS: Final = TextChecks(max_input_length=None, check_terms=True, remove_links=True, remove_noise=True)


@final
class _Engine(TtsEngine):
    def __init__(self) -> None:
        self.texts: Final[list[str]] = []

    @override
    async def synthesize(self, text: str, language: TtsLanguage) -> SynthesizedAudio:
        self.texts.append(text)
        return SynthesizedAudio(wav=text.encode(), duration_seconds=len(text) / 10)


@final
class _Detector(LanguageDetector):
    @override
    def detect(self, text: str) -> TtsLanguage:
        return TtsLanguage.GERMAN if "sagt" in text else TtsLanguage.ENGLISH


@final
class _Setup:
    def __init__(self, database: Database) -> None:
        self.database: Final = database
        self.engine: Final = _Engine()
        self.audio_store: Final = TtsAudioStore()
        self.overlay_events: Final[list[TtsEvent]] = []
        self.app_state: Final[AppState] = _app_state(
            database,
            TtsPlayer(
                engine=self.engine,
                language_detector=_Detector(),
                audio_store=self.audio_store,
                publish=self._publish,
            ),
        )

    async def _publish(self, event: TtsOverlayEvent) -> None:
        if isinstance(event, TtsEvent):
            self.overlay_events.append(event)

    async def compile(self, source: str) -> CompiledScript:
        compiled: Final = await compile_script("reward-test", source, ScriptKind.REWARD, self.app_state)
        assert isinstance(compiled, CompiledScript), compiled
        return compiled

    async def redeem(
        self,
        source: str = _READ_OUT,
        text: str = "Hello stream!",
        *,
        checks: TextChecks = _CHECKS,
        review_decision: ReviewDecision = ReviewDecision.ALLOWED,
        stores: Optional[list[ScriptStoreData]] = None,
        live_effects: Optional[Callable[[TtsRequestInfo], Effects]] = None,
    ) -> list[TimelineEntry]:
        compiled: Final = await self.compile(source)
        return await run_fake_redeem(
            self.app_state,
            compiled=compiled,
            stores=compiled.stores if stores is None else stores,
            checks=checks,
            reward_title="Read my message",
            cost=500,
            twitch_reward_id=None,
            redeem=FakeRedeem(user_display_name="Alice", user_input=text, review_decision=review_decision),
            live_effects=live_effects,
        )


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    database.store_configuration_setting(ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT, "5")
    for key in TranslationKey:
        database.add_translation(key=key, value=f"[{key.value}] {{user}} {{reward}} {{reason}}")
    add_term(database, "fuck", match=TermMatch.WORD, action=TermAction.BLOCK)
    add_term(database, "spoiler", match=TermMatch.WORD, action=TermAction.REVIEW)
    yield database


@pytest.fixture
def setup(database: Database) -> _Setup:
    return _Setup(database)


def _kinds(timeline: list[TimelineEntry]) -> list[EntryKind]:
    return [entry.kind for entry in timeline]


def _only(timeline: list[TimelineEntry], kind: EntryKind) -> TimelineEntry:
    (entry,) = [entry for entry in timeline if entry.kind == kind]
    return entry


@pytest.mark.asyncio
async def test_the_text_is_synthesized_but_not_read_out_on_stream(setup: _Setup) -> None:
    timeline: Final = await setup.redeem(text=_LONG_TEXT)

    assert _kinds(timeline) == [EntryKind.REDEEMED, EntryKind.TEXT_CHECK, EntryKind.TTS, EntryKind.FULFILLED]
    assert timeline[0].title == "Alice redeems “Read my message” (500 points)"
    assert timeline[1].title == "No blocked terms found"
    tts: Final = timeline[2]
    assert tts.text == "Alice says: " + _LONG_TEXT
    assert tts.detail is not None and tts.detail.startswith("English (detected), in 2 parts.")
    assert "'tts_say' returns 'played'." in tts.detail
    assert [chunk.text for chunk in tts.audio] == [
        "Alice says: Hello everyone in the stream, how are you all doing?",
        "I hope you all enjoy the stream today, everyone.",
    ]
    for chunk in tts.audio:
        assert setup.audio_store.get(chunk.url.rsplit("/", 1)[1].removesuffix(".wav")) == chunk.text.encode()
    assert setup.overlay_events == []


@pytest.mark.asyncio
async def test_the_text_is_cleaned_up_before_the_script_gets_it(setup: _Setup) -> None:
    timeline: Final = await setup.redeem(text="Look https://example.com now")

    assert _kinds(timeline)[:3] == [EntryKind.REDEEMED, EntryKind.TEXT_CHECK, EntryKind.TEXT_CHECK]
    assert timeline[1].title == "Text cleaned up"
    assert timeline[1].text == "Look now"
    assert _only(timeline, EntryKind.TTS).text == "Alice says: Look now"


@pytest.mark.asyncio
async def test_a_text_with_a_blocked_term_is_refunded_before_the_script_runs(setup: _Setup) -> None:
    timeline: Final = await setup.redeem(text="fuck this")

    assert _kinds(timeline) == [
        EntryKind.REDEEMED,
        EntryKind.TEXT_CHECK,
        EntryKind.REFUNDED,
        EntryKind.CHAT_MESSAGE,
    ]
    assert timeline[1].tone == Tone.DANGER
    assert timeline[2].text == REASON_BLOCKED
    assert timeline[3].text == f"[REWARD_REDEMPTION_REFUNDED] alice Read my message {REASON_BLOCKED}"
    assert setup.engine.texts == []


@pytest.mark.asyncio
async def test_a_too_long_text_is_refunded(setup: _Setup) -> None:
    checks: Final = TextChecks(max_input_length=5, check_terms=True, remove_links=True, remove_noise=True)

    timeline: Final = await setup.redeem(text="Far too long", checks=checks)

    assert _only(timeline, EntryKind.REFUNDED).text == reason_too_long(5)
    assert EntryKind.TTS not in _kinds(timeline)


@pytest.mark.parametrize(
    ("decision", "reason"),
    [(ReviewDecision.REFUSED, REASON_REFUSED), (ReviewDecision.TIMEOUT, REASON_NOT_REVIEWED)],
)
@pytest.mark.asyncio
async def test_an_uncertain_text_is_refunded_if_the_moderator_does_not_allow_it(
    setup: _Setup, decision: ReviewDecision, reason: str
) -> None:
    timeline: Final = await setup.redeem(text="No spoiler please", review_decision=decision)

    assert _kinds(timeline) == [
        EntryKind.REDEEMED,
        EntryKind.HELD,
        EntryKind.CHAT_MESSAGE,
        EntryKind.MODERATOR_REVIEW,
        EntryKind.REFUNDED,
        EntryKind.CHAT_MESSAGE,
    ]
    assert timeline[2].text is not None and timeline[2].text.startswith(
        "[REWARD_REDEMPTION_HELD] Alice Read my message"
    )
    assert _only(timeline, EntryKind.REFUNDED).text == reason


@pytest.mark.asyncio
async def test_an_uncertain_text_that_a_moderator_allows_is_read_out(setup: _Setup) -> None:
    timeline: Final = await setup.redeem(text="No spoiler please", review_decision=ReviewDecision.ALLOWED)

    assert _kinds(timeline)[-3:] == [EntryKind.MODERATOR_REVIEW, EntryKind.TTS, EntryKind.FULFILLED]
    # 'tts_say' doesn't ask again: the moderator allowed the text.
    assert _only(timeline, EntryKind.TTS).audio


@pytest.mark.asyncio
async def test_tts_say_shows_why_it_did_not_read_a_text_out(setup: _Setup) -> None:
    unchecked: Final = TextChecks(max_input_length=None, check_terms=False, remove_links=True, remove_noise=True)

    timeline: Final = await setup.redeem(text="fuck this", checks=unchecked)

    assert timeline[1].title == "Not checked for blocked terms"
    tts: Final = _only(timeline, EntryKind.TTS)
    assert tts.title == "Not read out: blocked term"
    assert tts.audio == ()
    assert tts.detail is not None and "“fuck”" in tts.detail and "'tts_say' returns 'blocked'." in tts.detail
    assert _only(timeline, EntryKind.REFUNDED).text == "Sorry (blocked)."
    assert setup.engine.texts == []


@pytest.mark.asyncio
async def test_rewards_without_text_skip_the_checks(setup: _Setup) -> None:
    timeline: Final = await setup.redeem("PRINT 'chat_send'('Thanks, ' + 'redeem_user'()) + 'redeem_fulfill'();", "")

    assert _kinds(timeline) == [EntryKind.REDEEMED, EntryKind.CHAT_MESSAGE, EntryKind.FULFILLED]
    assert timeline[0].text is None
    assert timeline[1].text == "Thanks, Alice"


@pytest.mark.asyncio
async def test_the_script_can_ask_a_moderator(setup: _Setup) -> None:
    source: Final = """LET decision = 'moderator_review'('redeem_input'());
PRINT decision == 'allowed' ? 'redeem_fulfill'() : 'redeem_refund'('Not allowed');"""

    timeline: Final = await setup.redeem(source, review_decision=ReviewDecision.REFUSED)

    review: Final = _only(timeline, EntryKind.MODERATOR_REVIEW)
    assert review.title == "The script asks a moderator"
    assert review.text == "Hello stream!"
    assert _only(timeline, EntryKind.REFUNDED).text == "Not allowed"


@pytest.mark.asyncio
async def test_store_changes_are_shown_but_not_saved(setup: _Setup) -> None:
    source: Final = "STORE count = 0;\ncount = count + 1;\nPRINT 'redeem_fulfill'();"
    compiled: Final = await setup.compile(source)
    (store,) = compiled.stores

    timeline: Final = await setup.redeem(source, stores=[store._replace(value_json='{"kind":"number","value":41}')])

    changes: Final = _only(timeline, EntryKind.STORE_CHANGES).store_changes
    assert [(change.name, change.before, change.after) for change in changes] == [("count", "41", "42")]
    assert setup.database.get_reward_script_stores("test") == []


@pytest.mark.asyncio
async def test_an_error_shows_its_line_and_a_decision_made_before_still_counts(setup: _Setup) -> None:
    source: Final = "PRINT 'redeem_fulfill'();\n\nPRINT '!missing'();"

    timeline: Final = await setup.redeem(source)

    error: Final = _only(timeline, EntryKind.ERROR)
    assert error.title == "The script failed (line 3)"
    assert error.text == "Script 'missing' not found."
    assert _kinds(timeline)[-1] == EntryKind.FULFILLED


@pytest.mark.asyncio
async def test_a_script_without_a_decision_is_refunded(setup: _Setup) -> None:
    source: Final = "LET x = 'redeem_input'();\nPRINT 'redeem_refund'('a' + 1);"

    timeline: Final = await setup.redeem(source)

    assert _only(timeline, EntryKind.ERROR).title == "The script failed (line 2)"
    assert _only(timeline, EntryKind.REFUNDED).text == REASON_FAILED


@pytest.mark.asyncio
async def test_only_one_fake_redeem_runs_at_a_time(setup: _Setup) -> None:
    async with fake_redeems._running:  # type: ignore[reportPrivateUsage]
        with pytest.raises(FakeRedeemBusyError):
            await setup.redeem()
    assert _kinds(await setup.redeem())[-1] == EntryKind.FULFILLED


@pytest.mark.asyncio
async def test_every_effect_has_a_preview_and_a_timeline_entry(setup: _Setup) -> None:
    """New effects (and intrinsics) can't be added without showing them in fake redeems."""
    effects: Final = PreviewEffects(tts_player=setup.app_state.tts_player)
    calls: Final[dict[str, Callable[[], Awaitable[object]]]] = {
        "send_chat_message": lambda: effects.send_chat_message("hi"),
        "say": lambda: effects.say("hi", None),
        "skip_say": lambda: effects.skip_say("hi", None, TtsSayOutcome.BLOCKED, "“hi”"),
        "request_review": lambda: effects.request_review("hi"),
        "send_discord_message": lambda: effects.send_discord_message(DiscordMessage.of("news", 1, "hi")),
    }
    # `send_discord_message` isn't abstract (effects without Discord needn't implement it), but previews record it.
    assert set(calls) == set(Effects.__abstractmethods__) | {"send_discord_message"}
    template: Final = require_template("alert")
    request: Final = ElementRequest(
        template=template,
        root=template.root,
        text="hi",
        enter=parse_animation("pop", AnimationPhase.ENTER),
        exit=parse_animation("fade", AnimationPhase.EXIT),
        layer_id=None,
    )
    sound: Final = Asset(name="chime", kind=AssetKind.SOUND, url="/static/soundboard/stage-assets/chime.wav")
    # The overlay's effects (`is_overlay_connected` only answers).
    stage_calls: Final[dict[str, Callable[[], Awaitable[object]]]] = {
        "show": lambda: effects.stage.show(request),
        "wait": lambda: effects.stage.wait("preview-1", None),
        "persist": lambda: effects.stage.persist("preview-1"),
        "hide": lambda: effects.stage.hide("preview-1", None),
        "play_sound": lambda: effects.stage.play_sound(sound),
        "warn": lambda: effects.stage.warn("The asset 'nope' doesn't exist: the overlay skips it."),
    }
    assert set(stage_calls) == set(StageEffects.__abstractmethods__) - {"is_overlay_connected"}
    for name, call in [*calls.items(), *stage_calls.items()]:
        before = len(effects.recorded)
        await call()
        assert len(effects.recorded) == before + 1, name

    recorded_types: Final = {type(effect) for effect in effects.recorded}
    stage_types: Final = set(get_args(StageEffect.__value__))
    assert recorded_types == (set(get_args(RecordedEffect.__value__)) - {StageEffect}) | stage_types
    for effect in effects.recorded:
        assert effect_entry(effect).title


@pytest.mark.asyncio
async def test_line_numbers_start_at_the_statement(setup: _Setup) -> None:
    compiled: Final = await setup.compile("LET a =\n  1;\n\nPRINT 'redeem_fulfill'();")
    assert [statement.line for statement in compiled.script.statements] == [1, 4]


_BROADCASTER: Final = UserInfo(id="1", login="streamer", display_name="Streamer")
_FIELDS: Final = {
    "title": "Read my message",
    "cost": "500",
    "is_user_input_required": "on",
    "check_terms": "on",
    "remove_links": "on",
    "remove_noise": "on",
    "max_input_length": "",
    "source_code": _READ_OUT,
    "fake_user": "Alice",
    "fake_text": "Hello stream!",
    "fake_review": "allowed",
}


@pytest.fixture
def client(setup: _Setup) -> TestClient:
    app = FastAPI()
    app.include_router(admin.router)
    app.include_router(moderation.router)
    app.dependency_overrides[get_app_state] = lambda: setup.app_state
    app.dependency_overrides[get_broadcaster_user] = lambda: _BROADCASTER
    app.dependency_overrides[get_moderator_user] = app.dependency_overrides[get_broadcaster_user]
    return TestClient(app, follow_redirects=False)


def test_a_fake_redeem_shows_the_timeline_with_audio(client: TestClient, setup: _Setup) -> None:
    response: Final = client.post("/admin/reward-scripts/fake-redeem", data=_FIELDS, headers=_HTMX)

    assert response.status_code == 200, response.text
    kinds: Final = [entry["data-kind"] for entry in find_all_by_test_id(response.text, "fake-redeem-entry")]
    assert kinds == ["redeemed", "text_check", "tts", "fulfilled"]
    assert "“Alice says: Hello stream!”" in response.text
    assert 'data-src="/overlay/tts/' in response.text
    assert setup.overlay_events == []


def test_a_fake_redeem_of_an_unsaved_broken_script_shows_the_errors(client: TestClient) -> None:
    response: Final = client.post(
        "/admin/reward-scripts/fake-redeem",
        data=_FIELDS | {"source_code": "PRINT 'chat_send'('hi');", "fake_text": " ", "max_input_length": "0"},
        headers=_HTMX,
    )

    assert response.status_code == 200
    assert find_all_by_test_id(response.text, "fake-redeem-entry") == []
    assert "The fake redeem can&#39;t run" in response.text
    assert "Maximum length: Enter a whole number of at least 1." in response.text
    assert "Viewer&#39;s text: enter a text" in response.text
    assert "Script: " in response.text


def test_the_text_is_ignored_if_the_reward_takes_none(client: TestClient) -> None:
    fields: Final = {key: value for key, value in _FIELDS.items() if key != "is_user_input_required"}
    response: Final = client.post(
        "/admin/reward-scripts/fake-redeem",
        data=fields | {"source_code": "PRINT 'redeem_fulfill'();", "fake_text": "fuck"},
        headers=_HTMX,
    )

    kinds: Final = [entry["data-kind"] for entry in find_all_by_test_id(response.text, "fake-redeem-entry")]
    assert kinds == ["redeemed", "fulfilled"]


@pytest.mark.asyncio
async def test_a_fake_redeem_shows_what_would_be_posted_to_discord(setup: _Setup, database: Database) -> None:
    database.add_discord_script_channel(name="log", discord_channel_id=123456789012345678, discord_channel_name="log")

    timeline: Final = await setup.redeem(
        "PRINT 'discord_send'('log', 'redeem_user'() + ': ' + 'redeem_input'()); PRINT 'redeem_fulfill'();"
    )

    entry: Final = _only(timeline, EntryKind.DISCORD_MESSAGE)
    assert entry.title == "Would post to Discord #log"
    assert entry.text == "Alice: Hello stream!"
    assert _kinds(timeline)[-1] == EntryKind.FULFILLED


# --- On stream (#467) ---


@final
class _Live:
    """Stands in for the bot's real effects: what the script did "on stream" is recorded."""

    def __init__(self) -> None:
        self.runs: list[tuple[TtsRequestInfo, PreviewEffects]] = []

    def __call__(self, info: TtsRequestInfo) -> Effects:
        effects: Final = PreviewEffects()
        self.runs.append((info, effects))
        return effects


@pytest.mark.asyncio
async def test_on_stream_the_effects_happen_and_nothing_happens_on_twitch(setup: _Setup) -> None:
    live: Final = _Live()
    source: Final = (
        "STORE count = 0; count = count + 1; PRINT 'chat_send'('Hi ' + 'redeem_user'()); "
        + "PRINT 'tts_say'('redeem_input'()) == 'played' ? 'redeem_fulfill'() : 'redeem_refund'('no');"
    )
    compiled: Final = await setup.compile(source)

    timeline: Final = await setup.redeem(source, live_effects=live, stores=compiled.stores)

    ((info, effects),) = live.runs
    assert (info.user_display_name, info.reward_title) == ("Alice", "Read my message (test)")
    assert info.redemption_id.startswith("fake-")
    assert [type(effect).__name__ for effect in effects.recorded] == ["ChatMessageEffect", "TtsEffect"]
    assert _kinds(timeline) == [
        EntryKind.REDEEMED,
        EntryKind.TEXT_CHECK,
        EntryKind.CHAT_MESSAGE,
        EntryKind.TTS,
        EntryKind.STORE_CHANGES,
        EntryKind.FULFILLED,
    ]
    assert "Nothing happens on Twitch" in (timeline[0].detail or "")
    assert timeline[2].title == "The script sent a chat message"
    assert timeline[3].title == "Read out on stream"
    assert _only(timeline, EntryKind.FULFILLED).title == "Would be fulfilled on Twitch"
    # Not synthesized for the browser: read out on stream instead.
    assert setup.engine.texts == []


@pytest.mark.asyncio
async def test_on_stream_the_bot_does_not_tell_the_chat_about_a_refund(setup: _Setup) -> None:
    live: Final = _Live()

    timeline: Final = await setup.redeem("PRINT 'redeem_refund'('Not today.');", live_effects=live)

    ((_, effects),) = live.runs
    assert effects.recorded == []
    assert _only(timeline, EntryKind.REFUNDED).title == "Would be refunded on Twitch"
    told: Final = _only(timeline, EntryKind.CHAT_MESSAGE)
    assert told.title == "The bot would tell the chat"
    assert told.detail == "Not sent: this test isn't a real redemption."


@pytest.mark.asyncio
async def test_on_stream_the_text_checks_run_and_no_moderator_is_asked(setup: _Setup) -> None:
    live: Final = _Live()

    held: Final = await setup.redeem(
        text="no spoiler please", review_decision=ReviewDecision.REFUSED, live_effects=live
    )
    blocked: Final = await setup.redeem(text="fuck", live_effects=live)
    asked: Final = await setup.redeem(
        "PRINT 'moderator_review'('redeem_input'()) == 'allowed' ? 'redeem_fulfill'() : 'redeem_refund'('no');",
        review_decision=ReviewDecision.REFUSED,
        live_effects=live,
    )

    assert _kinds(held) == [
        EntryKind.REDEEMED,
        EntryKind.HELD,
        EntryKind.CHAT_MESSAGE,
        EntryKind.MODERATOR_REVIEW,
        EntryKind.REFUNDED,
        EntryKind.CHAT_MESSAGE,
    ]
    assert held[1].title == "Would wait for a moderator"
    assert _only(blocked, EntryKind.REFUNDED).text == REASON_BLOCKED
    # The script ran only for the last redeem, and got the decision chosen for the test: the bot didn't ask.
    ((_, effects),) = live.runs
    assert effects.recorded == []
    assert _only(asked, EntryKind.MODERATOR_REVIEW).title == "The script asks a moderator"
    assert _only(asked, EntryKind.REFUNDED).text == "no"


def test_a_fake_redeem_on_stream_needs_the_running_bot(client: TestClient) -> None:
    response: Final = client.post(
        "/admin/reward-scripts/fake-redeem", data=_FIELDS | {"test_mode": "on_stream"}, headers=_HTMX
    )

    assert response.status_code == 200
    assert "The bot isn&#39;t running, so nothing can happen on stream." in response.text


def test_a_fake_redeem_on_stream_uses_the_bots_effects(client: TestClient, setup: _Setup) -> None:
    live: Final = _Live()

    @final
    class _Handler:
        def live_effects_for(self, info: TtsRequestInfo) -> Effects:
            return live(info)

    client.app.dependency_overrides[admin_event_log.get_event_script_handler] = lambda: _Handler()  # type: ignore[attr-defined]

    response: Final = client.post(
        "/admin/reward-scripts/fake-redeem", data=_FIELDS | {"test_mode": "on_stream"}, headers=_HTMX
    )

    assert response.status_code == 200, response.text
    assert 'aria-label="What happened"' in response.text
    assert "Read out on stream" in response.text
    assert len(live.runs) == 1
    assert setup.overlay_events == []
