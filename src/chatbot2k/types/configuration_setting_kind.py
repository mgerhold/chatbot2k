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
    # "true" or "false": whether clips uploaded by the channel's moderators were approved right away (#134). Replaced
    # by the named permission `clips.upload_without_review` (#505): read and deleted once at startup
    # (`chatbot2k.roles.setup.apply_clip_review_setting`).
    MODERATORS_SKIP_CLIP_APPROVAL = "moderators_skip_clip_approval"
    # Who could add quotes (#282): "everyone", "subscribers" or "moderators". Replaced by the audience of `!quote add`
    # (#505, R7): read and deleted once at startup (`chatbot2k.roles.setup.apply_quote_submitters_setting`).
    QUOTE_SUBMITTERS = "quote_submitters"
    # The Discord role ID of `DISCORD_MODERATOR_ROLE_ID` once it was added to the rule of the Moderators role (#505,
    # `chatbot2k.roles.setup`). Not set before that.
    DISCORD_MODERATOR_ROLE_APPLIED = "discord_moderator_role_applied"
    # How many seconds viewers (not moderators) have to wait after a quote was shown before `!quote` shows the next
    # one (`chatbot2k.quotes.DEFAULT_QUOTE_COOLDOWN_SECONDS` if not set).
    QUOTE_COOLDOWN_SECONDS = "quote_cooldown_seconds"
    SCRIPT_EXECUTION_TIMEOUT = "script_execution_timeout"
    # How many steps a script run may take (see `chatbot2k.script_runs.budget.ExecutionBudget`). The
    # engine's default if not set.
    SCRIPT_MAX_STEPS = "script_max_steps"
    DICTIONARY_TWITCH_COOLDOWN_SECONDS = "dictionary_twitch_cooldown_seconds"
    DICTIONARY_DISCORD_COOLDOWN_MESSAGES = "dictionary_discord_cooldown_messages"
    # "true" or "false": whether TTS rewards are read out (see `chatbot2k.tts_switch`). On if not set.
    TTS_ENABLED = "tts_enabled"
    # The secret key of the overlay URL (`/overlay?key=...`, #345/#346). Created when first needed; the Stage page can
    # replace it. Never logged (see `chatbot2k.utils.log_redaction`).
    OVERLAY_KEY = "overlay_key"
