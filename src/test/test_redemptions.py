"""Tests for handling channel point redemptions: running the reward script, telling Twitch and the chat, recording
the redemption, and refunding missed redemptions."""

import asyncio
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

from chatbot2k.database.engine import Database
from chatbot2k.database.tables import RewardRedemption
from chatbot2k.database.tables import RewardScript
from chatbot2k.lanes import LaneDroppedError
from chatbot2k.lanes import RunMode
from chatbot2k.lanes import RunOrigin
from chatbot2k.lanes import RunSettings
from chatbot2k.moderation.checks import TermAction
from chatbot2k.moderation.checks import TermMatch
from chatbot2k.moderation.input_check import AUTOMOD_HOLD_REASON
from chatbot2k.moderation.reviews import ReviewBoard
from chatbot2k.moderation.reviews import ReviewDecision
from chatbot2k.moderation.text_moderation import add_term
from chatbot2k.moderation.twitch_moderation import TwitchModerationApi
from chatbot2k.redemptions import REASON_BLOCKED
from chatbot2k.redemptions import REASON_BUSY
from chatbot2k.redemptions import REASON_CLEARED
from chatbot2k.redemptions import REASON_FAILED
from chatbot2k.redemptions import REASON_MISSED
from chatbot2k.redemptions import REASON_NOT_REVIEWED
from chatbot2k.redemptions import REASON_REFUSED
from chatbot2k.redemptions import RedemptionHandler
from chatbot2k.redemptions import RedemptionStatus
from chatbot2k.redemptions import RequestReview
from chatbot2k.reward_scripts import RewardScriptForm
from chatbot2k.reward_scripts import RewardScriptService
from chatbot2k.script_runs.effects import Effects
from chatbot2k.script_runs.effects import TtsSayOutcome
from chatbot2k.script_runs.errors import ExecutionError
from chatbot2k.script_runs.preview_effects import PreviewEffects
from chatbot2k.script_runs.preview_effects import TtsEffect
from chatbot2k.script_runs.redemptions import Redemption
from chatbot2k.scripting_engine.environment import ExecutionEnvironment
from chatbot2k.tts.state import is_tts_enabled
from chatbot2k.tts.types import TtsLanguage
from test.fake_twitch_moderation import FakeTwitchModerationApi
from test.fake_twitch_rewards import FakeTwitchRewardsApi
from test.test_execution import _app_state  # type: ignore[reportPrivateUsage]

_NOW: Final = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
_FULFILL: Final = "function main() ~> Decision {\n    Decision::Fulfill\n}\n"
# The outcomes of `tts.say` and `text.review` as the texts of the refunds.
_TTS_OUTCOME: Final = """
function tts_outcome(result: TtsResult) ~> String {
    match result {
        TtsResult::Played => "played",
        TtsResult::Failed => "failed",
        TtsResult::Rejected => "rejected",
        TtsResult::Skipped => "skipped",
        TtsResult::Blocked => "blocked",
        TtsResult::Uncertain => "uncertain",
    }
}
"""
_REVIEW_OUTCOME: Final = """
function review_outcome(result: ReviewResult) ~> String {
    match result {
        ReviewResult::Allowed => "allowed",
        ReviewResult::Refused => "refused",
        ReviewResult::Timeout => "timeout",
        ReviewResult::Withdrawn => "withdrawn",
    }
}
"""


def _tts_script(text: str = "{redemption.input}", reason: str = "Sorry, that did not work ({result}).") -> str:
    """Reads the text out; refunds with the reason if it wasn't played (`result`: the outcome)."""
    return (
        "function main(trigger: Trigger) ~> Decision {\n"
        + "    let Trigger::Reward(redemption) = trigger;\n"
        + f'    let result = tts_outcome(tts.say("{text}"));\n'
        + f'    if result == "played" {{ Decision::Fulfill }} else {{ Decision::Refund("{reason}") }}\n'
        + "}\n"
        + _TTS_OUTCOME
    )


def _review_script(text: str, reason: str) -> str:
    """Asks a moderator about the text; refunds with the reason unless allowed (`decision`: the outcome)."""
    return (
        "function main(trigger: Trigger) ~> Decision {\n"
        + "    let Trigger::Reward(redemption) = trigger;\n"
        + f'    let decision = review_outcome(text.review("{text}"));\n'
        + f'    if decision == "allowed" {{ Decision::Fulfill }} else {{ Decision::Refund("{reason}") }}\n'
        + "}\n"
        + _REVIEW_OUTCOME
    )


_TTS_SCRIPT: Final = _tts_script()


class _Clock:
    def __init__(self) -> None:
        self.now = _NOW

    def __call__(self) -> datetime:
        return self.now


class _RecordingEffects(Effects):
    """Records the effects like a preview, but asks moderators for real (through the handler)."""

    def __init__(self, *, tts_outcome: TtsSayOutcome, request_review: RequestReview) -> None:
        self._preview: Final = PreviewEffects(tts_outcome=tts_outcome)
        self._request: Final = request_review
        self.recorded: Final = self._preview.recorded

    @override
    async def send_chat_message(self, text: str) -> None:
        await self._preview.send_chat_message(text)

    @override
    async def say(self, text: str, language: Optional[TtsLanguage]) -> TtsSayOutcome:
        return await self._preview.say(text, language)

    @override
    async def skip_say(self, text: str, language: Optional[TtsLanguage], outcome: TtsSayOutcome, reason: str) -> None:
        await self._preview.skip_say(text, language, outcome, reason)

    @override
    async def request_review(self, text: str) -> ReviewDecision:
        return await self._request(text)


class _Setup:
    """A connected channel with a fake Twitch, and what the handler did (chat messages, effects)."""

    def __init__(
        self,
        database: Database,
        *,
        twitch: Optional[FakeTwitchRewardsApi] = None,
        review_timeout_seconds: float = 5.0,
        moderation_api: Optional[TwitchModerationApi] = None,
    ) -> None:
        self.database = database
        # Shared with another setup to simulate a restart of the bot.
        self.twitch = twitch or FakeTwitchRewardsApi()
        self.clock = _Clock()
        self.is_connected = True
        self.chat: list[str] = []
        self.effects: list[_RecordingEffects] = []
        self.tts_outcome = TtsSayOutcome.PLAYED
        self.app_state = _app_state(database)
        self.service = RewardScriptService(database=database, rewards_api=self.twitch, app_state=self.app_state)

        async def send_chat_message(text: str) -> None:
            self.chat.append(text)

        async def call_script(script_name: str, *args: str, environment: ExecutionEnvironment) -> str:
            raise ExecutionError(f"Script '{script_name}' not found.")

        def make_effects(request_review: RequestReview, record: RewardRedemption) -> Effects:
            effects: Final = _RecordingEffects(tts_outcome=self.tts_outcome, request_review=request_review)
            self.effects.append(effects)
            return effects

        self.review_board = ReviewBoard()
        self.handler = RedemptionHandler(
            app_state=self.app_state,
            database=database,
            rewards_api=self.twitch,
            is_channel_connected=lambda: self.is_connected,
            make_effects=make_effects,
            send_chat_message=send_chat_message,
            refund_message_template=lambda: "@{user} Your “{reward}” redemption was refunded: {reason}",
            held_message_template=lambda: "@{broadcaster} {user}'s “{reward}” waits: {url}",
            review_url=lambda: "https://bot.example/moderation/reviews",
            broadcaster_login=lambda: "streamer",
            review_board=self.review_board,
            call_script=call_script,
            timeout_seconds=lambda: 5,
            tts_enabled=lambda: is_tts_enabled(database),
            review_timeout_seconds=review_timeout_seconds,
            now=self.clock,
            moderation_api=moderation_api,
        )

    async def add_reward(self, source_code: str, title: str = "Read my message", **checks: str | bool) -> RewardScript:
        return await self.service.create(
            replace(
                RewardScriptForm(title=title, cost="500", is_user_input_required=True, source_code=source_code),
                **checks,  # type: ignore[arg-type]
            )
        )

    def add_terms(self) -> None:
        """A blocked term, and one that always needs a moderator."""
        add_term(self.database, "fuck", match=TermMatch.WORD, action=TermAction.BLOCK)
        add_term(self.database, "spoiler", match=TermMatch.WORD, action=TermAction.REVIEW)

    async def until_held(self, redemption_id: str = "redemption-1") -> RewardRedemption:
        for _ in range(1000):
            record = self.database.get_reward_redemption(redemption_id)
            if (
                record is not None
                and record.status == RedemptionStatus.HELD
                and self.review_board.is_waiting(redemption_id)
            ):
                return record
            await asyncio.sleep(0.001)
        raise AssertionError("The redemption doesn't wait for a moderator.")

    def redeem(self, reward_script: RewardScript, redemption_id: str = "redemption-1", user_input: str = "Hi!") -> None:
        """A viewer redeems the reward, and Twitch tells the bot (EventSub)."""
        assert reward_script.twitch_reward_id is not None
        self.twitch.redeem(reward_script.twitch_reward_id, redemption_id, self.clock.now, user_input)
        self.handler.submit(
            Redemption(
                redemption_id=redemption_id,
                reward_id=reward_script.twitch_reward_id,
                reward_title=reward_script.title,
                cost=reward_script.cost,
                user_id="7",
                user_login="viewer",
                user_display_name="Viewer",
                user_input=user_input,
            ),
            self.clock.now,
        )

    def record(self, redemption_id: str = "redemption-1") -> RewardRedemption:
        record: Final = self.database.get_reward_redemption(redemption_id)
        assert record is not None
        return record


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


@pytest.fixture
def setup(database: Database) -> _Setup:
    return _Setup(database)


@pytest.mark.asyncio
async def test_a_redemption_runs_the_script_and_is_fulfilled(setup: _Setup) -> None:
    reward_script: Final = await setup.add_reward(_TTS_SCRIPT)

    setup.redeem(reward_script, user_input="Hello stream!")
    await setup.handler.wait_until_idle()

    assert setup.effects[0].recorded == [TtsEffect(text="Hello stream!", language=None, outcome=TtsSayOutcome.PLAYED)]
    assert setup.twitch.completed == {"redemption-1": True}
    record: Final = setup.record()
    assert record.status == RedemptionStatus.FULFILLED
    assert (record.user_login, record.user_input, record.reward_title) == ("viewer", "Hello stream!", "Read my message")
    assert record.reason is None and record.error is None
    assert record.finished_at is not None
    assert setup.chat == []


@pytest.mark.asyncio
async def test_the_live_lists_learn_about_every_change(setup: _Setup) -> None:
    reward_script: Final = await setup.add_reward(_TTS_SCRIPT)
    before: Final = setup.handler.changes.version

    setup.redeem(reward_script, user_input="Hello stream!")
    # Recorded right away (as "running"), before the script runs.
    recorded: Final = setup.handler.changes.version
    assert recorded > before
    await setup.handler.wait_until_idle()

    # ... and again when it was fulfilled (#319).
    assert setup.handler.changes.version > recorded
    # A redemption seen before changes nothing.
    unchanged: Final = setup.handler.changes.version
    setup.redeem(reward_script, user_input="Hello stream!")
    assert setup.handler.changes.version == unchanged


@pytest.mark.asyncio
async def test_a_refund_tells_the_chat_why(setup: _Setup) -> None:
    setup.tts_outcome = TtsSayOutcome.REJECTED
    reward_script: Final = await setup.add_reward(_TTS_SCRIPT)

    setup.redeem(reward_script)
    await setup.handler.wait_until_idle()

    assert setup.twitch.completed == {"redemption-1": False}
    record: Final = setup.record()
    assert record.status == RedemptionStatus.REFUNDED
    assert record.reason == "Sorry, that did not work (rejected)."
    assert setup.chat == [
        "@viewer Your “Read my message” redemption was refunded: Sorry, that did not work (rejected)."
    ]


@pytest.mark.asyncio
async def test_a_failing_script_refunds(setup: _Setup) -> None:
    reward_script: Final = await setup.add_reward(
        "function main(trigger: Trigger) ~> Decision {\n"
        + "    let Trigger::Reward(redemption) = trigger;\n"
        + '    log("{100 / (redemption.cost - 500)}");\n'
        + "    Decision::Fulfill\n"
        + "}\n"
    )

    setup.redeem(reward_script)
    await setup.handler.wait_until_idle()

    assert setup.twitch.completed == {"redemption-1": False}
    record: Final = setup.record()
    assert record.status == RedemptionStatus.REFUNDED
    assert record.reason == REASON_FAILED
    assert record.error is not None and "division by zero" in record.error.lower()
    assert setup.chat == [f"@viewer Your “Read my message” redemption was refunded: {REASON_FAILED}"]


@pytest.mark.asyncio
async def test_the_reward_script_keeps_its_stores(setup: _Setup) -> None:
    reward_script: Final = await setup.add_reward(
        "store count: Int = 0;\nfunction main() ~> Decision {\n    count += 1;\n    Decision::Fulfill\n}\n"
    )

    setup.redeem(reward_script, "redemption-1")
    await setup.handler.wait_until_idle()
    setup.redeem(reward_script, "redemption-2")
    await setup.handler.wait_until_idle()

    row: Final = setup.database.get_script_store(script_name=reward_script.script_name, store_name="count")
    assert row is not None and '"value":2' in row.value_json


@pytest.mark.asyncio
async def test_other_rewards_and_repeated_redemptions_are_ignored(setup: _Setup) -> None:
    reward_script: Final = await setup.add_reward(_FULFILL)

    setup.handler.submit(
        Redemption(
            redemption_id="other",
            reward_id="not-managed-by-the-bot",
            reward_title="Hydrate!",
            cost=100,
            user_id="7",
            user_login="viewer",
            user_display_name="Viewer",
            user_input="",
        ),
        _NOW,
    )
    setup.redeem(reward_script)
    await setup.handler.wait_until_idle()
    setup.redeem(reward_script)
    await setup.handler.wait_until_idle()

    assert setup.database.get_reward_redemption("other") is None
    assert len(setup.effects) == 1
    assert setup.twitch.completed == {"redemption-1": True}


@pytest.mark.asyncio
async def test_an_outcome_that_twitch_does_not_accept_is_sent_again_later(setup: _Setup) -> None:
    reward_script: Final = await setup.add_reward(_FULFILL)
    setup.twitch.error = "Twitch can't be reached right now. Try again later."

    setup.redeem(reward_script)
    await setup.handler.wait_until_idle()

    record: Final = setup.record()
    assert record.status == RedemptionStatus.FULFILLED
    assert record.error == "Twitch didn't accept the outcome yet: Twitch can't be reached right now. Try again later."
    assert setup.twitch.completed == {}

    setup.twitch.error = None
    setup.clock.now += timedelta(minutes=11)
    await setup.handler.reconcile()

    assert setup.twitch.completed == {"redemption-1": True}


@pytest.mark.asyncio
async def test_missed_redemptions_are_refunded(setup: _Setup) -> None:
    reward_script: Final = await setup.add_reward(_FULFILL)
    assert reward_script.twitch_reward_id is not None
    # Redeemed while the bot was offline, and just now (EventSub may still deliver that one).
    setup.twitch.redeem(reward_script.twitch_reward_id, "old", _NOW - timedelta(minutes=30), "Hello")
    setup.twitch.redeem(reward_script.twitch_reward_id, "new", _NOW - timedelta(minutes=2))

    await setup.handler.reconcile()

    assert setup.twitch.completed == {"old": False}
    record: Final = setup.record("old")
    assert record.status == RedemptionStatus.REFUNDED
    assert record.reason == REASON_MISSED
    assert (record.user_id, record.user_display_name, record.user_input) == ("7", "Viewer", "Hello")
    assert setup.database.get_reward_redemption("new") is None
    assert setup.chat == []


@pytest.mark.asyncio
async def test_a_redemption_that_was_running_when_the_bot_stopped_is_refunded(setup: _Setup) -> None:
    reward_script: Final = await setup.add_reward(_FULFILL)
    assert reward_script.twitch_reward_id is not None
    setup.twitch.redeem(reward_script.twitch_reward_id, "redemption-1", _NOW)
    setup.database.add_reward_redemption(
        RewardRedemption(
            id="redemption-1",
            twitch_reward_id=reward_script.twitch_reward_id,
            reward_script_id=reward_script.id,
            reward_title=reward_script.title,
            cost=500,
            user_id="7",
            user_login="viewer",
            user_display_name="Viewer",
            user_input="",
            redeemed_at=_NOW,
            status=RedemptionStatus.RUNNING,
        )
    )
    setup.clock.now += timedelta(minutes=11)

    await setup.handler.reconcile()

    assert setup.twitch.completed == {"redemption-1": False}
    record: Final = setup.record()
    assert (record.status, record.reason) == (RedemptionStatus.REFUNDED, REASON_MISSED)
    assert record.error == "The bot stopped while the script was running."


@pytest.mark.asyncio
async def test_redemptions_wait_while_the_channel_is_not_connected(setup: _Setup) -> None:
    reward_script: Final = await setup.add_reward(_FULFILL)
    setup.is_connected = False

    setup.redeem(reward_script)
    await setup.handler.wait_until_idle()

    assert setup.effects == []
    assert setup.database.get_reward_redemption("redemption-1") is None

    # After reconnecting, it is refunded as missed.
    setup.is_connected = True
    setup.clock.now += timedelta(minutes=11)
    await setup.handler.reconcile()
    assert setup.twitch.completed == {"redemption-1": False}


@pytest.mark.asyncio
async def test_nothing_is_reconciled_without_a_connected_channel(setup: _Setup) -> None:
    reward_script: Final = await setup.add_reward(_FULFILL)
    assert reward_script.twitch_reward_id is not None
    setup.twitch.redeem(reward_script.twitch_reward_id, "old", _NOW - timedelta(minutes=30))
    setup.is_connected = False

    await setup.handler.reconcile()

    assert setup.twitch.completed == {}


def _record(redemption_id: str, redeemed_at: datetime) -> RewardRedemption:
    return RewardRedemption(
        id=redemption_id,
        twitch_reward_id="reward-1",
        reward_script_id=None,
        reward_title="Hydrate!",
        cost=100,
        user_id="7",
        user_login="viewer",
        user_display_name="Viewer",
        user_input="",
        redeemed_at=redeemed_at,
        status=RedemptionStatus.FULFILLED,
    )


def test_old_redemptions_are_purged(database: Database) -> None:
    database.add_reward_redemption(_record("old", _NOW - timedelta(days=31)))
    database.add_reward_redemption(_record("new", _NOW))

    database.purge_reward_redemptions(redeemed_before=_NOW - timedelta(days=30))

    assert [redemption.id for redemption in database.get_recent_reward_redemptions(limit=10)] == ["new"]


# The checks of the viewer's text (#303).


@pytest.mark.asyncio
async def test_a_text_with_a_blocked_term_is_refunded_without_running_the_script(setup: _Setup) -> None:
    setup.add_terms()
    reward_script: Final = await setup.add_reward(_TTS_SCRIPT)

    setup.redeem(reward_script, user_input="f u c k you")
    await setup.handler.wait_until_idle()

    assert setup.effects == []
    assert setup.twitch.completed == {"redemption-1": False}
    record: Final = setup.record()
    assert record.status == RedemptionStatus.REFUNDED
    assert record.reason == REASON_BLOCKED
    assert record.error is not None and "“fuck”" in record.error
    # The viewer isn't told which term it was.
    assert setup.chat == [f"@viewer Your “Read my message” redemption was refunded: {REASON_BLOCKED}"]


@pytest.mark.asyncio
async def test_a_too_long_text_is_refunded(setup: _Setup) -> None:
    reward_script: Final = await setup.add_reward(_TTS_SCRIPT, max_input_length="5")

    setup.redeem(reward_script, user_input="Hello stream!")
    await setup.handler.wait_until_idle()

    assert setup.effects == []
    assert setup.record().reason == "Your text is longer than 5 characters."


@pytest.mark.asyncio
async def test_the_script_gets_the_cleaned_text_and_the_raw_one(setup: _Setup) -> None:
    reward_script: Final = await setup.add_reward(
        "function main(trigger: Trigger) ~> Decision {\n"
        + "    let Trigger::Reward(redemption) = trigger;\n"
        + "    chat.send(redemption.input);\n"
        + "    chat.send(redemption.input_raw);\n"
        + "    Decision::Fulfill\n"
        + "}\n"
    )

    setup.redeem(reward_script, user_input="Look at https://example.com/x !!!!!!!! 12345678901")
    await setup.handler.wait_until_idle()

    assert [effect.text for effect in setup.effects[0].recorded] == [  # type: ignore[union-attr]
        "Look at !",
        "Look at https://example.com/x !!!!!!!! 12345678901",
    ]


@pytest.mark.asyncio
async def test_without_checks_the_script_still_cannot_read_out_blocked_terms(setup: _Setup) -> None:
    setup.add_terms()
    reward_script: Final = await setup.add_reward(_TTS_SCRIPT, check_terms=False)

    setup.redeem(reward_script, user_input="fuck this")
    await setup.handler.wait_until_idle()

    # `tts.say` checks by itself: nothing is read out, and the script refunds.
    assert [effect.outcome for effect in setup.effects[0].recorded if isinstance(effect, TtsEffect)] == [
        TtsSayOutcome.BLOCKED
    ]
    assert setup.record().reason == "Sorry, that did not work (blocked)."


@pytest.mark.asyncio
async def test_an_uncertain_text_waits_for_a_moderator_who_allows_it(setup: _Setup) -> None:
    setup.add_terms()
    reward_script: Final = await setup.add_reward(
        _tts_script("{redemption.user.name} says: {redemption.input}", "{result}")
    )

    setup.redeem(reward_script, user_input="No spoiler, please")
    held: Final = await setup.until_held()

    assert held.review_text == "No spoiler, please"
    assert held.review_reason is not None and "“spoiler”" in held.review_reason
    assert held.review_deadline is not None
    assert setup.chat == ["@streamer Viewer's “Read my message” waits: https://bot.example/moderation/reviews"]
    assert setup.effects == []

    assert setup.review_board.decide("redemption-1", allow=True, by="A_Mod")
    await setup.handler.wait_until_idle()

    # The allowed text passes the check of `tts.say`, also as part of a longer text.
    assert setup.effects[0].recorded == [
        TtsEffect(text="Viewer says: No spoiler, please", language=None, outcome=TtsSayOutcome.PLAYED)
    ]
    record: Final = setup.record()
    assert record.status == RedemptionStatus.FULFILLED
    assert record.review_decision == ReviewDecision.ALLOWED
    # Shown in the list of recent redemptions (#320).
    assert record.review_decided_by == "A_Mod"
    assert record.review_deadline is None


@pytest.mark.asyncio
async def test_a_text_twitchs_automod_would_hold_waits_for_a_moderator(database: Database) -> None:
    automod: Final = FakeTwitchModerationApi(permits=False)
    setup: Final = _Setup(database, moderation_api=automod)
    reward_script: Final = await setup.add_reward(_TTS_SCRIPT)

    setup.redeem(reward_script, user_input="Something AutoMod dislikes")
    held: Final = await setup.until_held()

    assert held.review_reason == AUTOMOD_HOLD_REASON
    assert automod.asked == [["Something AutoMod dislikes"]]
    setup.review_board.decide("redemption-1", allow=True)
    await setup.handler.wait_until_idle()

    # Not asked again after a moderator allowed it.
    assert automod.asked == [["Something AutoMod dislikes"]]
    assert setup.record().status == RedemptionStatus.FULFILLED


@pytest.mark.asyncio
async def test_automod_is_not_asked_about_texts_the_reward_does_not_check(database: Database) -> None:
    automod: Final = FakeTwitchModerationApi(permits=False)
    setup: Final = _Setup(database, moderation_api=automod)
    reward_script: Final = await setup.add_reward(_TTS_SCRIPT, check_terms=False)

    setup.redeem(reward_script, user_input="Something AutoMod dislikes")
    await setup.handler.wait_until_idle()

    assert automod.asked == []
    assert setup.record().status == RedemptionStatus.FULFILLED


@pytest.mark.asyncio
async def test_a_refused_text_is_refunded(setup: _Setup) -> None:
    setup.add_terms()
    reward_script: Final = await setup.add_reward(_TTS_SCRIPT)

    setup.redeem(reward_script, user_input="spoiler!")
    await setup.until_held()
    setup.review_board.decide("redemption-1", allow=False)
    await setup.handler.wait_until_idle()

    assert setup.effects == []
    assert setup.twitch.completed == {"redemption-1": False}
    record: Final = setup.record()
    assert (record.status, record.reason, record.review_decision) == (
        RedemptionStatus.REFUNDED,
        REASON_REFUSED,
        ReviewDecision.REFUSED,
    )


@pytest.mark.asyncio
async def test_a_text_nobody_decides_about_is_refunded(database: Database) -> None:
    setup: Final = _Setup(database, review_timeout_seconds=0.01)
    setup.add_terms()
    reward_script: Final = await setup.add_reward(_TTS_SCRIPT)

    setup.redeem(reward_script, user_input="spoiler!")
    await setup.handler.wait_until_idle()

    record: Final = setup.record()
    assert (record.status, record.reason, record.review_decision) == (
        RedemptionStatus.REFUNDED,
        REASON_NOT_REVIEWED,
        ReviewDecision.TIMEOUT,
    )


@pytest.mark.asyncio
async def test_a_held_redemption_waits_again_after_a_restart(setup: _Setup) -> None:
    setup.add_terms()
    reward_script: Final = await setup.add_reward(_TTS_SCRIPT)
    setup.redeem(reward_script, user_input="spoiler!")
    await setup.until_held()
    # The bot stops: the task is cancelled, the record stays held.
    for task in list(setup.handler._tasks):  # type: ignore[reportPrivateUsage]
        task.cancel()
    await setup.handler.wait_until_idle()
    assert setup.record().status == RedemptionStatus.HELD

    restarted: Final = _Setup(setup.database, twitch=setup.twitch)
    await restarted.handler.resume_held()
    await restarted.until_held()
    restarted.review_board.decide("redemption-1", allow=True)
    await restarted.handler.wait_until_idle()

    assert restarted.record().status == RedemptionStatus.FULFILLED
    assert setup.twitch.completed == {"redemption-1": True}


@pytest.mark.asyncio
async def test_the_script_can_ask_a_moderator(setup: _Setup) -> None:
    reward_script: Final = await setup.add_reward(
        _review_script("Read this? {redemption.input}", "Not allowed: {decision}")
    )

    setup.redeem(reward_script, user_input="Hi!")
    held: Final = await setup.until_held()
    assert held.review_text == "Read this? Hi!"
    assert held.is_review_by_script
    setup.review_board.decide("redemption-1", allow=False)
    await setup.handler.wait_until_idle()

    assert setup.record().reason == "Not allowed: refused"


@pytest.mark.asyncio
async def test_a_redemption_whose_script_waited_for_a_moderator_is_refunded_after_a_restart(setup: _Setup) -> None:
    reward_script: Final = await setup.add_reward(_review_script("{redemption.input}", "{decision}"))
    setup.redeem(reward_script)
    await setup.until_held()
    for task in list(setup.handler._tasks):  # type: ignore[reportPrivateUsage]
        task.cancel()
    await setup.handler.wait_until_idle()

    await setup.handler.resume_held()

    record: Final = setup.record()
    assert (record.status, record.reason) == (RedemptionStatus.REFUNDED, REASON_MISSED)
    assert setup.twitch.completed == {"redemption-1": False}


# --- Lanes (#342) ---


async def _occupy(setup: _Setup, lane: str) -> tuple[asyncio.Event, asyncio.Task[None]]:
    """Something runs in the lane until the returned event is set."""
    release: Final = asyncio.Event()

    async def work() -> None:
        await release.wait()

    task: Final = asyncio.create_task(
        setup.app_state.lanes.run(RunSettings(RunMode.QUEUE, lane), RunOrigin("other", "!other"), work)
    )
    for _ in range(5):
        await asyncio.sleep(0)
    return release, task


@pytest.mark.asyncio
async def test_a_redemption_dropped_from_its_busy_lane_is_refunded(setup: _Setup) -> None:
    reward_script: Final = await setup.add_reward(_TTS_SCRIPT, run_mode="drop_if_busy", lane="alerts")
    assert setup.database.get_reward_script(reward_script.id) is not None
    release, task = await _occupy(setup, "alerts")

    setup.redeem(reward_script)
    await setup.handler.wait_until_idle()
    release.set()
    await task

    assert setup.effects[0].recorded == []
    record: Final = setup.record()
    assert record.status == RedemptionStatus.REFUNDED
    assert record.reason == REASON_BUSY
    assert record.error == "Dropped: the lane “alerts” was busy."
    assert setup.twitch.completed == {"redemption-1": False}


@pytest.mark.asyncio
async def test_a_queued_redemption_runs_after_the_lane_is_free_or_is_refunded_when_it_is_cleared(
    setup: _Setup,
) -> None:
    reward_script: Final = await setup.add_reward(_TTS_SCRIPT, run_mode="queue", lane="alerts")
    release, task = await _occupy(setup, "alerts")

    setup.redeem(reward_script, "redemption-1")
    for _ in range(100):
        if setup.app_state.lanes.view("alerts").waiting:
            break
        await asyncio.sleep(0.001)
    assert [run.origin.user for run in setup.app_state.lanes.view("alerts").waiting] == ["Viewer"]
    release.set()
    await task
    await setup.handler.wait_until_idle()
    assert setup.record("redemption-1").status == RedemptionStatus.FULFILLED

    release, task = await _occupy(setup, "alerts")
    setup.redeem(reward_script, "redemption-2")
    for _ in range(100):
        if setup.app_state.lanes.view("alerts").waiting:
            break
        await asyncio.sleep(0.001)
    assert setup.app_state.lanes.clear("alerts") == (1, 1)
    await setup.handler.wait_until_idle()
    with pytest.raises(LaneDroppedError):
        await task
    record: Final = setup.record("redemption-2")
    assert record.status == RedemptionStatus.REFUNDED
    assert record.reason == REASON_CLEARED
