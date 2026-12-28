"""Tests for the admin page "Text Moderation" (/admin/text-moderation) and the moderators' review page
(/moderation/reviews)."""

import asyncio
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from typing import Final

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel
from twitchAPI.type import AuthScope

from chatbot2k.channel_connection import ChannelConnectionState
from chatbot2k.database.engine import Database
from chatbot2k.database.tables import RewardRedemption
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_web_access
from chatbot2k.moderation.checks import TermAction
from chatbot2k.moderation.checks import TermMatch
from chatbot2k.moderation.reviews import ReviewBoard
from chatbot2k.moderation.reviews import ReviewDecision
from chatbot2k.moderation.text_moderation import add_term
from chatbot2k.redemptions import RedemptionStatus
from chatbot2k.routes import admin
from chatbot2k.routes import commands as commands_routes
from chatbot2k.routes import moderation
from chatbot2k.routes import viewer
from chatbot2k.routes.admin_text_moderation import get_twitch_moderation_api
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from test.fake_twitch_moderation import FakeTwitchModerationApi
from test.html_helpers import find_all_by_test_id
from test.html_helpers import find_by_test_id
from test.tts_fakes import RecordingPlayer
from test.web_access_fakes import moderator_access

_BROADCASTER: Final = UserInfo(id="1", login="streamer", display_name="Streamer")
_MODERATOR: Final = UserInfo(id="2", login="mod", display_name="Mod")
_HTMX: Final = {"HX-Request": "true"}


@dataclass
class _ConnectionStatus:
    state: ChannelConnectionState


class _ChannelConnection:
    def __init__(self) -> None:
        self.state = ChannelConnectionState.CONNECTED
        self.scopes: set[AuthScope] = set()

    def status(self) -> _ConnectionStatus:
        return _ConnectionStatus(self.state)

    def has_scope(self, scope: AuthScope) -> bool:
        return self.state == ChannelConnectionState.CONNECTED and scope in self.scopes


class _AppState:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.review_board = ReviewBoard()
        self.tts_player = RecordingPlayer().player
        self.channel_connection = _ChannelConnection()
        self.twitch_moderation = FakeTwitchModerationApi()


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


@pytest.fixture
def app_state(database: Database) -> _AppState:
    return _AppState(database)


@pytest.fixture
def client(app_state: _AppState) -> TestClient:
    app = FastAPI()
    app.include_router(admin.router)
    app.include_router(moderation.router)
    app.include_router(viewer.router)
    app.include_router(commands_routes.router)
    app.dependency_overrides[get_app_state] = lambda: app_state
    app.dependency_overrides[get_broadcaster_user] = lambda: _BROADCASTER
    app.dependency_overrides[get_web_access] = moderator_access(_MODERATOR)
    app.dependency_overrides[get_twitch_moderation_api] = lambda: app_state.twitch_moderation
    app.dependency_overrides[get_common_context] = lambda: CommonContext(
        bot_name="TestBot",
        author_name="Tester",
        copyright_year=2026,
        current_user=_BROADCASTER,
        profile_image_url=None,
        is_broadcaster=True,
        pending_clips_count=0,
        unread_notifications_count=0,
        total_notifications_count=0,
    )
    return TestClient(app, follow_redirects=False)


def _text_of(html: str, test_id_or_attribute: str) -> str:
    """The HTML from the element with the test ID (or attribute) to the end of its list item or paragraph."""
    marker: Final = test_id_or_attribute if "=" in test_id_or_attribute else f'data-testid="{test_id_or_attribute}"'
    assert html.count(marker) == 1, marker
    rest: Final = html.split(marker, 1)[1]
    return min((rest.split(end, 1)[0] for end in ("</li>", "</p>")), key=len)


def _terms(database: Database) -> dict[str, tuple[str, str]]:
    return {term.term: (term.match, term.action) for term in database.get_moderation_terms()}


def test_the_page_shows_the_lists_and_no_terms(client: TestClient) -> None:
    response: Final = client.get("/admin/text-moderation")

    assert response.status_code == 200
    assert "No terms yet" in response.text
    find_by_test_id(response.text, "moderation-import")
    assert 'value="en"' in response.text and 'value="ru"' in response.text


def test_adding_changing_and_removing_a_term(client: TestClient, database: Database) -> None:
    response = client.post(
        "/admin/text-moderation/terms/add", data={"term": "Spoiler", "match": "word", "action": "review"}, headers=_HTMX
    )
    assert response.status_code == 200, response.text
    assert [row["data-term"] for row in find_all_by_test_id(response.text, "moderation-term")] == ["Spoiler"]
    assert _terms(database) == {"Spoiler": (TermMatch.WORD, TermAction.REVIEW)}

    duplicate: Final = client.post("/admin/text-moderation/terms/add", data={"term": "spoiler"}, headers=_HTMX)
    assert duplicate.status_code == 422

    (term,) = database.get_moderation_terms()
    response = client.post(
        f"/admin/text-moderation/terms/{term.id}/update", data={"match": "anywhere", "action": "block"}, headers=_HTMX
    )
    assert response.status_code == 204
    assert _terms(database) == {"Spoiler": (TermMatch.ANYWHERE, TermAction.BLOCK)}

    response = client.post(f"/admin/text-moderation/terms/{term.id}/delete", headers=_HTMX)
    assert response.status_code == 200
    assert _terms(database) == {}
    assert "No terms yet" in response.text


def test_importing_and_searching(client: TestClient, database: Database) -> None:
    response = client.post("/admin/text-moderation/import", data={"languages": ["de"]}, headers=_HTMX)

    assert response.status_code == 200, response.text
    assert "hurensohn" in _terms(database)
    # The term list is replaced out of band.
    assert 'hx-swap-oob="outerHTML"' in response.text

    response = client.get("/admin/text-moderation/terms", params={"q": "hure"})
    terms: Final = [row["data-term"] for row in find_all_by_test_id(response.text, "moderation-term")]
    assert terms == ["hure", "hurensohn"]

    response = client.get("/admin/text-moderation/terms", params={"filter_action": "allow"})
    rows: Final = find_all_by_test_id(response.text, "moderation-term")
    assert rows and {row["data-action"] for row in rows} == {"allow"}

    nothing: Final = client.post("/admin/text-moderation/import", data={}, headers=_HTMX)
    assert nothing.status_code == 422


def test_the_page_shows_the_twitch_settings(client: TestClient, app_state: _AppState) -> None:
    # Connected before the bot asked for the optional permissions.
    html = client.get("/admin/text-moderation").text
    assert "Off" in _text_of(html, "moderation-automod")
    assert "Reconnect it on the Twitch Channel page" in _text_of(html, "moderation-twitch-reconnect")
    assert "Import from Twitch" not in html

    app_state.channel_connection.scopes = {AuthScope.MODERATION_READ, AuthScope.MODERATOR_READ_BLOCKED_TERMS}
    html = client.get("/admin/text-moderation").text
    assert "On" in _text_of(html, "moderation-automod")
    assert "0 imported from Twitch" in _text_of(html, "moderation-twitch-terms")
    assert "Import from Twitch" in html

    app_state.channel_connection.state = ChannelConnectionState.NOT_CONNECTED
    html = client.get("/admin/text-moderation").text
    assert "Connect it on the Twitch Channel page" in _text_of(html, "moderation-twitch-reconnect")


def test_importing_the_blocked_terms_from_twitch(client: TestClient, app_state: _AppState, database: Database) -> None:
    app_state.channel_connection.scopes = {AuthScope.MODERATOR_READ_BLOCKED_TERMS}
    add_term(database, "mine", match=TermMatch.WORD, action=TermAction.REVIEW)
    app_state.twitch_moderation.terms = ["darn", "*heck*", "in*side"]

    response = client.post("/admin/text-moderation/import-twitch", headers=_HTMX)

    assert response.status_code == 200, response.text
    assert "2 imported from Twitch" in _text_of(response.text, "moderation-twitch-terms")
    toast: Final = response.headers["HX-Trigger"]
    assert "Imported 3 blocked terms from Twitch" in toast
    assert "2 terms added" in toast and "1 skipped" in toast
    # The term list is replaced out of band; imported terms are marked.
    assert 'hx-swap-oob="outerHTML"' in response.text
    rows: Final = {row["data-term"] for row in find_all_by_test_id(response.text, "moderation-term")}
    assert rows == {"darn", "heck", "mine"}
    assert '<span class="pill pill-accent">Twitch</span>' in _text_of(response.text, 'data-term="darn"')
    assert "Twitch</span>" not in _text_of(response.text, 'data-term="mine"')
    assert _terms(database)["heck"] == (TermMatch.ANYWHERE, TermAction.BLOCK)

    app_state.twitch_moderation.terms = ["darn"]
    response = client.post("/admin/text-moderation/import-twitch", headers=_HTMX)
    assert "1 removed (gone on Twitch)" in response.headers["HX-Trigger"]
    assert set(_terms(database)) == {"darn", "mine"}


def test_importing_from_twitch_explains_what_went_wrong(client: TestClient, app_state: _AppState) -> None:
    app_state.twitch_moderation.error = "Twitch didn't send the blocked terms. Try again later."

    response: Final = client.post("/admin/text-moderation/import-twitch", headers=_HTMX)

    assert response.status_code == 502
    assert "Try again later" in response.headers["HX-Trigger"]


def test_trying_a_text(client: TestClient, database: Database) -> None:
    add_term(database, "fuck", match=TermMatch.WORD, action=TermAction.BLOCK)

    response: Final = client.post("/admin/text-moderation/try", data={"text": "f u c k this"}, headers=_HTMX)

    result: Final = find_by_test_id(response.text, "moderation-try-result")
    assert result["data-verdict"] == "blocked"
    assert "spelled out" in response.text


def _held(database: Database, redemption_id: str = "redemption-1") -> None:
    database.add_reward_redemption(
        RewardRedemption(
            id=redemption_id,
            twitch_reward_id="reward-1",
            reward_script_id="script-1",
            reward_title="Read my message",
            cost=500,
            user_id="7",
            user_login="viewer",
            user_display_name="Viewer",
            user_input="No spoiler please",
            redeemed_at=datetime.now(UTC),
            status=RedemptionStatus.HELD,
            review_text="No spoiler please",
            review_reason="“spoiler” (contains: “spoiler”)",
            review_deadline=datetime.now(UTC) + timedelta(minutes=9, seconds=30),
        )
    )


def test_moderators_see_the_held_redemptions(client: TestClient, database: Database) -> None:
    empty: Final = client.get("/moderation/tts")
    assert "Nothing to decide" in empty.text

    _held(database)
    response: Final = client.get("/moderation/tts")

    (review,) = find_all_by_test_id(response.text, "review")
    assert review["data-redemption"] == "redemption-1"
    assert "No spoiler please" in response.text
    assert "9 min left" in response.text
    # The bot isn't waiting (e.g. it's restarting): no buttons yet.
    assert "restarting" in response.text


@pytest.mark.asyncio
async def test_a_moderator_decides(client: TestClient, app_state: _AppState) -> None:
    _held(app_state.database)
    waiting: Final = asyncio.create_task(app_state.review_board.wait("redemption-1", timeout_seconds=5))
    await asyncio.sleep(0)

    page: Final = client.get("/moderation/tts/queue")
    assert "Refuse and refund" in page.text
    response: Final = client.post("/moderation/reviews/redemption-1/allow", headers=_HTMX)

    assert response.status_code == 200
    assert await waiting == ReviewDecision.ALLOWED
    late: Final = client.post("/moderation/reviews/redemption-1/refuse", headers=_HTMX)
    assert "isn't waiting anymore" in late.headers["HX-Trigger"]


def test_the_former_review_page_leads_to_the_tts_queue(client: TestClient) -> None:
    response: Final = client.get("/moderation/reviews")

    assert response.status_code == 303
    assert response.headers["location"] == "/moderation/tts"
