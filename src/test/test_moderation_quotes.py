"""Tests for the Quotes page (#282): in the moderator area (/moderation/quotes) and the broadcaster's workspace
(/admin/quotes): the quotes waiting for approval, approving, rejecting, correcting, deleting and searching."""

import html
from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Final
from typing import Optional
from typing import override

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.database.tables import Quote
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_web_access
from chatbot2k.moderation.reviews import ReviewBoard
from chatbot2k.roles.permissions import Permission
from chatbot2k.routes import admin
from chatbot2k.routes import admin_reward_scripts
from chatbot2k.routes import commands as commands_routes
from chatbot2k.routes import moderation
from chatbot2k.routes import viewer
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from test.fake_twitch_rewards import FakeTwitchRewardsApi
from test.web_access_fakes import moderator_access

_MODERATOR: Final = UserInfo(id="2", login="a_mod", display_name="A_Mod")


class _AppState:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.review_board = ReviewBoard()


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


@pytest.fixture
def client(database: Database) -> TestClient:
    app = FastAPI()
    app.include_router(moderation.router)
    app.include_router(admin.router)
    app.include_router(viewer.router)
    app.include_router(commands_routes.router)
    app.dependency_overrides[get_app_state] = lambda: _AppState(database)
    app.dependency_overrides[get_web_access] = moderator_access(_MODERATOR)
    app.dependency_overrides[get_broadcaster_user] = lambda: _MODERATOR
    app.dependency_overrides[admin_reward_scripts.get_rewards_api] = FakeTwitchRewardsApi
    app.dependency_overrides[get_common_context] = lambda: CommonContext(
        bot_name="TestBot",
        author_name="Tester",
        copyright_year=2026,
        current_user=_MODERATOR,
        profile_image_url=None,
        is_broadcaster=True,
        pending_clips_count=0,
        unread_notifications_count=0,
        total_notifications_count=0,
        permissions=frozenset(Permission),
        pending_quotes_count=database.get_number_of_pending_quotes(),
    )
    return TestClient(app, follow_redirects=False)


def _add(
    database: Database,
    text: str,
    *,
    status: str = "pending",
    quoted: str = "FunnyPerson",
    edited_text: Optional[str] = None,
    stream_offset_seconds: Optional[int] = None,
) -> int:
    quote: Final = database.add_quote(
        Quote(
            status=status,
            chat_platform="twitch",
            quoted_platform="twitch",
            quoted_user_id="9",
            quoted_login=quoted.lower(),
            quoted_display_name=quoted,
            creator_platform="twitch",
            creator_user_id="7",
            creator_login="viewer",
            creator_display_name="Viewer",
            original_text=text,
            edited_text=edited_text,
            created_at=datetime(2026, 12, 20, 20, 0, tzinfo=UTC),
            stream_offset_seconds=stream_offset_seconds,
            stream_title="Coding" if stream_offset_seconds is not None else None,
            stream_game="Software" if stream_offset_seconds is not None else None,
        )
    )
    assert quote.id is not None
    return quote.id


_VOID_ELEMENTS: Final = frozenset({"input", "br", "img", "meta", "link", "hr", "source", "use", "path"})


class _TextsByTestId(HTMLParser):
    """The text inside every element with the `data-testid` (whitespace collapsed)."""

    def __init__(self, test_id: str) -> None:
        super().__init__()
        self._test_id: Final = test_id
        self._open: list[list[str]] = []  # The texts of the matching elements that are open.
        self._depths: list[int] = []  # How deep inside each of them the parser is.
        self.texts: list[str] = []

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        if tag in _VOID_ELEMENTS:
            return
        self._depths = [depth + 1 for depth in self._depths]
        if dict(attrs).get("data-testid") == self._test_id:
            self._open.append([])
            self._depths.append(1)

    @override
    def handle_endtag(self, tag: str) -> None:
        if tag in _VOID_ELEMENTS:
            return
        self._depths = [depth - 1 for depth in self._depths]
        while self._depths and self._depths[-1] == 0:
            self._depths.pop()
            self.texts.append(" ".join("".join(self._open.pop()).split()))

    @override
    def handle_data(self, data: str) -> None:
        for parts in self._open:
            parts.append(data)


def _texts(page: str, test_id: str) -> list[str]:
    parser: Final = _TextsByTestId(test_id)
    parser.feed(page)
    return parser.texts


def test_the_page_lists_pending_and_all_quotes_escaped(client: TestClient, database: Database) -> None:
    _add(database, "<b>bold</b> claim", stream_offset_seconds=3723)
    _add(database, "an approved one", status="approved", edited_text="an approved one, fixed")

    for path in ("/moderation/quotes", "/admin/quotes"):
        response = client.get(path)
        assert response.status_code == 200
        assert "&lt;b&gt;bold&lt;/b&gt; claim" in response.text
        assert "<b>bold</b>" not in response.text
        [pending] = _texts(response.text, "pending-quote")
        assert "#1 “<b>bold</b> claim”" in pending
        assert "1:02:03 into “Coding” (Software)" in pending
        assert "Added by Viewer in the Twitch chat" in pending
        all_quotes = _texts(response.text, "quote")
        assert len(all_quotes) == 2
        assert "#2 “an approved one, fixed”" in all_quotes[0]
        assert "As written: “an approved one”" in all_quotes[0]


def test_approving_and_rejecting_on_the_web(client: TestClient, database: Database) -> None:
    first: Final = _add(database, "one")
    second: Final = _add(database, "two")

    approved: Final = client.post(
        f"/moderation/quotes/{first}/approve", headers={"referer": "http://test/admin/quotes"}
    )
    rejected: Final = client.post(f"/moderation/quotes/{second}/reject")

    assert approved.status_code == 303
    assert approved.headers["location"] == f"/admin/quotes?message=approved&quote={first}"
    assert rejected.headers["location"] == f"/moderation/quotes?message=rejected&quote={second}"
    quote_one: Final = database.get_quote(id_=first)
    quote_two: Final = database.get_quote(id_=second)
    assert quote_one is not None and (quote_one.status, quote_one.decided_by) == ("approved", "A_Mod")
    assert quote_two is not None and quote_two.status == "rejected"
    descriptions: Final = [activity.description for activity in database.get_recent_moderator_activities(limit=5)]
    assert descriptions == [f"rejected the quote #{second}", f"approved the quote #{first}"]
    page: Final = client.get(approved.headers["location"]).text
    assert f"Quote #{first} was approved." in html.unescape(page)


def test_correcting_keeps_the_original(client: TestClient, database: Database) -> None:
    quote_id: Final = _add(database, "teh quote", status="approved")

    client.post(f"/moderation/quotes/{quote_id}/edit", data={"text": " the quote "})

    quote = database.get_quote(id_=quote_id)
    assert quote is not None and (quote.original_text, quote.edited_text) == ("teh quote", "the quote")
    # An empty text shows the original again.
    client.post(f"/moderation/quotes/{quote_id}/edit", data={"text": ""})
    quote = database.get_quote(id_=quote_id)
    assert quote is not None and quote.edited_text is None
    assert (
        "too_long" in client.post(f"/moderation/quotes/{quote_id}/edit", data={"text": "x" * 501}).headers["location"]
    )


def test_deleting_for_good(client: TestClient, database: Database) -> None:
    quote_id: Final = _add(database, "gone soon", status="approved")

    deleted: Final = client.post(f"/moderation/quotes/{quote_id}/delete")
    again: Final = client.post(f"/moderation/quotes/{quote_id}/delete")

    assert "message=deleted" in deleted.headers["location"]
    assert "message=already_gone" in again.headers["location"]
    assert database.get_quote(id_=quote_id) is None
    assert [activity.description for activity in database.get_recent_moderator_activities(limit=5)] == [
        f"deleted the quote #{quote_id}"
    ]


def test_showing_a_quote_hidden_because_of_a_ban_again(client: TestClient, database: Database) -> None:
    quote_id: Final = _add(database, "banned words", status="approved")
    database.set_quotes_of_user_hidden(platform="twitch", user_id="9", hidden=True)

    page: Final = client.get("/moderation/quotes").text
    assert "Hidden: banned" in page and f'aria-label="Show quote #{quote_id} again"' in page

    shown: Final = client.post(f"/moderation/quotes/{quote_id}/show")
    assert shown.status_code == 303 and "message=shown_again" in shown.headers["location"]
    quote: Final = database.get_quote(id_=quote_id)
    assert quote is not None and not quote.is_hidden_while_banned
    assert "Show quote #" not in client.get("/moderation/quotes").text
    assert "already_gone" in client.post("/moderation/quotes/999/show").headers["location"]


def test_searching_and_filtering(client: TestClient, database: Database) -> None:
    _add(database, "about cats", status="approved")
    _add(database, "about dogs", status="approved", quoted="DogPerson")
    _add(database, "100% sure", status="rejected")

    def found(query: str) -> list[str]:
        return _texts(client.get(f"/moderation/quotes?{query}").text, "quote")

    assert [text.split("”")[0] for text in found("q=CATS")] == ["Approved #1 “about cats"]
    assert len(found("q=dogperson")) == 1
    assert len(found("q=%233")) == 1  # "#3"
    assert len(found("q=%25")) == 1  # A literal "%".
    assert len(found("status=rejected")) == 1
    assert len(found("status=approved&q=about")) == 2
    assert "No quote matches the search." in client.get("/moderation/quotes?q=nothing").text


def test_the_back_link_keeps_the_search(client: TestClient, database: Database) -> None:
    quote_id: Final = _add(database, "one")

    response: Final = client.post(
        f"/moderation/quotes/{quote_id}/approve",
        headers={"referer": "http://test/moderation/quotes?q=one&status=pending&message=x"},
    )

    assert response.headers["location"] == f"/moderation/quotes?q=one&status=pending&message=approved&quote={quote_id}"


def test_the_navigation_shows_how_many_quotes_wait(client: TestClient, database: Database) -> None:
    _add(database, "one")
    _add(database, "two")

    for path in ("/moderation/quotes", "/admin/quotes"):
        badges = _texts(client.get(path).text, "pending-quotes-badge")
        assert badges and all(badge.startswith("2") for badge in badges)


def test_the_quote_settings(client: TestClient, database: Database) -> None:
    page: Final = client.get("/admin/general-settings").text
    assert 'name="quote_submitters"' in page and 'name="quote_cooldown_seconds"' in page

    form: Final = {
        "bot_name": "Bot",
        "author_name": "Me",
        "timezone": "Europe/Berlin",
        "locale": "de_DE.UTF-8",
        "max_pending_soundboard_clips": "10",
        "max_pending_soundboard_clips_per_user": "2",
        "script_execution_timeout": "30",
        "script_max_steps": "100000",
        "dictionary_twitch_cooldown_seconds": "60",
        "dictionary_discord_cooldown_messages": "20",
        "quote_submitters": "nobody",
        "quote_cooldown_seconds": "10",
    }
    assert client.post("/admin/general-settings", data=form).status_code == 422
    assert client.post("/admin/general-settings", data={**form, "quote_submitters": "subscribers"}).status_code == 303

    from chatbot2k.quotes import QuoteSubmitters
    from chatbot2k.quotes import quote_cooldown_seconds
    from chatbot2k.quotes import quote_submitters

    assert quote_submitters(database) == QuoteSubmitters.SUBSCRIBERS
    assert quote_cooldown_seconds(database) == 10
