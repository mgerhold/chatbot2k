"""Tests for the admin's General Settings (/admin/general-settings): grouped fields, inline errors and saving."""

import re
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Final

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_moderator_user
from chatbot2k.routes import admin
from chatbot2k.routes import commands
from chatbot2k.routes import moderation
from chatbot2k.routes import viewer
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from test.html_helpers import find_by_test_id

_BROADCASTER: Final = UserInfo(id="1", login="streamer", display_name="Streamer")
_HTMX: Final = {"HX-Request": "true"}
_VALID: Final = {
    "bot_name": "Botty",
    "author_name": "Me",
    "timezone": "Europe/Berlin",
    "locale": "de_DE.UTF-8",
    "max_pending_soundboard_clips": "12",
    "max_pending_soundboard_clips_per_user": "3",
    "script_execution_timeout": "5",
    "script_max_steps": "250000",
    "dictionary_twitch_cooldown_seconds": "0",
    "dictionary_discord_cooldown_messages": "07",
    "quote_submitters": "moderators",
    "quote_cooldown_seconds": "15",
}


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    database.store_configuration_setting(ConfigurationSettingKind.BOT_NAME, "OldBot")
    database.store_configuration_setting(ConfigurationSettingKind.TIMEZONE, "America/New_York")
    yield database


@pytest.fixture
def client(database: Database) -> TestClient:
    app = FastAPI()
    app.include_router(commands.router)
    app.include_router(admin.router)
    app.include_router(moderation.router)
    app.include_router(viewer.router)
    app.dependency_overrides[get_app_state] = lambda: SimpleNamespace(database=database)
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


def _setting(database: Database, kind: ConfigurationSettingKind) -> object:
    return database.retrieve_configuration_setting(kind)


def test_page_groups_the_fields_and_shows_stored_values_or_defaults(client: TestClient) -> None:
    html = client.get("/admin/general-settings").text

    for group in ("identity", "localization", "soundboard-limits", "clip-review", "scripting", "dictionary"):
        find_by_test_id(html, f"settings-{group}")
    assert 'id="setting-bot_name" name="bot_name" value="OldBot"' in html
    assert 'value="America/New_York"' in html
    assert 'list="timezone-options"' in html
    assert '<option value="Europe/Berlin"></option>' in html
    # Not stored yet: the default.
    assert re.search(r'name="script_execution_timeout"\s+value="30"', html)


def test_saving_with_htmx_returns_the_form_and_a_toast(client: TestClient, database: Database) -> None:
    response = client.post("/admin/general-settings", data=_VALID, headers=_HTMX)

    assert response.status_code == 200
    assert response.text.lstrip().startswith('<form id="general-settings-form"')
    assert "Settings saved." in response.headers["HX-Trigger"]
    assert _setting(database, ConfigurationSettingKind.BOT_NAME) == "Botty"
    assert _setting(database, ConfigurationSettingKind.TIMEZONE) == "Europe/Berlin"
    assert _setting(database, ConfigurationSettingKind.DICTIONARY_TWITCH_COOLDOWN_SECONDS) == "0"
    # Numbers are stored normalized.
    assert _setting(database, ConfigurationSettingKind.DICTIONARY_DISCORD_COOLDOWN_MESSAGES) == "7"


def test_moderators_skip_review_is_a_switch_that_is_off_by_default(client: TestClient, database: Database) -> None:
    html = client.get("/admin/general-settings").text
    find_by_test_id(html, "settings-clip-review")
    assert re.search(
        r'role="switch" id="setting-moderators_skip_clip_approval"\s+name="moderators_skip_clip_approval"', html
    )
    assert not re.search(r'name="moderators_skip_clip_approval"\s+checked', html)

    client.post("/admin/general-settings", data={**_VALID, "moderators_skip_clip_approval": "on"}, headers=_HTMX)
    assert _setting(database, ConfigurationSettingKind.MODERATORS_SKIP_CLIP_APPROVAL) == "true"
    assert re.search(r'name="moderators_skip_clip_approval"\s+checked', client.get("/admin/general-settings").text)

    # Unchecked switches aren't sent.
    client.post("/admin/general-settings", data=_VALID, headers=_HTMX)
    assert _setting(database, ConfigurationSettingKind.MODERATORS_SKIP_CLIP_APPROVAL) == "false"


def test_saving_without_javascript_redirects(client: TestClient, database: Database) -> None:
    response = client.post("/admin/general-settings", data=_VALID)

    assert response.status_code == 303
    assert _setting(database, ConfigurationSettingKind.LOCALE) == "de_DE.UTF-8"


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("bot_name", "  ", "Enter the bot name."),
        ("timezone", "Berlin", "Choose a time zone from the list"),
        ("locale", "xx_XX", "Choose a locale from the list."),
        ("max_pending_soundboard_clips", "0", "Enter a whole number of at least 1."),
        ("script_execution_timeout", "1.5", "Enter a whole number of at least 1."),
        ("dictionary_twitch_cooldown_seconds", "-1", "Enter a whole number of at least 0."),
    ],
)
def test_invalid_values_are_shown_inline_and_nothing_is_saved(
    client: TestClient, database: Database, field: str, value: str, message: str
) -> None:
    response = client.post("/admin/general-settings", data=_VALID | {field: value}, headers=_HTMX)

    assert response.status_code == 422
    assert message in response.text
    assert f'id="setting-{field}-message"' in response.text
    assert "Settings not saved" in response.text
    # The entered values are kept.
    assert 'value="Me"' in response.text
    assert _setting(database, ConfigurationSettingKind.BOT_NAME) == "OldBot"


def test_invalid_values_without_javascript_render_the_page(client: TestClient) -> None:
    response = client.post("/admin/general-settings", data=_VALID | {"timezone": "Nowhere"})

    assert response.status_code == 422
    assert "<h1" in response.text
    assert "Choose a time zone from the list" in response.text
