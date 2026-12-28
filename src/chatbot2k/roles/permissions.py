"""Named permissions (#505): abilities shared by the chat and the web interface (N7), each held by one role
(`PermissionGrant`, decision 4) or, without a grant, only by the broadcaster. Only trusted roles may hold them
(decision 16, checked when granting, R7). The broadcaster holds every one of them, whether logged in with Twitch or
with the Discord account linked to it (N8).

This module is the registry: every permission with what it allows, where it applies and the role it is granted to by
default (by the migration of R4, or by a startup step, see `chatbot2k.roles.setup`). Broadcaster-only pages (Setup,
the roles and permission pages, API keys, the Twitch channel connection) aren't in it and can't be granted. The web
routes check the permissions with `chatbot2k.dependencies.require`, the chat with `RoleService.holds_for_message`.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.roles.audiences import BuiltinRole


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
    # Clip uploads on the viewer area's soundboard page are added right away (#134).
    CLIPS_UPLOAD_WITHOUT_REVIEW = "clips.upload_without_review"
    TTS_CONTROL = "tts.control"
    LANES_CONTROL = "lanes.control"
    SOUNDBOARD_TOGGLE_WEB = "soundboard.toggle_web"
    SESSIONS_RESET = "sessions.reset"
    STORES_EDIT = "stores.edit"
    # The operations of the alert editor (#349, `chatbot2k.alerts.operations.AlertPermission`).
    ALERTS_VIEW = "alerts.view"
    ALERTS_EDIT = "alerts.edit"
    ALERTS_PREVIEW = "alerts.preview"
    ALERTS_PUBLISH = "alerts.publish"
    ALERTS_TEST_ON_STREAM = "alerts.test_on_stream"
    ALERTS_CONVERT = "alerts.convert"
    # The LLM assistant (#551); it acts with exactly the permissions of whoever uses it (decision 17).
    ASSISTANT_USE = "assistant.use"


@final
class Applies(StrEnum):
    """Where a permission is checked."""

    WEB = "web"
    CHAT = "chat"
    BOTH = "both"


@final
@dataclass(frozen=True, kw_only=True)
class PermissionInfo:
    # What the permission allows (for the Permissions page, R7).
    description: str
    applies: Applies
    # The role it is granted to by default (by key); `None`: the broadcaster only.
    default_role: Optional[BuiltinRole]


def _info(description: str, applies: Applies = Applies.WEB, *, moderators: bool = True) -> PermissionInfo:
    return PermissionInfo(
        description=description, applies=applies, default_role=BuiltinRole.MODERATORS if moderators else None
    )


PERMISSIONS: Final[dict[Permission, PermissionInfo]] = {
    Permission.MODERATION_DASHBOARD: _info("Open the moderators' dashboard."),
    Permission.REDEMPTIONS_VIEW: _info("See the recent channel point redemptions."),
    Permission.QUOTES_REVIEW: _info(
        "Approve, reject, correct and delete quotes; their own quotes are approved right away.", Applies.BOTH
    ),
    Permission.QUOTES_NO_COOLDOWN: _info("Use !quote without waiting for its cooldown.", Applies.CHAT),
    Permission.CLIPS_REVIEW: _info("Review the clips viewers suggest for the soundboard."),
    # Granted to the Moderators at startup only if "Moderators skip review" was on (`chatbot2k.roles.setup`).
    Permission.CLIPS_UPLOAD_WITHOUT_REVIEW: _info(
        "Add soundboard clips right away, without waiting for review.", moderators=False
    ),
    Permission.TTS_CONTROL: _info("Switch TTS, skip texts and decide about held ones."),
    Permission.LANES_CONTROL: _info("See the lanes and clear them."),
    Permission.SOUNDBOARD_TOGGLE_WEB: _info("Switch the soundboard on and off."),
    Permission.SESSIONS_RESET: _info("Reset the entrance sounds and automatic shoutouts of the session."),
    Permission.STORES_EDIT: _info("See and edit the stored values of scripts."),
    Permission.ALERTS_VIEW: _info("See alerts and their history.", moderators=False),
    Permission.ALERTS_EDIT: _info("Change the drafts of alerts, create and copy alerts.", moderators=False),
    Permission.ALERTS_PREVIEW: _info("Preview alerts in the editor.", moderators=False),
    Permission.ALERTS_PUBLISH: _info("Publish and delete alerts.", moderators=False),
    Permission.ALERTS_TEST_ON_STREAM: _info("Play alerts on stream with a fake event.", moderators=False),
    Permission.ALERTS_CONVERT: _info("Convert alerts to scripts.", moderators=False),
    Permission.ASSISTANT_USE: _info("Use the assistant, with their own permissions.", moderators=False),
}

# The pages of the moderator area in the order of its menu (route names), with the permission each needs. The account
# menu offers the area to whoever holds one of them and leads to the first page they may open.
MODERATOR_AREA_PAGES: Final[tuple[tuple[str, Permission], ...]] = (
    ("moderation_dashboard", Permission.MODERATION_DASHBOARD),
    ("moderation_pending_clips", Permission.CLIPS_REVIEW),
    ("moderation_tts", Permission.TTS_CONTROL),
    ("moderation_lanes", Permission.LANES_CONTROL),
    ("moderation_quotes", Permission.QUOTES_REVIEW),
)
