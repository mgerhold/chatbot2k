"""Switching scripts off and on (#431), from the lists of the Scripts page.

A switched-off script (`Script.is_switched_off`) doesn't run for its triggers:

- chat commands: not loaded, so the command answers like an unknown one and isn't listed on the Commands page,
- rewards: the reward is paused on Twitch (switching the script on resumes it, if the bot paused it); a redemption that
  still comes in (e.g. the broadcaster resumed the reward in the Twitch dashboard) is refunded,
- Twitch events: the script doesn't run; the Event Log shows the event without a run of it.

Other scripts can't call it. Test runs in its editor still work, and its stores keep their values. Being switched off
is independent of being disabled because the script doesn't compile anymore (`Script.compile_error`).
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
from chatbot2k.database.tables import RewardScript
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.tts.state import is_tts_enabled
from chatbot2k.tts.state import is_tts_reward

logger: Final = logging.getLogger(__name__)


def switched_off_message(script_name: str) -> str:
    """Why a switched-off script doesn't run, e.g. when another script calls it."""
    return f"The script '{script_name}' is switched off."


@final
@dataclass(frozen=True)
class ScriptSwitchResult:
    # Why Twitch didn't pause (or resume) the script's reward, if it didn't. The script is switched anyway.
    twitch_error: Optional[str] = None


async def set_switched_off(
    app_state: AppState, script_name: str, is_switched_off: bool, rewards_api: TwitchRewardsApi
) -> ScriptSwitchResult:
    """Switches the script off or on, and pauses or resumes its rewards on Twitch. Raises `KeyError`."""
    database: Final = app_state.database
    database.set_script_switched_off(script_name, is_switched_off)
    logger.info(f"The script '{script_name}' was switched {'off' if is_switched_off else 'on'}.")
    kinds: Final = {trigger.kind for trigger in database.get_script_triggers(script_name)}
    if TriggerKind.COMMAND in kinds:
        app_state.reload_command_handlers()
    error: Optional[str] = None
    if TriggerKind.REWARD in kinds:
        for reward_script in database.get_reward_scripts():
            if reward_script.script_name == script_name:
                error = await _update_reward(app_state, reward_script, rewards_api, pause=is_switched_off) or error
    return ScriptSwitchResult(twitch_error=error)


async def _update_reward(
    app_state: AppState, reward_script: RewardScript, rewards_api: TwitchRewardsApi, *, pause: bool
) -> Optional[str]:
    """Pauses the reward on Twitch (and remembers it, `is_paused_while_off`), or resumes a reward the bot paused.
    Only pausing is sent: the other settings stay as they are on Twitch. Returns Twitch's error, if any.

    A reward paused for TTS (`is_paused_for_tts`) is paused because the script is switched off from then on, so that
    turning TTS on doesn't resume it. When the script is switched on while TTS is off, a TTS reward stays paused for
    TTS."""
    database: Final = app_state.database
    stays_paused_for_tts: Final = not pause and is_tts_reward(reward_script, database) and not is_tts_enabled(database)
    if pause and reward_script.is_paused_for_tts:
        reward_script.is_paused_for_tts = False
        reward_script.is_paused_while_off = True
        database.update_reward_script(reward_script)
        return None
    if not pause and (not reward_script.is_paused_while_off or stays_paused_for_tts):
        if reward_script.is_paused_while_off:
            # Paused before: from now on for TTS, which resumes it when TTS is turned on.
            reward_script.is_paused_while_off = False
            reward_script.is_paused_for_tts = True
            database.update_reward_script(reward_script)
        return None
    if reward_script.twitch_reward_id is None:
        if not pause:
            reward_script.is_paused_while_off = False
            database.update_reward_script(reward_script)
        return None
    try:
        rewards: Final = await rewards_api.get_rewards()
    except TwitchRewardsError as e:
        logger.warning(f"Can't {'pause' if pause else 'resume'} the reward “{reward_script.title}”: {e}")
        return str(e)
    settings: Final = next(
        (reward.settings for reward in rewards.managed if reward.id == reward_script.twitch_reward_id), None
    )
    if settings is None or (pause and settings.is_paused):
        # Deleted on Twitch, or already paused (e.g. by the broadcaster): nothing to pause (or resume).
        if not pause:
            reward_script.is_paused_while_off = False
            database.update_reward_script(reward_script)
        return None
    try:
        reward: Final = await rewards_api.update_reward(
            reward_script.twitch_reward_id, replace(settings, is_paused=pause)
        )
    except TwitchRewardsError as e:
        logger.warning(f"Can't {'pause' if pause else 'resume'} the reward “{reward_script.title}”: {e}")
        return str(e)
    reward_script.is_enabled = reward.settings.is_enabled
    reward_script.is_paused = reward.settings.is_paused
    reward_script.is_paused_while_off = pause
    database.update_reward_script(reward_script)
    return None
