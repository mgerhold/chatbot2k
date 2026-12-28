"""Who is logged in to the web interface and which named permissions they hold (#505, R5), for route tests that don't
test the permission checks themselves (those are in `test_web_permissions.py`)."""

from collections.abc import Callable
from collections.abc import Iterable
from typing import Final

from fastapi import FastAPI

from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_web_access
from chatbot2k.roles.audiences import BuiltinRole
from chatbot2k.roles.permissions import PERMISSIONS
from chatbot2k.roles.permissions import Permission
from chatbot2k.roles.web import WebAccess
from chatbot2k.roles.web import web_subject
from chatbot2k.types.user_info import LoginPlatform
from chatbot2k.types.user_info import UserInfo
from chatbot2k.types.user_info import Viewer

# What the Moderators role holds after the migration.
MODERATOR_PERMISSIONS: Final = frozenset(
    permission for permission, info in PERMISSIONS.items() if info.default_role is BuiltinRole.MODERATORS
)


def access_of(
    user: UserInfo, *, permissions: Iterable[Permission] = Permission, is_broadcaster: bool = True
) -> WebAccess:
    """`user`, logged in with Twitch: by default the broadcaster, with every permission."""
    viewer: Final = Viewer(logged_in_with=LoginPlatform.TWITCH, twitch=user, discord=None)
    return WebAccess(
        viewer=viewer, subject=web_subject(viewer), is_broadcaster=is_broadcaster, permissions=frozenset(permissions)
    )


def moderator_access(user: UserInfo) -> Callable[[], WebAccess]:
    """An override of `get_web_access`: `user` holds what the Moderators role holds by default."""
    access: Final = access_of(user, permissions=MODERATOR_PERMISSIONS, is_broadcaster=False)
    return lambda: access


def grant_all_to_broadcaster(app: FastAPI) -> None:
    """Opens the routes behind named permissions to whoever `get_broadcaster_user` is overridden with (set it first)."""
    access: Final = access_of(app.dependency_overrides[get_broadcaster_user]())
    app.dependency_overrides[get_web_access] = lambda: access
