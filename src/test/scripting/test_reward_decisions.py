"""Reward decisions (spec §6.3.4, §7.6): the `Decision` a reward script's `main` returns becomes the redemption's
decision; a run that fails or is cancelled before `main` returns has none, so the redemption is refunded."""

import asyncio
from collections.abc import Awaitable
from collections.abc import Callable
from typing import Final
from typing import Optional
from typing import cast

import pytest

from chatbot2k.lanes import DropReason
from chatbot2k.lanes import LaneDroppedError
from chatbot2k.lanes import LaneTicket
from chatbot2k.script_runs.effects import TtsSayOutcome
from chatbot2k.script_runs.preview_effects import PreviewEffects
from chatbot2k.script_runs.redemptions import Redemption
from chatbot2k.script_runs.redemptions import RedemptionDecision
from chatbot2k.script_runs.redemptions import RedemptionDecisionKind
from chatbot2k.scripting.catalogue.records import BUILTIN_ENUMS
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.runtime.runs import ChatTargets
from chatbot2k.scripting.runtime.runs import RewardStart
from chatbot2k.scripting.runtime.runs import V3RunResult
from chatbot2k.scripting.runtime.runs import decision_of
from chatbot2k.scripting.runtime.runs import run_v3_script
from chatbot2k.scripting.runtime.values import variant_value
from test.scripting import spec_examples
from test.scripting.v3_runs import NOW
from test.scripting.v3_runs import RunAppState
from test.scripting.v3_runs import prepare
from test.scripting.v3_runs import run

FULFILL: Final = RedemptionDecision(RedemptionDecisionKind.FULFILL)

REDEMPTION: Final = Redemption(
    redemption_id="r1",
    reward_id="w1",
    reward_title="TTS",
    cost=300,
    user_id="1",
    user_login="ann",
    user_display_name="Ann",
    user_input="hello chat",
)
START: Final = RewardStart(redemption=REDEMPTION, redeemed_at=NOW)


def redeem(source: str, *, effects: Optional[PreviewEffects] = None, max_steps: int = 100_000) -> V3RunResult:
    return run(prepare(source, [TriggerKind.REWARD]), START, effects=effects, max_steps=max_steps)


def refund(reason: str) -> RedemptionDecision:
    return RedemptionDecision(RedemptionDecisionKind.REFUND, reason)


def test_the_tts_reward_of_the_spec_fulfills_when_the_text_was_read_out() -> None:
    result: Final = redeem(spec_examples.TTS_REWARD)
    assert result.error is None
    assert result.decision == FULFILL
    assert result.reward_result().decision == FULFILL


@pytest.mark.parametrize(
    ("outcome", "reason"),
    [
        (TtsSayOutcome.BLOCKED, "That text isn't allowed."),
        (TtsSayOutcome.FAILED, "Sorry, that did not work (Failed)."),
    ],
)
def test_the_tts_reward_of_the_spec_refunds_otherwise(outcome: TtsSayOutcome, reason: str) -> None:
    result: Final = redeem(spec_examples.TTS_REWARD, effects=PreviewEffects(tts_outcome=outcome))
    assert result.decision == refund(reason)


def test_a_refund_carries_its_reason() -> None:
    result: Final = redeem('function main() ~> Decision { Decision::Refund("Not today.") }')
    assert result.decision == refund("Not today.")
    reward_result: Final = result.reward_result()
    assert reward_result.decision == refund("Not today.")
    assert reward_result.error is None


def test_helpers_may_compute_the_decision_and_only_mains_value_counts() -> None:
    source: Final = """\
function main(trigger: Trigger) ~> Decision {
    let Trigger::Reward(redemption) = trigger;
    let first = decide(0);   // computed, but not returned
    log("{first:?}");
    let later = decide(redemption.cost);
    later
}

function decide(cost: Int) ~> Decision {
    if cost > 100 { Decision::Fulfill } else { Decision::Refund("Too cheap.") }
}
"""
    assert redeem(source).decision == FULFILL


def test_an_early_return_decides() -> None:
    source: Final = """\
function main(trigger: Trigger) ~> Decision {
    let Trigger::Reward(redemption) = trigger;
    if redemption.input.is_empty() {
        return Decision::Refund("Say something.");
    }
    Decision::Fulfill
}
"""
    assert redeem(source).decision == FULFILL


def test_a_failing_run_has_no_decision_and_is_refunded() -> None:
    source: Final = """\
function main(trigger: Trigger) ~> Decision {
    let Trigger::Reward(redemption) = trigger;
    let share = 100 / (redemption.cost - 300);
    log("{share}");
    Decision::Fulfill
}
"""
    result: Final = redeem(source)
    assert result.decision is None
    assert result.error is not None and "division by zero" in result.error.lower()
    assert result.error_line == 3
    reward_result: Final = result.reward_result()
    assert reward_result.decision is None  # `RedemptionHandler` refunds it, with the error on the redemption.
    assert reward_result.error == result.error


def test_a_run_over_its_step_budget_is_refunded() -> None:
    source: Final = """\
function main() ~> Decision {
    let mutable n = 0;
    while n >= 0 { n += 1; }
    Decision::Fulfill
}
"""
    result: Final = redeem(source, max_steps=1_000)
    assert result.decision is None
    assert result.error is not None


def test_a_cancelled_run_is_refunded_with_the_reason_of_its_lane() -> None:
    class ClearedLane:
        async def run(self, _run: Callable[[], Awaitable[Optional[str]]]) -> Optional[str]:
            raise LaneDroppedError(DropReason.CLEARED, "tts", started=True)

    async def go() -> V3RunResult:
        async def ignore(_text: str) -> None:
            pass

        return await run_v3_script(
            RunAppState(),
            prepare("function main() ~> Decision { Decision::Fulfill }", [TriggerKind.REWARD]),
            START,
            targets=ChatTargets(send=ignore),
            effects=PreviewEffects(),
            lane=cast(LaneTicket, ClearedLane()),
            timeout_seconds=10,
            max_steps=1000,
        )

    result: Final = asyncio.run(go())
    assert result.decision is None
    assert result.dropped is DropReason.CLEARED
    assert result.reward_result().dropped is DropReason.CLEARED


def test_decision_values() -> None:
    decision: Final = BUILTIN_ENUMS["Decision"]
    assert decision_of(variant_value(decision, "Fulfill")) == FULFILL
    assert decision_of(variant_value(decision, "Refund", ("Sorry.",))) == refund("Sorry.")
    with pytest.raises(TypeError):
        decision_of(variant_value(BUILTIN_ENUMS["TtsResult"], "Played"))
