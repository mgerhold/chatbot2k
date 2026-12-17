"""Tests for the viewer's connected accounts page (/viewer/accounts) and the account menu's hints about it."""

import html as html_module
from datetime import UTC
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from typing import Final

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.dependencies import NotAuthenticatedException
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_authenticated_user
from chatbot2k.dependencies import get_authenticated_viewer
from chatbot2k.dependencies import get_common_context
from chatbot2k.routes import viewer
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import DiscordUserInfo
from chatbot2k.types.user_info import LoginPlatform
from chatbot2k.types.user_info import UserInfo
from chatbot2k.types.user_info import Viewer

_TWITCH: Final = UserInfo(id="7", login="viewer", display_name="Viewer")
_DISCORD: Final = DiscordUserInfo(id="900", username="viewer_dc", display_name="Viewer on Discord")


@pytest.fixture
def database(tmp_path: Path) -> Database:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    return database


@pytest.fixture
def config() -> SimpleNamespace:
    """The app's config (set `discord_oauth_settings` to `None` to turn logging in with Discord off)."""
    return SimpleNamespace(discord_oauth_settings=object())


@pytest.fixture
def logged_in() -> list[Viewer]:
    """Who is logged in (change the list's item to change it): by default, `_TWITCH` with Twitch, not linked."""
    return [Viewer(logged_in_with=LoginPlatform.TWITCH, twitch=_TWITCH, discord=None)]


@pytest.fixture
def context_fields() -> dict[str, Any]:
    """Fields of the common context to change (e.g. `admin_needs_twitch_login`)."""
    return {}


@pytest.fixture
def client(
    database: Database, config: SimpleNamespace, logged_in: list[Viewer], context_fields: dict[str, Any]
) -> TestClient:
    def _twitch_account() -> UserInfo:
        if logged_in[0].twitch is None:
            raise NotAuthenticatedException()
        return logged_in[0].twitch

    app = FastAPI()
    app.include_router(viewer.router)
    # The account menu links to the admin area.
    app.add_api_route("/admin/", lambda: None, name="admin_overview")
    app.dependency_overrides[get_app_state] = lambda: SimpleNamespace(database=database, config=config)
    app.dependency_overrides[get_authenticated_viewer] = lambda: logged_in[0]
    app.dependency_overrides[get_authenticated_user] = _twitch_account
    app.dependency_overrides[get_common_context] = lambda: CommonContext(
        bot_name="TestBot",
        author_name="Tester",
        copyright_year=2026,
        current_user=logged_in[0].twitch,
        viewer=logged_in[0],
        profile_image_url=None,
        is_broadcaster=False,
        pending_clips_count=0,
        unread_notifications_count=0,
        total_notifications_count=0,
    ).model_copy(update=context_fields)
    return TestClient(app, follow_redirects=False)


def _link(database: Database) -> None:
    database.add_account_link(
        twitch_user_id=_TWITCH.id,
        twitch_login=_TWITCH.login,
        twitch_display_name=_TWITCH.display_name,
        discord_user_id=_DISCORD.id,
        discord_username=_DISCORD.username,
        discord_display_name=_DISCORD.display_name,
        linked_at=datetime.now(UTC),
    )


def _section(response_html: str, test_id: str) -> str:
    """The (unescaped) HTML of the element `test_id`, up to the next row or section of the page."""
    start: Final = response_html.index(f'data-testid="{test_id}"')
    ends: Final = [
        index
        for marker in ('data-testid="account-', "<section")
        if (index := response_html.find(marker, start + 1)) != -1
    ]
    return html_module.unescape(response_html[start : min(ends) if ends else None])


def test_twitch_login_can_connect_discord(client: TestClient) -> None:
    html = client.get("/viewer/accounts").text

    assert "You're logged in with it" in _section(html, "account-twitch")
    discord = _section(html, "account-discord")
    assert "Not connected" in discord
    assert 'href="/auth/discord/login?link=1"' in discord
    assert 'data-dialog-open="disconnect-accounts"' not in html


def test_discord_login_can_connect_twitch(client: TestClient, logged_in: list[Viewer]) -> None:
    logged_in[0] = Viewer(logged_in_with=LoginPlatform.DISCORD, twitch=None, discord=_DISCORD)

    html = client.get("/viewer/accounts").text

    twitch = _section(html, "account-twitch")
    assert 'href="/auth/twitch/login?link=1"' in twitch
    assert "Suggesting clips and notifications need a Twitch account." in twitch
    assert "Viewer on Discord (viewer_dc) · You're logged in with it" in _section(html, "account-discord")
    # Without a Twitch account, the navigation only has the connected accounts and privacy pages.
    assert 'href="/viewer/accounts" aria-current="page"' in html
    assert "/viewer/notifications" not in html


def test_without_discord_login_there_is_no_discord_row(client: TestClient, config: SimpleNamespace) -> None:
    config.discord_oauth_settings = None

    html = client.get("/viewer/accounts").text

    assert 'data-testid="account-discord"' not in html


@pytest.mark.parametrize("platform", [LoginPlatform.TWITCH, LoginPlatform.DISCORD])
def test_connected_accounts_can_be_disconnected(
    client: TestClient, database: Database, logged_in: list[Viewer], platform: LoginPlatform
) -> None:
    _link(database)
    logged_in[0] = Viewer(logged_in_with=platform, twitch=_TWITCH, discord=_DISCORD)

    html = client.get("/viewer/accounts").text

    assert "?link=1" not in html
    other = "account-discord" if platform == LoginPlatform.TWITCH else "account-twitch"
    assert "Connected" in _section(html, other) and "disconnect-accounts" in _section(html, other)

    response = client.post("/viewer/accounts/disconnect")

    assert response.headers["location"].endswith("/viewer/accounts?message=accounts_disconnected")
    assert database.get_account_link(twitch_user_id=_TWITCH.id) is None
    again = client.post("/viewer/accounts/disconnect")
    assert again.headers["location"].endswith("?message=already_disconnected")


@pytest.mark.parametrize(
    ("message", "title"),
    [
        ("accounts_connected", "Accounts connected"),
        ("accounts_conflict", "Couldn't connect the accounts"),
        ("accounts_disconnected", "Accounts disconnected"),
    ],
)
def test_notices(client: TestClient, message: str, title: str) -> None:
    html = client.get(f"/viewer/accounts?message={message}").text

    assert title in _section(html, "accounts-notice")


def test_account_menu_offers_connecting_the_other_account(client: TestClient, context_fields: dict[str, Any]) -> None:
    context_fields["connectable_platform"] = LoginPlatform.DISCORD

    html = client.get("/viewer/accounts").text

    assert "Connect Discord" in _section(html, "connect-account")


def test_account_menu_without_an_account_to_connect(client: TestClient) -> None:
    assert 'data-testid="connect-account"' not in client.get("/viewer/accounts").text


def test_broadcaster_with_a_discord_login_is_told_the_admin_area_needs_twitch(
    client: TestClient, database: Database, logged_in: list[Viewer], context_fields: dict[str, Any]
) -> None:
    _link(database)
    logged_in[0] = Viewer(logged_in_with=LoginPlatform.DISCORD, twitch=_TWITCH, discord=_DISCORD)
    context_fields["admin_needs_twitch_login"] = True

    html = client.get("/viewer/accounts").text

    hint = _section(html, "admin-needs-twitch")
    assert 'href="/auth/twitch/login?next=/admin/"' in hint
    assert "Log in with Twitch to open it" in hint
    assert "The admin area always needs a Twitch login" in html


def test_other_viewers_get_no_admin_hint(client: TestClient) -> None:
    html = client.get("/viewer/accounts").text

    assert 'data-testid="admin-needs-twitch"' not in html
    assert 'data-testid="accounts-admin-note"' not in html
