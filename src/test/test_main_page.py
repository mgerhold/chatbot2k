"""Tests for the public reference page (/): the section tabs, each section, and refreshing scripts with htmx."""

import json
import os
import re
from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Final
from typing import Optional
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k.command_handlers.clip_handler import ClipHandler
from chatbot2k.command_handlers.v3_script_command_handler import V3ScriptCommandHandler
from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_web_access
from chatbot2k.roles.audiences import BROADCASTER_ONLY
from chatbot2k.roles.audiences import NO_RESTRICTION
from chatbot2k.roles.audiences import Audience
from chatbot2k.roles.audiences import role_audience
from chatbot2k.roles.web import NOBODY
from chatbot2k.routes import admin
from chatbot2k.routes import commands as commands_routes
from chatbot2k.routes import moderation
from chatbot2k.routes import viewer
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from chatbot2k.utils import soundboard as soundboard_utils
from test.html_helpers import find_all_by_test_id
from test.roles_fakes import MODERATORS_ID
from test.roles_fakes import fake_roles
from test.roles_fakes import seed_builtin_roles
from test.web_access_fakes import MODERATOR_PERMISSIONS
from test.web_access_fakes import access_of

_BROADCASTER: Final = UserInfo(id="1", login="streamer", display_name="Streamer")
_HTMX: Final = {"HX-Request": "true"}
_GIST_URL: Final = "https://gist.example.com/giveaway.js"


class _AppState:
    def __init__(self, database: Database) -> None:
        self.database = database
        seed_builtin_roles(database)
        roles = fake_roles(database)
        self.roles = roles.roles
        self.helix = roles.helix
        self.is_soundboard_enabled = True
        self.command_handlers: list[object] = []
        self.dictionary = SimpleNamespace(as_dict=lambda: {"LGTM": "Looks good to me", "PR": "A *pull* request"})


_MODERATORS: Final = role_audience(MODERATORS_ID)


def _script_handler(name: str, usages: list[str], audience: Audience = NO_RESTRICTION) -> MagicMock:
    handler = MagicMock(spec=V3ScriptCommandHandler)
    handler.name = name
    handler.script_name = name
    handler.usages = usages
    handler.audience = NO_RESTRICTION  # The run checks the permission.
    handler.listed_audience = audience
    return handler


@pytest.fixture
def app_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_AppState]:
    clips_directory = tmp_path / "clips"
    clips_directory.mkdir()
    monkeypatch.setattr(soundboard_utils, "SOUNDBOARD_FILES_DIRECTORY", clips_directory)

    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    state = _AppState(database)

    state.command_handlers.append(
        SimpleNamespace(
            name="discord",
            usages=["!discord"],
            description="Get the invite link to our [Discord](https://discord.gg/x) server.",
            audience=NO_RESTRICTION,
        )
    )
    state.command_handlers.append(
        SimpleNamespace(
            name="command",
            usages=["!command add <name>"],
            description="Manage custom commands.",
            audience=_MODERATORS,
        )
    )
    for name, timestamp in (
        ("bonk", datetime(2026, 6, 11, 12, tzinfo=UTC)),
        ("airhorn", datetime(2026, 6, 14, 12, tzinfo=UTC)),
    ):
        clip = clips_directory / f"{name}.mp3"
        clip.write_bytes(b"ID3")
        os.utime(clip, (timestamp.timestamp(), timestamp.timestamp()))
        state.command_handlers.append(
            ClipHandler(
                state,  # type: ignore[arg-type]
                name=name,
                filename=clip.name,
                volume=1.0,
                uploader_twitch_login="nightowl" if name == "bonk" else None,
                uploader_twitch_display_name="NightOwl" if name == "bonk" else None,
            )
        )
    yield state


def _make_client(
    app_state: _AppState,
    *,
    is_broadcaster: bool = False,
    current_user: Optional[UserInfo] = None,
    is_moderator: bool = False,
) -> TestClient:
    app = FastAPI()
    app.include_router(commands_routes.router)
    app.include_router(admin.router)
    app.include_router(moderation.router)
    app.include_router(viewer.router)
    app.dependency_overrides[get_app_state] = lambda: app_state
    app.dependency_overrides[get_broadcaster_user] = lambda: _BROADCASTER
    # Who visits the page: the commands are listed by the real checks of the roles (decision 15).
    if current_user is not None and is_moderator:
        app_state.helix.moderators.add(current_user.id)
    access: Final = (
        access_of(_BROADCASTER)
        if is_broadcaster
        else NOBODY
        if current_user is None
        else access_of(
            current_user, permissions=MODERATOR_PERMISSIONS if is_moderator else frozenset(), is_broadcaster=False
        )
    )
    app.dependency_overrides[get_web_access] = lambda: access
    app.dependency_overrides[get_common_context] = lambda: CommonContext(
        bot_name="TestBot",
        author_name="Tester",
        copyright_year=2026,
        current_user=_BROADCASTER if is_broadcaster else current_user,
        profile_image_url=None,
        is_broadcaster=is_broadcaster,
        pending_clips_count=0,
        unread_notifications_count=0,
        total_notifications_count=0,
        permissions=access.permissions,
    )
    return TestClient(app, follow_redirects=False)


def _visible_text(html: str) -> str:
    without_tags: Final = re.sub(r"<script.*?</script>|<[^>]+>", " ", html, flags=re.DOTALL)
    return " ".join(without_tags.split())


def _add_scripts(app_state: _AppState) -> None:
    app_state.database.add_script(command="giveaway", source_code=_GIST_URL, stores=[])
    app_state.database.add_or_update_cached_source_code(url=_GIST_URL, source_code="const a = 1;\nconst b = 2;")
    app_state.database.add_script(command="welcome", source_code="PRINT 'hi';", stores=[])
    app_state.command_handlers.append(_script_handler("giveaway", ["!giveaway", "!gw"]))
    app_state.command_handlers.append(_script_handler("welcome", ["!welcome"]))


@pytest.mark.parametrize("section", ["commands", "constants", "scripts", "dictionary", "soundboard"])
def test_tabs_are_links_and_mark_the_current_section(app_state: _AppState, section: str) -> None:
    html = _make_client(app_state).get(f"/?section={section}").text

    assert re.findall(r'href="/\?section=(\w+)"', html) == [
        "commands",
        "constants",
        "scripts",
        "dictionary",
        "soundboard",
    ]
    assert re.findall(r'href="/\?section=(\w+)" aria-current="page"', html) == [section]


def test_soundboard_tab_shows_the_status_as_text(app_state: _AppState) -> None:
    assert "Enabled on stream" in _visible_text(_make_client(app_state).get("/").text)
    app_state.is_soundboard_enabled = False
    assert "Disabled on stream" in _visible_text(_make_client(app_state).get("/").text)


def test_commands_section(app_state: _AppState) -> None:
    html = _make_client(app_state, is_broadcaster=True).get("/").text

    commands = find_all_by_test_id(html, "command")
    assert [command["data-search"] for command in commands] == [
        "!command add <name> manage custom commands.",
        "!discord get the invite link to our discord server.",
    ]
    text = _visible_text(html)
    assert "2 commands" in text
    assert "!discord Everyone Get the invite link" in text
    assert "Moderators Manage custom commands." in text
    assert '<a href="https://discord.gg/x"' in html  # Markdown is rendered.


@pytest.mark.parametrize(
    ("visitor", "expected"),
    [
        ("guest", ["!discord"]),
        ("viewer", ["!discord"]),
        ("moderator", ["!command add <name>", "!discord"]),
        ("broadcaster", ["!command add <name>", "!discord", "!giveaway"]),
    ],
)
def test_role_limited_commands_are_only_listed_to_the_roles_members(
    app_state: _AppState, visitor: str, expected: list[str]
) -> None:
    """Decision 15 (#505): commands without a restriction for everyone, also without a login; the others only for
    logged-in members of their role (here the Moderators), broadcaster-only ones for the broadcaster."""
    app_state.command_handlers.append(
        SimpleNamespace(name="giveaway", usages=["!giveaway"], description="Run a giveaway.", audience=BROADCASTER_ONLY)
    )
    client: Final = _make_client(
        app_state,
        is_broadcaster=visitor == "broadcaster",
        is_moderator=visitor == "moderator",
        current_user=None if visitor == "guest" else UserInfo(id="2", login="someone", display_name="Someone"),
    )

    html: Final = client.get("/?section=commands").text

    assert [str(command["data-search"]).split(" ")[0] for command in find_all_by_test_id(html, "command")] == [
        usage.split(" ")[0] for usage in expected
    ]


def test_only_the_shown_section_is_loaded(app_state: _AppState, monkeypatch: pytest.MonkeyPatch) -> None:
    _add_scripts(app_state)
    fetched: list[str] = []

    async def _fetch(url: str, app_state: object, *, force_refresh: bool = False) -> Optional[str]:
        fetched.append(url)
        return "source"

    monkeypatch.setattr(commands_routes, "_fetch_script_source", _fetch)
    _make_client(app_state).get("/?section=commands")
    assert fetched == []
    _make_client(app_state).get("/?section=scripts")
    assert fetched == [_GIST_URL]


def test_constants_and_dictionary_are_cards(app_state: _AppState) -> None:
    app_state.database.add_constant(name="SCHEDULE", text="Mon/Wed/Fri 19:00 CET")
    client = _make_client(app_state)

    assert "SCHEDULE Mon/Wed/Fri 19:00 CET" in _visible_text(client.get("/?section=constants").text)
    dictionary = client.get("/?section=dictionary").text
    assert len(find_all_by_test_id(dictionary, "dictionary-entry")) == 2
    assert "A <em>pull</em> request" in dictionary


@pytest.mark.parametrize(
    ("section", "message"),
    [
        ("commands", "No commands yet"),
        ("constants", "No constants yet"),
        ("scripts", "No scripts yet"),
        ("dictionary", "No dictionary entries yet"),
        ("soundboard", "No clips yet"),
    ],
)
def test_every_section_has_an_empty_state(tmp_path: Path, section: str, message: str) -> None:
    database = Database(tmp_path / "empty.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    state = _AppState(database)
    state.dictionary = SimpleNamespace(as_dict=dict)

    assert message in _visible_text(_make_client(state).get(f"/?section={section}").text)


def test_scripts_section(app_state: _AppState) -> None:
    _add_scripts(app_state)

    guest_html = _make_client(app_state).get("/?section=scripts").text
    cards = find_all_by_test_id(guest_html, "script-card")
    assert [card["aria-label"] for card in cards] == ["Script !giveaway", "Script !welcome"]
    assert f"Pulled from: {_GIST_URL}" in _visible_text(guest_html)
    assert "2 lines" in _visible_text(guest_html)
    assert "Refresh" not in _visible_text(guest_html.split("<aside", 1)[0])

    broadcaster_html = _make_client(app_state, is_broadcaster=True).get("/?section=scripts").text
    # Only scripts pulled from a URL can be refreshed.
    assert broadcaster_html.count('hx-post="/api/refresh-source-code/') == 1


def _add_scripts_for_each_level(app_state: _AppState) -> None:
    for name, level in (
        ("hello", NO_RESTRICTION),
        ("modtools", _MODERATORS),
        ("raidnow", BROADCASTER_ONLY),
    ):
        app_state.database.add_script(
            command=name,
            source_code=f"PRINT '{name}';",
            stores=[],
            is_code_public=level == NO_RESTRICTION,
        )
        app_state.command_handlers.append(_script_handler(name, [f"!{name}"], level))


@pytest.mark.parametrize(
    ("visitor", "expected"),
    [
        ("guest", ["Script !hello"]),
        ("moderator", ["Script !hello", "Script !modtools"]),
        ("broadcaster", ["Script !hello", "Script !modtools", "Script !raidnow"]),
    ],
)
def test_script_commands_are_only_listed_to_those_who_may_run_them(
    app_state: _AppState, visitor: str, expected: list[str]
) -> None:
    _add_scripts_for_each_level(app_state)
    client: Final = _make_client(
        app_state,
        is_broadcaster=visitor == "broadcaster",
        is_moderator=visitor == "moderator",
        current_user=None if visitor == "guest" else UserInfo(id="2", login="mod", display_name="Mod"),
    )

    html: Final = client.get("/?section=scripts").text

    assert [card["aria-label"] for card in find_all_by_test_id(html, "script-card")] == expected
    # Every command above viewer level has a badge.
    assert len(find_all_by_test_id(html, "script-permission")) == len(expected) - 1


def test_the_code_of_a_script_command_is_only_shown_if_it_is_public(app_state: _AppState) -> None:
    _add_scripts_for_each_level(app_state)

    html: Final = _make_client(app_state, is_broadcaster=True).get("/?section=scripts").text

    assert "PRINT &#39;hello&#39;;" in html
    assert "modtools&#39;;" not in html and "raidnow&#39;;" not in html
    assert len(find_all_by_test_id(html, "script-code-hidden")) == 2
    text: Final = _visible_text(html)
    # The badges name the role (#505, R7).
    assert "Moderators" in text and "Broadcaster" in text and "Mods" not in text


def test_script_without_source(app_state: _AppState, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _fetch(url: str, app_state: object, *, force_refresh: bool = False) -> Optional[str]:
        return None

    monkeypatch.setattr(commands_routes, "_fetch_script_source", _fetch)
    app_state.database.add_script(command="giveaway", source_code=_GIST_URL, stores=[])
    app_state.command_handlers.append(_script_handler("giveaway", ["!giveaway"]))

    html = _make_client(app_state).get("/?section=scripts").text
    assert len(find_all_by_test_id(html, "script-no-source")) == 1


@pytest.mark.parametrize("succeeds", [True, False])
def test_refresh_with_htmx_returns_the_card(
    app_state: _AppState,
    monkeypatch: pytest.MonkeyPatch,
    succeeds: bool,
) -> None:
    _add_scripts(app_state)

    async def _fetch(url: str, app_state: _AppState, *, force_refresh: bool = False) -> Optional[str]:
        if force_refresh:
            if not succeeds:
                return None
            app_state.database.add_or_update_cached_source_code(url=url, source_code="const fresh = 3;")
        return app_state.database.get_cached_source_code(url=url)

    monkeypatch.setattr(commands_routes, "_fetch_script_source", _fetch)
    response = _make_client(app_state, is_broadcaster=True).post("/api/refresh-source-code/giveaway", headers=_HTMX)

    assert response.status_code == 200
    assert len(find_all_by_test_id(response.text, "script-card")) == 1
    if succeeds:
        assert "const fresh = 3;" in response.text
        assert json.loads(response.headers["HX-Trigger"])["toast"]["message"] == "!giveaway refreshed."
        assert "Refresh failed" not in response.text
    else:
        assert "const a = 1;" in response.text  # The saved source is still shown.
        assert "Refresh failed" in response.text
        assert "Retry refresh" in response.text


def test_refresh_without_htmx_redirects_to_the_scripts(app_state: _AppState, monkeypatch: pytest.MonkeyPatch) -> None:
    _add_scripts(app_state)

    async def _fetch(url: str, app_state: object, *, force_refresh: bool = False) -> Optional[str]:
        return "source"

    monkeypatch.setattr(commands_routes, "_fetch_script_source", _fetch)
    response = _make_client(app_state, is_broadcaster=True).post("/api/refresh-source-code/giveaway")

    assert response.status_code == 303
    assert response.headers["location"].endswith("/?section=scripts")


def test_soundboard_section(app_state: _AppState) -> None:
    app_state.database.store_configuration_setting(ConfigurationSettingKind.LOCALE, "de_DE")
    app_state.database.store_configuration_setting(ConfigurationSettingKind.TIMEZONE, "Europe/Berlin")

    html = _make_client(app_state).get("/?section=soundboard&sort_by=date&order=desc").text

    rows = find_all_by_test_id(html, "soundboard-clip")
    assert [row["data-search"] for row in rows] == ["!airhorn ", "!bonk nightowl"]
    text = _visible_text(html)
    assert "2 clips" in text
    assert "14.06.2026" in text  # Dates follow the configured locale.
    assert 'href="/static/soundboard/bonk.mp3" target="_blank"' in html


@pytest.mark.parametrize(
    ("user", "expected_label", "expected_href"),
    [
        # Logged out: log in first, then go straight to the form.
        ("signed out", "Suggest a clip", "/login?next=/viewer/soundboard"),
        ("viewer", "Suggest a clip", "/viewer/soundboard"),
        # The broadcaster adds clips without a review.
        ("broadcaster", "Upload clip", "/admin/soundboard"),
    ],
)
def test_soundboard_section_says_where_clips_come_from(
    app_state: _AppState, user: str, expected_label: str, expected_href: str
) -> None:
    client: Final = _make_client(
        app_state,
        is_broadcaster=user == "broadcaster",
        current_user=UserInfo(id="2", login="viewer", display_name="Viewer") if user == "viewer" else None,
    )
    html: Final = client.get("/?section=soundboard").text

    [link] = find_all_by_test_id(html, "add-clip-link")
    assert link["href"] == expected_href
    assert re.search(rf'data-testid="add-clip-link">.*?<span>{expected_label}</span>', html, flags=re.DOTALL)


def test_soundboard_section_works_while_disabled(app_state: _AppState) -> None:
    app_state.is_soundboard_enabled = False

    html = _make_client(app_state).get("/?section=soundboard").text

    assert len(find_all_by_test_id(html, "soundboard-clip")) == 2
    assert "The soundboard is off on stream" in _visible_text(html)
    assert "data-soundboard-disabled-note hidden" not in html
