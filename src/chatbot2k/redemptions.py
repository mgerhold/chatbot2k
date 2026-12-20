"""Channel point redemptions of the reward scripts' rewards: running the reward script and telling Twitch the outcome.

Twitch announces redemptions with EventSub (see `MonitoredStreamsManager`), which `RedemptionHandler.submit` takes.
Every redemption is recorded (`RewardRedemption`), so the broadcaster can see what happened. Redemptions that the bot
missed (e.g. while it was offline, since EventSub doesn't deliver them later) wait unfulfilled in the reward's queue
on Twitch: `reconcile` refunds them.
"""

import asyncio
import logging
from collections.abc import Awaitable
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from enum import StrEnum
from typing import Final
from typing import Optional
from typing import final

from twitchAPI.object.eventsub import ChannelPointsCustomRewardRedemptionAddEvent

from chatbot2k.app_state import AppState
from chatbot2k.channel_connection import ChannelConnectionState
from chatbot2k.channel_rewards import LiveTwitchRewardsApi
from chatbot2k.channel_rewards import PendingRedemption
from chatbot2k.channel_rewards import TwitchRewardsApi
from chatbot2k.channel_rewards import TwitchRewardsError
from chatbot2k.command_handlers.loader import make_script_caller
from chatbot2k.command_handlers.script_command_handler import script_timeout_seconds
from chatbot2k.database.engine import Database
from chatbot2k.database.tables import RewardRedemption
from chatbot2k.database.tables import RewardScript
from chatbot2k.scripting_engine.database_persistent_store import DatabasePersistentStore
from chatbot2k.scripting_engine.effects import LiveEffects
from chatbot2k.scripting_engine.environment import Effects
from chatbot2k.scripting_engine.environment import Redemption
from chatbot2k.scripting_engine.environment import RedemptionDecisionKind
from chatbot2k.scripting_engine.reward_script_store import RewardScriptPersistentStore
from chatbot2k.scripting_engine.runner import run_reward_script
from chatbot2k.scripting_engine.types.ast import Script
from chatbot2k.scripting_engine.types.script_caller import ScriptCaller
from chatbot2k.translation_key import TranslationKey

logger: Final = logging.getLogger(__name__)

# How long redemptions are kept for the broadcaster (and the viewer's privacy page).
REDEMPTION_RETENTION_DAYS: Final = 30
# How often missed redemptions are looked for.
RECONCILE_INTERVAL_SECONDS: Final = 10 * 60
# A redemption that is still unfulfilled after this long, and isn't being handled, was missed. EventSub messages
# older than this are ignored (see `MonitoredStreamsManager`), so the two never handle the same redemption.
MISSED_AFTER: Final = timedelta(minutes=10)

# The reasons viewers are told when the bot refunds a redemption by itself.
REASON_FAILED: Final = "Something went wrong."
REASON_MISSED: Final = "The bot couldn't handle it in time."


@final
class RedemptionStatus(StrEnum):
    RUNNING = "running"
    FULFILLED = "fulfilled"
    REFUNDED = "refunded"


@final
class RedemptionHandler:
    def __init__(
        self,
        *,
        app_state: AppState,
        database: Database,
        rewards_api: TwitchRewardsApi,
        is_channel_connected: Callable[[], bool],
        make_effects: Callable[[], Effects],
        send_chat_message: Callable[[str], Awaitable[None]],
        refund_message_template: Callable[[], str],
        call_script: ScriptCaller,
        timeout_seconds: Callable[[], float],
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._app_state: Final = app_state
        self._database: Final = database
        self._rewards_api: Final = rewards_api
        self._is_channel_connected: Final = is_channel_connected
        self._make_effects: Final = make_effects
        self._send_chat_message: Final = send_chat_message
        self._refund_message_template: Final = refund_message_template
        self._call_script: Final = call_script
        self._timeout_seconds: Final = timeout_seconds
        self._now: Final = now
        # The redemptions this process is handling right now.
        self._in_progress: Final[set[str]] = set()
        self._tasks: Final[set[asyncio.Task[None]]] = set()

    def submit(self, redemption: Redemption, redeemed_at: datetime) -> None:
        """Handles the redemption in the background (EventSub expects a quick answer). Ignores redemptions of rewards
        that the bot doesn't manage, redemptions it has seen before, and all while the channel isn't connected."""
        reward_script: Final = self._reward_script(redemption.reward_id)
        if reward_script is None:
            return
        if not self._is_channel_connected():
            # The outcome couldn't be sent to Twitch. The redemption waits in the reward's queue, and is refunded
            # after the channel is connected again.
            logger.warning(f"Ignoring redemption {redemption.redemption_id}: the Twitch channel isn't connected.")
            return
        record: Final = RewardRedemption(
            id=redemption.redemption_id,
            twitch_reward_id=redemption.reward_id,
            reward_script_id=reward_script.id,
            reward_title=redemption.reward_title,
            cost=redemption.cost,
            user_id=redemption.user_id,
            user_login=redemption.user_login,
            user_display_name=redemption.user_display_name,
            user_input=redemption.user_input,
            redeemed_at=redeemed_at,
            status=RedemptionStatus.RUNNING,
        )
        if redemption.redemption_id in self._in_progress or not self._database.add_reward_redemption(record):
            logger.info(f"Ignoring redemption {redemption.redemption_id}, which was handled before.")
            return
        self._in_progress.add(redemption.redemption_id)
        logger.info(f"{redemption.user_login} redeemed “{redemption.reward_title}” ({redemption.redemption_id}).")
        task: Final = asyncio.create_task(self._handle(reward_script, redemption, record))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def wait_until_idle(self) -> None:
        """Waits until the submitted redemptions are handled (for tests)."""
        while self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    async def run(self) -> None:
        """Looks for missed redemptions at startup and then regularly, and removes old records. Cancels the running
        redemptions when cancelled: they stay unfulfilled on Twitch, and are refunded after the next start."""
        try:
            while True:
                try:
                    await self.reconcile()
                    self._database.purge_reward_redemptions(
                        redeemed_before=self._now() - timedelta(days=REDEMPTION_RETENTION_DAYS)
                    )
                except Exception:
                    logger.exception("Looking for missed channel point redemptions failed.")
                await asyncio.sleep(RECONCILE_INTERVAL_SECONDS)
        finally:
            for task in self._tasks:
                task.cancel()
            with suppress(asyncio.CancelledError):
                await asyncio.gather(*self._tasks, return_exceptions=True)

    async def reconcile(self) -> None:
        """Completes the redemptions that wait in the queues of the bot's rewards for longer than `MISSED_AFTER` and
        aren't being handled: missed ones are refunded, and decided ones whose outcome Twitch didn't accept are sent
        again."""
        if not self._is_channel_connected():
            return
        missed_before: Final = self._now() - MISSED_AFTER
        for reward_script in self._database.get_reward_scripts():
            if reward_script.twitch_reward_id is None:
                continue
            try:
                pending = await self._rewards_api.get_unfulfilled_redemptions(reward_script.twitch_reward_id)
            except TwitchRewardsError as e:
                logger.warning(f"Can't look for missed redemptions of “{reward_script.title}”: {e}")
                continue
            for redemption in pending:
                if redemption.id in self._in_progress or _as_utc(redemption.redeemed_at) > missed_before:
                    continue
                await self._complete_missed(reward_script, redemption)

    async def _handle(self, reward_script: RewardScript, redemption: Redemption, record: RewardRedemption) -> None:
        try:
            error: Optional[str] = None
            try:
                result = await run_reward_script(
                    Script.model_validate_json(reward_script.script_json),
                    redemption=redemption,
                    effects=self._make_effects(),
                    persistent_store=RewardScriptPersistentStore(
                        self._database, reward_script.id, DatabasePersistentStore(self._database)
                    ),
                    call_script=self._call_script,
                    app_state=self._app_state,
                    timeout_seconds=self._timeout_seconds(),
                )
                decision = result.decision
                error = result.error
            except Exception as e:
                logger.exception(f"Running the reward script of “{reward_script.title}” failed.")
                decision = None
                error = str(e)
            if error is not None:
                logger.warning(f"The reward script of “{reward_script.title}” failed: {error}")
            # A decision made before an error still counts: the viewer may already have got what they paid for.
            if decision is None:
                fulfill = False
                reason = REASON_FAILED
                error = error or "The script didn't fulfill or refund the redemption."
            else:
                fulfill = decision.kind == RedemptionDecisionKind.FULFILL
                reason = None if fulfill else (decision.reason or REASON_FAILED)
            record.status = RedemptionStatus.FULFILLED if fulfill else RedemptionStatus.REFUNDED
            record.reason = reason
            record.error = error
            record.finished_at = self._now()
            self._database.update_reward_redemption(record)
            await self._complete(record, fulfill=fulfill)
            if reason is not None:
                await self._tell_refunded(redemption.user_login, redemption.reward_title, reason)
        finally:
            self._in_progress.discard(redemption.redemption_id)

    async def _complete_missed(self, reward_script: RewardScript, redemption: PendingRedemption) -> None:
        record: Final = self._database.get_reward_redemption(redemption.id)
        if record is None:
            missed: Final = RewardRedemption(
                id=redemption.id,
                twitch_reward_id=reward_script.twitch_reward_id or "",
                reward_script_id=reward_script.id,
                reward_title=redemption.reward_title,
                cost=redemption.cost,
                user_id=redemption.user_id,
                # Twitch doesn't tell the login here; the display name is the login in most cases.
                user_login=redemption.user_display_name.lower(),
                user_display_name=redemption.user_display_name,
                user_input=redemption.user_input,
                redeemed_at=redemption.redeemed_at,
                status=RedemptionStatus.REFUNDED,
                reason=REASON_MISSED,
                error="Missed: the bot wasn't running or didn't get the redemption from Twitch.",
                finished_at=self._now(),
            )
            self._database.add_reward_redemption(missed)
            logger.info(f"Refunding the missed redemption {redemption.id} of “{reward_script.title}”.")
            await self._complete(missed, fulfill=False)
            return
        if record.status == RedemptionStatus.RUNNING:
            # The bot stopped while the script was running.
            record.status = RedemptionStatus.REFUNDED
            record.reason = REASON_MISSED
            record.error = "The bot stopped while the script was running."
            record.finished_at = self._now()
            self._database.update_reward_redemption(record)
        # Otherwise the outcome was decided, but Twitch didn't accept it: try again.
        await self._complete(record, fulfill=record.status == RedemptionStatus.FULFILLED)

    async def _complete(self, record: RewardRedemption, *, fulfill: bool) -> None:
        """Tells Twitch the outcome. If Twitch doesn't accept it, the redemption stays unfulfilled, and the next
        `reconcile` tries again."""
        try:
            await self._rewards_api.complete_redemption(record.twitch_reward_id, record.id, fulfill=fulfill)
        except TwitchRewardsError as e:
            logger.warning(f"Twitch didn't accept the outcome of the redemption {record.id}: {e}")
            note: Final = f"Twitch didn't accept the outcome yet: {e}"
            if record.error is None or note not in record.error:
                record.error = note if record.error is None else f"{record.error}\n{note}"
                self._database.update_reward_redemption(record)

    async def _tell_refunded(self, user_login: str, reward_title: str, reason: str) -> None:
        message: Final = (
            self._refund_message_template()
            .replace("{user}", user_login)
            .replace("{reward}", reward_title)
            .replace("{reason}", reason)
        )
        try:
            await self._send_chat_message(message)
        except Exception:
            logger.exception("Telling the chat about a refunded redemption failed.")

    def _reward_script(self, twitch_reward_id: str) -> Optional[RewardScript]:
        return next(
            (
                reward_script
                for reward_script in self._database.get_reward_scripts()
                if reward_script.twitch_reward_id == twitch_reward_id
            ),
            None,
        )


def _as_utc(timestamp: datetime) -> datetime:
    return timestamp if timestamp.tzinfo is not None else timestamp.replace(tzinfo=UTC)


def create_redemption_handler(
    app_state: AppState, *, send_chat_message: Callable[[str], Awaitable[None]]
) -> RedemptionHandler:
    """The handler as the bot uses it: real Twitch requests, chat messages and TTS."""

    return RedemptionHandler(
        app_state=app_state,
        database=app_state.database,
        rewards_api=LiveTwitchRewardsApi(app_state.channel_connection),
        is_channel_connected=lambda: app_state.channel_connection.status().state == ChannelConnectionState.CONNECTED,
        make_effects=lambda: LiveEffects(send_chat_message=send_chat_message, tts_player=app_state.tts_player),
        send_chat_message=send_chat_message,
        refund_message_template=lambda: app_state.translations_manager.get_translation(
            TranslationKey.REWARD_REDEMPTION_REFUNDED
        ),
        call_script=make_script_caller(app_state),
        timeout_seconds=lambda: script_timeout_seconds(app_state.database),
    )


def redemption_of_event(event: ChannelPointsCustomRewardRedemptionAddEvent) -> tuple[Redemption, datetime]:
    """The redemption from Twitch's EventSub notification, and when it was redeemed."""
    data: Final = event.event
    return (
        Redemption(
            redemption_id=data.id,
            reward_id=data.reward.id,
            reward_title=data.reward.title,
            cost=data.reward.cost,
            user_id=data.user_id,
            user_login=data.user_login,
            user_display_name=data.user_name,
            user_input=data.user_input,
        ),
        data.redeemed_at,
    )
