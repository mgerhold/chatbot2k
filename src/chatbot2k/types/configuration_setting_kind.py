from enum import Enum
from typing import final


@final
class ConfigurationSettingKind(Enum):
    BOT_NAME = "bot_name"
    AUTHOR_NAME = "author_name"
    TIMEZONE = "timezone"
    LOCALE = "locale"
    MAX_PENDING_SOUNDBOARD_CLIPS = "max_pending_soundboard_clips"
    MAX_PENDING_SOUNDBOARD_CLIPS_PER_USER = "max_pending_soundboard_clips_per_user"
    SCRIPT_EXECUTION_TIMEOUT = "script_execution_timeout"
    # How many steps a script run may take (see `chatbot2k.scripting_engine.environment.ExecutionBudget`). The
    # engine's default if not set.
    SCRIPT_MAX_STEPS = "script_max_steps"
    DICTIONARY_TWITCH_COOLDOWN_SECONDS = "dictionary_twitch_cooldown_seconds"
    DICTIONARY_DISCORD_COOLDOWN_MESSAGES = "dictionary_discord_cooldown_messages"
    # "true" or "false": whether TTS rewards are read out (see `chatbot2k.tts_switch`). On if not set.
    TTS_ENABLED = "tts_enabled"
    # The secret key of the overlay URL (`/overlay?key=...`, #345/#346). Created when first needed; the Stage page can
    # replace it. Never logged (see `chatbot2k.utils.log_redaction`).
    OVERLAY_KEY = "overlay_key"
