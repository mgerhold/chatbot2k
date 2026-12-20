"""Tests for handling channel point redemptions: running the reward script, telling Twitch and the chat, recording
the redemption, and refunding missed redemptions."""

from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from typing import Final

import pytest
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.database.tables import RewardRedemption
from chatbot2k.database.tables import RewardScript
from chatbot2k.redemptions import REASON_FAILED
from chatbot2k.redemptions import REASON_MISSED
from chatbot2k.redemptions import RedemptionHandler
from chatbot2k.redemptions import RedemptionStatus
from chatbot2k.reward_scripts import RewardScriptForm
from chatbot2k.reward_scripts import RewardScriptService
from chatbot2k.scripting_engine.effects import PreviewEffects
from chatbot2k.scripting_engine.effects import TtsEffect
from chatbot2k.scripting_engine.environment import ExecutionEnvironment
from chatbot2k.scripting_engine.environment import Redemption
from chatbot2k.scripting_engine.environment import TtsSayOutcome
from chatbot2k.scripting_engine.reward_script_store import RewardScriptPersistentStore
from chatbot2k.scripting_engine.reward_script_store import reward_script_name
from chatbot2k.scripting_engine.stores import StoreKey
from chatbot2k.scripting_engine.types.execution_error import ExecutionError
from chatbot2k.scripting_engine.types.value import NumberValue
from test.fake_twitch_rewards import FakeTwitchRewardsApi
from test.mock_store import MockStore
from test.test_execution import _app_state  # type: ignore[reportPrivateUsage]

_NOW: Final = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
_TTS_SCRIPT: Final = """LET result = 'tts_say'('redeem_input'());
PRINT result == 'played'
    ? 'redeem_fulfill'()
    : 'redeem_refund'('Sorry, that did not work (' + result + ').');"""


class _Clock:
    def __init__(self) -> None:
        self.now = _NOW

    def __call__(self) -> datetime:
        return self.now


class _Setup:
    """A connected channel with a fake Twitch, and what the handler did (chat messages, effects)."""

    def __init__(self, database: Database) -> None:
        self.database = database
        self.twitch = FakeTwitchRewardsApi()
        self.clock = _Clock()
        self.is_connected = True
        self.chat: list[str] = []
        self.effects: list[PreviewEffects] = []
        self.tts_outcome = TtsSayOutcome.PLAYED
        self.app_state = _app_state()
        self.service = RewardScriptService(database=database, rewards_api=self.twitch, app_state=self.app_state)

        async def send_chat_message(text: str) -> None:
            self.chat.append(text)

        async def call_script(script_name: str, *args: str, environment: ExecutionEnvironment) -> str:
            raise ExecutionError(f"Script '{script_name}' not found.")

        def make_effects() -> PreviewEffects:
            effects: Final = PreviewEffects(tts_outcome=self.tts_outcome)
            self.effects.append(effects)
            return effects

        self.handler = RedemptionHandler(
            app_state=self.app_state,
            database=database,
            rewards_api=self.twitch,
            is_channel_connected=lambda: self.is_connected,
            make_effects=make_effects,
            send_chat_message=send_chat_message,
            refund_message_template=lambda: "@{user} Your “{reward}” redemption was refunded: {reason}",
            call_script=call_script,
            timeout_seconds=lambda: 5,
            now=self.clock,
        )

    async def add_reward(self, source_code: str, title: str = "Read my message") -> RewardScript:
        return await self.service.create(
            RewardScriptForm(title=title, cost="500", is_user_input_required=True, source_code=source_code)
        )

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
    reward_script: Final = await setup.add_reward("PRINT '!missing'();\nPRINT 'redeem_fulfill'();")

    setup.redeem(reward_script)
    await setup.handler.wait_until_idle()

    assert setup.twitch.completed == {"redemption-1": False}
    record: Final = setup.record()
    assert record.status == RedemptionStatus.REFUNDED
    assert record.reason == REASON_FAILED
    assert record.error is not None and "missing" in record.error
    assert setup.chat == [f"@viewer Your “Read my message” redemption was refunded: {REASON_FAILED}"]


@pytest.mark.asyncio
async def test_a_decision_before_an_error_counts(setup: _Setup) -> None:
    reward_script: Final = await setup.add_reward("PRINT 'redeem_fulfill'();\nPRINT '!missing'();")

    setup.redeem(reward_script)
    await setup.handler.wait_until_idle()

    assert setup.twitch.completed == {"redemption-1": True}
    record: Final = setup.record()
    assert record.status == RedemptionStatus.FULFILLED
    assert record.error is not None and "missing" in record.error


@pytest.mark.asyncio
async def test_the_reward_script_keeps_its_stores(setup: _Setup) -> None:
    reward_script: Final = await setup.add_reward("STORE count = 0;\ncount = count + 1;\nPRINT 'redeem_fulfill'();")

    setup.redeem(reward_script, "redemption-1")
    await setup.handler.wait_until_idle()
    setup.redeem(reward_script, "redemption-2")
    await setup.handler.wait_until_idle()

    store: Final = RewardScriptPersistentStore(setup.database, reward_script.id, MockStore())
    key: Final = StoreKey(reward_script_name(reward_script.id), "count")
    assert store.read_values({key}) == {key: NumberValue(value=2)}


@pytest.mark.asyncio
async def test_other_rewards_and_repeated_redemptions_are_ignored(setup: _Setup) -> None:
    reward_script: Final = await setup.add_reward("PRINT 'redeem_fulfill'();")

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
    reward_script: Final = await setup.add_reward("PRINT 'redeem_fulfill'();")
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
    reward_script: Final = await setup.add_reward("PRINT 'redeem_fulfill'();")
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
    reward_script: Final = await setup.add_reward("PRINT 'redeem_fulfill'();")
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
    reward_script: Final = await setup.add_reward("PRINT 'redeem_fulfill'();")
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
    reward_script: Final = await setup.add_reward("PRINT 'redeem_fulfill'();")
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
