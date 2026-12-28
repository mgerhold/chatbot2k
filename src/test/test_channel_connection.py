"""Tests for the broadcaster's channel connection: connecting, the hourly check, refreshing and disconnecting."""

from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from typing import Final
from typing import Optional
from typing import final
from typing import override
from urllib.parse import parse_qs
from urllib.parse import urlparse

import pytest
from sqlmodel import SQLModel
from twitchAPI.type import AuthScope

from chatbot2k.channel_connection import REQUESTED_SCOPES
from chatbot2k.channel_connection import ChannelConnectionManager
from chatbot2k.channel_connection import ChannelConnectionState
from chatbot2k.channel_connection import ChannelNotConnectedError
from chatbot2k.channel_connection import ConnectError
from chatbot2k.channel_connection import ConnectFailure
from chatbot2k.channel_connection import LiveTwitchOAuth
from chatbot2k.channel_connection import TokenInfo
from chatbot2k.channel_connection import TokenPair
from chatbot2k.channel_connection import TwitchOAuth
from chatbot2k.database.engine import Database

_SCOPES: Final = ("channel:manage:redemptions", "channel:read:redemptions")
_STREAMER: Final = TokenInfo(user_id="42", login="streamer", scopes=frozenset(_SCOPES))
_START: Final = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)


@final
class FakeTwitchOAuth(TwitchOAuth):
    """Twitch's side: which codes and tokens are valid, and who they belong to."""

    def __init__(self) -> None:
        self.codes: dict[str, TokenInfo] = {"good-code": _STREAMER}
        self.valid_tokens: dict[str, TokenInfo] = {}
        self.refresh_tokens: dict[str, TokenInfo] = {}
        self.revoked: list[str] = []
        self.unreachable = False
        self._issued = 0

    def issue(self, info: TokenInfo) -> TokenPair:
        self._issued += 1
        tokens: Final = TokenPair(access_token=f"access-{self._issued}", refresh_token=f"refresh-{self._issued}")
        self.valid_tokens[tokens.access_token] = info
        self.refresh_tokens[tokens.refresh_token] = info
        return tokens

    def expire_all_access_tokens(self) -> None:
        self.valid_tokens.clear()

    def revoke_authorization(self) -> None:
        self.valid_tokens.clear()
        self.refresh_tokens.clear()

    @override
    def authorize_url(self, state: str) -> str:
        return f"https://id.twitch.tv/oauth2/authorize?state={state}"

    @override
    async def exchange_code(self, code: str) -> TokenPair:
        self._check_reachable()
        info: Final = self.codes.pop(code, None)
        if info is None:
            raise RuntimeError("invalid code")
        return self.issue(info)

    @override
    async def validate(self, access_token: str) -> Optional[TokenInfo]:
        self._check_reachable()
        return self.valid_tokens.get(access_token)

    @override
    async def refresh(self, refresh_token: str) -> Optional[TokenPair]:
        self._check_reachable()
        info: Final = self.refresh_tokens.pop(refresh_token, None)
        return None if info is None else self.issue(info)

    @override
    async def revoke(self, access_token: str) -> None:
        self._check_reachable()
        self.revoked.append(access_token)
        self.valid_tokens.pop(access_token, None)

    def _check_reachable(self) -> None:
        if self.unreachable:
            raise ConnectionError("Twitch can't be reached")


@final
class _Clock:
    def __init__(self) -> None:
        self.now = _START

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


@pytest.fixture
def oauth() -> FakeTwitchOAuth:
    return FakeTwitchOAuth()


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
def manager(database: Database, oauth: FakeTwitchOAuth, clock: _Clock) -> ChannelConnectionManager:
    return ChannelConnectionManager(
        database=database,
        oauth=oauth,
        channel="Streamer",
        client_id="client-id",
        client_secret="client-secret",
        now=clock,
    )


def test_without_a_redirect_uri_it_is_not_set_up(database: Database) -> None:
    manager: Final = ChannelConnectionManager(
        database=database, oauth=None, channel="streamer", client_id="id", client_secret="secret"
    )
    assert manager.status().state == ChannelConnectionState.NOT_SET_UP


def test_not_connected_at_first(manager: ChannelConnectionManager) -> None:
    assert manager.status().state == ChannelConnectionState.NOT_CONNECTED


@pytest.mark.asyncio
async def test_connect(manager: ChannelConnectionManager, database: Database) -> None:
    await manager.connect("good-code")

    status: Final = manager.status()
    assert status.state == ChannelConnectionState.CONNECTED
    assert status.login == "streamer"
    assert status.scopes == _SCOPES
    assert status.connected_at == _START
    assert status.last_validated_at == _START
    assert status.last_refreshed_at is None
    connection: Final = database.get_twitch_channel_connection()
    assert connection is not None
    assert (connection.twitch_user_id, connection.access_token, connection.refresh_token) == (
        "42",
        "access-1",
        "refresh-1",
    )


@pytest.mark.asyncio
async def test_connecting_another_account_is_refused(manager: ChannelConnectionManager, oauth: FakeTwitchOAuth) -> None:
    oauth.codes["bot-code"] = TokenInfo(user_id="7", login="the_bot", scopes=frozenset(_SCOPES))

    with pytest.raises(ConnectError) as error:
        await manager.connect("bot-code")

    assert error.value.failure == ConnectFailure.WRONG_ACCOUNT
    assert str(error.value) == "Log in to Twitch as Streamer, not as the_bot."
    assert oauth.revoked == ["access-1"]
    assert manager.status().state == ChannelConnectionState.NOT_CONNECTED


@pytest.mark.asyncio
async def test_connecting_without_the_scope_is_refused(
    manager: ChannelConnectionManager, oauth: FakeTwitchOAuth
) -> None:
    oauth.codes["code"] = TokenInfo(user_id="42", login="streamer", scopes=frozenset({"channel:manage:redemptions"}))

    with pytest.raises(ConnectError) as error:
        await manager.connect("code")

    assert error.value.failure == ConnectFailure.MISSING_SCOPES
    assert str(error.value) == "Twitch didn't grant these permissions: channel:read:redemptions."
    assert oauth.revoked == ["access-1"]
    assert manager.status().state == ChannelConnectionState.NOT_CONNECTED


@pytest.mark.asyncio
async def test_an_invalid_code_fails(manager: ChannelConnectionManager) -> None:
    with pytest.raises(ConnectError) as error:
        await manager.connect("bad-code")
    assert error.value.failure == ConnectFailure.FAILED
    assert manager.status().state == ChannelConnectionState.NOT_CONNECTED


@pytest.mark.asyncio
async def test_validate_records_the_check(manager: ChannelConnectionManager, clock: _Clock) -> None:
    await manager.connect("good-code")
    clock.now = _START + timedelta(hours=1)

    await manager.validate()

    status: Final = manager.status()
    assert status.state == ChannelConnectionState.CONNECTED
    assert status.last_validated_at == clock.now
    assert status.last_refreshed_at is None


@pytest.mark.asyncio
async def test_validate_refreshes_an_expired_token(
    manager: ChannelConnectionManager, oauth: FakeTwitchOAuth, database: Database, clock: _Clock
) -> None:
    await manager.connect("good-code")
    oauth.expire_all_access_tokens()
    clock.now = _START + timedelta(hours=5)

    await manager.validate()

    status: Final = manager.status()
    assert status.state == ChannelConnectionState.CONNECTED
    assert status.last_refreshed_at == clock.now
    assert status.last_validated_at == clock.now
    connection: Final = database.get_twitch_channel_connection()
    assert connection is not None
    assert (connection.access_token, connection.refresh_token) == ("access-2", "refresh-2")


@pytest.mark.asyncio
async def test_a_revoked_authorization_needs_a_reconnect(
    manager: ChannelConnectionManager, oauth: FakeTwitchOAuth
) -> None:
    await manager.connect("good-code")
    oauth.revoke_authorization()

    await manager.validate()

    status: Final = manager.status()
    assert status.state == ChannelConnectionState.NEEDS_RECONNECT
    assert status.error == "Twitch no longer accepts the authorization: it was revoked or has expired."
    assert status.login == "streamer"


@pytest.mark.asyncio
async def test_validate_keeps_the_connection_while_twitch_is_unreachable(
    manager: ChannelConnectionManager, oauth: FakeTwitchOAuth, clock: _Clock
) -> None:
    await manager.connect("good-code")
    oauth.unreachable = True
    clock.now = _START + timedelta(hours=1)

    await manager.validate()

    status: Final = manager.status()
    assert status.state == ChannelConnectionState.CONNECTED
    assert status.last_validated_at == _START


@pytest.mark.asyncio
async def test_reconnecting_clears_the_error(manager: ChannelConnectionManager, oauth: FakeTwitchOAuth) -> None:
    await manager.connect("good-code")
    manager.mark_needs_reconnect("Refreshing the token failed.")
    assert manager.status().state == ChannelConnectionState.NEEDS_RECONNECT
    assert manager.status().error == "Refreshing the token failed."

    oauth.codes["new-code"] = _STREAMER
    await manager.connect("new-code")

    assert manager.status().state == ChannelConnectionState.CONNECTED
    assert manager.status().error is None


@pytest.mark.asyncio
async def test_disconnect_revokes_and_deletes(
    manager: ChannelConnectionManager, oauth: FakeTwitchOAuth, database: Database
) -> None:
    await manager.connect("good-code")

    await manager.disconnect()

    assert oauth.revoked == ["access-1"]
    assert database.get_twitch_channel_connection() is None
    assert manager.status().state == ChannelConnectionState.NOT_CONNECTED


@pytest.mark.asyncio
async def test_disconnect_deletes_the_tokens_even_if_twitch_is_unreachable(
    manager: ChannelConnectionManager, oauth: FakeTwitchOAuth, database: Database
) -> None:
    await manager.connect("good-code")
    oauth.unreachable = True

    await manager.disconnect()

    assert database.get_twitch_channel_connection() is None


@pytest.mark.asyncio
async def test_features_cannot_use_a_missing_or_broken_connection(manager: ChannelConnectionManager) -> None:
    with pytest.raises(ChannelNotConnectedError):
        await manager.get_twitch()

    await manager.connect("good-code")
    manager.mark_needs_reconnect("Refreshing the token failed.")

    with pytest.raises(ChannelNotConnectedError):
        await manager.get_twitch()


@pytest.mark.asyncio
async def test_features_get_a_client_with_the_broadcasters_token(manager: ChannelConnectionManager) -> None:
    await manager.connect("good-code")

    twitch: Final = await manager.get_twitch()
    try:
        assert twitch.get_user_auth_token() == "access-1"
        assert await manager.get_twitch() is twitch
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_a_connection_without_a_newly_required_scope_needs_a_reconnect(
    manager: ChannelConnectionManager, oauth: FakeTwitchOAuth, database: Database
) -> None:
    # Connected before the bot needed `channel:read:redemptions` too.
    tokens: Final = oauth.issue(
        TokenInfo(user_id="42", login="streamer", scopes=frozenset({"channel:manage:redemptions"}))
    )
    await manager.connect("good-code")
    connection: Final = database.get_twitch_channel_connection()
    assert connection is not None
    connection.access_token = tokens.access_token
    database.save_twitch_channel_connection(connection)

    await manager.validate()

    status: Final = manager.status()
    assert status.state == ChannelConnectionState.NEEDS_RECONNECT
    assert status.error == "The bot now also needs these permissions: channel:read:redemptions."


@pytest.mark.asyncio
async def test_a_connection_without_an_optional_scope_keeps_working(
    manager: ChannelConnectionManager, database: Database
) -> None:
    # Connected before the bot asked for `moderation:read` (#320) and `moderator:read:blocked_terms` (#314): only the
    # moderator check, AutoMod and the import of the blocked terms fall back.
    await manager.connect("good-code")

    await manager.validate()

    assert manager.status().state == ChannelConnectionState.CONNECTED
    assert manager.missing_optional_scopes() == (
        "moderation:read",
        "moderator:read:blocked_terms",
        "moderator:read:followers",
        "channel:read:subscriptions",
        "bits:read",
        "channel:read:hype_train",
        "channel:read:vips",
        "channel:manage:raids",
    )
    assert not manager.has_scope(AuthScope.MODERATION_READ)
    twitch: Final = await manager.get_twitch()
    try:
        # The client only claims the permissions the broadcaster granted.
        assert set(twitch._user_auth_scope) == {  # type: ignore[reportPrivateUsage]
            AuthScope.CHANNEL_READ_REDEMPTIONS,
            AuthScope.CHANNEL_MANAGE_REDEMPTIONS,
        }
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_connecting_grants_the_optional_scope(manager: ChannelConnectionManager, oauth: FakeTwitchOAuth) -> None:
    oauth.codes["good-code"] = TokenInfo(
        user_id="42", login="streamer", scopes=frozenset(scope.value for scope in REQUESTED_SCOPES)
    )

    await manager.connect("good-code")

    assert manager.missing_optional_scopes() == ()
    assert manager.has_scope(AuthScope.MODERATION_READ)
    twitch: Final = await manager.get_twitch()
    try:
        assert AuthScope.MODERATION_READ in twitch._user_auth_scope  # type: ignore[reportPrivateUsage]
        assert AuthScope.MODERATOR_READ_BLOCKED_TERMS in twitch._user_auth_scope  # type: ignore[reportPrivateUsage]
    finally:
        await manager.close()


def test_the_bot_asks_for_the_optional_scopes() -> None:
    oauth: Final = LiveTwitchOAuth(client_id="id", client_secret="secret", redirect_uri="https://bot.example/callback")

    scopes: Final = parse_qs(urlparse(oauth.authorize_url("state")).query)["scope"][0].split()

    assert set(scopes) == {
        "channel:read:redemptions",
        "channel:manage:redemptions",
        "moderation:read",
        "moderator:read:blocked_terms",
        "moderator:read:followers",
        "channel:read:subscriptions",
        "bits:read",
        "channel:read:hype_train",
        "channel:read:vips",
        "channel:manage:raids",
    }
