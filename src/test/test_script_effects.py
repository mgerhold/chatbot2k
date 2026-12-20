"""Tests for script effects, the redemption functions, their guards and the time limits of the runner."""

import asyncio
from collections.abc import Sequence
from typing import Final
from typing import Optional
from typing import final
from typing import override

import pytest

from chatbot2k.app_state import AppState
from chatbot2k.models.tts_event import TtsOverlayEvent
from chatbot2k.moderation.checks import TermAction
from chatbot2k.moderation.checks import TermMatch
from chatbot2k.moderation.reviews import ReviewDecision
from chatbot2k.moderation.text_moderation import add_term
from chatbot2k.scripting_engine.effects import ChatMessageEffect
from chatbot2k.scripting_engine.effects import LiveEffects
from chatbot2k.scripting_engine.effects import PreviewEffects
from chatbot2k.scripting_engine.effects import PreviewPersistentStore
from chatbot2k.scripting_engine.effects import ReviewEffect
from chatbot2k.scripting_engine.effects import TtsEffect
from chatbot2k.scripting_engine.environment import Effects
from chatbot2k.scripting_engine.environment import ExecutionBudget
from chatbot2k.scripting_engine.environment import ExecutionEnvironment
from chatbot2k.scripting_engine.environment import Redemption
from chatbot2k.scripting_engine.environment import RedemptionDecision
from chatbot2k.scripting_engine.environment import RedemptionDecisionKind
from chatbot2k.scripting_engine.environment import TtsSayOutcome
from chatbot2k.scripting_engine.lexer import Lexer
from chatbot2k.scripting_engine.parser import Parser
from chatbot2k.scripting_engine.runner import RewardScriptResult
from chatbot2k.scripting_engine.runner import ScriptTimeoutError
from chatbot2k.scripting_engine.runner import ScriptTimeoutKind
from chatbot2k.scripting_engine.runner import run_reward_script
from chatbot2k.scripting_engine.runner import run_script
from chatbot2k.scripting_engine.stores import StoreKey
from chatbot2k.scripting_engine.types.ast import Script
from chatbot2k.scripting_engine.types.execution_error import ExecutionError
from chatbot2k.scripting_engine.types.script_caller import ScriptCaller
from chatbot2k.scripting_engine.types.value import NumberValue
from chatbot2k.tts.audio_store import TtsAudioStore
from chatbot2k.tts.engine import TtsEngine
from chatbot2k.tts.language_detection import LanguageDetector
from chatbot2k.tts.player import TtsPlayer
from chatbot2k.tts.types import SynthesizedAudio
from chatbot2k.tts.types import TtsLanguage
from test.mock_store import MockStore
from test.test_execution import _app_state  # type: ignore[reportPrivateUsage]

_REDEMPTION: Final = Redemption(
    redemption_id="redemption-1",
    reward_id="reward-1",
    reward_title="Read my message",
    cost=500,
    user_id="1234",
    user_login="some_viewer",
    user_display_name="Some_Viewer",
    user_input="Hello, stream!",
)


def _parse(source: str, name: str = "!reward") -> Script:
    return Parser(name, Lexer(source).tokenize()).parse()


async def _no_scripts(script_name: str, *args: str, environment: ExecutionEnvironment) -> str:
    raise ExecutionError(f"Script '{script_name}' not found.")


def _script_caller(scripts: dict[str, str]) -> ScriptCaller:
    async def call_script(script_name: str, *args: str, environment: ExecutionEnvironment) -> str:
        output: Final = await _parse(scripts[script_name], script_name).execute(
            list(args), environment=environment, call_script=call_script, app_state=_app_state()
        )
        return "" if output is None else output

    return call_script


async def _run_reward(
    source: str,
    *,
    effects: Optional[Effects] = None,
    scripts: Optional[dict[str, str]] = None,
    timeout_seconds: float = 5.0,
    max_waiting_seconds: float = 5.0,
    app_state: Optional[AppState] = None,
    approved_texts: Sequence[str] = (),
) -> RewardScriptResult:
    return await run_reward_script(
        _parse(source),
        redemption=_REDEMPTION,
        effects=PreviewEffects() if effects is None else effects,
        persistent_store=MockStore(),
        call_script=_no_scripts if scripts is None else _script_caller(scripts),
        app_state=_app_state() if app_state is None else app_state,
        timeout_seconds=timeout_seconds,
        max_waiting_seconds=max_waiting_seconds,
        approved_texts=approved_texts,
    )


async def _run_command(source: str, effects: Effects) -> Optional[str]:
    return await run_script(
        _parse(source, "!command"),
        arguments=[],
        environment=ExecutionEnvironment(persistent_store=MockStore(), effects=effects, budget=ExecutionBudget()),
        call_script=_no_scripts,
        app_state=_app_state(),
        timeout_seconds=5.0,
    )


@pytest.mark.asyncio
async def test_fulfill() -> None:
    result: Final = await _run_reward("PRINT 'Thanks, ' + 'redeem_user'() + '!'; PRINT 'redeem_fulfill'();")
    assert result == RewardScriptResult(
        output="Thanks, Some_Viewer!",
        decision=RedemptionDecision(RedemptionDecisionKind.FULFILL),
        error=None,
    )


@pytest.mark.asyncio
async def test_refund_with_reason() -> None:
    result: Final = await _run_reward("PRINT 'redeem_refund'('Not today.');")
    assert result.decision == RedemptionDecision(RedemptionDecisionKind.REFUND, reason="Not today.")
    assert result.error is None


@pytest.mark.asyncio
async def test_redemption_information() -> None:
    result: Final = await _run_reward(
        "PRINT 'redeem_user'() + '|' + 'redeem_user_login'() + '|' + 'redeem_input'() + '|' "
        + "+ 'redeem_reward'() + '|' + 'redeem_cost'(); PRINT 'redeem_fulfill'();"
    )
    assert result.output == "Some_Viewer|some_viewer|Hello, stream!|Read my message|500"


@pytest.mark.asyncio
async def test_deciding_twice_fails_and_keeps_the_first_decision() -> None:
    result: Final = await _run_reward("PRINT 'redeem_fulfill'(); PRINT 'redeem_refund'('no');")
    assert result.decision == RedemptionDecision(RedemptionDecisionKind.FULFILL)
    assert result.error is not None
    assert "already decided (fulfill)" in result.error


@pytest.mark.parametrize("outcome", list(TtsSayOutcome))
@pytest.mark.asyncio
async def test_tts_say_returns_the_outcome_to_the_script(outcome: TtsSayOutcome) -> None:
    effects: Final = PreviewEffects(tts_outcome=outcome)
    result: Final = await _run_reward(
        "LET result = 'tts_say'('redeem_input'()); PRINT result; "
        + "PRINT result == 'played' ? 'redeem_fulfill'() : 'redeem_refund'('TTS: ' + result);",
        effects=effects,
    )
    assert result.output == outcome.value
    assert effects.recorded == [TtsEffect(text="Hello, stream!", language=None, outcome=outcome)]
    expected_kind: Final = (
        RedemptionDecisionKind.FULFILL if outcome == TtsSayOutcome.PLAYED else RedemptionDecisionKind.REFUND
    )
    assert result.decision is not None
    assert result.decision.kind == expected_kind


@pytest.mark.asyncio
async def test_tts_say_with_a_language() -> None:
    effects: Final = PreviewEffects()
    await _run_reward("PRINT 'tts_say'('Hallo', 'de'); PRINT 'redeem_fulfill'();", effects=effects)
    assert effects.recorded == [TtsEffect(text="Hallo", language=TtsLanguage.GERMAN, outcome=TtsSayOutcome.PLAYED)]


@pytest.mark.asyncio
async def test_tts_say_with_an_unsupported_language() -> None:
    result: Final = await _run_reward("PRINT 'tts_say'('Bonjour', 'fr'); PRINT 'redeem_fulfill'();")
    assert result.error == "'tts_say' doesn't support the language 'fr' (supported: 'en', 'de')."
    assert result.decision is None


@pytest.mark.asyncio
async def test_chat_send() -> None:
    effects: Final = PreviewEffects()
    result: Final = await _run_reward("PRINT 'chat_send'('first'); PRINT 'redeem_fulfill'();", effects=effects)
    assert result.output == ""
    assert effects.recorded == [ChatMessageEffect(text="first")]


@pytest.mark.asyncio
async def test_chat_send_in_a_command_script() -> None:
    effects: Final = PreviewEffects()
    assert await _run_command("PRINT 'chat_send'('hi'); PRINT 'done';", effects) == "done"
    assert effects.recorded == [ChatMessageEffect(text="hi")]


@pytest.mark.asyncio
async def test_chat_messages_are_limited() -> None:
    effects: Final = PreviewEffects()
    with pytest.raises(ExecutionError, match="at most 5 chat messages"):
        await _run_command("PRINT join(for 1..=6 as i yeet 'chat_send'(#i));", effects)
    assert effects.recorded == [ChatMessageEffect(text=str(i)) for i in range(1, 6)]


@pytest.mark.parametrize("function_call", ["'tts_say'('hi')", "'redeem_input'()", "'redeem_fulfill'()"])
@pytest.mark.asyncio
async def test_reward_functions_are_unavailable_in_command_scripts(function_call: str) -> None:
    name: Final = function_call.split("'")[1]
    with pytest.raises(ExecutionError, match=f"'{name}' is only available in reward scripts."):
        await _run_command(f"PRINT {function_call};", PreviewEffects())


@pytest.mark.asyncio
async def test_called_scripts_cannot_decide() -> None:
    result: Final = await _run_reward(
        "PRINT 'helper'(); PRINT 'redeem_fulfill'();", scripts={"helper": "PRINT 'redeem_refund'('sneaky');"}
    )
    assert result.decision is None
    assert result.error is not None
    assert "can only be called by the reward script itself" in result.error


@pytest.mark.asyncio
async def test_called_scripts_can_use_effects_and_read_the_redemption() -> None:
    effects: Final = PreviewEffects()
    result: Final = await _run_reward(
        "PRINT 'helper'(); PRINT 'redeem_fulfill'();",
        effects=effects,
        scripts={"helper": "PRINT 'tts_say'('redeem_user'());"},
    )
    assert result.error is None
    assert result.output == "played"
    assert effects.recorded == [TtsEffect(text="Some_Viewer", language=None, outcome=TtsSayOutcome.PLAYED)]


@pytest.mark.asyncio
async def test_evaluated_code_cannot_decide() -> None:
    result: Final = await _run_reward("PRINT !'PRINT \\'redeem_fulfill\\'();';")
    assert result.decision is None
    assert result.error is not None
    assert "can only be called by the reward script itself" in result.error


@pytest.mark.asyncio
async def test_decisions_must_be_called_by_name() -> None:
    result: Final = await _run_reward("LET name = 'redeem_' + 'fulfill'; PRINT name();")
    assert result.decision is None
    assert result.error == "'redeem_fulfill' must be called by its name, e.g. 'redeem_fulfill'(...)."


@final
class _SlowEffects(Effects):
    """Sending a chat message counts as running; reading out counts as waiting."""

    def __init__(self, *, chat_seconds: float = 0.0, say_seconds: float = 0.0) -> None:
        self._chat_seconds: Final = chat_seconds
        self._say_seconds: Final = say_seconds

    @override
    async def send_chat_message(self, text: str) -> None:
        await asyncio.sleep(self._chat_seconds)

    @override
    async def say(self, text: str, language: Optional[TtsLanguage]) -> TtsSayOutcome:
        await asyncio.sleep(self._say_seconds)
        return TtsSayOutcome.PLAYED

    @override
    async def skip_say(self, text: str, language: Optional[TtsLanguage], outcome: TtsSayOutcome, reason: str) -> None:
        pass

    @override
    async def request_review(self, text: str) -> ReviewDecision:
        return ReviewDecision.ALLOWED


@pytest.mark.asyncio
async def test_waiting_for_tts_does_not_count_against_the_script_timeout() -> None:
    result: Final = await _run_reward(
        "PRINT 'tts_say'('hi'); PRINT 'redeem_fulfill'();",
        effects=_SlowEffects(say_seconds=0.3),
        timeout_seconds=0.1,
    )
    assert result.error is None
    assert result.decision == RedemptionDecision(RedemptionDecisionKind.FULFILL)


@pytest.mark.asyncio
async def test_waiting_too_long() -> None:
    result: Final = await _run_reward(
        "PRINT 'tts_say'('hi'); PRINT 'redeem_fulfill'();",
        effects=_SlowEffects(say_seconds=10.0),
        max_waiting_seconds=0.1,
    )
    assert result.error == "Timed out: waited for longer than 0.1s"
    assert result.decision is None


@pytest.mark.asyncio
async def test_running_too_long() -> None:
    with pytest.raises(ScriptTimeoutError) as error:
        await run_script(
            _parse("PRINT 'chat_send'('hi');", "!command"),
            arguments=[],
            environment=ExecutionEnvironment(
                persistent_store=MockStore(),
                effects=_SlowEffects(chat_seconds=10.0),
                budget=ExecutionBudget(),
            ),
            call_script=_no_scripts,
            app_state=_app_state(),
            timeout_seconds=0.1,
        )
    assert error.value.kind == ScriptTimeoutKind.RUNNING
    assert str(error.value) == "exceeded 0.1s"


def test_budget_counts_only_the_time_spent_waiting() -> None:
    now = 100.0

    def clock() -> float:
        return now

    budget: Final = ExecutionBudget(clock=clock)

    async def wait_for_two_seconds() -> None:
        nonlocal now
        async with budget.waiting():
            assert budget.is_waiting
            now += 2.0
            assert budget.waited_seconds() == 2.0

    asyncio.run(wait_for_two_seconds())
    now += 5.0
    assert not budget.is_waiting
    assert budget.waited_seconds() == 2.0


def test_preview_store_does_not_write_through() -> None:
    key: Final = StoreKey("!reward", "count")
    other_key: Final = StoreKey("!reward", "other")
    base: Final = MockStore({key: NumberValue(value=1), other_key: NumberValue(value=7)})
    preview: Final = PreviewPersistentStore(base)

    assert preview.read_values({key, other_key}) == {key: NumberValue(value=1), other_key: NumberValue(value=7)}
    preview.store_values({key: NumberValue(value=2), other_key: NumberValue(value=7)})

    assert preview.read_values({key}) == {key: NumberValue(value=2)}
    assert base.get_value(key) == NumberValue(value=1)
    assert preview.changes() == {key: (NumberValue(value=1), NumberValue(value=2))}


@pytest.mark.asyncio
async def test_preview_of_a_reward_script_with_a_store() -> None:
    base: Final = MockStore({StoreKey("!reward", "count"): NumberValue(value=41)})
    preview: Final = PreviewPersistentStore(base)
    result: Final = await run_reward_script(
        _parse("STORE count = 0; count = count + 1; PRINT #count; PRINT 'redeem_fulfill'();"),
        redemption=_REDEMPTION,
        effects=PreviewEffects(),
        persistent_store=preview,
        call_script=_no_scripts,
        app_state=_app_state(),
        timeout_seconds=5.0,
    )
    assert result.output == "42"
    assert preview.changes() == {StoreKey("!reward", "count"): (NumberValue(value=41), NumberValue(value=42))}
    assert base.get_value(StoreKey("!reward", "count")) == NumberValue(value=41)


@final
class _FakeEngine(TtsEngine):
    @override
    async def synthesize(self, text: str, language: TtsLanguage) -> SynthesizedAudio:
        if text == "broken":
            raise RuntimeError("cannot synthesize")
        return SynthesizedAudio(wav=b"", duration_seconds=0.0)


@final
class _FakeDetector(LanguageDetector):
    @override
    def detect(self, text: str) -> TtsLanguage:
        return TtsLanguage.ENGLISH


async def _no_overlay(event: TtsOverlayEvent) -> None:
    pass


async def _no_sleep(seconds: float) -> None:
    await asyncio.sleep(0)


@pytest.mark.parametrize(
    ("text", "expected"),
    [("hello", TtsSayOutcome.PLAYED), ("broken", TtsSayOutcome.FAILED), ("   ", TtsSayOutcome.REJECTED)],
)
@pytest.mark.asyncio
async def test_live_effects_report_the_tts_outcome(text: str, expected: TtsSayOutcome) -> None:
    player: Final = TtsPlayer(
        engine=_FakeEngine(),
        language_detector=_FakeDetector(),
        audio_store=TtsAudioStore(),
        publish=_no_overlay,
        sleep=_no_sleep,
    )
    sent: Final[list[str]] = []

    async def send_chat_message(message: str) -> None:
        sent.append(message)

    effects: Final = LiveEffects(send_chat_message=send_chat_message, tts_player=player)
    player_task: Final = asyncio.create_task(player.run())
    try:
        assert await effects.say(text, None) == expected
        await effects.send_chat_message("hi")
        assert sent == ["hi"]
    finally:
        player_task.cancel()


# The text moderation (#303).


def _with_terms() -> AppState:
    app_state: Final = _app_state()
    add_term(app_state.database, "fuck", match=TermMatch.WORD, action=TermAction.BLOCK)
    add_term(app_state.database, "spoiler", match=TermMatch.WORD, action=TermAction.REVIEW)
    return app_state


@pytest.mark.asyncio
async def test_text_check_and_text_clean() -> None:
    result: Final = await _run_reward(
        "PRINT 'text_check'('f u c k') + ' ' + 'text_check'('a spoiler') + ' ' + 'text_check'('hi') + ' | ';"
        + "PRINT 'text_clean'('see https://example.com !!!!!!');"
        + "PRINT 'redeem_fulfill'();",
        app_state=_with_terms(),
    )
    assert result.error is None
    assert result.output == "blocked uncertain allowed | see !"


@pytest.mark.asyncio
async def test_tts_say_does_not_read_out_blocked_or_uncertain_texts() -> None:
    effects: Final = PreviewEffects()
    result: Final = await _run_reward(
        "PRINT 'tts_say'('fuck you') + ' ' + 'tts_say'('a spoiler') + ' ' + 'tts_say'('hi');"
        + "PRINT 'redeem_fulfill'();",
        effects=effects,
        app_state=_with_terms(),
    )
    assert result.output == "blocked uncertain played"
    # The texts that weren't read out are recorded with the reason (e.g. for fake redeems), but not synthesized.
    said: Final = [effect for effect in effects.recorded if isinstance(effect, TtsEffect)]
    assert len(said) == len(effects.recorded)
    assert [(effect.text, effect.outcome, effect.reason is not None) for effect in said] == [
        ("fuck you", TtsSayOutcome.BLOCKED, True),
        ("a spoiler", TtsSayOutcome.UNCERTAIN, True),
        ("hi", TtsSayOutcome.PLAYED, False),
    ]


@pytest.mark.asyncio
async def test_texts_a_moderator_allowed_pass_the_checks() -> None:
    effects: Final = PreviewEffects()
    result: Final = await _run_reward(
        "PRINT 'text_check'('a spoiler') + ' ';"
        + "PRINT 'moderator_review'('another spoiler') + ' ';"
        + "PRINT 'tts_say'('Viewer says: another spoiler');"
        + "PRINT 'redeem_fulfill'();",
        effects=effects,
        app_state=_with_terms(),
        approved_texts=["a spoiler"],
    )
    assert result.error is None
    assert result.output == "allowed allowed played"
    assert effects.recorded == [
        ReviewEffect(text="another spoiler", decision=ReviewDecision.ALLOWED),
        TtsEffect(text="Viewer says: another spoiler", language=None, outcome=TtsSayOutcome.PLAYED),
    ]


@pytest.mark.asyncio
async def test_a_refused_text_stays_uncertain() -> None:
    result: Final = await _run_reward(
        "PRINT 'moderator_review'('a spoiler') + ' ' + 'tts_say'('a spoiler'); PRINT 'redeem_fulfill'();",
        effects=PreviewEffects(review_decision=ReviewDecision.REFUSED),
        app_state=_with_terms(),
    )
    assert result.output == "refused uncertain"


@pytest.mark.asyncio
async def test_only_the_reward_script_can_ask_a_moderator() -> None:
    result: Final = await _run_reward(
        "PRINT '!helper'(); PRINT 'redeem_fulfill'();",
        scripts={"!helper": "PRINT 'moderator_review'('hi');"},
    )
    assert result.error is not None and "can only be called by the reward script itself" in result.error


@pytest.mark.asyncio
async def test_text_language() -> None:
    player: Final = TtsPlayer(
        engine=_FakeEngine(), language_detector=_FakeDetector(), audio_store=TtsAudioStore(), publish=_no_overlay
    )
    result: Final = await _run_reward(
        "PRINT 'text_language'('Hello there'); PRINT 'redeem_fulfill'();",
        app_state=_app_state(tts_player=player),
    )
    assert result.output == "en"
