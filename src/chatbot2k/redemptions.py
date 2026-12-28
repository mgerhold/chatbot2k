"""Channel point redemptions of the reward scripts' rewards: running the reward script and telling Twitch the outcome.

Twitch announces redemptions with EventSub (see `MonitoredStreamsManager`), which `RedemptionHandler.submit` takes.
Every redemption is recorded (`RewardRedemption`), so the broadcaster can see what happened. Redemptions that the bot
missed (e.g. while it was offline, since EventSub doesn't deliver them later) wait unfulfilled in the reward's queue
on Twitch: `reconcile` refunds them.

Before the script runs, the viewer's text is checked (#303), as the reward's settings say: too long texts and texts with
blocked terms are refunded, and texts that may contain one wait for a moderator (`ReviewBoard`), who is asked in the
chat. The script gets the text cleaned up (e.g. without links), and can ask a moderator itself (`moderator_review`).
"""

import asyncio
import logging
from collections.abc import Awaitable
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from dataclasses import replace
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
from chatbot2k.command_handlers.script_command_handler import script_max_steps
from chatbot2k.command_handlers.script_command_handler import script_timeout_seconds
from chatbot2k.config import is_scripting_v3_enabled
from chatbot2k.database.engine import Database
from chatbot2k.database.tables import RewardRedemption
from chatbot2k.database.tables import RewardScript
from chatbot2k.discord_messages import discord_sender
from chatbot2k.lanes import DropReason
from chatbot2k.lanes import LaneTicket
from chatbot2k.lanes import lane_ticket
from chatbot2k.moderation.input_check import InputVerdict
from chatbot2k.moderation.input_check import TextChecks
from chatbot2k.moderation.input_check import ask_automod
from chatbot2k.moderation.input_check import check_input
from chatbot2k.moderation.reviews import REVIEW_TIMEOUT_SECONDS
from chatbot2k.moderation.reviews import REVIEWS_PATH
from chatbot2k.moderation.reviews import ReviewBoard
from chatbot2k.moderation.reviews import ReviewDecision
from chatbot2k.moderation.twitch_moderation import LiveTwitchModerationApi
from chatbot2k.moderation.twitch_moderation import TwitchModerationApi
from chatbot2k.script_runs.budget import DEFAULT_MAX_STEPS
from chatbot2k.script_runs.effects import Effects
from chatbot2k.script_runs.live_effects import LiveEffects
from chatbot2k.script_runs.redemptions import Redemption
from chatbot2k.script_runs.redemptions import RedemptionDecisionKind
from chatbot2k.script_runs.runs import RewardScriptResult
from chatbot2k.script_switch import switched_off_message
from chatbot2k.script_versions import FLAG_NEEDED
from chatbot2k.script_versions import compiled_v3_script
from chatbot2k.script_versions import disabled_message
from chatbot2k.script_versions import is_new_language
from chatbot2k.scripting_engine.database_persistent_store import DatabasePersistentStore
from chatbot2k.scripting_engine.runner import run_reward_script
from chatbot2k.scripting_engine.types.ast import Script
from chatbot2k.scripting_engine.types.script_caller import ScriptCaller
from chatbot2k.stage.script_effects import LiveStageEffects
from chatbot2k.translation_key import TranslationKey
from chatbot2k.tts.player import TtsRequestInfo
from chatbot2k.tts.state import is_tts_enabled
from chatbot2k.tts.state import is_tts_reward
from chatbot2k.utils.changes import ChangeSignal
from chatbot2k.utils.public_url import get_public_base_url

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
REASON_BLOCKED: Final = "Your text contains a blocked term."
REASON_REFUSED: Final = "A moderator didn't allow your text."
REASON_NOT_REVIEWED: Final = "No moderator could check your text in time."
REASON_TTS_OFF: Final = "TTS was turned off."
REASON_SWITCHED_OFF: Final = "The reward is switched off."
# The run was dropped from its lane (#342), e.g. the lane was busy, or a moderator cleared it.
REASON_BUSY: Final = "It's busy right now, try again later."
REASON_CLEARED: Final = "A moderator cleared the waiting runs."
# Why moderators are asked when the script asks them (`moderator_review`).
REVIEW_REASON_SCRIPT: Final = "The reward script asked a moderator."


def _drop_reason(dropped: Optional[DropReason]) -> str:
    """What the viewer is told when the script didn't decide: why its run was dropped from its lane, if it was."""
    match dropped:
        case None:
            return REASON_FAILED
        case DropReason.CLEARED:
            return REASON_CLEARED
        case DropReason.BUSY | DropReason.FULL | DropReason.TOO_OLD:
            return REASON_BUSY


def reason_too_long(max_length: int) -> str:
    return f"Your text is longer than {max_length} characters."


@final
class RedemptionStatus(StrEnum):
    RUNNING = "running"
    # Waiting for a moderator's decision about the text.
    HELD = "held"
    FULFILLED = "fulfilled"
    REFUNDED = "refunded"


@final
@dataclass(frozen=True)
class _Refund:
    reason: str
    error: Optional[str] = None


# Asks a moderator about a text and waits for the decision.
type RequestReview = Callable[[str], Awaitable[ReviewDecision]]


@final
class RedemptionHandler:
    def __init__(
        self,
        *,
        app_state: AppState,
        database: Database,
        rewards_api: TwitchRewardsApi,
        is_channel_connected: Callable[[], bool],
        # The effects of one redemption's script: asking moderators about it, and the redemption itself.
        make_effects: Callable[[RequestReview, RewardRedemption], Effects],
        send_chat_message: Callable[[str], Awaitable[None]],
        refund_message_template: Callable[[], str],
        held_message_template: Callable[[], str],
        review_url: Callable[[], str],
        broadcaster_login: Callable[[], str],
        review_board: ReviewBoard,
        call_script: ScriptCaller,
        timeout_seconds: Callable[[], float],
        # How many steps a reward script may take (General Settings).
        max_steps: Callable[[], int] = lambda: DEFAULT_MAX_STEPS,
        # Whether TTS is on (see `chatbot2k.tts_switch`).
        tts_enabled: Callable[[], bool] = lambda: True,
        review_timeout_seconds: float = REVIEW_TIMEOUT_SECONDS,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        # Notified whenever a redemption is recorded or changes (for the live lists of recent redemptions).
        changes: Optional[ChangeSignal] = None,
        # Twitch's AutoMod (#314); `None`: only the bot's own checks.
        moderation_api: Optional[TwitchModerationApi] = None,
    ) -> None:
        self._app_state: Final = app_state
        self.changes: Final = changes or ChangeSignal()
        self._moderation_api: Final = moderation_api
        self._database: Final = database
        self._rewards_api: Final = rewards_api
        self._is_channel_connected: Final = is_channel_connected
        self._make_effects: Final = make_effects
        self._send_chat_message: Final = send_chat_message
        self._refund_message_template: Final = refund_message_template
        self._held_message_template: Final = held_message_template
        self._review_url: Final = review_url
        self._broadcaster_login: Final = broadcaster_login
        self._review_board: Final = review_board
        self._call_script: Final = call_script
        self._timeout_seconds: Final = timeout_seconds
        self._max_steps: Final = max_steps
        self._tts_enabled: Final = tts_enabled
        self._review_timeout_seconds: Final = review_timeout_seconds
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
        self.changes.notify()
        logger.info(f"{redemption.user_login} redeemed “{redemption.reward_title}” ({redemption.redemption_id}).")
        self._start(reward_script, redemption, record, resumed=False)

    def _start(
        self, reward_script: RewardScript, redemption: Redemption, record: RewardRedemption, *, resumed: bool
    ) -> None:
        self._in_progress.add(redemption.redemption_id)
        task: Final = asyncio.create_task(self._handle(reward_script, redemption, record, resumed=resumed))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def wait_until_idle(self) -> None:
        """Waits until the submitted redemptions are handled (for tests)."""
        while self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    async def run(self) -> None:
        """Looks for missed redemptions at startup and then regularly, and removes old records. Cancels the running
        redemptions when cancelled: they stay unfulfilled on Twitch, and are refunded after the next start. Redemptions
        that were waiting for a moderator before the scripts ran wait again."""
        try:
            try:
                await self.resume_held()
            except Exception:
                logger.exception("Resuming the redemptions that wait for a moderator failed.")
            while True:
                try:
                    await self.reconcile()
                    self._database.purge_reward_redemptions(
                        redeemed_before=self._now() - timedelta(days=REDEMPTION_RETENTION_DAYS)
                    )
                    self.changes.notify()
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

    async def resume_held(self) -> None:
        """After a start of the bot: the redemptions that were waiting for a moderator before their script ran wait
        for the rest of their time. Those whose script was waiting can't continue and are refunded."""
        for record in self._database.get_reward_redemptions_by_status(RedemptionStatus.HELD):
            if record.id in self._in_progress:
                continue
            reward_script = (
                None if record.reward_script_id is None else self._database.get_reward_script(record.reward_script_id)
            )
            if reward_script is None or record.is_review_by_script:
                record.status = RedemptionStatus.REFUNDED
                record.reason = REASON_MISSED
                record.error = "The bot stopped while the redemption was waiting for a moderator."
                record.finished_at = self._now()
                self._save(record)
                await self._complete(record, fulfill=False)
                continue
            logger.info(f"The redemption {record.id} waits for a moderator again.")
            self._start(reward_script, _redemption_of_record(record), record, resumed=True)

    async def _handle(
        self, reward_script: RewardScript, redemption: Redemption, record: RewardRedemption, *, resumed: bool
    ) -> None:
        try:
            if self._is_switched_off(reward_script):
                # Its script is switched off (#431), so the reward should be paused on Twitch (e.g. the broadcaster
                # resumed it in the Twitch dashboard).
                if record.status == RedemptionStatus.HELD:
                    record.review_decision = ReviewDecision.WITHDRAWN
                    record.review_deadline = None
                await self._finish(
                    record,
                    fulfill=False,
                    reason=REASON_SWITCHED_OFF,
                    error=switched_off_message(reward_script.script_name),
                )
                return
            if not self._tts_enabled() and is_tts_reward(reward_script, self._database):
                # E.g. Twitch didn't pause the reward: nothing would be read out anyway, and moderators don't need to
                # check the text (also not one that waited for them before the bot restarted).
                if record.status == RedemptionStatus.HELD:
                    record.review_decision = ReviewDecision.WITHDRAWN
                    record.review_deadline = None
                await self._finish(record, fulfill=False, reason=REASON_TTS_OFF, error=None)
                return
            checked = await self._check_input(reward_script, redemption, record, resumed=resumed)
            if isinstance(checked, _Refund):
                await self._finish(record, fulfill=False, reason=checked.reason, error=checked.error)
                return
            cleaned, approved_texts = checked
            await self._run_script(reward_script, cleaned, record, approved_texts)
        finally:
            self._in_progress.discard(redemption.redemption_id)

    async def _check_input(
        self, reward_script: RewardScript, redemption: Redemption, record: RewardRedemption, *, resumed: bool
    ) -> tuple[Redemption, list[str]] | _Refund:
        """Checks the viewer's text as the reward's settings say. Returns the redemption with the cleaned-up text and
        the texts a moderator allowed, or why it is refunded."""
        checks: Final = TextChecks.of(reward_script)
        checked: Final = await ask_automod(
            None if resumed else self._moderation_api,
            checks,
            check_input(self._database, checks, redemption.user_input),
        )
        cleaned: Final = replace(redemption, user_input=checked.cleaned, user_input_raw=checked.raw)
        if resumed:
            deadline = _as_utc(record.review_deadline or self._now())
            decision = await self._wait_for_review(record, (deadline - self._now()).total_seconds())
        else:
            match checked.verdict:
                case InputVerdict.ALLOWED:
                    return cleaned, []
                case InputVerdict.TOO_LONG:
                    return _Refund(reason_too_long(reward_script.max_input_length or 0))
                case InputVerdict.BLOCKED:
                    logger.info(f"The text of the redemption {record.id} is blocked: {checked.hits}")
                    return _Refund(REASON_BLOCKED, f"Blocked: {checked.hits}")
                case InputVerdict.UNCERTAIN:
                    decision = await self._review(record, checked.raw, reason=checked.hits or "", by_script=False)
        match decision:
            case ReviewDecision.ALLOWED:
                return cleaned, [checked.raw, checked.cleaned]
            case ReviewDecision.REFUSED:
                return _Refund(REASON_REFUSED)
            case ReviewDecision.TIMEOUT:
                return _Refund(REASON_NOT_REVIEWED)
            case ReviewDecision.WITHDRAWN:
                return _Refund(REASON_TTS_OFF)

    async def _review(self, record: RewardRedemption, text: str, *, reason: str, by_script: bool) -> ReviewDecision:
        """Asks the moderators (in the chat) to decide about the text, and waits for the decision."""
        record.status = RedemptionStatus.HELD
        record.review_text = text
        record.review_reason = reason
        record.review_deadline = self._now() + timedelta(seconds=self._review_timeout_seconds)
        record.review_decision = None
        record.review_decided_by = None
        record.is_review_by_script = by_script
        self._save(record)
        logger.info(f"The redemption {record.id} waits for a moderator: {reason}")
        await self._tell_held(record)
        return await self._wait_for_review(record, self._review_timeout_seconds)

    async def _wait_for_review(self, record: RewardRedemption, timeout_seconds: float) -> ReviewDecision:
        decision: Final = await self._review_board.wait(record.id, timeout_seconds=timeout_seconds)
        logger.info(f"Review of the redemption {record.id}: {decision.value}.")
        record.status = RedemptionStatus.RUNNING
        record.review_decision = decision
        record.review_decided_by = self._review_board.take_decided_by(record.id)
        record.review_deadline = None
        self._save(record)
        return decision

    async def _run_script(
        self, reward_script: RewardScript, redemption: Redemption, record: RewardRedemption, approved_texts: list[str]
    ) -> None:
        if reward_script.compile_error is not None:
            # Disabled after a change of the language (see `chatbot2k.script_versions`).
            message: Final = disabled_message(reward_script.script_name, reward_script.compile_error)
            logger.warning(f"The reward script of “{reward_script.title}” didn't run: {message}")
            await self._finish(record, fulfill=False, reason=REASON_FAILED, error=message)
            return

        if self._is_switched_off(reward_script):
            # Switched off while the redemption was waiting for a moderator.
            await self._finish(
                record, fulfill=False, reason=REASON_SWITCHED_OFF, error=switched_off_message(reward_script.script_name)
            )
            return

        if is_new_language(reward_script) and not is_scripting_v3_enabled():
            logger.warning(f"The reward script of “{reward_script.title}” didn't run: {FLAG_NEEDED}")
            await self._finish(record, fulfill=False, reason=REASON_FAILED, error=FLAG_NEEDED)
            return

        async def request_review(text: str) -> ReviewDecision:
            return await self._review(record, text, reason=REVIEW_REASON_SCRIPT, by_script=True)

        error: Optional[str] = None
        dropped: Optional[DropReason] = None
        lane: Final = lane_ticket(
            self._app_state.lanes,
            self._database,
            reward_script.script_name,
            trigger=f"Reward “{reward_script.title}”",
            user=redemption.user_display_name,
        )
        try:
            if is_new_language(reward_script):
                result = await self._run_v3_script(
                    reward_script, redemption, record, request_review, approved_texts, lane
                )
            else:
                result = await run_reward_script(
                    Script.model_validate_json(reward_script.script_json),
                    redemption=redemption,
                    effects=self._make_effects(request_review, record),
                    persistent_store=DatabasePersistentStore(self._database),
                    call_script=self._call_script,
                    app_state=self._app_state,
                    timeout_seconds=self._timeout_seconds(),
                    max_steps=self._max_steps(),
                    approved_texts=approved_texts,
                    lane=lane,
                )
            decision = result.decision
            error = result.error
            dropped = result.dropped
        except Exception as e:
            logger.exception(f"Running the reward script of “{reward_script.title}” failed.")
            decision = None
            error = str(e)
        if error is not None:
            logger.warning(f"The reward script of “{reward_script.title}” failed: {error}")
        # A decision made before an error still counts: the viewer may already have got what they paid for.
        if decision is None:
            await self._finish(
                record,
                fulfill=False,
                reason=_drop_reason(dropped),
                error=error or "The script didn't fulfill or refund the redemption.",
            )
            return
        fulfill: Final = decision.kind == RedemptionDecisionKind.FULFILL
        await self._finish(
            record, fulfill=fulfill, reason=None if fulfill else (decision.reason or REASON_FAILED), error=error
        )

    async def _run_v3_script(  # noqa: PLR0913
        self,
        reward_script: RewardScript,
        redemption: Redemption,
        record: RewardRedemption,
        request_review: RequestReview,
        approved_texts: list[str],
        lane: LaneTicket,
    ) -> RewardScriptResult:
        """Runs a new-language reward script (#491): the `Decision` its `main` returns is the result's decision."""
        # Imported here: the new engine imports much of the bot, which imports this module.
        from chatbot2k.scripting.runtime.runs import ChatTargets  # noqa: PLC0415
        from chatbot2k.scripting.runtime.runs import RewardStart  # noqa: PLC0415
        from chatbot2k.scripting.runtime.runs import run_v3_script  # noqa: PLC0415

        script: Final = self._database.get_script(reward_script.script_name)
        compiled: Final = (
            "The script doesn't exist anymore." if script is None else compiled_v3_script(self._app_state, script)
        )
        if isinstance(compiled, str):
            return RewardScriptResult(
                output=None, decision=None, error=disabled_message(reward_script.script_name, compiled)
            )
        effects: Final = self._make_effects(request_review, record)
        result: Final = await run_v3_script(
            self._app_state,
            compiled,
            RewardStart(redemption=redemption, redeemed_at=_as_utc(record.redeemed_at)),
            targets=ChatTargets(send=effects.send_chat_message),
            effects=effects,
            lane=lane,
            timeout_seconds=self._timeout_seconds(),
            max_steps=self._max_steps(),
            approved_texts=approved_texts,
        )
        return result.reward_result()

    async def _finish(
        self, record: RewardRedemption, *, fulfill: bool, reason: Optional[str], error: Optional[str]
    ) -> None:
        """Records the outcome, tells Twitch, and the viewer if it was refunded."""
        record.status = RedemptionStatus.FULFILLED if fulfill else RedemptionStatus.REFUNDED
        record.reason = reason
        record.error = error
        record.finished_at = self._now()
        self._save(record)
        await self._complete(record, fulfill=fulfill)
        if reason is not None:
            await self._tell_refunded(record.user_login, record.reward_title, reason)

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
            self.changes.notify()
            logger.info(f"Refunding the missed redemption {redemption.id} of “{reward_script.title}”.")
            await self._complete(missed, fulfill=False)
            return
        if record.status in (RedemptionStatus.RUNNING, RedemptionStatus.HELD):
            # The bot stopped while the script was running (or the redemption was waiting for a moderator).
            record.status = RedemptionStatus.REFUNDED
            record.reason = REASON_MISSED
            record.error = "The bot stopped while the script was running."
            record.finished_at = self._now()
            self._save(record)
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
                self._save(record)

    def _save(self, record: RewardRedemption) -> None:
        self._database.update_reward_redemption(record)
        self.changes.notify()

    async def _tell_held(self, record: RewardRedemption) -> None:
        message: Final = held_message(
            self._held_message_template(),
            broadcaster=self._broadcaster_login(),
            user=record.user_display_name,
            reward=record.reward_title,
            url=self._review_url(),
        )
        try:
            await self._send_chat_message(message)
        except Exception:
            logger.exception("Telling the chat about a redemption that waits for a moderator failed.")

    async def _tell_refunded(self, user_login: str, reward_title: str, reason: str) -> None:
        message: Final = refund_message(
            self._refund_message_template(), user=user_login, reward=reward_title, reason=reason
        )
        try:
            await self._send_chat_message(message)
        except Exception:
            logger.exception("Telling the chat about a refunded redemption failed.")

    def _is_switched_off(self, reward_script: RewardScript) -> bool:
        """Whether the reward's script is switched off now (#431; it may have been switched since the redemption came
        in)."""
        script: Final = self._database.get_script(reward_script.script_name)
        return reward_script.is_switched_off if script is None else script.is_switched_off

    def _reward_script(self, twitch_reward_id: str) -> Optional[RewardScript]:
        return next(
            (
                reward_script
                for reward_script in self._database.get_reward_scripts()
                if reward_script.twitch_reward_id == twitch_reward_id
            ),
            None,
        )


def held_message(template: str, *, broadcaster: str, user: str, reward: str, url: str) -> str:
    """The chat message that asks the moderators to decide about a redemption's text."""
    return (
        template.replace("{broadcaster}", broadcaster)
        .replace("{user}", user)
        .replace("{reward}", reward)
        .replace("{url}", url)
    )


def refund_message(template: str, *, user: str, reward: str, reason: str) -> str:
    """The chat message that tells a viewer why their redemption was refunded."""
    return template.replace("{user}", user).replace("{reward}", reward).replace("{reason}", reason)


def _as_utc(timestamp: datetime) -> datetime:
    return timestamp if timestamp.tzinfo is not None else timestamp.replace(tzinfo=UTC)


def _redemption_of_record(record: RewardRedemption) -> Redemption:
    return Redemption(
        redemption_id=record.id,
        reward_id=record.twitch_reward_id,
        reward_title=record.reward_title,
        cost=record.cost,
        user_id=record.user_id,
        user_login=record.user_login,
        user_display_name=record.user_display_name,
        user_input=record.user_input,
    )


def create_redemption_handler(
    app_state: AppState, *, send_chat_message: Callable[[str], Awaitable[None]]
) -> RedemptionHandler:
    """The handler as the bot uses it: real Twitch requests, chat messages and TTS."""

    return RedemptionHandler(
        app_state=app_state,
        database=app_state.database,
        rewards_api=LiveTwitchRewardsApi(app_state.channel_connection),
        is_channel_connected=lambda: app_state.channel_connection.status().state == ChannelConnectionState.CONNECTED,
        make_effects=lambda request_review, record: LiveEffects(
            send_chat_message=send_chat_message,
            tts_player=app_state.tts_player,
            request_review=request_review,
            send_discord_message=discord_sender(app_state),
            tts_info=TtsRequestInfo(
                redemption_id=record.id,
                user_display_name=record.user_display_name,
                reward_title=record.reward_title,
            ),
            stage=LiveStageEffects(app_state),
        ),
        send_chat_message=send_chat_message,
        refund_message_template=lambda: app_state.translations_manager.get_translation(
            TranslationKey.REWARD_REDEMPTION_REFUNDED
        ),
        held_message_template=lambda: app_state.translations_manager.get_translation(
            TranslationKey.REWARD_REDEMPTION_HELD
        ),
        review_url=lambda: get_public_base_url(app_state.config) + REVIEWS_PATH,
        broadcaster_login=lambda: app_state.config.twitch_channel,
        review_board=app_state.review_board,
        call_script=make_script_caller(app_state),
        timeout_seconds=lambda: script_timeout_seconds(app_state.database),
        max_steps=lambda: script_max_steps(app_state.database),
        tts_enabled=lambda: is_tts_enabled(app_state.database),
        changes=app_state.redemption_changes,
        moderation_api=LiveTwitchModerationApi(app_state.channel_connection),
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
