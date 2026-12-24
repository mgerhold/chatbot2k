"""Moderator controls for TTS (#304): skipping the text being read out, and turning TTS off and on.

Turning TTS off stops the text being read out, drops the waiting ones (their scripts get 'skipped' from 'tts_say'),
withdraws the reviews of TTS redemptions that wait for a moderator (they are refunded), and pauses the TTS rewards on
Twitch, so viewers can't redeem them meanwhile. A TTS reward is a reward whose script calls 'tts_say'. Turning TTS on
again resumes the rewards the bot paused; rewards the broadcaster paused stay paused, and so do the rewards whose
script is switched off (#431).

Whether TTS is on is stored in the database, so it stays off after the bot restarts. The chat command (`!tts`) and the
Scripts page (rewards) both use `TtsSwitch`.
"""

import logging
from dataclasses import dataclass
from dataclasses import replace
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.app_state import AppState
from chatbot2k.channel_rewards import TwitchRewardsApi
from chatbot2k.channel_rewards import TwitchRewardsError
from chatbot2k.database.engine import Database
from chatbot2k.database.tables import RewardScript
from chatbot2k.moderation.reviews import ReviewBoard
from chatbot2k.moderator_activity import Moderator
from chatbot2k.moderator_activity import record_moderator_activity
from chatbot2k.redemptions import RedemptionStatus
from chatbot2k.tts.player import TtsPlayer
from chatbot2k.tts.state import is_tts_enabled
from chatbot2k.tts.state import is_tts_reward
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind

logger: Final = logging.getLogger(__name__)


@final
@dataclass(frozen=True)
class TtsSwitchResult:
    # The titles of the TTS rewards Twitch didn't pause (or resume), and why.
    not_updated: list[str]
    error: Optional[str]


@final
class TtsSwitch:
    def __init__(
        self,
        *,
        database: Database,
        tts_player: TtsPlayer,
        review_board: ReviewBoard,
        rewards_api: TwitchRewardsApi,
    ) -> None:
        self._database: Final = database
        self._tts_player: Final = tts_player
        self._review_board: Final = review_board
        self._rewards_api: Final = rewards_api

    @classmethod
    def of(cls, app_state: AppState, rewards_api: TwitchRewardsApi) -> "TtsSwitch":
        return cls(
            database=app_state.database,
            tts_player=app_state.tts_player,
            review_board=app_state.review_board,
            rewards_api=rewards_api,
        )

    @property
    def is_enabled(self) -> bool:
        return is_tts_enabled(self._database)

    async def skip(self, *, by: Moderator) -> bool:
        """Stops the text being read out. Returns `False` if no text is being read out."""
        skipped: Final = await self._tts_player.skip(by=by.name)
        if skipped:
            record_moderator_activity(self._database, by, "skipped the TTS text being read out")
        return skipped

    async def set_enabled(self, enabled: bool, *, by: Moderator) -> TtsSwitchResult:
        """Turns TTS on or off (also if it already is, e.g. to try pausing the rewards again)."""
        record_moderator_activity(self._database, by, f"turned TTS {'on' if enabled else 'off'}")
        self._database.store_configuration_setting(ConfigurationSettingKind.TTS_ENABLED, str(enabled).lower())
        await self._tts_player.set_enabled(enabled)
        if not enabled:
            tts_rewards: Final = [
                reward_script
                for reward_script in self._database.get_reward_scripts()
                if is_tts_reward(reward_script, self._database)
            ]
            self._withdraw_reviews({reward_script.id for reward_script in tts_rewards})
            return await self._update_rewards(tts_rewards, pause=True)
        paused_for_tts: Final = [
            reward_script for reward_script in self._database.get_reward_scripts() if reward_script.is_paused_for_tts
        ]
        for reward_script in paused_for_tts:
            if reward_script.is_switched_off:
                # Its script is switched off (#431): the reward stays paused until the script is switched on.
                reward_script.is_paused_for_tts = False
                reward_script.is_paused_while_off = True
                self._database.update_reward_script(reward_script)
        return await self._update_rewards(
            [reward_script for reward_script in paused_for_tts if not reward_script.is_switched_off], pause=False
        )

    def _withdraw_reviews(self, reward_script_ids: set[str]) -> None:
        """The TTS redemptions that wait for a moderator are refunded (or their script gets 'withdrawn')."""
        for record in self._database.get_reward_redemptions_by_status(RedemptionStatus.HELD):
            if record.reward_script_id in reward_script_ids and self._review_board.withdraw(record.id):
                logger.info(f"Withdrew the review of the redemption {record.id}: TTS is off.")

    async def _update_rewards(self, reward_scripts: list[RewardScript], *, pause: bool) -> TtsSwitchResult:
        """Pauses or resumes the rewards on Twitch. Only pausing is sent: the other settings stay as they are on
        Twitch. Visible rewards that aren't paused yet are paused, and remembered (`is_paused_for_tts`)."""
        on_twitch_only: Final = [
            reward_script for reward_script in reward_scripts if reward_script.twitch_reward_id is not None
        ]
        if not on_twitch_only:
            return TtsSwitchResult(not_updated=[], error=None)
        try:
            rewards: Final = await self._rewards_api.get_rewards()
        except TwitchRewardsError as e:
            logger.warning(f"Can't {'pause' if pause else 'resume'} the TTS rewards: {e}")
            return TtsSwitchResult(not_updated=[reward_script.title for reward_script in on_twitch_only], error=str(e))
        settings_on_twitch: Final = {reward.id: reward.settings for reward in rewards.managed}
        not_updated: Final[list[str]] = []
        error: Optional[str] = None
        for reward_script in on_twitch_only:
            settings = settings_on_twitch.get(reward_script.twitch_reward_id or "")
            if settings is None or (pause and (settings.is_paused or not settings.is_enabled)):
                # Deleted on Twitch, already paused, or hidden: nothing to pause (or resume).
                if not pause and reward_script.is_paused_for_tts:
                    reward_script.is_paused_for_tts = False
                    self._database.update_reward_script(reward_script)
                continue
            try:
                reward = await self._rewards_api.update_reward(
                    reward_script.twitch_reward_id or "", replace(settings, is_paused=pause)
                )
            except TwitchRewardsError as e:
                logger.warning(f"Can't {'pause' if pause else 'resume'} the reward “{reward_script.title}”: {e}")
                not_updated.append(reward_script.title)
                error = str(e)
                continue
            reward_script.is_enabled = reward.settings.is_enabled
            reward_script.is_paused = reward.settings.is_paused
            reward_script.is_paused_for_tts = pause
            self._database.update_reward_script(reward_script)
        return TtsSwitchResult(not_updated=not_updated, error=error)
