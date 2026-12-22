"""Tests for the admin's Discord Channels page (/admin/discord-channels, #367): the names scripts post to with
'discord_send'. Adding, renaming, changing and deleting them, with Discord reachable (choose a channel) or not (enter
its ID)."""

from collections.abc import Iterator
from html import unescape
from pathlib import Path
from types import SimpleNamespace
from typing import Final
from typing import Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_moderator_user
from chatbot2k.discord_messages import DiscordTextChannelOption
from chatbot2k.routes import admin
from chatbot2k.routes import admin_discord_channels
from chatbot2k.routes import commands
from chatbot2k.routes import moderation
from chatbot2k.routes import viewer
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from test.html_helpers import find_all_by_test_id

_BROADCASTER: Final = UserInfo(id="1", login="streamer", display_name="Streamer")
_HTMX: Final = {"HX-Request": "true"}
_NEWS_ID: Final = 111111111111111111
_GENERAL_ID: Final = 222222222222222222
_OPTIONS: Final = [
    DiscordTextChannelOption(id=_GENERAL_ID, name="general", guild_name="Community"),
    DiscordTextChannelOption(id=_NEWS_ID, name="stream-news", guild_name="Community"),
]


class _Discord:
    """The text channels the bot can post in (`None`: Discord isn't reachable)."""

    def __init__(self) -> None:
        self.options: Optional[list[DiscordTextChannelOption]] = list(_OPTIONS)


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    database.add_discord_script_channel(
        name="announcements", discord_channel_id=_NEWS_ID, discord_channel_name="stream-news"
    )
    yield database


@pytest.fixture
def discord(monkeypatch: pytest.MonkeyPatch) -> _Discord:
    state: Final = _Discord()

    async def _options(app_state: object) -> Optional[list[DiscordTextChannelOption]]:
        return state.options

    monkeypatch.setattr(admin_discord_channels, "get_discord_text_channel_options", _options)
    return state


@pytest.fixture
def client(database: Database, discord: _Discord) -> TestClient:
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


def _channels(database: Database) -> dict[str, tuple[int, str]]:
    return {
        channel.name: (channel.discord_channel_id, channel.discord_channel_name)
        for channel in database.get_discord_script_channels()
    }


def test_page_lists_the_channels(client: TestClient) -> None:
    html: Final = client.get("/admin/discord-channels").text

    (card,) = find_all_by_test_id(html, "discord-channel")
    assert card["data-search"] == f"announcements stream-news {_NEWS_ID}"
    assert "to #stream-news" in html
    assert "Discord Channels" in html


def test_page_shows_an_empty_state(client: TestClient, database: Database) -> None:
    database.remove_discord_script_channel("announcements")
    html: Final = client.get("/admin/discord-channels").text
    assert find_all_by_test_id(html, "discord-channel") == []
    assert "No Discord channels yet" in html


def test_only_the_broadcaster_may_open_the_page(database: Database) -> None:
    app = FastAPI()
    app.include_router(admin.router)
    app.dependency_overrides[get_app_state] = lambda: SimpleNamespace(database=database)
    response: Final = TestClient(app, follow_redirects=False).get("/admin/discord-channels")
    assert response.status_code != 200


def test_the_editor_offers_the_channels_the_bot_can_post_in(client: TestClient) -> None:
    new: Final = client.get("/admin/discord-channels/new", headers=_HTMX).text
    assert 'id="record-editor-title">Add Discord channel</h2>' in new
    assert f'<option value="{_GENERAL_ID}">#general</option>' in new

    edit: Final = client.get("/admin/discord-channels/announcements/edit", headers=_HTMX).text
    assert "Edit announcements" in edit
    assert f'<option value="{_NEWS_ID}" selected>#stream-news</option>' in edit
    assert 'id="discord-channel-delete"' in edit

    assert client.get("/admin/discord-channels/gone/edit", headers=_HTMX).status_code == 404


def test_without_discord_the_id_is_entered(client: TestClient, discord: _Discord) -> None:
    discord.options = None
    edit: Final = client.get("/admin/discord-channels/announcements/edit", headers=_HTMX).text
    assert "Discord isn't reachable right now" in edit
    assert f'value="{_NEWS_ID}"' in edit


def test_add_with_htmx_updates_the_list_and_closes_the_sheet(client: TestClient, database: Database) -> None:
    response: Final = client.post(
        "/admin/discord-channels/add",
        data={"channel_name": " Chat-Log ", "discord_channel_id": str(_GENERAL_ID)},
        headers=_HTMX,
    )

    assert response.status_code == 200
    assert _channels(database)["chat-log"] == (_GENERAL_ID, "general")
    assert 'hx-swap-oob="innerHTML"' in response.text
    assert len(find_all_by_test_id(response.text, "discord-channel")) == 2
    assert response.headers["HX-Reswap"] == "none"
    assert "closeDialogs" in response.headers["HX-Trigger"]
    assert "'chat-log' added." in response.headers["HX-Trigger"]


def test_add_without_javascript_redirects(client: TestClient, database: Database) -> None:
    response: Final = client.post(
        "/admin/discord-channels/add", data={"channel_name": "log", "discord_channel_id": str(_GENERAL_ID)}
    )
    assert response.status_code == 303
    assert "log" in _channels(database)


def test_add_by_id_without_discord(client: TestClient, database: Database, discord: _Discord) -> None:
    discord.options = None
    response: Final = client.post(
        "/admin/discord-channels/add",
        data={"channel_name": "log", "discord_channel_id": " 333333333333333333 "},
        headers=_HTMX,
    )
    assert response.status_code == 200
    assert _channels(database)["log"] == (333333333333333333, "")
    assert "to Channel ID 333333333333333333" in response.text


@pytest.mark.parametrize(
    ("name", "channel_id", "field_message"),
    [
        ("", str(_GENERAL_ID), "Enter a name."),
        ("two words", str(_GENERAL_ID), "Use up to 50 lowercase letters"),
        ("announcements", str(_GENERAL_ID), "'announcements' already exists. Choose another name."),
        ("log", "", "Choose a channel."),
        ("log", "333333333333333333", "Choose a channel from the list."),
    ],
)
def test_add_shows_inline_errors(
    client: TestClient, database: Database, name: str, channel_id: str, field_message: str
) -> None:
    response: Final = client.post(
        "/admin/discord-channels/add", data={"channel_name": name, "discord_channel_id": channel_id}, headers=_HTMX
    )

    assert response.status_code == 422
    assert field_message in unescape(response.text)
    assert 'aria-invalid="true"' in response.text
    assert list(_channels(database)) == ["announcements"]


def test_an_invalid_id_without_discord_is_an_error(client: TestClient, database: Database, discord: _Discord) -> None:
    discord.options = None
    response: Final = client.post(
        "/admin/discord-channels/add", data={"channel_name": "log", "discord_channel_id": "#general"}, headers=_HTMX
    )
    assert response.status_code == 422
    assert "Enter the channel's ID: 17 to 20 digits" in unescape(response.text)


def test_add_without_javascript_reports_errors_as_a_page(client: TestClient) -> None:
    response: Final = client.post("/admin/discord-channels/add", data={"channel_name": "", "discord_channel_id": ""})
    assert response.status_code == 400


def test_rename_and_change_the_channel(client: TestClient, database: Database) -> None:
    response: Final = client.post(
        "/admin/discord-channels/announcements/update",
        data={"channel_name": "news", "discord_channel_id": str(_GENERAL_ID)},
        headers=_HTMX,
    )

    assert response.status_code == 200
    assert _channels(database) == {"news": (_GENERAL_ID, "general")}
    assert "Renamed to 'news'." in response.headers["HX-Trigger"]


def test_save_keeps_a_channel_the_bot_cant_reach_anymore(
    client: TestClient, database: Database, discord: _Discord
) -> None:
    discord.options = [option for option in _OPTIONS if option.id != _NEWS_ID]
    edit: Final = client.get("/admin/discord-channels/announcements/edit", headers=_HTMX).text
    assert "(the bot can't post there right now)" in edit

    response: Final = client.post(
        "/admin/discord-channels/announcements/update",
        data={"channel_name": "announcements", "discord_channel_id": str(_NEWS_ID)},
        headers=_HTMX,
    )
    assert response.status_code == 200
    assert "'announcements' saved." in response.headers["HX-Trigger"]
    assert _channels(database) == {"announcements": (_NEWS_ID, "stream-news")}


def test_update_checks_the_new_name(client: TestClient, database: Database) -> None:
    database.add_discord_script_channel(name="log", discord_channel_id=_GENERAL_ID, discord_channel_name="general")
    response: Final = client.post(
        "/admin/discord-channels/log/update",
        data={"channel_name": "announcements", "discord_channel_id": str(_GENERAL_ID)},
        headers=_HTMX,
    )
    assert response.status_code == 422
    assert "'announcements' already exists." in unescape(response.text)
    assert set(_channels(database)) == {"announcements", "log"}
    assert client.post("/admin/discord-channels/gone/update", data={}, headers=_HTMX).status_code == 404


def test_delete(client: TestClient, database: Database) -> None:
    response: Final = client.post("/admin/discord-channels/announcements/delete", headers=_HTMX)

    assert response.status_code == 200
    assert _channels(database) == {}
    assert "'announcements' deleted." in response.headers["HX-Trigger"]
    assert client.post("/admin/discord-channels/announcements/delete", headers=_HTMX).status_code == 404


def test_pings_are_off_unless_allowed(client: TestClient, database: Database) -> None:
    new: Final = client.get("/admin/discord-channels/new", headers=_HTMX).text
    assert "Allow @everyone/@here and role pings" in new
    assert 'name="allow_pings" value="on" aria-describedby' in new  # Not checked.

    client.post(
        "/admin/discord-channels/add",
        data={"channel_name": "quiet", "discord_channel_id": str(_GENERAL_ID)},
        headers=_HTMX,
    )
    response: Final = client.post(
        "/admin/discord-channels/add",
        data={"channel_name": "live", "discord_channel_id": str(_GENERAL_ID), "allow_pings": "on"},
        headers=_HTMX,
    )

    allow_pings: Final = {channel.name: channel.allow_pings for channel in database.get_discord_script_channels()}
    assert allow_pings == {"announcements": False, "live": True, "quiet": False}
    assert "to #general · pings allowed" in response.text
    edit: Final = client.get("/admin/discord-channels/live/edit", headers=_HTMX).text
    assert 'name="allow_pings" value="on" checked' in edit


def test_saving_changes_the_ping_setting(client: TestClient, database: Database) -> None:
    def save(**fields: str) -> None:
        response = client.post(
            "/admin/discord-channels/announcements/update",
            data={"channel_name": "announcements", "discord_channel_id": str(_NEWS_ID)} | fields,
            headers=_HTMX,
        )
        assert response.status_code == 200

    save(allow_pings="on")
    assert [channel.allow_pings for channel in database.get_discord_script_channels()] == [True]
    save()
    assert [channel.allow_pings for channel in database.get_discord_script_channels()] == [False]


def test_an_inline_error_keeps_the_ping_setting(client: TestClient) -> None:
    response: Final = client.post(
        "/admin/discord-channels/add",
        data={"channel_name": "", "discord_channel_id": "", "allow_pings": "on"},
        headers=_HTMX,
    )
    assert response.status_code == 422
    assert 'name="allow_pings" value="on" checked' in response.text
