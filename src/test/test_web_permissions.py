"""Tests for named permissions on the web (#505, R5): what whoever is logged in holds (`chatbot2k.roles.web`), the
`require` dependency, the moderator area's entry in the menu, the startup step that turned "Moderators skip review"
into a permission, and the alert editor's use of the registry.

The equivalence tests check that today's moderators and the broadcaster keep exactly the web access they had before
(the old check: the Twitch account, logged in with or linked to the Discord login, is on Twitch's moderator list, or
is the broadcaster). The only decided change: Discord-only logins can hold permissions through the Moderators rule.
"""

from collections.abc import Iterator
from http import HTTPStatus
from pathlib import Path
from typing import Final
from typing import Optional

import pytest
from fastapi import HTTPException
from sqlmodel import SQLModel
from twitchAPI.type import AuthScope

from chatbot2k.alerts.operations import Actor
from chatbot2k.alerts.operations import AlertPermission
from chatbot2k.alerts.operations import permits
from chatbot2k.database.engine import Database
from chatbot2k.dependencies import NotAuthenticatedException
from chatbot2k.dependencies import require
from chatbot2k.moderator_activity import Moderator
from chatbot2k.moderator_activity import ModeratorActivitySource
from chatbot2k.roles.audiences import BROADCASTER_ONLY
from chatbot2k.roles.audiences import NO_RESTRICTION
from chatbot2k.roles.audiences import role_audience
from chatbot2k.roles.permissions import PERMISSIONS
from chatbot2k.roles.permissions import Permission
from chatbot2k.roles.service import RoleService
from chatbot2k.roles.setup import apply_clip_review_setting
from chatbot2k.roles.setup import apply_discord_moderator_role
from chatbot2k.roles.web import NOBODY
from chatbot2k.roles.web import WebAccess
from chatbot2k.roles.web import permits_visitor
from chatbot2k.roles.web import web_access
from chatbot2k.roles.web import web_subject
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import DiscordUserInfo
from chatbot2k.types.user_info import LoginPlatform
from chatbot2k.types.user_info import UserInfo
from chatbot2k.types.user_info import Viewer
from test.roles_fakes import MODERATORS_ID
from test.roles_fakes import FakeRoles
from test.roles_fakes import discord_member
from test.roles_fakes import fake_roles
from test.roles_fakes import seed_builtin_roles
from test.web_access_fakes import MODERATOR_PERMISSIONS

_BROADCASTER: Final = UserInfo(id="1", login="streamer", display_name="Streamer")
_MODERATOR: Final = UserInfo(id="2", login="a_mod", display_name="A_Mod")
_VIEWER: Final = UserInfo(id="3", login="a_viewer", display_name="A_Viewer")
_DISCORD_ROLE: Final = 555


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    seed_builtin_roles(database)
    yield database


@pytest.fixture
def roles(database: Database) -> FakeRoles:
    return fake_roles(database)


def _twitch(user: UserInfo) -> Viewer:
    return Viewer(logged_in_with=LoginPlatform.TWITCH, twitch=user, discord=None)


def _linked_discord(user: UserInfo, discord_id: str = "70") -> Viewer:
    """Logged in with Discord, linked to `user`'s Twitch account."""
    return Viewer(
        logged_in_with=LoginPlatform.DISCORD,
        twitch=user,
        discord=DiscordUserInfo(id=discord_id, username=user.login, display_name=user.display_name),
    )


def _discord_only(discord_id: str) -> Viewer:
    return Viewer(
        logged_in_with=LoginPlatform.DISCORD,
        twitch=None,
        discord=DiscordUserInfo(id=discord_id, username="someone", display_name="Someone"),
    )


async def _broadcaster_id() -> Optional[str]:
    return _BROADCASTER.id


async def _access(roles: RoleService, viewer: Optional[Viewer]) -> WebAccess:
    return await web_access(roles, viewer, _broadcaster_id)


# The permissions the routes of the moderator area need: before R5 they all needed "moderates the channel".
_MODERATOR_AREA: Final = frozenset(
    {
        Permission.MODERATION_DASHBOARD,
        Permission.REDEMPTIONS_VIEW,
        Permission.CLIPS_REVIEW,
        Permission.TTS_CONTROL,
        Permission.LANES_CONTROL,
        Permission.QUOTES_REVIEW,
        Permission.SOUNDBOARD_TOGGLE_WEB,
        Permission.SESSIONS_RESET,
    }
)


# region Equivalence with the old web check


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("viewer", "old_is_moderator"),
    [
        (_twitch(_VIEWER), False),
        (_twitch(_MODERATOR), True),
        (_linked_discord(_MODERATOR), True),
        (_linked_discord(_VIEWER), False),
        (_discord_only("80"), False),  # Not a member of the Discord server.
    ],
    ids=["twitch viewer", "twitch moderator", "discord linked moderator", "discord linked viewer", "discord only"],
)
async def test_moderators_keep_their_access(roles: FakeRoles, viewer: Viewer, old_is_moderator: bool) -> None:
    roles.helix.moderators.add(_MODERATOR.id)

    access: Final = await _access(roles.roles, viewer)

    assert not access.is_broadcaster
    assert (access.permissions >= _MODERATOR_AREA) == old_is_moderator
    assert access.permissions == (MODERATOR_PERMISSIONS if old_is_moderator else frozenset())
    # Nothing the moderators didn't have before (e.g. the alert editor or uploads without review).
    assert MODERATOR_PERMISSIONS - _MODERATOR_AREA == {Permission.QUOTES_NO_COOLDOWN, Permission.STORES_EDIT}


@pytest.mark.asyncio
@pytest.mark.parametrize("viewer", [_twitch(_BROADCASTER), _linked_discord(_BROADCASTER)], ids=["twitch", "discord"])
async def test_the_broadcaster_holds_everything(roles: FakeRoles, viewer: Viewer) -> None:
    """Before: the moderator area with both logins. Now every permission with both logins (N8); the admin area still
    needs the Twitch login (`get_broadcaster_user`, unchanged)."""
    access: Final = await _access(roles.roles, viewer)

    assert access.is_broadcaster
    assert access.permissions == frozenset(Permission)
    assert roles.helix.calls == []  # Without asking who moderates.


@pytest.mark.asyncio
async def test_the_connected_channel_tells_the_broadcaster_without_asking_twitch(
    database: Database, roles: FakeRoles
) -> None:
    async def _unknown() -> Optional[str]:
        raise AssertionError("not asked")

    assert not (await web_access(roles.roles, _twitch(_VIEWER), lambda: _unknown())).is_broadcaster
    roles.roles._broadcaster_twitch_id = _BROADCASTER.id  # type: ignore[reportPrivateUsage]  # From a chat message.
    assert (await web_access(roles.roles, _twitch(_BROADCASTER), _unknown)).is_broadcaster


@pytest.mark.asyncio
async def test_discord_only_logins_hold_what_the_moderators_rule_grants(database: Database, roles: FakeRoles) -> None:
    """The decided change (decision 16): Discord administrators and members of the Discord moderator role, also without
    a Twitch account."""
    roles.discord_members.members["81"] = discord_member(administrator=True)
    roles.discord_members.members["82"] = discord_member(role_ids=frozenset({str(_DISCORD_ROLE)}))
    roles.discord_members.members["83"] = discord_member()
    apply_discord_moderator_role(database, _DISCORD_ROLE)
    roles.roles.reload()

    assert (await _access(roles.roles, _discord_only("81"))).permissions == MODERATOR_PERMISSIONS
    assert (await _access(roles.roles, _discord_only("82"))).permissions == MODERATOR_PERMISSIONS
    assert (await _access(roles.roles, _discord_only("83"))).permissions == frozenset()
    assert roles.helix.calls == []


@pytest.mark.asyncio
async def test_unknown_answers_grant_nothing(roles: FakeRoles) -> None:
    """Twitch down, or `moderation:read` missing (before: not a moderator, and not kept)."""
    roles.helix.moderators.add(_MODERATOR.id)
    roles.helix.is_down = True
    assert (await _access(roles.roles, _twitch(_MODERATOR))).permissions == frozenset()

    roles.helix.is_down = False
    roles.helix.granted_scopes.discard(AuthScope.MODERATION_READ)
    assert (await _access(roles.roles, _linked_discord(_MODERATOR))).permissions == frozenset()

    # Not kept: once Twitch answers again, the moderator gets in.
    roles.helix.granted_scopes.add(AuthScope.MODERATION_READ)
    assert (await _access(roles.roles, _twitch(_MODERATOR))).permissions == MODERATOR_PERMISSIONS


# endregion

# region Failing closed


@pytest.mark.asyncio
async def test_a_failing_check_grants_nothing(roles: FakeRoles, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _fail(permission: Permission, subject: object) -> bool:
        raise RuntimeError("broken")

    monkeypatch.setattr(roles.roles, "holds", _fail)
    assert (await _access(roles.roles, _twitch(_MODERATOR))).permissions == frozenset()


@pytest.mark.asyncio
async def test_a_failing_broadcaster_lookup_is_not_the_broadcaster(roles: FakeRoles) -> None:
    async def _fail() -> Optional[str]:
        raise RuntimeError("Twitch is down")

    access: Final = await web_access(roles.roles, _twitch(_BROADCASTER), _fail)
    assert not access.is_broadcaster
    assert access.permissions == frozenset()


@pytest.mark.asyncio
async def test_nobody_logged_in_holds_nothing(roles: FakeRoles) -> None:
    assert await _access(roles.roles, None) == NOBODY


# endregion

# region Audiences on the web (the Commands page)


@pytest.mark.asyncio
async def test_audiences_on_the_web(roles: FakeRoles) -> None:
    roles.helix.moderators.add(_MODERATOR.id)
    moderators: Final = role_audience(MODERATORS_ID)
    broadcaster: Final = await _access(roles.roles, _twitch(_BROADCASTER))
    moderator: Final = await _access(roles.roles, _twitch(_MODERATOR))
    viewer: Final = await _access(roles.roles, _twitch(_VIEWER))

    for access in (NOBODY, viewer, moderator, broadcaster):
        assert await permits_visitor(roles.roles, access, NO_RESTRICTION)
    assert [await permits_visitor(roles.roles, access, moderators) for access in (NOBODY, viewer, moderator)] == [
        False,
        False,
        True,
    ]
    assert await permits_visitor(roles.roles, broadcaster, moderators)
    assert not await permits_visitor(roles.roles, moderator, BROADCASTER_ONLY)
    assert await permits_visitor(roles.roles, broadcaster, BROADCASTER_ONLY)


@pytest.mark.asyncio
async def test_a_failing_audience_check_doesnt_admit(roles: FakeRoles, monkeypatch: pytest.MonkeyPatch) -> None:
    access: Final = await _access(roles.roles, _twitch(_MODERATOR))

    async def _fail(audience: object, subject: object) -> bool:
        raise RuntimeError("broken")

    monkeypatch.setattr(roles.roles, "permits", _fail)
    assert not await permits_visitor(roles.roles, access, role_audience(MODERATORS_ID))


# endregion

# region `require` and the menu


def _access_holding(*permissions: Permission) -> WebAccess:
    viewer: Final = _twitch(_MODERATOR)
    return WebAccess(
        viewer=viewer, subject=web_subject(viewer), is_broadcaster=False, permissions=frozenset(permissions)
    )


@pytest.mark.asyncio
async def test_require() -> None:
    check: Final = require(Permission.TTS_CONTROL)
    assert require(Permission.TTS_CONTROL) is check  # One dependency per permission (FastAPI runs it once).

    assert await check(_access_holding(Permission.TTS_CONTROL)) == _twitch(_MODERATOR)
    with pytest.raises(HTTPException) as refused:
        await check(_access_holding(Permission.LANES_CONTROL))
    assert refused.value.status_code == HTTPStatus.FORBIDDEN
    with pytest.raises(NotAuthenticatedException):
        await check(NOBODY)


@pytest.mark.parametrize(
    ("permissions", "page"),
    [
        (frozenset[Permission](), None),
        (frozenset({Permission.STORES_EDIT}), None),
        (frozenset({Permission.LANES_CONTROL, Permission.QUOTES_REVIEW}), "moderation_lanes"),
        (MODERATOR_PERMISSIONS, "moderation_dashboard"),
    ],
)
def test_the_menu_leads_to_the_first_page_they_may_open(
    permissions: frozenset[Permission], page: Optional[str]
) -> None:
    context: Final = CommonContext(
        bot_name="Bot",
        author_name="Me",
        copyright_year=2026,
        current_user=None,
        profile_image_url=None,
        is_broadcaster=False,
        pending_clips_count=0,
        unread_notifications_count=0,
        total_notifications_count=0,
        permissions=permissions,
    )
    assert context.moderator_area_page == page
    assert context.model_dump()["moderator_area_page"] == page


def test_activities_on_the_web_name_the_twitch_account_or_else_the_discord_one() -> None:
    assert Moderator.of_viewer(_linked_discord(_MODERATOR)) == Moderator(
        name="A_Mod", source=ModeratorActivitySource.WEB, twitch_user_id=_MODERATOR.id
    )
    assert Moderator.of_viewer(_discord_only("90")) == Moderator(name="Someone", source=ModeratorActivitySource.WEB)


# endregion

# region Clip uploads without review (the old setting)


def _grants(database: Database) -> dict[str, int]:
    return {grant.permission_key: grant.role_id for grant in database.get_permission_grants()}


@pytest.mark.parametrize(("value", "granted"), [("true", True), ("false", False)])
def test_the_old_setting_becomes_a_grant_once(database: Database, value: str, granted: bool) -> None:
    database.store_configuration_setting(ConfigurationSettingKind.MODERATORS_SKIP_CLIP_APPROVAL, value)

    apply_clip_review_setting(database)

    assert (_grants(database).get(Permission.CLIPS_UPLOAD_WITHOUT_REVIEW.value) == MODERATORS_ID) == granted
    assert database.retrieve_configuration_setting(ConfigurationSettingKind.MODERATORS_SKIP_CLIP_APPROVAL) is None
    before: Final = _grants(database)
    apply_clip_review_setting(database)  # The next start changes nothing.
    assert _grants(database) == before


def test_a_grant_that_exists_is_kept(database: Database) -> None:
    database.grant_permission_once(
        permission_key=Permission.CLIPS_UPLOAD_WITHOUT_REVIEW.value,
        role_id=2,  # Subscribers (only possible by hand: R7 offers trusted roles only).
        setting=ConfigurationSettingKind.MODERATORS_SKIP_CLIP_APPROVAL,
    )
    database.store_configuration_setting(ConfigurationSettingKind.MODERATORS_SKIP_CLIP_APPROVAL, "true")

    apply_clip_review_setting(database)

    assert _grants(database)[Permission.CLIPS_UPLOAD_WITHOUT_REVIEW.value] == 2
    assert database.retrieve_configuration_setting(ConfigurationSettingKind.MODERATORS_SKIP_CLIP_APPROVAL) is None


def test_without_a_moderators_role_nothing_is_granted(tmp_path: Path) -> None:
    database: Final = Database(tmp_path / "empty.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    database.store_configuration_setting(ConfigurationSettingKind.MODERATORS_SKIP_CLIP_APPROVAL, "true")

    apply_clip_review_setting(database)

    assert _grants(database) == {}
    assert database.retrieve_configuration_setting(ConfigurationSettingKind.MODERATORS_SKIP_CLIP_APPROVAL) is None


@pytest.mark.asyncio
async def test_moderators_hold_the_permission_only_if_the_setting_was_on(database: Database, roles: FakeRoles) -> None:
    roles.helix.moderators.add(_MODERATOR.id)
    assert Permission.CLIPS_UPLOAD_WITHOUT_REVIEW not in (await _access(roles.roles, _twitch(_MODERATOR))).permissions

    database.store_configuration_setting(ConfigurationSettingKind.MODERATORS_SKIP_CLIP_APPROVAL, "true")
    apply_clip_review_setting(database)
    roles.roles.reload()

    assert Permission.CLIPS_UPLOAD_WITHOUT_REVIEW in (await _access(roles.roles, _twitch(_MODERATOR))).permissions


# endregion

# region The registry


def test_every_permission_is_registered() -> None:
    assert set(PERMISSIONS) == set(Permission)
    assert {permission.value for permission in AlertPermission} <= {permission.value for permission in Permission}


def test_the_alert_editor_asks_the_users_permissions() -> None:
    broadcaster: Final = Actor(user_id="1", is_broadcaster=True)
    editor: Final = Actor(user_id="2", is_broadcaster=False, permissions=frozenset({Permission.ALERTS_EDIT.value}))

    assert all(permits(permission, broadcaster) for permission in AlertPermission)
    assert permits(AlertPermission.EDIT, editor)
    assert not permits(AlertPermission.PUBLISH, editor)
    assert not permits(AlertPermission.VIEW, Actor(user_id="3", is_broadcaster=False))


# endregion
