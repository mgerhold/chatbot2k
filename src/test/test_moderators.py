"""Tests for the moderator check (`chatbot2k.moderators`, #320): who counts as a moderator of the channel, also when
logged in with a Discord account linked to Twitch, and how long the answer is kept."""

from collections.abc import AsyncIterator
from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from http import HTTPStatus
from pathlib import Path
from types import SimpleNamespace
from typing import Final
from typing import Optional
from unittest.mock import AsyncMock
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from sqlmodel import SQLModel

from chatbot2k import moderators
from chatbot2k.channel_connection import ChannelConnectionManager
from chatbot2k.database.engine import Database
from chatbot2k.database.tables import TwitchChannelConnection
from chatbot2k.dependencies import get_moderator_user
from chatbot2k.moderators import forget_moderator_checks
from chatbot2k.moderators import is_channel_moderator
from chatbot2k.types.user_info import UserInfo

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


@pytest.fixture(autouse=True)
def fresh_cache() -> Iterator[None]:
    forget_moderator_checks()
    yield
    forget_moderator_checks()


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


@pytest.mark.asyncio
async def test_the_channel_connection_answers_for_every_login(database: Database, twitch: _FakeTwitch) -> None:
    app_state: Final = _app_state(database, twitch, scopes=f"{_REDEMPTION_SCOPES} moderation:read")

    # No Twitch tokens of the users are needed (e.g. a Discord login linked to the Twitch account).
    assert await is_channel_moderator(app_state, _MODERATOR.id)  # type: ignore[arg-type]
    assert not await is_channel_moderator(app_state, _VIEWER.id)  # type: ignore[arg-type]
    # The broadcaster is a moderator of their own channel, without asking.
    assert await is_channel_moderator(app_state, _BROADCASTER_ID)  # type: ignore[arg-type]
    assert twitch.asked == [[_MODERATOR.id], [_VIEWER.id]]


@pytest.mark.asyncio
async def test_the_answer_is_kept_for_a_minute(database: Database, twitch: _FakeTwitch) -> None:
    app_state: Final = _app_state(database, twitch, scopes=f"{_REDEMPTION_SCOPES} moderation:read")

    for _ in range(3):
        assert await is_channel_moderator(app_state, _MODERATOR.id)  # type: ignore[arg-type]
    twitch.moderator_ids.clear()  # Lost the role: still a moderator until the answer expires.
    assert await is_channel_moderator(app_state, _MODERATOR.id)  # type: ignore[arg-type]

    assert twitch.asked == [[_MODERATOR.id]]
    assert moderators.MODERATOR_CHECK_CACHE_SECONDS == 60
    forget_moderator_checks()
    assert not await is_channel_moderator(app_state, _MODERATOR.id)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_a_failed_check_is_not_kept(database: Database, twitch: _FakeTwitch) -> None:
    app_state: Final = _app_state(database, twitch, scopes=f"{_REDEMPTION_SCOPES} moderation:read")
    app_state.channel_connection.get_twitch = AsyncMock(side_effect=[RuntimeError("Twitch is down"), twitch])

    assert not await is_channel_moderator(app_state, _MODERATOR.id)  # type: ignore[arg-type]
    assert await is_channel_moderator(app_state, _MODERATOR.id)  # type: ignore[arg-type]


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
    monkeypatch.setattr(moderators, "get_authenticated_twitch_client", AsyncMock(return_value=own_client))
    monkeypatch.setattr(moderators, "get_broadcaster_id", AsyncMock(return_value=_BROADCASTER_ID))
    is_user_moderator: Final = AsyncMock(return_value=True)
    monkeypatch.setattr(moderators, "is_user_moderator", is_user_moderator)

    assert await is_channel_moderator(app_state, _MODERATOR.id)  # type: ignore[arg-type]

    is_user_moderator.assert_awaited_once_with(own_client, _BROADCASTER_ID, _MODERATOR.id)
    own_client.close.assert_awaited_once()
    assert twitch.asked == []


@pytest.mark.asyncio
async def test_without_the_permission_a_linked_account_is_only_the_broadcaster(
    database: Database, twitch: _FakeTwitch, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Not connected at all, and no Twitch tokens of the users (logged in with Discord).
    app_state: Final = _app_state(database, twitch, scopes=None)
    monkeypatch.setattr(
        moderators, "get_twitch_user_by_login", AsyncMock(return_value=SimpleNamespace(id=_BROADCASTER_ID))
    )

    assert not await is_channel_moderator(app_state, _MODERATOR.id)  # type: ignore[arg-type]
    assert await is_channel_moderator(app_state, _BROADCASTER_ID)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_the_dependency_lets_moderators_in(database: Database, twitch: _FakeTwitch) -> None:
    app_state: Final = _app_state(database, twitch, scopes=f"{_REDEMPTION_SCOPES} moderation:read")

    assert await get_moderator_user(_MODERATOR, app_state=app_state) == _MODERATOR  # type: ignore[arg-type]
    with pytest.raises(HTTPException) as refused:
        await get_moderator_user(_VIEWER, app_state=app_state)  # type: ignore[arg-type]
    assert refused.value.status_code == HTTPStatus.FORBIDDEN
