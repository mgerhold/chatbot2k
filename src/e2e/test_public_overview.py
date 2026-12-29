"""End-to-end tests for the public reference page (/): tabs, search, scripts (code viewer, refresh) and soundboard."""

from types import SimpleNamespace
from typing import Optional
from unittest.mock import MagicMock

import pytest
from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.command_handlers.v3_script_command_handler import V3ScriptCommandHandler
from chatbot2k.roles.audiences import NO_RESTRICTION
from chatbot2k.roles.audiences import role_audience
from chatbot2k.routes import commands as commands_routes
from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.helpers import assert_video_plays_in_row
from e2e.server import E2EAppState
from test.roles_fakes import MODERATORS_ID

_SCRIPT_URL = "https://gist.example.com/giveaway.js"


def _add_commands(state: E2EAppState) -> None:
    state.extra_command_handlers += [
        SimpleNamespace(
            name="discord",
            usages=["!discord"],
            description="Get the invite link to our [Discord](https://discord.example) server.",
            audience=NO_RESTRICTION,
        ),
        SimpleNamespace(
            name="giveaway",
            usages=["!giveaway enter"],
            description="Join the current giveaway.",
            audience=NO_RESTRICTION,
        ),
        SimpleNamespace(
            name="command",
            usages=["!command add <name> <text>"],
            description="Manage custom commands (moderators only).",
            audience=role_audience(MODERATORS_ID),
        ),
    ]


def _add_script(state: E2EAppState, data: E2EData) -> None:
    data.database.add_script(command="giveaway", source_code=_SCRIPT_URL, stores=[])
    data.database.add_or_update_cached_source_code(url=_SCRIPT_URL, source_code="const winner = 'Ada';\n")
    handler = MagicMock(spec=V3ScriptCommandHandler)
    handler.name = "giveaway"
    handler.script_name = "giveaway"
    handler.usages = ["!giveaway", "!gw"]
    handler.audience = NO_RESTRICTION
    handler.listed_audience = NO_RESTRICTION
    state.extra_command_handlers.append(handler)


def test_tabs_switch_sections(page: Page, e2e_state: E2EAppState, data: E2EData) -> None:
    _add_commands(e2e_state)
    data.database.add_constant(name="SCHEDULE", text="Mon/Wed/Fri 19:00 CET")
    e2e_state.dictionary_entries = {"LGTM": "Looks good to me"}
    e2e_state.is_signed_in = False
    page.goto("/")
    tabs = page.get_by_role("navigation", name="Sections")

    expect(tabs.get_by_role("link", name="Commands")).to_have_attribute("aria-current", "page")
    assert_accessible(page)
    for name, text in (("Constants", "Mon/Wed/Fri 19:00 CET"), ("Dictionary", "Looks good to me")):
        tabs.get_by_role("link", name=name).click()
        expect(tabs.get_by_role("link", name=name)).to_have_attribute("aria-current", "page")
        expect(page.get_by_role("main")).to_contain_text(text)
        assert_accessible(page)


def test_command_search(page: Page, e2e_state: E2EAppState) -> None:
    _add_commands(e2e_state)
    page.goto("/")
    search = page.get_by_role("searchbox", name="Search commands")
    visible_commands = page.locator("[data-testid=command]:visible")

    expect(visible_commands).to_have_count(3)
    search.fill("giveaway")
    expect(visible_commands).to_have_count(1)
    search.fill("moderators")
    expect(visible_commands).to_have_count(1)
    expect(visible_commands).to_contain_text("!command add")
    search.fill("nothing like this")
    expect(visible_commands).to_have_count(0)
    expect(page.get_by_text("No matching commands")).to_be_visible()


def test_scripts_show_a_code_viewer_and_refresh(
    page: Page,
    e2e_state: E2EAppState,
    data: E2EData,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _add_script(e2e_state, data)
    fetch_succeeds = True

    async def _fetch(url: str, app_state: E2EAppState, *, force_refresh: bool = False) -> Optional[str]:
        if force_refresh:
            if not fetch_succeeds:
                return None
            app_state.database.add_or_update_cached_source_code(url=url, source_code="const winner = 'Lin';\n")
        return app_state.database.get_cached_source_code(url=url)

    monkeypatch.setattr(commands_routes, "_fetch_script_source", _fetch)
    page.goto("/?section=scripts")
    card = page.get_by_test_id("script-card")

    expect(card.locator(".cm-editor")).to_be_visible()
    expect(card.locator(".cm-content")).to_contain_text("const winner = 'Ada';")
    expect(card).to_contain_text(f"Pulled from: {_SCRIPT_URL}")
    assert_accessible(page)

    card.get_by_role("button", name="Refresh").click()
    expect(page.get_by_role("status").filter(has_text="!giveaway refreshed.")).to_be_visible()
    expect(card.locator(".cm-content")).to_contain_text("const winner = 'Lin';")

    fetch_succeeds = False
    card.get_by_role("button", name="Refresh").click()
    expect(card.get_by_role("alert")).to_contain_text("Refresh failed")
    expect(card.locator(".cm-content")).to_contain_text("const winner = 'Lin';")
    expect(card.get_by_role("button", name="Retry refresh")).to_be_visible()
    assert_accessible(page)


def test_guests_cannot_refresh_scripts(page: Page, e2e_state: E2EAppState, data: E2EData) -> None:
    _add_script(e2e_state, data)
    e2e_state.is_signed_in = False
    page.goto("/?section=scripts")

    expect(page.get_by_test_id("script-card").locator(".cm-editor")).to_be_visible()
    expect(page.get_by_role("button", name="Refresh")).to_have_count(0)


def test_soundboard_section(page: Page, e2e_state: E2EAppState, data: E2EData) -> None:
    data.add_clip("airhorn", uploader="NightOwl")
    data.add_clip("bonk")
    e2e_state.is_signed_in = False
    page.goto("/?section=soundboard")
    status = page.get_by_test_id("soundboard-live-status")
    note = page.get_by_text("The soundboard is off on stream")
    rows = page.locator("[data-testid=soundboard-clip]:visible")

    expect(rows).to_have_count(2)
    expect(status).to_have_text("Enabled on stream")
    expect(note).to_be_hidden()
    assert_accessible(page)

    page.get_by_role("searchbox", name="Search clips").fill("night")
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text("!airhorn")

    # Clips can still be previewed while the soundboard is off on stream; the status follows live.
    e2e_state.wait_for_soundboard_listener()
    e2e_state.is_soundboard_enabled = False
    expect(status).to_have_text("Disabled on stream")
    expect(note).to_be_visible()
    rows.get_by_role("button", name="Play !airhorn").click()
    expect(rows.get_by_role("button", name="Pause !airhorn")).to_be_visible()


def test_soundboard_video_clip_shows_its_picture(page: Page, e2e_state: E2EAppState, data: E2EData) -> None:
    data.add_clip("bonk")
    data.add_clip("dance", video=True)
    e2e_state.is_signed_in = False
    page.goto("/?section=soundboard")
    video_row = page.locator("[data-testid=soundboard-clip]:visible", has_text="!dance")
    audio_row = page.locator("[data-testid=soundboard-clip]:visible", has_text="!bonk")
    assert_video_plays_in_row(page, video_row, "!dance")

    # An audio clip has no picture.
    audio_row.get_by_role("button", name="Play !bonk").click()
    expect(audio_row.get_by_role("button", name="Pause !bonk")).to_be_visible()
    expect(audio_row.locator("video")).to_have_count(0)
    # The video clip shows its first frame again.
    expect(video_row.locator("[data-clip-video-slot] > video")).to_have_count(0)
    expect(video_row.locator("[data-clip-poster] video")).to_be_visible()


def test_signed_out_visitors_are_invited_to_suggest_clips(page: Page, e2e_state: E2EAppState, data: E2EData) -> None:
    data.add_clip("bonk")
    e2e_state.is_signed_in = False
    page.goto("/?section=soundboard")

    page.get_by_role("link", name="Suggest a clip").click()
    # After logging in, the visitor lands on the form.
    expect(page).to_have_url("/login?next=/viewer/soundboard")
    expect(page.get_by_test_id("twitch-login")).to_be_visible()


def test_the_broadcaster_uploads_clips_from_the_soundboard_section(page: Page, data: E2EData) -> None:
    data.add_clip("bonk")
    page.goto("/?section=soundboard")
    expect(page.get_by_role("link", name="Suggest a clip")).to_have_count(0)

    page.get_by_role("link", name="Upload clip").click()
    expect(page).to_have_url("/admin/soundboard")
