"""The broadcaster's Twitch channel, connected to the bot's own Twitch app.

Channel point rewards can only be managed, and their redemptions fulfilled or refunded, with a token of the broadcaster
for the app that created the reward. The bot's app (`TWITCH_CLIENT_ID`) is used for that, not the app of the web
interface's login. The broadcaster connects their channel once in the admin area; the tokens are kept in the database,
refreshed when needed and checked every hour (as Twitch requires).
"""

import asyncio
import logging
from abc import ABC
from abc import abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from enum import StrEnum
from typing import Final
from typing import Optional
from typing import cast
from typing import final
from typing import override
from urllib.parse import urlencode

import aiohttp
from twitchAPI.twitch import Twitch
from twitchAPI.type import AuthScope

from chatbot2k.database.engine import Database
from chatbot2k.database.tables import TwitchChannelConnection

logger: Final = logging.getLogger(__name__)

# On Twitch, `channel:manage:redemptions` also allows reading rewards and redemptions, but twitchAPI insists on
# `channel:read:redemptions` for reading them (e.g. `get_custom_reward`), so both are requested.
REQUIRED_SCOPES: Final = (AuthScope.CHANNEL_READ_REDEMPTIONS, AuthScope.CHANNEL_MANAGE_REDEMPTIONS)
# Requested as well, but the channel stays connected without them (e.g. a connection made before they were added):
# the features that need them fall back or tell the broadcaster to reconnect. What each one is for, for the Twitch
# Channel page.
OPTIONAL_SCOPE_PURPOSES: Final = {
    # `chatbot2k.moderators`, `chatbot2k.moderation.twitch_moderation` and `chatbot2k.quote_bans`.
    AuthScope.MODERATION_READ: "check who moderates your channel (also for moderators who log in with Discord), "
    + "check viewers' texts with Twitch's AutoMod, and show the quotes of unbanned viewers again",
    AuthScope.MODERATOR_READ_BLOCKED_TERMS: "import your channel's blocked terms on the Text Moderation page",
    # The Twitch events of the channel (`chatbot2k.twitch_events`).
    AuthScope.MODERATOR_READ_FOLLOWERS: "learn about new followers",
    AuthScope.CHANNEL_READ_SUBSCRIPTIONS: "learn about subs, resubs and gift subs",
    AuthScope.BITS_READ: "learn about cheers",
    AuthScope.CHANNEL_READ_HYPE_TRAIN: "follow hype trains",
    # `chatbot2k.user_attributes` (#505).
    AuthScope.CHANNEL_READ_VIPS: "check who is a VIP of your channel also outside the chat",
    # Not used yet: asked for now, so the broadcaster doesn't have to reconnect again when scripts can raid (#362).
    AuthScope.CHANNEL_MANAGE_RAIDS: "start and cancel raids",
}
OPTIONAL_SCOPES: Final = tuple(OPTIONAL_SCOPE_PURPOSES)
REQUESTED_SCOPES: Final = (*REQUIRED_SCOPES, *OPTIONAL_SCOPES)

VALIDATION_INTERVAL_SECONDS: Final = 60 * 60

_TWITCH_OAUTH_URL: Final = "https://id.twitch.tv/oauth2"


@final
@dataclass(frozen=True)
class TokenPair:
    access_token: str
    refresh_token: str


@final
@dataclass(frozen=True)
class TokenInfo:
    """What Twitch says about a valid access token."""

    user_id: str
    login: str
    scopes: frozenset[str]


class TwitchOAuth(ABC):
    """The OAuth requests to Twitch for the bot's app. Replaced by a fake in tests."""

    @abstractmethod
    def authorize_url(self, state: str) -> str: ...

    @abstractmethod
    async def exchange_code(self, code: str) -> TokenPair: ...

    @abstractmethod
    async def validate(self, access_token: str) -> Optional[TokenInfo]:
        """Returns `None` if the token is invalid. Raises if Twitch can't be reached."""

    @abstractmethod
    async def refresh(self, refresh_token: str) -> Optional[TokenPair]:
        """Returns `None` if Twitch refuses the refresh token. Raises if Twitch can't be reached."""

    @abstractmethod
    async def revoke(self, access_token: str) -> None: ...


@final
class LiveTwitchOAuth(TwitchOAuth):
    def __init__(self, *, client_id: str, client_secret: str, redirect_uri: str) -> None:
        self._client_id: Final = client_id
        self._client_secret: Final = client_secret
        self._redirect_uri: Final = redirect_uri

    @override
    def authorize_url(self, state: str) -> str:
        query: Final = urlencode(
            {
                "response_type": "code",
                "client_id": self._client_id,
                "redirect_uri": self._redirect_uri,
                "scope": " ".join(scope.value for scope in REQUESTED_SCOPES),
                "state": state,
                # Always ask, so the broadcaster can switch accounts (e.g. when logged in as the bot).
                "force_verify": "true",
            }
        )
        return f"{_TWITCH_OAUTH_URL}/authorize?{query}"

    @override
    async def exchange_code(self, code: str) -> TokenPair:
        status, data = await self._post(
            "token",
            {
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "code": code,
                "grant_type": "authorization_code",
                "redirect_uri": self._redirect_uri,
            },
        )
        if status != 200:
            raise RuntimeError(f"Twitch refused the authorization code (HTTP {status}): {data.get('message')}")
        return TokenPair(access_token=str(data["access_token"]), refresh_token=str(data["refresh_token"]))

    @override
    async def validate(self, access_token: str) -> Optional[TokenInfo]:
        async with (
            aiohttp.ClientSession() as session,
            session.get(f"{_TWITCH_OAUTH_URL}/validate", headers={"Authorization": f"OAuth {access_token}"}) as result,
        ):
            if result.status == 401:
                return None
            result.raise_for_status()
            data: Final[dict[str, object]] = await result.json()
        scopes: Final = data.get("scopes")
        return TokenInfo(
            user_id=str(data["user_id"]),
            login=str(data["login"]),
            scopes=frozenset(str(scope) for scope in scopes) if isinstance(scopes, list) else frozenset(),  # type: ignore[reportUnknownVariableType]
        )

    @override
    async def refresh(self, refresh_token: str) -> Optional[TokenPair]:
        status, data = await self._post(
            "token",
            {
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            },
        )
        if status in (400, 401):
            return None
        if status != 200:
            raise RuntimeError(f"Refreshing the token failed (HTTP {status}): {data.get('message')}")
        return TokenPair(access_token=str(data["access_token"]), refresh_token=str(data["refresh_token"]))

    @override
    async def revoke(self, access_token: str) -> None:
        status, data = await self._post("revoke", {"client_id": self._client_id, "token": access_token})
        if status != 200:
            raise RuntimeError(f"Revoking the token failed (HTTP {status}): {data.get('message')}")

    @staticmethod
    async def _post(endpoint: str, form: dict[str, str]) -> tuple[int, dict[str, object]]:
        url: Final = f"{_TWITCH_OAUTH_URL}/{endpoint}"
        async with aiohttp.ClientSession() as session, session.post(url, data=form) as result:
            # The revoke endpoint answers with an empty body on success.
            body: Final = await result.read()
            data: Final[object] = await result.json(content_type=None) if body else {}
            return result.status, cast(dict[str, object], data) if isinstance(data, dict) else {}


@final
class ChannelConnectionState(StrEnum):
    # The redirect URI isn't configured, so the channel can't be connected.
    NOT_SET_UP = "not_set_up"
    NOT_CONNECTED = "not_connected"
    CONNECTED = "connected"
    # Twitch no longer accepts the authorization (revoked or expired): the broadcaster has to connect again.
    NEEDS_RECONNECT = "needs_reconnect"


@final
@dataclass(frozen=True)
class ChannelConnectionStatus:
    state: ChannelConnectionState
    # The rest is only set if the channel is connected (or needs to be reconnected).
    user_id: Optional[str] = None
    login: Optional[str] = None
    scopes: tuple[str, ...] = ()
    connected_at: Optional[datetime] = None
    last_validated_at: Optional[datetime] = None
    last_refreshed_at: Optional[datetime] = None
    error: Optional[str] = None


@final
class ConnectFailure(StrEnum):
    WRONG_ACCOUNT = "wrong_account"
    MISSING_SCOPES = "missing_scopes"
    FAILED = "failed"


@final
class ConnectError(Exception):
    def __init__(self, failure: ConnectFailure, message: str) -> None:
        super().__init__(message)
        self.failure: Final = failure


@final
class ChannelNotConnectedError(Exception):
    """A feature needs the channel connection, but the channel isn't connected (or needs to be reconnected)."""

    def __init__(self) -> None:
        super().__init__("The Twitch channel isn't connected to the bot. Connect it in the admin area.")


_REVOKED_MESSAGE: Final = "Twitch no longer accepts the authorization: it was revoked or has expired."


def _as_utc(value: Optional[datetime]) -> Optional[datetime]:
    # SQLite doesn't keep the timezone.
    return None if value is None else value.replace(tzinfo=UTC) if value.tzinfo is None else value


@final
class ChannelConnectionManager:
    def __init__(
        self,
        *,
        database: Database,
        oauth: Optional[TwitchOAuth],
        channel: str,
        client_id: str,
        client_secret: str,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """`oauth` is `None` if connecting the channel isn't set up."""
        self._database: Final = database
        self._oauth: Final = oauth
        self._channel: Final = channel
        self._client_id: Final = client_id
        self._client_secret: Final = client_secret
        self._now: Final = now
        self._lock: Final = asyncio.Lock()
        self._twitch: Optional[Twitch] = None

    @property
    def channel(self) -> str:
        return self._channel

    def status(self) -> ChannelConnectionStatus:
        if self._oauth is None:
            return ChannelConnectionStatus(state=ChannelConnectionState.NOT_SET_UP)
        connection: Final = self._database.get_twitch_channel_connection()
        if connection is None:
            return ChannelConnectionStatus(state=ChannelConnectionState.NOT_CONNECTED)
        return ChannelConnectionStatus(
            state=ChannelConnectionState.CONNECTED
            if connection.error is None
            else ChannelConnectionState.NEEDS_RECONNECT,
            user_id=connection.twitch_user_id,
            login=connection.twitch_login,
            scopes=tuple(connection.scopes.split()),
            connected_at=_as_utc(connection.connected_at),
            last_validated_at=_as_utc(connection.last_validated_at),
            last_refreshed_at=_as_utc(connection.last_refreshed_at),
            error=connection.error,
        )

    def authorize_url(self, state: str) -> str:
        return self._require_oauth().authorize_url(state)

    async def connect(self, code: str) -> None:
        """Connects the channel with the code Twitch sent back. Raises `ConnectError`."""
        oauth: Final = self._require_oauth()
        async with self._lock:
            try:
                tokens: Final = await oauth.exchange_code(code)
                info: Final = await oauth.validate(tokens.access_token)
            except Exception as e:
                logger.exception("Connecting the Twitch channel failed.")
                raise ConnectError(ConnectFailure.FAILED, "Twitch didn't accept the authorization.") from e
            if info is None:
                raise ConnectError(ConnectFailure.FAILED, "Twitch didn't accept the authorization.")
            if info.login.lower() != self._channel.lower():
                await self._revoke_quietly(tokens.access_token)
                raise ConnectError(
                    ConnectFailure.WRONG_ACCOUNT, f"Log in to Twitch as {self._channel}, not as {info.login}."
                )
            missing: Final = {scope.value for scope in REQUIRED_SCOPES} - info.scopes
            if missing:
                await self._revoke_quietly(tokens.access_token)
                raise ConnectError(
                    ConnectFailure.MISSING_SCOPES,
                    f"Twitch didn't grant these permissions: {', '.join(sorted(missing))}.",
                )
            now: Final = self._now()
            self._database.save_twitch_channel_connection(
                TwitchChannelConnection(
                    twitch_user_id=info.user_id,
                    twitch_login=info.login,
                    access_token=tokens.access_token,
                    refresh_token=tokens.refresh_token,
                    scopes=" ".join(sorted(info.scopes)),
                    connected_at=now,
                    last_validated_at=now,
                    last_refreshed_at=None,
                    error=None,
                )
            )
            await self._close_client()
            logger.info(f"Connected the Twitch channel of {info.login} (user ID {info.user_id}).")

    async def disconnect(self) -> None:
        """Revokes the authorization (as far as Twitch can be reached) and deletes the tokens."""
        async with self._lock:
            connection: Final = self._database.get_twitch_channel_connection()
            if connection is None:
                return
            if self._oauth is not None:
                await self._revoke_quietly(connection.access_token)
            self._database.delete_twitch_channel_connection()
            await self._close_client()
            logger.info("Disconnected the Twitch channel.")

    async def validate(self) -> None:
        """Checks that Twitch still accepts the authorization, and refreshes the token if needed. A revoked or
        expired authorization is marked, so the admin area asks for reconnecting."""
        if self._oauth is None:
            return
        async with self._lock:
            connection: Final = self._database.get_twitch_channel_connection()
            if connection is None or connection.error is not None:
                return
            try:
                info = await self._oauth.validate(connection.access_token)
                if info is None:
                    tokens = await self._oauth.refresh(connection.refresh_token)
                    if tokens is None:
                        self._mark_needs_reconnect(connection, _REVOKED_MESSAGE)
                        await self._close_client()
                        return
                    connection.access_token = tokens.access_token
                    connection.refresh_token = tokens.refresh_token
                    connection.last_refreshed_at = self._now()
                    await self._close_client()
                    info = await self._oauth.validate(tokens.access_token)
                    if info is None:
                        self._mark_needs_reconnect(connection, _REVOKED_MESSAGE)
                        return
            except Exception:
                # Twitch can't be reached: try again later, and keep the connection meanwhile.
                logger.exception("Checking the Twitch channel connection failed.")
                return
            if info.user_id != connection.twitch_user_id:
                self._mark_needs_reconnect(connection, "The authorization belongs to a different Twitch account.")
                return
            connection.scopes = " ".join(sorted(info.scopes))
            missing: Final = {scope.value for scope in REQUIRED_SCOPES} - info.scopes
            if missing:
                # E.g. after an update that needs another permission.
                self._mark_needs_reconnect(
                    connection, f"The bot now also needs these permissions: {', '.join(sorted(missing))}."
                )
                await self._close_client()
                return
            connection.last_validated_at = self._now()
            self._database.save_twitch_channel_connection(connection)

    def mark_needs_reconnect(self, reason: str) -> None:
        """For features that find out that Twitch refuses the authorization (e.g. a failed token refresh)."""
        connection: Final = self._database.get_twitch_channel_connection()
        if connection is not None and connection.error is None:
            self._mark_needs_reconnect(connection, reason)

    def has_scope(self, scope: AuthScope) -> bool:
        """Whether the channel is connected and the broadcaster granted `scope` (one of `OPTIONAL_SCOPES`, say)."""
        status: Final = self.status()
        return status.state == ChannelConnectionState.CONNECTED and scope.value in status.scopes

    def missing_optional_scopes(self) -> tuple[str, ...]:
        """The optional permissions a connected channel lacks: reconnecting grants them."""
        status: Final = self.status()
        if status.state != ChannelConnectionState.CONNECTED:
            return ()
        return tuple(scope.value for scope in OPTIONAL_SCOPES if scope.value not in status.scopes)

    async def get_twitch(self) -> Twitch:
        """A Twitch API client authorized by the broadcaster. Raises `ChannelNotConnectedError`."""
        async with self._lock:
            if self.status().state != ChannelConnectionState.CONNECTED:
                raise ChannelNotConnectedError
            if self._twitch is not None:
                return self._twitch
            connection: Final = self._database.get_twitch_channel_connection()
            if connection is None:
                raise ChannelNotConnectedError
            twitch: Final = await Twitch(self._client_id, self._client_secret, authenticate_app=False)

            async def on_refresh(access_token: str, refresh_token: str) -> None:
                stored = self._database.get_twitch_channel_connection()
                if stored is None:
                    return
                stored.access_token = access_token
                stored.refresh_token = refresh_token
                stored.last_refreshed_at = self._now()
                self._database.save_twitch_channel_connection(stored)

            twitch.user_auth_refresh_callback = on_refresh
            granted: Final = set(connection.scopes.split())
            await twitch.set_user_authentication(
                connection.access_token,
                [scope for scope in REQUESTED_SCOPES if scope.value in granted],
                connection.refresh_token,
                validate=False,
            )
            self._twitch = twitch
            return twitch

    async def run(self) -> None:
        """Checks the connection at startup and then every hour. Closes the API client when cancelled."""
        try:
            while True:
                await self.validate()
                await asyncio.sleep(VALIDATION_INTERVAL_SECONDS)
        finally:
            await self.close()

    async def close(self) -> None:
        async with self._lock:
            await self._close_client()

    def _require_oauth(self) -> TwitchOAuth:
        if self._oauth is None:
            raise AssertionError("Connecting the Twitch channel isn't set up (TWITCH_CHANNEL_CONNECTION_REDIRECT_URI).")
        return self._oauth

    def _mark_needs_reconnect(self, connection: TwitchChannelConnection, reason: str) -> None:
        connection.error = reason
        self._database.save_twitch_channel_connection(connection)
        logger.warning(f"The Twitch channel connection needs to be reconnected: {reason}")

    async def _revoke_quietly(self, access_token: str) -> None:
        try:
            await self._require_oauth().revoke(access_token)
        except Exception:
            logger.exception("Failed to revoke the Twitch channel token.")

    async def _close_client(self) -> None:
        if self._twitch is not None:
            await self._twitch.close()
            self._twitch = None
