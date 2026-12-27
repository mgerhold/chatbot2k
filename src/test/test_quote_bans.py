"""Tests for deleted messages and bans for quotes (#282): a deleted Twitch message deletes its quote, a ban hides the
viewer's quotes (a timeout doesn't), the regular sync with Twitch's ban list shows them again after an unban, and
moderators can show a hidden quote again."""

from collections.abc import AsyncIterator
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import Final
from typing import Optional
from typing import cast

import pytest
from sqlmodel import SQLModel
from twitchAPI.type import AuthScope

from chatbot2k.channel_connection import ChannelConnectionManager
from chatbot2k.channel_connection import ChannelConnectionState
from chatbot2k.channel_connection import ChannelConnectionStatus
from chatbot2k.database.engine import Database
from chatbot2k.database.tables import Quote
from chatbot2k.moderator_activity import Moderator
from chatbot2k.quote_bans import on_chat_cleared
from chatbot2k.quote_bans import on_message_deleted
from chatbot2k.quote_bans import show_quote_again
from chatbot2k.quote_bans import sync_bans


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


def _add(
    database: Database, *, user_id: str, message_id: str, platform: str = "twitch", status: str = "approved"
) -> int:
    quote: Final = database.add_quote(
        Quote(
            status=status,
            chat_platform=platform,
            quoted_platform=platform,
            quoted_user_id=user_id,
            quoted_login=f"login-{user_id}",
            quoted_display_name=f"Name {user_id}",
            original_text=f"words of {user_id}",
            message_id=message_id,
            created_at=datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
        )
    )
    assert quote.id is not None
    return quote.id


def _hidden(database: Database, quote_id: int) -> bool:
    quote: Final = database.get_quote(id_=quote_id)
    assert quote is not None
    return quote.is_hidden_while_banned


def test_a_deleted_message_deletes_its_quote(database: Database) -> None:
    first: Final = _add(database, user_id="7", message_id="m1")
    other: Final = _add(database, user_id="7", message_id="m2")

    assert on_message_deleted(database, "m1") == [first]

    assert database.get_quote(id_=first) is None
    assert database.get_quote(id_=other) is not None
    assert on_message_deleted(database, "m1") == []
    assert on_message_deleted(database, "") == []
    # The ID isn't used again.
    assert _add(database, user_id="7", message_id="m3") == other + 1


def test_a_ban_hides_the_quotes_of_the_viewer(database: Database) -> None:
    banned: Final = _add(database, user_id="7", message_id="m1")
    pending: Final = _add(database, user_id="7", message_id="m2", status="pending")
    someone_else: Final = _add(database, user_id="8", message_id="m3")
    on_discord: Final = _add(database, user_id="7", message_id="m4", platform="discord")

    assert sorted(on_chat_cleared(database, "7", None)) == [banned, pending]

    assert _hidden(database, banned) and _hidden(database, pending)
    assert not _hidden(database, someone_else) and not _hidden(database, on_discord)
    assert banned not in database.get_shown_quote_ids()
    assert someone_else in database.get_shown_quote_ids()


def test_timeouts_and_clearing_the_chat_hide_nothing(database: Database) -> None:
    quote_id: Final = _add(database, user_id="7", message_id="m1")

    assert on_chat_cleared(database, "7", 600) == []
    assert on_chat_cleared(database, None, None) == []

    assert not _hidden(database, quote_id)


def test_moderators_can_show_a_hidden_quote_again(database: Database) -> None:
    quote_id: Final = _add(database, user_id="7", message_id="m1")
    on_chat_cleared(database, "7", None)

    assert show_quote_again(database, quote_id, moderator=Moderator.in_chat("A_Mod"))

    assert not _hidden(database, quote_id)
    activities: Final = database.get_recent_moderator_activities(limit=5)
    assert [activity.description for activity in activities] == [
        f"showed the quote #{quote_id} again (hidden because of a ban)"
    ]
    assert not show_quote_again(database, 999, moderator=Moderator.in_chat("A_Mod"))


@dataclass
class _BannedUser:
    user_id: str
    expires_at: Optional[datetime]


class _FakeTwitch:
    def __init__(self, banned: list[_BannedUser]) -> None:
        self.banned: Final = banned
        self.calls = 0

    async def get_banned_users(self, broadcaster_id: str, first: int = 20) -> AsyncIterator[_BannedUser]:
        assert broadcaster_id == "1"
        self.calls += 1
        for user in self.banned:
            yield user


class _FakeConnection:
    def __init__(self, twitch: _FakeTwitch, *, scopes: tuple[str, ...] = (AuthScope.MODERATION_READ.value,)) -> None:
        self._twitch: Final = twitch
        self._scopes: Final = scopes

    def status(self) -> ChannelConnectionStatus:
        return ChannelConnectionStatus(state=ChannelConnectionState.CONNECTED, user_id="1", scopes=self._scopes)

    def has_scope(self, scope: AuthScope) -> bool:
        return scope.value in self._scopes

    async def get_twitch(self) -> _FakeTwitch:
        return self._twitch


def _connection(fake: _FakeConnection) -> ChannelConnectionManager:
    return cast(ChannelConnectionManager, fake)


@pytest.mark.asyncio
async def test_the_sync_shows_quotes_of_unbanned_viewers_again_and_hides_new_bans(database: Database) -> None:
    unbanned: Final = _add(database, user_id="7", message_id="m1")
    still_banned: Final = _add(database, user_id="8", message_id="m2")
    banned_while_offline: Final = _add(database, user_id="9", message_id="m3")
    timed_out: Final = _add(database, user_id="10", message_id="m4")
    on_chat_cleared(database, "7", None)
    on_chat_cleared(database, "8", None)
    twitch: Final = _FakeTwitch(
        [
            _BannedUser("8", None),
            _BannedUser("9", None),
            _BannedUser("10", datetime(2026, 12, 27, 13, 0, tzinfo=UTC)),
        ]
    )

    await sync_bans(database, _connection(_FakeConnection(twitch)))

    assert not _hidden(database, unbanned)
    assert _hidden(database, still_banned)
    assert _hidden(database, banned_while_offline)
    assert not _hidden(database, timed_out)


@pytest.mark.asyncio
async def test_the_sync_needs_moderation_read(database: Database) -> None:
    quote_id: Final = _add(database, user_id="7", message_id="m1")
    on_chat_cleared(database, "7", None)
    twitch: Final = _FakeTwitch([])

    await sync_bans(database, _connection(_FakeConnection(twitch, scopes=())))

    assert _hidden(database, quote_id)
    assert twitch.calls == 0


@pytest.mark.asyncio
async def test_the_sync_doesnt_ask_twitch_without_twitch_quotes(database: Database) -> None:
    _add(database, user_id="900", message_id="m1", platform="discord")
    twitch: Final = _FakeTwitch([])

    await sync_bans(database, _connection(_FakeConnection(twitch)))

    assert twitch.calls == 0
