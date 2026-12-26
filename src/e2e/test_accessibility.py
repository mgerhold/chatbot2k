"""Accessibility pass over the whole web interface: axe-core on every page (filled with data, on phone and desktop),
keyboard-only use of the navigation and the edit sheets, and reduced motion."""

import pytest
from playwright.sync_api import Page
from playwright.sync_api import expect

from e2e.helpers import E2EData
from e2e.helpers import Viewport
from e2e.helpers import assert_accessible

_PAGES = [
    "/",
    "/?section=scripts",
    "/?section=soundboard",
    "/legal-notice",
    "/viewer/notifications",
    "/viewer/soundboard",
    "/viewer/profile",
    "/viewer/accounts",
    "/admin/",
    "/admin/pending-clips",
    "/admin/soundboard",
    "/admin/general-settings",
    "/admin/constants",
    "/admin/broadcasts",
    "/admin/live-notifications",
    "/admin/entrance-sounds",
    "/admin/automatic-shoutouts",
    "/admin/event-actions",
    "/admin/reward-scripts",
    "/admin/twitch-channel",
    "/admin/assets",
]

_FOCUS_IN_SHEET_OR_BROWSER_UI = " || ".join(
    [
        "document.querySelector('dialog[open]').contains(document.activeElement)",
        "document.activeElement === document.body",
    ]
)


def _fill(data: E2EData) -> None:
    """Something to show on every page."""
    data.add_clip("bonk", uploader="CoolViewer42")
    data.add_pending_clip("airhorn", uploader="NightOwl")
    data.add_pending_clip("mine", own=True)
    data.add_notification("Your clip !bonk was approved.")
    data.add_notification("Welcome!", hours_ago=30, read=True)
    data.database.add_static_command(name="discord", response="Join us: {DISCORD_LINK}")
    data.database.add_constant(name="DISCORD_LINK", text="https://discord.gg/example")
    data.database.add_broadcast(interval_seconds=900, message="Follow the channel!", alias_command=None)
    data.database.add_live_notification_channel(
        broadcaster_id="100", text_template="{broadcaster} is live!", target_channel="general"
    )
    data.database.add_entrance_sound(twitch_user_id="100", filename="bonk.wav")
    data.database.add_automatic_shoutout(twitch_user_id="200")
    data.database.add_raid_event_action(
        twitch_user_id="200",
        chat_message_to_send="Thanks, {raider_name}!",
        soundboard_clip_to_play="bonk",
        should_shoutout=True,
    )


@pytest.mark.parametrize("path", _PAGES)
def test_every_page_passes_axe(page: Page, data: E2EData, path: str) -> None:
    _fill(data)

    response = page.goto(path)

    assert response is not None and response.ok
    assert_accessible(page)


def test_skip_link_moves_to_the_content(page: Page, data: E2EData) -> None:
    page.goto("/admin/constants")

    page.keyboard.press("Tab")
    skip = page.get_by_role("link", name="Skip to content")
    expect(skip).to_be_focused()
    expect(skip).to_be_visible()
    page.keyboard.press("Enter")

    page.keyboard.press("Tab")
    focused_in_main = page.evaluate("document.querySelector('main').contains(document.activeElement)")
    assert focused_in_main


def test_edit_sheet_with_the_keyboard_only(page: Page, viewport: Viewport, data: E2EData) -> None:
    data.database.add_constant(name="DISCORD_LINK", text="https://discord.gg/example")
    page.goto("/admin/constants")

    edit = page.get_by_role("button", name="Edit {DISCORD_LINK}")
    edit.focus()
    page.keyboard.press("Enter")
    sheet = page.get_by_role("dialog", name="Edit {DISCORD_LINK}")
    expect(sheet).to_be_visible()
    # Tab never reaches the page behind the sheet (the rest of the page is inert; after the sheet's last control,
    # focus moves to the browser's own UI, where `activeElement` is the body).
    for _ in range(12):
        page.keyboard.press("Tab")
        assert page.evaluate(_FOCUS_IN_SHEET_OR_BROWSER_UI)

    page.keyboard.press("Escape")
    expect(sheet).to_be_hidden()
    expect(edit).to_be_focused()


def test_focus_is_visible(page: Page, data: E2EData) -> None:
    page.goto("/admin/")

    page.keyboard.press("Tab")
    page.keyboard.press("Tab")
    outline = page.evaluate("getComputedStyle(document.activeElement).outlineStyle")
    assert outline not in ("", "none")


def test_reduced_motion_turns_off_transitions(page: Page, data: E2EData) -> None:
    page.emulate_media(reduced_motion="reduce")
    page.goto("/admin/")

    duration = page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--cb-duration-standard')")
    assert duration.strip() in ("0ms", "0s")
