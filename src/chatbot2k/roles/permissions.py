"""Named permissions (#505): abilities shared by the chat and the web interface (N7), each held by one role
(`PermissionGrant`, decision 4) or, without a grant, only by the broadcaster. Only trusted roles may hold them
(decision 16, checked when granting, R7).

The migration of R4 grants today's moderator abilities to the Moderators role. R4 uses the quote permissions in chat;
the web routes switch to these permissions with R5.
"""

from enum import StrEnum
from typing import final


@final
class Permission(StrEnum):
    MODERATION_DASHBOARD = "moderation.dashboard"
    REDEMPTIONS_VIEW = "redemptions.view"
    # Approving and rejecting quotes (web and `!quote approve/reject`). Quotes of its holders are approved right away,
    # and they may always add quotes, whoever the quote submitters are.
    QUOTES_REVIEW = "quotes.review"
    # `!quote` without the cooldown.
    QUOTES_NO_COOLDOWN = "quotes.no_cooldown"
    CLIPS_REVIEW = "clips.review"
    TTS_CONTROL = "tts.control"
    LANES_CONTROL = "lanes.control"
    SOUNDBOARD_TOGGLE_WEB = "soundboard.toggle_web"
    SESSIONS_RESET = "sessions.reset"
    STORES_EDIT = "stores.edit"
