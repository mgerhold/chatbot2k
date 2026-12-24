"""Whether TTS is on, and which rewards read texts out (see `chatbot2k.tts_switch`)."""

from typing import Final
from typing import Optional

from chatbot2k.database.engine import Database
from chatbot2k.database.tables import RewardScript
from chatbot2k.scripting_engine.analysis import reads_text_out
from chatbot2k.scripting_engine.libraries import database_library_resolver
from chatbot2k.scripting_engine.types.ast import Script
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind


def is_tts_enabled(database: Database) -> bool:
    """Whether TTS is on (`!tts on` / `!tts off`). On unless it was turned off."""
    return database.retrieve_configuration_setting(ConfigurationSettingKind.TTS_ENABLED) != "false"


def is_tts_reward(reward_script: RewardScript, database: Optional[Database] = None) -> bool:
    """Whether the reward script reads texts out (calls 'tts_say'), so its reward is paused while TTS is off. With the
    database, calls of 'tts_say' in the library functions the script calls (#331) count too."""
    libraries: Final = None if database is None else database_library_resolver(database)
    return reads_text_out(Script.model_validate_json(reward_script.script_json), libraries)
