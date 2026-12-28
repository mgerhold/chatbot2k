"""Tests for the admin page "Twitch Channel" (/admin/twitch-channel) and its OAuth flow."""

import asyncio
import re
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Final
from urllib.parse import parse_qs
from urllib.parse import urlparse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k.channel_connection import REQUESTED_SCOPES
from chatbot2k.channel_connection import ChannelConnectionManager
from chatbot2k.channel_connection import TokenInfo
from chatbot2k.config import Environment
from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_moderator_user
from chatbot2k.routes import admin
from chatbot2k.routes import commands
from chatbot2k.routes import moderation
from chatbot2k.routes import viewer
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from test.html_helpers import find_by_test_id
from test.test_channel_connection import FakeTwitchOAuth

_BROADCASTER: Final = UserInfo(id="42", login="streamer", display_name="Streamer")
_PAGE: Final = "/admin/twitch-channel"


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


@pytest.fixture
def oauth() -> FakeTwitchOAuth:
    return FakeTwitchOAuth()


def _client(database: Database, oauth: FakeTwitchOAuth | None) -> TestClient:
    app = FastAPI()
    app.include_router(commands.router)
    app.include_router(admin.router)
    app.include_router(moderation.router)
    app.include_router(viewer.router)
    app_state: Final = SimpleNamespace(
        database=database,
        config=SimpleNamespace(environment=Environment.DEVELOPMENT),
        channel_connection=ChannelConnectionManager(
            database=database, oauth=oauth, channel="streamer", client_id="id", client_secret="secret"
        ),
        monitored_channels_changed=asyncio.Event(),
    )
    app.dependency_overrides[get_app_state] = lambda: app_state
    app.dependency_overrides[get_broadcaster_user] = lambda: _BROADCASTER
    app.dependency_overrides[get_moderator_user] = app.dependency_overrides[get_broadcaster_user]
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


@pytest.fixture
def client(database: Database, oauth: FakeTwitchOAuth) -> TestClient:
    return _client(database, oauth)


def app_state_of(client: TestClient) -> SimpleNamespace:
    return client.app.dependency_overrides[get_app_state]()  # type: ignore[attr-defined, no-any-return]


def _visible_text(html: str) -> str:
    return " ".join(re.sub(r"<[^>]*>", " ", html).split())


def _state(client: TestClient) -> str:
    state: Final = find_by_test_id(client.get(_PAGE).text, "twitch-channel-status")["data-state"]
    assert state is not None
    return state


def _start_connecting(client: TestClient) -> str:
    """Opens /connect like the "Connect" button and returns the state that Twitch would send back."""
    response: Final = client.get(f"{_PAGE}/connect")
    assert response.status_code == 302
    return parse_qs(urlparse(response.headers["location"]).query)["state"][0]


def _callback(client: TestClient, **params: str) -> str:
    """Comes back from Twitch and returns the `result` the page shows."""
    response: Final = client.get(f"{_PAGE}/callback", params=params)
    assert response.status_code == 303
    location: Final = urlparse(response.headers["location"])
    assert location.path == _PAGE
    return parse_qs(location.query)["result"][0]


def test_page_explains_the_setup_without_a_redirect_uri(database: Database) -> None:
    client: Final = _client(database, oauth=None)
    html: Final = client.get(_PAGE).text

    assert find_by_test_id(html, "twitch-channel-status")["data-state"] == "not_set_up"
    assert "TWITCH_CHANNEL_CONNECTION_REDIRECT_URI" in html
    assert "https://&lt;your domain&gt;/admin/twitch-channel/callback" in html
    assert client.get(f"{_PAGE}/connect").status_code == 404


def test_page_offers_to_connect(client: TestClient) -> None:
    html: Final = client.get(_PAGE).text

    assert find_by_test_id(html, "twitch-channel-status")["data-state"] == "not_connected"
    assert f'href="{_PAGE}/connect"' in html
    # The page is in the admin navigation and marked as the current one.
    assert html.count(f'href="{_PAGE}" aria-current="page"') == 2


def test_connect(client: TestClient, database: Database) -> None:
    state: Final = _start_connecting(client)

    assert _callback(client, code="good-code", state=state) == "connected"

    html: Final = client.get(f"{_PAGE}?result=connected").text
    assert find_by_test_id(html, "twitch-channel-status")["data-state"] == "connected"
    assert "Channel connected" in html
    details: Final = _visible_text(html.split('data-testid="twitch-channel-details"', 1)[1].split("</dl>", 1)[0])
    assert "Account streamer" in details
    assert "Permissions channel:manage:redemptions, channel:read:redemptions" in details
    assert "Last token refresh Never" in details
    assert database.get_twitch_channel_connection() is not None
    # The EventSub subscriptions are set up again, now with the channel point redemptions.
    assert app_state_of(client).monitored_channels_changed.is_set()


def test_an_older_connection_is_asked_to_reconnect_for_the_moderator_check(
    client: TestClient, oauth: FakeTwitchOAuth
) -> None:
    # Connected without `moderation:read` (asked for since #320): everything works, the page suggests reconnecting.
    assert _callback(client, code="good-code", state=_start_connecting(client)) == "connected"
    html: Final = client.get(_PAGE).text
    assert find_by_test_id(html, "twitch-channel-status")["data-state"] == "connected"
    hint: Final = html.split('data-testid="missing-optional-scopes"', 1)[1]
    assert "moderation:read, to check who moderates your channel" in hint
    assert "moderator:read:blocked_terms, to import your channel&#39;s blocked terms" in hint
    # The Twitch events (#338), and raids for scripts later (#362).
    assert "moderator:read:followers, to learn about new followers" in hint
    assert "channel:read:subscriptions, to learn about subs, resubs and gift subs" in hint
    assert "bits:read, to learn about cheers" in hint
    assert "channel:read:hype_train, to follow hype trains" in hint
    assert "channel:read:vips, to check who is a VIP of your channel also outside the chat" in hint
    assert "channel:manage:raids, to start and cancel raids" in hint
    assert f'href="{_PAGE}/connect"' in html

    oauth.codes["new-code"] = TokenInfo(
        user_id="42",
        login="streamer",
        scopes=frozenset({scope.value for scope in REQUESTED_SCOPES}),
    )
    assert _callback(client, code="new-code", state=_start_connecting(client)) == "connected"
    reconnected: Final = client.get(_PAGE).text
    assert 'data-testid="missing-optional-scopes"' not in reconnected
    assert f'href="{_PAGE}/connect"' not in reconnected


def test_connect_sends_the_broadcaster_to_twitch_with_a_state_cookie(client: TestClient) -> None:
    response: Final = client.get(f"{_PAGE}/connect")
    state: Final = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    cookie: Final = response.headers["set-cookie"]
    assert f"twitch_channel_oauth_state={state}" in cookie
    assert "HttpOnly" in cookie
    assert "Path=/admin/twitch-channel" in cookie


def test_callback_without_the_matching_state_is_refused(client: TestClient, database: Database) -> None:
    _start_connecting(client)

    assert _callback(client, code="good-code", state="forged") == "expired"
    assert database.get_twitch_channel_connection() is None


def test_cancelled_authorization(client: TestClient) -> None:
    state: Final = _start_connecting(client)
    assert _callback(client, error="access_denied", state=state) == "denied"
    assert _state(client) == "not_connected"


def test_wrong_account(client: TestClient, oauth: FakeTwitchOAuth) -> None:
    oauth.codes["bot-code"] = TokenInfo(
        user_id="7", login="the_bot", scopes=frozenset({"channel:manage:redemptions", "channel:read:redemptions"})
    )
    state: Final = _start_connecting(client)

    assert _callback(client, code="bot-code", state=state) == "wrong_account"
    html: Final = client.get(f"{_PAGE}?result=wrong_account").text
    assert "Log in to Twitch as streamer, then connect again." in html
    assert _state(client) == "not_connected"


def test_missing_scope(client: TestClient, oauth: FakeTwitchOAuth) -> None:
    oauth.codes["code"] = TokenInfo(user_id="42", login="streamer", scopes=frozenset())
    state: Final = _start_connecting(client)
    assert _callback(client, code="code", state=state) == "missing_scopes"


def test_unknown_results_are_ignored(client: TestClient) -> None:
    html: Final = client.get(f"{_PAGE}?result=<script>").text
    assert "twitch-channel-notice" not in html


@pytest.mark.asyncio
async def test_needs_reconnect(client: TestClient, oauth: FakeTwitchOAuth) -> None:
    _callback(client, code="good-code", state=_start_connecting(client))
    oauth.revoke_authorization()
    app_state = client.app.dependency_overrides[get_app_state]()  # type: ignore[reportAttributeAccessIssue,reportUnknownVariableType]
    await app_state.channel_connection.validate()  # type: ignore[reportUnknownMemberType]

    html: Final = client.get(_PAGE).text
    assert find_by_test_id(html, "twitch-channel-status")["data-state"] == "needs_reconnect"
    assert "it was revoked or has expired" in html
    assert f'href="{_PAGE}/connect"' in html


def test_disconnect(client: TestClient, oauth: FakeTwitchOAuth, database: Database) -> None:
    _callback(client, code="good-code", state=_start_connecting(client))

    response: Final = client.post(f"{_PAGE}/disconnect")

    assert response.status_code == 303
    assert response.headers["location"] == f"{_PAGE}?result=disconnected"
    assert oauth.revoked == ["access-1"]
    assert database.get_twitch_channel_connection() is None
    assert _state(client) == "not_connected"
