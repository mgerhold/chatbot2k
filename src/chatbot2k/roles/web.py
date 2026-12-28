"""Named permissions and audiences on the web (#505, R5): what whoever is logged in may do and see.

- **The web subject** is the session's `Viewer`: the account they logged in with (Twitch or Discord) and the linked one
  of the other platform. A Discord-only login is a subject too (decision 16): it holds what its Discord roles (or a
  hand-picked member list) grant through the roles' rules.
- **The broadcaster** holds every permission and passes every audience, also when logged in with the Discord account
  linked to their Twitch account (N8). Besides `RoleService.is_broadcaster` (the connected channel, or a chat message
  of the broadcaster), the web asks Twitch for the user ID of the configured channel (`broadcaster_twitch_id`).
- **Fail closed:** a check that fails (an unexpected error) counts as not granted, like an unknown rule result.
"""

import logging
from collections.abc import Awaitable
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.roles.audiences import Audience
from chatbot2k.roles.permissions import Permission
from chatbot2k.roles.service import RoleService
from chatbot2k.types.chat_platform import ChatPlatform
from chatbot2k.types.user_info import Viewer
from chatbot2k.user_attributes.attributes import Subject
from chatbot2k.user_attributes.attributes import UserAttributes

logger: Final = logging.getLogger(__name__)

# Asks for the Twitch user ID of the configured channel (`None` if it can't be told).
BroadcasterLookup = Callable[[], Awaitable[Optional[str]]]


@final
@dataclass(frozen=True, kw_only=True)
class WebAccess:
    """Whoever is logged in, and what they may do (see the module's description)."""

    viewer: Optional[Viewer]
    subject: Optional[Subject]
    # The broadcaster, logged in with Twitch or with the Discord account linked to it (N8).
    is_broadcaster: bool
    permissions: frozenset[Permission]

    def holds(self, permission: Permission) -> bool:
        return permission in self.permissions


NOBODY: Final = WebAccess(viewer=None, subject=None, is_broadcaster=False, permissions=frozenset())


def web_subject(viewer: Viewer) -> Subject:
    return UserAttributes.subject_of_viewer(viewer)


async def web_access(
    roles: RoleService, viewer: Optional[Viewer], broadcaster_twitch_id: BroadcasterLookup
) -> WebAccess:
    """What the viewer may do: every permission for the broadcaster, otherwise those of the roles they have."""
    if viewer is None:
        return NOBODY
    subject: Final = web_subject(viewer)
    if await _is_broadcaster(roles, subject, broadcaster_twitch_id):
        return WebAccess(viewer=viewer, subject=subject, is_broadcaster=True, permissions=frozenset(Permission))
    held: Final[set[Permission]] = set()
    for permission in Permission:
        try:
            if await roles.holds(permission, subject):
                held.add(permission)
        except Exception:
            logger.exception(f"Checking the permission {permission.value} failed; it isn't granted.")
    return WebAccess(viewer=viewer, subject=subject, is_broadcaster=False, permissions=frozenset(held))


async def permits_visitor(roles: RoleService, access: WebAccess, audience: Audience) -> bool:
    """Whether the visitor of a page belongs to the audience: everyone to no restriction, the broadcaster to every
    audience, a logged-in visitor to a role's audience if they have the role."""
    if audience.is_unrestricted:
        return True
    if access.subject is None:
        return False
    if access.is_broadcaster:
        return True
    try:
        return await roles.permits(audience, access.subject)
    except Exception:
        logger.exception("Checking an audience on the web failed; it doesn't admit the visitor.")
        return False


async def _is_broadcaster(roles: RoleService, subject: Subject, broadcaster_twitch_id: BroadcasterLookup) -> bool:
    if roles.is_broadcaster(subject):
        return True
    twitch: Final = subject.account_on(ChatPlatform.TWITCH)
    if twitch is None:
        return False
    try:
        broadcaster_id: Final = await broadcaster_twitch_id()
    except Exception:
        logger.exception("Looking up the broadcaster's Twitch account failed.")
        return False
    return broadcaster_id is not None and broadcaster_id == twitch.user_id
