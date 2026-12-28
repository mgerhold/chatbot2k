from datetime import UTC
from datetime import datetime
from typing import Final
from typing import NoReturn
from typing import Optional
from unittest.mock import Mock

import jwt
import pytest
from fastapi import HTTPException
from starlette.requests import Request
from twitchAPI.type import InvalidRefreshTokenException

from chatbot2k import dependencies
from chatbot2k.app_state import AppState
from chatbot2k.config import Config
from chatbot2k.config import DiscordOAuthSettings
from chatbot2k.database.engine import Database
from chatbot2k.database.tables import AccountLink
from chatbot2k.database.tables import DiscordLogin
from chatbot2k.database.tables import TwitchTokenSet
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_current_user
from chatbot2k.dependencies import get_current_viewer
from chatbot2k.roles.permissions import Permission
from chatbot2k.roles.web import NOBODY
from chatbot2k.roles.web import WebAccess
from chatbot2k.roles.web import web_subject
from chatbot2k.routes.auth_constants import JWT_ALG
from chatbot2k.routes.auth_constants import SESSION_COOKIE
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from chatbot2k.types.user_info import LoginPlatform
from chatbot2k.utils import auth
from chatbot2k.utils.twitch import TwitchUserInfo


def _make_database(
    token_set: Optional[TwitchTokenSet] = None,
    *,
    discord_login: Optional[DiscordLogin] = None,
    link: Optional[AccountLink] = None,
) -> Database:
    database: Final = Mock(spec=Database)
    database.get_discord_login.return_value = discord_login
    database.get_account_link.return_value = link
    database.get_notifications.return_value = []

    def _mock_get_twitch_token_set(*, user_id: str) -> Optional[TwitchTokenSet]:
        return token_set

    database.get_twitch_token_set.side_effect = _mock_get_twitch_token_set
    database.get_number_of_pending_soundboard_clips.return_value = 0
    database.get_open_twitch_streams.return_value = []
    database.get_number_of_pending_quotes.return_value = 0

    def _mock_retrieve_configuration_setting_or_default[T](kind: ConfigurationSettingKind, default: T) -> str | T:
        return default

    database.retrieve_configuration_setting_or_default.side_effect = _mock_retrieve_configuration_setting_or_default
    return database


def _make_app_state(
    token_set: Optional[TwitchTokenSet] = None,
    *,
    discord_login: Optional[DiscordLogin] = None,
    link: Optional[AccountLink] = None,
) -> AppState:
    app_state: Final = Mock(spec=AppState)
    app_state.config = Config()
    app_state.database = _make_database(token_set, discord_login=discord_login, link=link)
    return app_state


def _session_jwt(config: Config, user_id: str, *, platform: Optional[str] = None) -> str:
    return jwt.encode(  # type: ignore[reportUnknownMemberType]
        {
            "sub": user_id,
            "login": "alice",
            "display_name": "Alice",
        }
        | ({} if platform is None else {"platform": platform}),
        config.jwt_secret,
        algorithm=JWT_ALG,
    )


def _request_with_session_cookie(token: str) -> Request:
    return Request(
        scope={
            "type": "http",
            "headers": [(b"cookie", f"{SESSION_COOKIE}={token}".encode())],
        }
    )


def _token_set(user_id: str) -> TwitchTokenSet:
    return TwitchTokenSet(
        user_id=user_id,
        access_token="access",
        refresh_token="refresh",
        expires_at=0,
    )


def test_valid_jwt_without_token_row_is_logged_out() -> None:
    # Logout on another device deletes the token row while this cookie stays valid.
    app_state: Final = _make_app_state(None)
    request: Final = _request_with_session_cookie(_session_jwt(app_state.config, "12345"))

    assert get_current_user(request, app_state) is None


def test_valid_jwt_with_token_row_returns_user() -> None:
    app_state: Final = _make_app_state(_token_set("12345"))
    request: Final = _request_with_session_cookie(_session_jwt(app_state.config, "12345"))

    current_user: Final = get_current_user(request, app_state)
    assert current_user is not None
    assert current_user.id == "12345"
    assert current_user.login == "alice"


@pytest.mark.asyncio
async def test_revoked_twitch_tokens_render_logged_out_context(monkeypatch: pytest.MonkeyPatch) -> None:
    # The token row still exists, but Twitch rejects the tokens on validation/refresh.
    async def _refuse_tokens(app_state: AppState, user_id: str) -> NoReturn:
        raise InvalidRefreshTokenException

    monkeypatch.setattr(auth, "get_authenticated_twitch_client", _refuse_tokens)

    app_state: Final = _make_app_state(_token_set("67890"))
    request: Final = _request_with_session_cookie(_session_jwt(app_state.config, "67890"))
    viewer: Final = get_current_viewer(request, app_state)
    assert viewer is not None

    # What the stale session's account would hold isn't shown either.
    holding_everything: Final = WebAccess(
        viewer=viewer, subject=web_subject(viewer), is_broadcaster=True, permissions=frozenset(Permission)
    )
    context: Final = await get_common_context(viewer, app_state, holding_everything)
    assert context.current_user is None
    assert context.profile_image_url is None
    assert context.is_broadcaster is False
    assert context.permissions == frozenset()


_LINK: Final = AccountLink(
    twitch_user_id="12345",
    twitch_login="alice_twitch",
    twitch_display_name="AliceTwitch",
    discord_user_id="999",
    discord_username="alice_discord",
    discord_display_name="AliceDiscord",
    linked_at=datetime(2026, 1, 1, tzinfo=UTC),
)
_DISCORD_LOGIN: Final = DiscordLogin(
    discord_user_id="999", username="alice", display_name="Alice", logged_in_at=datetime(2026, 1, 1, tzinfo=UTC)
)


def test_discord_session_without_link_has_no_twitch_account() -> None:
    app_state: Final = _make_app_state(discord_login=_DISCORD_LOGIN)
    request: Final = _request_with_session_cookie(_session_jwt(app_state.config, "999", platform="discord"))

    viewer: Final = get_current_viewer(request, app_state)

    assert viewer is not None
    assert viewer.logged_in_with == LoginPlatform.DISCORD
    assert viewer.discord is not None and viewer.discord.id == "999"
    assert viewer.twitch is None
    assert get_current_user(request, app_state) is None


def test_discord_session_after_logout_is_logged_out() -> None:
    app_state: Final = _make_app_state(None)
    request: Final = _request_with_session_cookie(_session_jwt(app_state.config, "999", platform="discord"))

    assert get_current_viewer(request, app_state) is None


def test_linked_discord_session_acts_as_the_twitch_account() -> None:
    app_state: Final = _make_app_state(discord_login=_DISCORD_LOGIN, link=_LINK)
    request: Final = _request_with_session_cookie(_session_jwt(app_state.config, "999", platform="discord"))

    current_user: Final = get_current_user(request, app_state)

    assert current_user is not None
    assert (current_user.id, current_user.login) == ("12345", "alice_twitch")


def test_linked_twitch_session_knows_the_discord_account() -> None:
    app_state: Final = _make_app_state(_token_set("12345"), link=_LINK)
    request: Final = _request_with_session_cookie(_session_jwt(app_state.config, "12345", platform="twitch"))

    viewer: Final = get_current_viewer(request, app_state)

    assert viewer is not None and viewer.discord is not None
    assert viewer.discord.username == "alice_discord"


@pytest.mark.asyncio
async def test_admin_needs_a_twitch_login() -> None:
    app_state: Final = _make_app_state(discord_login=_DISCORD_LOGIN, link=_LINK)
    request: Final = _request_with_session_cookie(_session_jwt(app_state.config, "999", platform="discord"))
    viewer: Final = get_current_viewer(request, app_state)
    current_user: Final = get_current_user(request, app_state)
    assert current_user is not None

    with pytest.raises(HTTPException) as error:
        await get_broadcaster_user(current_user, viewer, app_state)

    assert error.value.status_code == 403


@pytest.mark.asyncio
async def test_discord_session_is_never_the_broadcaster(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _no_twitch_users(user_ids: list[str], app_state: object) -> dict[str, object]:
        return {}

    monkeypatch.setattr(dependencies, "get_twitch_user_info_by_ids", _no_twitch_users)
    _broadcaster_is(monkeypatch, "12345")
    app_state: Final = _make_app_state(discord_login=_DISCORD_LOGIN, link=_LINK)
    request: Final = _request_with_session_cookie(_session_jwt(app_state.config, "999", platform="discord"))

    context: Final = await get_common_context(get_current_viewer(request, app_state), app_state, NOBODY)

    assert context.is_broadcaster is False
    assert context.current_user is not None and context.current_user.id == "12345"
    assert context.viewer is not None and context.viewer.display_name == "Alice"


def _broadcaster_is(monkeypatch: pytest.MonkeyPatch, twitch_user_id: str) -> None:
    """The broadcaster's Twitch account, as the app's token finds it (no Twitch API calls)."""

    async def _get_twitch_user_by_login(login: str, app_state: object) -> TwitchUserInfo:
        return TwitchUserInfo(id=twitch_user_id, login=login, display_name=login, profile_image_url="")

    async def _no_twitch_users(user_ids: list[str], app_state: object) -> dict[str, object]:
        return {}

    monkeypatch.setattr(dependencies, "get_twitch_user_by_login", _get_twitch_user_by_login)
    monkeypatch.setattr(dependencies, "get_twitch_user_info_by_ids", _no_twitch_users)


def _twitch_session_of_the_broadcaster(monkeypatch: pytest.MonkeyPatch, *, broadcaster: bool) -> None:
    async def _is_user_broadcaster(app_state: object, user_id: str) -> bool:
        return broadcaster

    async def _profile_image_url(app_state: object, user_id: str) -> Optional[str]:
        return None

    monkeypatch.setattr(dependencies, "is_user_broadcaster", _is_user_broadcaster)
    monkeypatch.setattr(dependencies, "get_user_profile_image_url", _profile_image_url)


def _with_discord_login(app_state: AppState, available: bool) -> None:
    app_state.config._discord_oauth_settings = (  # type: ignore[reportPrivateUsage]
        DiscordOAuthSettings(client_id="id", client_secret="secret", redirect_uri="http://testserver/cb")
        if available
        else None
    )


@pytest.mark.asyncio
async def test_broadcaster_with_a_discord_login_is_told_the_admin_area_needs_twitch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _broadcaster_is(monkeypatch, "12345")
    app_state: Final = _make_app_state(discord_login=_DISCORD_LOGIN, link=_LINK)
    request: Final = _request_with_session_cookie(_session_jwt(app_state.config, "999", platform="discord"))

    context: Final = await get_common_context(get_current_viewer(request, app_state), app_state, NOBODY)

    assert context.admin_needs_twitch_login is True
    assert context.is_broadcaster is False


@pytest.mark.asyncio
async def test_other_viewers_with_a_discord_login_get_no_admin_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    _broadcaster_is(monkeypatch, "1")
    app_state: Final = _make_app_state(discord_login=_DISCORD_LOGIN, link=_LINK)
    request: Final = _request_with_session_cookie(_session_jwt(app_state.config, "999", platform="discord"))

    context: Final = await get_common_context(get_current_viewer(request, app_state), app_state, NOBODY)

    assert context.admin_needs_twitch_login is False


@pytest.mark.asyncio
async def test_unlinked_discord_login_gets_no_admin_hint_and_can_connect_twitch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _broadcaster_is(monkeypatch, "12345")
    app_state: Final = _make_app_state(discord_login=_DISCORD_LOGIN)
    request: Final = _request_with_session_cookie(_session_jwt(app_state.config, "999", platform="discord"))

    context: Final = await get_common_context(get_current_viewer(request, app_state), app_state, NOBODY)

    assert context.admin_needs_twitch_login is False
    assert context.connectable_platform == LoginPlatform.TWITCH


@pytest.mark.asyncio
async def test_broadcaster_with_a_twitch_login_gets_admin_and_no_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    _twitch_session_of_the_broadcaster(monkeypatch, broadcaster=True)
    app_state: Final = _make_app_state(_token_set("12345"), link=_LINK)
    request: Final = _request_with_session_cookie(_session_jwt(app_state.config, "12345", platform="twitch"))

    context: Final = await get_common_context(get_current_viewer(request, app_state), app_state, NOBODY)

    assert context.is_broadcaster is True
    assert context.admin_needs_twitch_login is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("linked", "discord_login_available", "expected"),
    [(False, True, LoginPlatform.DISCORD), (False, False, None), (True, True, None)],
)
async def test_twitch_login_can_connect_discord(
    monkeypatch: pytest.MonkeyPatch, linked: bool, discord_login_available: bool, expected: Optional[LoginPlatform]
) -> None:
    _twitch_session_of_the_broadcaster(monkeypatch, broadcaster=False)
    app_state: Final = _make_app_state(_token_set("12345"), link=_LINK if linked else None)
    _with_discord_login(app_state, discord_login_available)
    request: Final = _request_with_session_cookie(_session_jwt(app_state.config, "12345", platform="twitch"))

    context: Final = await get_common_context(get_current_viewer(request, app_state), app_state, NOBODY)

    assert context.connectable_platform == expected
