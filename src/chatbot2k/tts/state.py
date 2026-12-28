"""Whether TTS is on, and which rewards read texts out (see `chatbot2k.tts_switch`)."""

from chatbot2k.database.engine import Database
from chatbot2k.database.tables import RewardScript
from chatbot2k.scripting_engine.analysis import reads_text_out
from chatbot2k.scripting_engine.types.ast import Script
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind


def is_tts_enabled(database: Database) -> bool:
    """Whether TTS is on (`!tts on` / `!tts off`). On unless it was turned off."""
    return database.retrieve_configuration_setting(ConfigurationSettingKind.TTS_ENABLED) != "false"


def is_tts_reward(reward_script: RewardScript) -> bool:
    """Whether the reward script reads texts out (calls 'tts_say'), so its reward is paused while TTS is off. Not yet
    for new-language scripts (#491), which keep no AST: they count as not reading texts out."""
    if reward_script.language_version >= 3:  # noqa: PLR2004 (`chatbot2k.script_versions.is_new_language`)
        return False
    return reads_text_out(Script.model_validate_json(reward_script.script_json))
