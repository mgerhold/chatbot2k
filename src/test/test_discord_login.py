"""Tests for logging in with Discord (/auth/discord), linking a Discord account to a Twitch login, and cancelling a
login on Twitch's or Discord's page."""

from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Final
from typing import Optional
from urllib.parse import parse_qs
from urllib.parse import urlparse

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k.config import DiscordOAuthSettings
from chatbot2k.config import Environment
from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_current_viewer
from chatbot2k.routes import auth
from chatbot2k.routes import auth_discord
from chatbot2k.routes import login
from chatbot2k.routes import viewer
from chatbot2k.routes.auth_constants import JWT_ALG
from chatbot2k.routes.auth_constants import SESSION_COOKIE
from chatbot2k.types.user_info import DiscordUserInfo
from chatbot2k.types.user_info import LoginPlatform
from chatbot2k.types.user_info import Viewer
from chatbot2k.utils import discord_oauth

_SECRET: Final = "a-test-secret-that-is-long-enough-for-the-jwt-library-to-be-happy"
_DISCORD_USER: Final = DiscordUserInfo(id="900", username="viewer_dc", display_name="Viewer on Discord")


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


@pytest.fixture
def app_state(database: Database) -> SimpleNamespace:
    return SimpleNamespace(
        database=database,
        config=SimpleNamespace(
            environment=Environment.DEVELOPMENT,
            twitch_channel="streamer",
            jwt_secret=_SECRET,
            twitch_chatbot_web_interface_client_id="twitch-client",
            twitch_redirect_uri="http://testserver/auth/twitch/callback",
            discord_oauth_settings=DiscordOAuthSettings(
                client_id="discord-client", client_secret="discord-secret", redirect_uri="http://testserver/cb"
            ),
        ),
    )


@pytest.fixture(autouse=True)
def discord(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Discord's answer: always `_DISCORD_USER`. Collects the codes that were exchanged."""
    codes: Final[list[str]] = []

    async def _fetch_discord_user(settings: DiscordOAuthSettings, code: str) -> DiscordUserInfo:
        codes.append(code)
        return _DISCORD_USER

    monkeypatch.setattr(discord_oauth, "fetch_discord_user", _fetch_discord_user)
    return codes


@pytest.fixture
def client(app_state: SimpleNamespace) -> TestClient:
    app = FastAPI()
    app.include_router(auth.router)
    app.include_router(auth_discord.router)
    app.include_router(login.router)
    app.include_router(viewer.router)
    app.dependency_overrides[get_app_state] = lambda: app_state
    return TestClient(app, follow_redirects=False)


def _start_login(client: TestClient, query: str = "") -> str:
    """Opens /auth/discord/login and returns the state Discord would send back."""
    response = client.get(f"/auth/discord/login{query}")
    assert response.status_code == 302
    location = urlparse(response.headers["location"])
    assert location.netloc == "discord.com"
    parameters = parse_qs(location.query)
    assert parameters["scope"] == ["identify"]
    assert parameters["client_id"] == ["discord-client"]
    return parameters["state"][0]


def _twitch_session(client: TestClient, database: Database) -> None:
    """Logged in with the Twitch account 7 (in `client`)."""
    database.add_or_update_twitch_token_set(user_id="7", access_token="a", refresh_token="r", expires_at=2_000_000_000)
    client.cookies.set(
        SESSION_COOKIE,
        jwt.encode(  # type: ignore[reportUnknownMemberType]
            {"platform": "twitch", "sub": "7", "login": "viewer", "display_name": "Viewer"}, _SECRET, algorithm=JWT_ALG
        ),
    )


def _viewer_of(client: TestClient, app_state: SimpleNamespace) -> Optional[Viewer]:
    request = SimpleNamespace(cookies={SESSION_COOKIE: client.cookies.get(SESSION_COOKIE)})
    return get_current_viewer(request, app_state)  # type: ignore[arg-type]


def test_not_offered_without_settings(client: TestClient, app_state: SimpleNamespace) -> None:
    app_state.config.discord_oauth_settings = None

    assert client.get("/auth/discord/login").status_code == 404
    assert 'data-testid="discord-login"' not in client.get("/login").text


def test_login_page_offers_discord(client: TestClient) -> None:
    html = client.get("/login?next=/viewer/privacy").text

    assert 'href="/auth/discord/login?next=%2Fviewer%2Fprivacy"' in html


def test_login(client: TestClient, database: Database, app_state: SimpleNamespace, discord: list[str]) -> None:
    state = _start_login(client)

    response = client.get(f"/auth/discord/callback?code=the-code&state={state}")

    assert response.status_code == 303
    assert response.headers["location"].endswith("/viewer/privacy")
    assert discord == ["the-code"]
    stored = database.get_discord_login(discord_user_id="900")
    assert stored is not None and stored.username == "viewer_dc"
    current = _viewer_of(client, app_state)
    assert current is not None
    assert current.logged_in_with == LoginPlatform.DISCORD
    assert current.twitch is None


def test_login_returns_to_the_page(client: TestClient) -> None:
    state = _start_login(client, "?next=/soundboard")

    response = client.get(f"/auth/discord/callback?code=c&state={state}")

    assert response.headers["location"] == "/soundboard"


def test_state_must_match(client: TestClient, database: Database) -> None:
    _start_login(client)

    assert client.get("/auth/discord/callback?code=c&state=forged").status_code == 400
    assert database.get_discord_login(discord_user_id="900") is None


def test_cancelled_login_goes_back_to_the_login_page(client: TestClient, database: Database) -> None:
    state = _start_login(client)

    response = client.get(f"/auth/discord/callback?error=access_denied&state={state}")

    assert response.headers["location"].endswith("/login")
    assert database.get_discord_login(discord_user_id="900") is None


def test_cancelled_linking_goes_back_to_the_connected_accounts(client: TestClient, database: Database) -> None:
    _twitch_session(client, database)
    state = _start_login(client, "?link=1")

    response = client.get(f"/auth/discord/callback?error=access_denied&state={state}")

    assert response.headers["location"].endswith("/viewer/accounts")
    assert database.get_account_link(twitch_user_id="7") is None


def test_link_to_the_logged_in_twitch_account(
    client: TestClient, database: Database, app_state: SimpleNamespace
) -> None:
    _twitch_session(client, database)
    twitch_session = client.cookies.get(SESSION_COOKIE)
    state = _start_login(client, "?link=1")

    response = client.get(f"/auth/discord/callback?code=c&state={state}")

    assert response.headers["location"].endswith("/viewer/accounts?message=accounts_connected")
    link = database.get_account_link(twitch_user_id="7")
    assert link is not None and link.discord_user_id == "900" and link.discord_username == "viewer_dc"
    # Still the Twitch session, now with the Discord account.
    assert client.cookies.get(SESSION_COOKIE) == twitch_session
    assert database.get_discord_login(discord_user_id="900") is None
    current = _viewer_of(client, app_state)
    assert current is not None and current.discord is not None


def test_link_conflict(client: TestClient, database: Database) -> None:
    database.add_account_link(
        twitch_user_id="8",
        twitch_login="other",
        twitch_display_name="Other",
        discord_user_id="900",
        discord_username="viewer_dc",
        discord_display_name="Viewer on Discord",
        linked_at=datetime.now(UTC),
    )
    _twitch_session(client, database)
    state = _start_login(client, "?link=1")

    response = client.get(f"/auth/discord/callback?code=c&state={state}")

    assert response.headers["location"].endswith("/viewer/accounts?message=accounts_conflict")
    assert database.get_account_link(twitch_user_id="7") is None


def test_linked_discord_login_gets_the_twitch_account(
    client: TestClient, database: Database, app_state: SimpleNamespace
) -> None:
    database.add_account_link(
        twitch_user_id="7",
        twitch_login="viewer",
        twitch_display_name="Viewer",
        discord_user_id="900",
        discord_username="old_name",
        discord_display_name="Old name",
        linked_at=datetime.now(UTC),
    )
    state = _start_login(client)

    client.get(f"/auth/discord/callback?code=c&state={state}")

    current = _viewer_of(client, app_state)
    assert current is not None and current.twitch is not None
    assert current.twitch.id == "7"
    # The link keeps the names of the last login.
    link = database.get_account_link(discord_user_id="900")
    assert link is not None and link.discord_username == "viewer_dc"


def test_logout_ends_the_discord_login(client: TestClient, database: Database, app_state: SimpleNamespace) -> None:
    state = _start_login(client)
    client.get(f"/auth/discord/callback?code=c&state={state}")

    client.get("/auth/twitch/logout")

    assert database.get_discord_login(discord_user_id="900") is None


def _start_twitch_login(client: TestClient, query: str = "") -> str:
    """Opens /auth/twitch/login and returns the state Twitch would send back."""
    response = client.get(f"/auth/twitch/login{query}")
    assert response.status_code == 302
    location = urlparse(response.headers["location"])
    assert location.netloc == "id.twitch.tv"
    return parse_qs(location.query)["state"][0]


def test_cancelled_twitch_login_goes_back_to_the_login_page(client: TestClient) -> None:
    state = _start_twitch_login(client, "?next=/viewer/soundboard")

    response = client.get(f"/auth/twitch/callback?error=access_denied&error_description=denied&state={state}")

    assert response.status_code == 303
    assert response.headers["location"].endswith("/login")
    assert client.cookies.get(SESSION_COOKIE) is None


def test_cancelled_twitch_linking_goes_back_to_the_connected_accounts(
    client: TestClient, database: Database, app_state: SimpleNamespace
) -> None:
    _discord_session(client, database)
    discord_session = client.cookies.get(SESSION_COOKIE)
    state = _start_twitch_login(client, "?link=1")

    response = client.get(f"/auth/twitch/callback?error=access_denied&state={state}")

    assert response.headers["location"].endswith("/viewer/accounts")
    assert client.cookies.get(SESSION_COOKIE) == discord_session
    assert database.get_account_link(discord_user_id="900") is None


def test_cancelled_twitch_login_needs_the_state(client: TestClient) -> None:
    _start_twitch_login(client)

    assert client.get("/auth/twitch/callback?error=access_denied&state=forged").status_code == 400


def _discord_session(client: TestClient, database: Database) -> None:
    """Logged in with the Discord account 900 (in `client`)."""
    state = _start_login(client)
    client.get(f"/auth/discord/callback?code=c&state={state}")
    assert client.cookies.get(SESSION_COOKIE) is not None
    assert database.get_discord_login(discord_user_id="900") is not None
