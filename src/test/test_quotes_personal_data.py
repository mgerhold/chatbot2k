"""Tests for quotes on the privacy page (#282): a user's quotes and the quotes they created are listed and exported;
deleting their data deletes their quotes and removes them from the quotes they created."""

import json
from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import Final
from typing import Optional

import pytest
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.database.tables import Quote
from chatbot2k.personal_data import collect_personal_data
from chatbot2k.personal_data import delete_personal_data
from chatbot2k.personal_data import delete_quote_of_user
from chatbot2k.personal_data import export_personal_data
from chatbot2k.types.user_info import DiscordUserInfo
from chatbot2k.types.user_info import LoginPlatform
from chatbot2k.types.user_info import UserInfo
from chatbot2k.types.user_info import Viewer

_TWITCH: Final = UserInfo(id="7", login="viewer", display_name="Viewer")
_DISCORD: Final = DiscordUserInfo(id="900", username="viewer_dc", display_name="Viewer on Discord")
_LINKED: Final = Viewer(logged_in_with=LoginPlatform.TWITCH, twitch=_TWITCH, discord=_DISCORD)
_DISCORD_ONLY: Final = Viewer(logged_in_with=LoginPlatform.DISCORD, twitch=None, discord=_DISCORD)


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


def _add(
    database: Database,
    *,
    text: str,
    quoted: tuple[str, str],
    creator: Optional[tuple[str, str]] = None,
) -> int:
    quote: Final = database.add_quote(
        Quote(
            status="approved",
            chat_platform=quoted[0],
            quoted_platform=quoted[0],
            quoted_user_id=quoted[1],
            quoted_login=f"login-{quoted[1]}",
            quoted_display_name=f"Name {quoted[1]}",
            creator_platform=None if creator is None else creator[0],
            creator_user_id=None if creator is None else creator[1],
            creator_login=None if creator is None else f"login-{creator[1]}",
            creator_display_name=None if creator is None else f"Name {creator[1]}",
            original_text=text,
            message_id=f"msg-{text}",
            created_at=datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
        )
    )
    assert quote.id is not None
    return quote.id


def _setup(database: Database) -> None:
    _add(database, text="twitch words", quoted=("twitch", "7"), creator=("twitch", "8"))
    _add(database, text="discord words", quoted=("discord", "900"), creator=("discord", "901"))
    _add(database, text="someone else", quoted=("twitch", "8"), creator=("twitch", "7"))
    _add(database, text="also someone else", quoted=("discord", "901"), creator=("discord", "900"))
    # The same user ID on the other platform is someone else.
    _add(database, text="not them", quoted=("discord", "7"), creator=("discord", "8"))


def test_quotes_of_both_accounts_are_collected(database: Database) -> None:
    _setup(database)

    data: Final = collect_personal_data(database, _LINKED)

    assert [(quote.id, quote.platform, quote.text) for quote in data.quotes] == [
        (1, "twitch", "twitch words"),
        (2, "discord", "discord words"),
    ]
    assert [(quote.id, quote.platform) for quote in data.created_quotes] == [(3, "twitch"), (4, "discord")]


def test_a_discord_only_viewer_sees_their_quotes(database: Database) -> None:
    _setup(database)

    data: Final = collect_personal_data(database, _DISCORD_ONLY)

    assert [quote.id for quote in data.quotes] == [2]
    assert [quote.id for quote in data.created_quotes] == [4]


def test_the_export_has_the_quotes_but_not_the_texts_of_created_quotes(database: Database) -> None:
    _setup(database)

    exported: Final = json.loads(export_personal_data(database, _LINKED))

    assert [quote["text"] for quote in exported["data"]["quotes"]] == ["twitch words", "discord words"]
    assert all("text" not in quote for quote in exported["data"]["created_quotes"])


def test_deleting_everything_deletes_the_quotes_and_removes_the_creator(database: Database) -> None:
    _setup(database)

    delete_personal_data(database, _LINKED)

    assert database.get_quote(id_=1) is None
    assert database.get_quote(id_=2) is None
    for created in (3, 4):
        quote = database.get_quote(id_=created)
        assert quote is not None
        assert (quote.creator_platform, quote.creator_user_id, quote.creator_login, quote.creator_display_name) == (
            None,
            None,
            None,
            None,
        )
    others: Final = database.get_quote(id_=5)
    assert others is not None and others.creator_user_id == "8"
    data: Final = collect_personal_data(database, _LINKED)
    assert (data.quotes, data.created_quotes) == ([], [])


def test_deleting_everything_as_a_discord_only_viewer_deletes_their_quotes(database: Database) -> None:
    _setup(database)

    delete_personal_data(database, _DISCORD_ONLY)

    assert database.get_quote(id_=2) is None
    assert database.get_quote(id_=1) is not None


def test_a_viewer_deletes_one_of_their_quotes_but_no_one_elses(database: Database) -> None:
    _setup(database)

    assert not delete_quote_of_user(database, _LINKED, 3)
    assert delete_quote_of_user(database, _LINKED, 2)
    assert not delete_quote_of_user(database, _LINKED, 2)

    assert database.get_quote(id_=2) is None
    assert database.get_quote(id_=3) is not None
