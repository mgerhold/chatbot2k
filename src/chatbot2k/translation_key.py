from enum import StrEnum
from typing import final


@final
class TranslationKey(StrEnum):
    COMMAND_ALREADY_EXISTS = "COMMAND_ALREADY_EXISTS"
    COMMAND_TO_UPDATE_NOT_FOUND = "COMMAND_TO_UPDATE_NOT_FOUND"
    COMMAND_TO_DELETE_NOT_FOUND = "COMMAND_TO_DELETE_NOT_FOUND"
    COMMAND_UPDATE_CAUSES_AMBIGUITY = "COMMAND_UPDATE_CAUSES_AMBIGUITY"
    BUILTIN_COMMAND_CANNOT_BE_DELETED = "BUILTIN_COMMAND_CANNOT_BE_DELETED"
    BUILTIN_COMMAND_CANNOT_BE_CHANGED = "BUILTIN_COMMAND_CANNOT_BE_CHANGED"
    COMMAND_ADDED = "COMMAND_ADDED"
    COMMAND_UPDATED = "COMMAND_UPDATED"
    COMMAND_REMOVED = "COMMAND_REMOVED"
    SOUNDBOARD_ENABLED = "SOUNDBOARD_ENABLED"
    SOUNDBOARD_DISABLED = "SOUNDBOARD_DISABLED"
    CANNOT_ADD_OR_UPDATE_SOUNDBOARD_COMMAND = "CANNOT_ADD_OR_UPDATE_SOUNDBOARD_COMMAND"
    CANNOT_ADD_OR_UPDATE_SCRIPT_COMMAND = "CANNOT_ADD_OR_UPDATE_SCRIPT_COMMAND"
    SOUNDBOARD_MANAGED_VIA_WEB_UI = "SOUNDBOARD_MANAGED_VIA_WEB_UI"
    # Placeholders: {broadcaster}, {soundboard_url}
    SOUNDBOARD_CLIP_SUGGESTED = "SOUNDBOARD_CLIP_SUGGESTED"
    # Placeholders: {broadcaster}, {uploader}, {soundboard_url}
    SOUNDBOARD_CLIP_SUGGESTED_BY_USER = "SOUNDBOARD_CLIP_SUGGESTED_BY_USER"
    # Sent to the chat when a channel point redemption is refunded. Placeholders: {user}, {reward}, {reason}
    REWARD_REDEMPTION_REFUNDED = "REWARD_REDEMPTION_REFUNDED"
    # Sent to the chat when a redemption's text waits for a moderator. Placeholders: {broadcaster}, {user}, {reward},
    # {url} (the review page)
    REWARD_REDEMPTION_HELD = "REWARD_REDEMPTION_HELD"
    # The answers to `!tts skip`, `!tts off` and `!tts on`.
    TTS_SKIPPED = "TTS_SKIPPED"
    TTS_NOTHING_TO_SKIP = "TTS_NOTHING_TO_SKIP"
    TTS_DISABLED = "TTS_DISABLED"
    TTS_ENABLED = "TTS_ENABLED"
    # Added to the answer to `!tts off` or `!tts on` if Twitch didn't pause or resume some rewards. Placeholders:
    # {rewards} (their titles), {error}
    TTS_REWARDS_NOT_UPDATED = "TTS_REWARDS_NOT_UPDATED"
