"""Tests for asking Twitch who moderates the channel (`LiveHelix.is_moderator`, the source of
`users.is_twitch_moderator` and so of the Moderators role on the web, #505): with the channel connection for every
login, else with the user's own Twitch login."""

from collections.abc import AsyncIterator
from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Final
from typing import Optional
from unittest.mock import AsyncMock
from unittest.mock import MagicMock

import pytest
from sqlmodel import SQLModel

from chatbot2k.channel_connection import ChannelConnectionManager
from chatbot2k.database.engine import Database
from chatbot2k.database.tables import TwitchChannelConnection
from chatbot2k.types.user_info import UserInfo
from chatbot2k.user_attributes.facts import ScopeMissingError
from chatbot2k.user_attributes.sources import LiveHelix
from chatbot2k.utils import auth

_BROADCASTER_ID: Final = "42"
_MODERATOR: Final = UserInfo(id="7", login="a_mod", display_name="A_Mod")
_VIEWER: Final = UserInfo(id="8", login="a_viewer", display_name="A_Viewer")
_REDEMPTION_SCOPES: Final = "channel:manage:redemptions channel:read:redemptions"


class _FakeTwitch:
    """The broadcaster's client: Twitch's moderator list of the channel."""

    def __init__(self, moderator_ids: set[str]) -> None:
        self.moderator_ids = moderator_ids
        self.asked: list[list[str]] = []

    async def get_moderators(
        self, broadcaster_id: str, user_ids: Optional[list[str]] = None, first: Optional[int] = 20
    ) -> AsyncIterator[SimpleNamespace]:
        assert broadcaster_id == _BROADCASTER_ID
        self.asked.append(list(user_ids or []))
        for user_id in user_ids or []:
            if user_id in self.moderator_ids:
                yield SimpleNamespace(user_id=user_id)


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


@pytest.fixture
def twitch() -> _FakeTwitch:
    return _FakeTwitch({_MODERATOR.id})


def _app_state(database: Database, twitch: _FakeTwitch, *, scopes: Optional[str]) -> SimpleNamespace:
    """`scopes=None`: the channel isn't connected."""
    connection: Final = ChannelConnectionManager(
        database=database, oauth=MagicMock(), channel="streamer", client_id="id", client_secret="secret"
    )
    if scopes is not None:
        now: Final = datetime(2026, 12, 20, tzinfo=UTC)
        database.save_twitch_channel_connection(
            TwitchChannelConnection(
                twitch_user_id=_BROADCASTER_ID,
                twitch_login="streamer",
                access_token="access",
                refresh_token="refresh",
                scopes=scopes,
                connected_at=now,
                last_validated_at=now,
                last_refreshed_at=None,
                error=None,
            )
        )
    connection.get_twitch = AsyncMock(return_value=twitch)  # type: ignore[method-assign]
    return SimpleNamespace(
        database=database, channel_connection=connection, config=SimpleNamespace(twitch_channel="streamer")
    )


def _helix(app_state: SimpleNamespace) -> LiveHelix:
    return LiveHelix(app_state)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_the_channel_connection_answers_for_every_login(database: Database, twitch: _FakeTwitch) -> None:
    helix: Final = _helix(_app_state(database, twitch, scopes=f"{_REDEMPTION_SCOPES} moderation:read"))

    # No Twitch tokens of the users are needed (e.g. a Discord login linked to the Twitch account).
    assert await helix.is_moderator(_MODERATOR.id)
    assert not await helix.is_moderator(_VIEWER.id)
    assert twitch.asked == [[_MODERATOR.id], [_VIEWER.id]]


@pytest.mark.asyncio
async def test_a_failed_check_raises(database: Database, twitch: _FakeTwitch) -> None:
    """The caches of the user attributes make the answer unavailable then (and keep nothing)."""
    app_state: Final = _app_state(database, twitch, scopes=f"{_REDEMPTION_SCOPES} moderation:read")
    app_state.channel_connection.get_twitch = AsyncMock(side_effect=[RuntimeError("Twitch is down"), twitch])

    with pytest.raises(RuntimeError):
        await _helix(app_state).is_moderator(_MODERATOR.id)
    assert await _helix(app_state).is_moderator(_MODERATOR.id)


@pytest.mark.asyncio
async def test_without_the_permission_twitch_logins_ask_with_their_own_token(
    database: Database, twitch: _FakeTwitch, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Connected before the bot asked for `moderation:read`.
    app_state: Final = _app_state(database, twitch, scopes=_REDEMPTION_SCOPES)
    database.add_or_update_twitch_token_set(
        user_id=_MODERATOR.id, access_token="a", refresh_token="r", expires_at=2_000_000_000
    )
    own_client: Final = MagicMock(close=AsyncMock())
    monkeypatch.setattr(auth, "get_authenticated_twitch_client", AsyncMock(return_value=own_client))
    monkeypatch.setattr(auth, "get_broadcaster_id", AsyncMock(return_value=_BROADCASTER_ID))
    is_user_moderator: Final = AsyncMock(return_value=True)
    monkeypatch.setattr(auth, "is_user_moderator", is_user_moderator)

    assert await _helix(app_state).is_moderator(_MODERATOR.id)

    is_user_moderator.assert_awaited_once_with(own_client, _BROADCASTER_ID, _MODERATOR.id)
    own_client.close.assert_awaited_once()
    assert twitch.asked == []


@pytest.mark.asyncio
async def test_without_the_permission_a_linked_account_cant_be_told(database: Database, twitch: _FakeTwitch) -> None:
    """Not connected, and no Twitch tokens of the user (logged in with Discord): unknown, so not a moderator. The web
    still knows the broadcaster (`chatbot2k.roles.web`)."""
    with pytest.raises(ScopeMissingError):
        await _helix(_app_state(database, twitch, scopes=None)).is_moderator(_MODERATOR.id)
