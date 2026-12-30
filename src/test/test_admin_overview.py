"""Tests for the admin overview (/admin): live controls, session resets and the count per section."""

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Final
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k.channel_connection import ChannelConnectionManager
from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.routes import admin
from chatbot2k.routes import commands as commands_routes
from chatbot2k.routes import moderation
from chatbot2k.routes import viewer
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from test.html_helpers import find_all_by_test_id
from test.html_helpers import find_by_test_id
from test.web_access_fakes import grant_all_to_broadcaster

_BROADCASTER: Final = UserInfo(id="1", login="streamer", display_name="Streamer")
_HTMX: Final = {"HX-Request": "true"}


class _AppState:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.is_soundboard_enabled = False
        self.entrance_sound_handler = MagicMock()
        self.automatic_shoutout_handler = MagicMock()
        self.channel_connection = ChannelConnectionManager(
            database=database, oauth=None, channel="streamer", client_id="id", client_secret="secret"
        )


@pytest.fixture
def app_state(tmp_path: Path) -> Iterator[_AppState]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    database.add_constant(name="discord", text="https://discord.gg/example")
    database.add_constant(name="github", text="https://github.com/example")
    database.add_broadcast(interval_seconds=600, message="Follow the channel!")
    for name in ("bonk", "airhorn", "wow"):
        database.add_soundboard_command(
            name=name,
            filename=f"{name}.mp3",
            uploader_twitch_id=None,
            uploader_twitch_login=None,
            uploader_twitch_display_name=None,
        )
    yield _AppState(database)


def _make_client(app_state: _AppState, *, pending_clips_count: int = 4) -> TestClient:
    app = FastAPI()
    app.include_router(admin.router)
    app.include_router(moderation.router)
    app.include_router(viewer.router)
    app.include_router(commands_routes.router)
    app.dependency_overrides[get_app_state] = lambda: app_state
    app.dependency_overrides[get_broadcaster_user] = lambda: _BROADCASTER
    grant_all_to_broadcaster(app)
    app.dependency_overrides[get_common_context] = lambda: CommonContext(
        bot_name="TestBot",
        author_name="Tester",
        copyright_year=2026,
        current_user=_BROADCASTER,
        profile_image_url=None,
        is_broadcaster=True,
        pending_clips_count=pending_clips_count,
        unread_notifications_count=0,
        total_notifications_count=0,
    )
    return TestClient(app, follow_redirects=False)


def _visible_text(html: str) -> str:
    """The page's text without tags, with runs of whitespace collapsed to single spaces."""
    without_tags: Final = re.sub(r"<script.*?</script>|<[^>]+>", " ", html, flags=re.DOTALL)
    return " ".join(without_tags.split())


def test_admin_root_shows_the_overview(app_state: _AppState) -> None:
    response = _make_client(app_state).get("/admin/")

    assert response.status_code == 200
    assert "<h1" in response.text and ">Overview</h1>" in response.text
    assert "4 clips to review" in _visible_text(response.text)
    # The overview is the current page in the sidebar, the bottom navigation and the "More" menu.
    assert response.text.count('href="/admin/" aria-current="page"') == 3


def test_overview_counts_the_entries_of_each_section(app_state: _AppState) -> None:
    response = _make_client(app_state).get("/admin/")

    # The tiles follow the groups and order of the admin menu (`chatbot2k.admin_navigation`).
    tiles = find_all_by_test_id(response.text, "section-tile")
    assert [tile["href"] for tile in tiles] == [
        "/admin/pending-clips",
        "/admin/tts",
        "/admin/mixer",
        "/admin/soundboard",
        "/admin/event-log",
        "/admin/stage",
        "/admin/assets",
        "/admin/alerts",
        "/admin/scripts",
        "/admin/event-actions",
        "/admin/text-moderation",
        "/admin/quotes",
        "/admin/entrance-sounds",
        "/admin/automatic-shoutouts",
        "/admin/broadcasts",
        "/admin/constants",
        "/admin/chat-commands",
        "/admin/live-notifications",
        "/admin/discord-channels",
        "/admin/general-settings",
        "/admin/twitch-channel",
        "/admin/roles",
        "/admin/permissions",
    ]
    all_sections: Final = _visible_text(response.text).split("All sections", 1)[1].strip()
    expected: Final = [
        "Live",
        "Pending Clips 4 pending",
        "TTS Queue 0 waiting",
        "Audio Mixer 0 muted",
        "Soundboard 3 clips",
        "Event Log 0 events",
        "Stage 0 layers",
        "Assets 0 assets",
        "Alerts 0 alerts",
        "Automation",
        "Scripts 0 scripts",
        "Event Actions 0 actions",
        "Text Moderation 0 terms",
        "Chat &amp; Viewers",
        "Quotes 0 waiting",
        "Entrance Sounds 0 sounds",
        "Automatic Shoutouts 0 users",
        "Broadcasts 1 message",
        "Constants 2 constants",
        "Chat Commands 0 custom commands",
        "Discord",
        "Live Notifications 0 rules",
        "Discord Channels 0 channels",
        "Setup",
        "General Settings 11 settings",
        "Twitch Channel not set up",
        "Roles 0 roles",
        "Permissions 0 granted",
    ]
    assert all_sections.startswith(" ".join(expected))


def test_overview_shows_the_soundboard_status(app_state: _AppState) -> None:
    response = _make_client(app_state).get("/admin/")

    switch = find_by_test_id(response.text, "soundboard-switch")
    assert "checked" not in switch
    assert switch["data-url"] == "/moderation/soundboard/enabled"
    assert "Soundboard Disabled" in _visible_text(response.text)


def test_singular_pending_clip(app_state: _AppState) -> None:
    response = _make_client(app_state, pending_clips_count=1).get("/admin/")

    assert "1 clip to review" in _visible_text(response.text)


@pytest.mark.parametrize(
    ("url", "handler", "method", "message"),
    [
        (
            "/moderation/entrance-sounds/reset-session",
            "entrance_sound_handler",
            "reset_entrance_sounds_session",
            "Entrance sounds can play again this session.",
        ),
        (
            "/moderation/automatic-shoutouts/reset-session",
            "automatic_shoutout_handler",
            "reset_automatic_shoutouts_session",
            "Automatic shoutouts can trigger again this session.",
        ),
    ],
)
def test_session_reset_with_htmx_closes_the_dialog_and_shows_a_toast(
    app_state: _AppState,
    url: str,
    handler: str,
    method: str,
    message: str,
) -> None:
    response = _make_client(app_state).post(f"{url}?return_to=overview", headers=_HTMX)

    assert response.status_code == 200
    assert response.text == ""
    getattr(getattr(app_state, handler), method).assert_called_once_with()
    events = json.loads(response.headers["HX-Trigger"])
    assert "closeDialogs" in events
    assert events["toast"] == {"kind": "success", "message": message}


@pytest.mark.parametrize(
    ("url", "query", "location"),
    [
        ("/moderation/entrance-sounds/reset-session", "?return_to=overview", "/admin/"),
        ("/moderation/entrance-sounds/reset-session", "", "/admin/entrance-sounds"),
        ("/moderation/automatic-shoutouts/reset-session", "?return_to=overview", "/admin/"),
        ("/moderation/automatic-shoutouts/reset-session", "", "/admin/automatic-shoutouts"),
    ],
)
def test_session_reset_without_htmx_redirects_back(app_state: _AppState, url: str, query: str, location: str) -> None:
    response = _make_client(app_state).post(url + query)

    assert response.status_code == 303
    assert response.headers["location"].endswith(location)


def test_general_settings_moved(app_state: _AppState) -> None:
    html = _make_client(app_state).get("/admin/").text

    # The account menu's "Admin" link leads to the overview; General Settings has its own URL now.
    assert 'href="/admin/general-settings"' in html
    assert 'href="/admin/"><svg' in html


def test_overview_lists_disabled_scripts_with_their_error(app_state: _AppState) -> None:
    assert find_all_by_test_id(_make_client(app_state).get("/admin/").text, "overview-disabled-scripts") == []
    app_state.database.add_script(command="greet", source_code="PRINT ;", stores=[])
    app_state.database.disable_script("greet", compile_error="Script parsing error: nope")

    response = _make_client(app_state).get("/admin/")

    assert len(find_all_by_test_id(response.text, "overview-disabled-scripts")) == 1
    assert "greet : Script parsing error: nope" in _visible_text(response.text)


def _expanded_groups(html: str) -> list[tuple[str, str]]:
    """(group key, aria-expanded) of every group header of the admin menus (sidebar first, then the "More" sheet)."""
    return re.findall(
        r'aria-expanded="(true|false)" aria-controls="[a-z]+-group-[a-z]+"\s+data-nav-group-toggle="([a-z]+)"', html
    )


def test_the_admin_menu_has_the_groups_in_order_with_the_first_open_on_the_overview(app_state: _AppState) -> None:
    response = _make_client(app_state).get("/admin/")

    headers: Final = _expanded_groups(response.text)
    keys: Final = ["live", "automation", "chat", "discord", "setup"]
    # The sidebar and the "More" sheet each have all groups; only Live is open.
    assert headers == [("true" if key == "live" else "false", key) for key in keys] * 2
    # On the overview (no group of its own), the browser restores the group opened last.
    assert response.text.count("data-nav-groups data-nav-groups-remember") == 2
    # The TTS queue and the lanes have their own pages in the admin workspace (#495), not the moderator area's.
    assert response.text.count('href="/admin/tts"') >= 2
    assert response.text.count('href="/admin/lanes"') == 2
    assert 'href="/moderation/tts"' not in response.text
    assert 'href="/moderation/lanes"' not in response.text


def test_the_admin_menu_opens_the_group_of_the_current_page(app_state: _AppState) -> None:
    response = _make_client(app_state).get("/admin/constants")

    assert response.status_code == 200
    headers: Final = _expanded_groups(response.text)
    assert [key for expanded, key in headers if expanded == "true"] == ["chat", "chat"]
    assert "data-nav-groups-remember" not in response.text
    assert response.text.count('href="/admin/constants" aria-current="page"') == 2


def test_the_mixer_tile_counts_the_muted_strips(app_state: _AppState) -> None:
    muted = app_state.database.add_stage_layer("Alerts")
    app_state.database.add_stage_layer("Music")
    assert muted.id is not None
    app_state.database.update_stage_layer(muted.id, is_muted=True)

    response = _make_client(app_state).get("/admin/")

    sections: Final = _visible_text(response.text).split("All sections", 1)[1]
    assert "Audio Mixer 1 muted" in sections
    assert "Stage 2 layers" in sections
