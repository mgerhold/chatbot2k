"""End-to-end tests for the admin page "Event Log" (#339): the latest Twitch events, filtered by kind, new events
appearing without reloading the page, and replays (#343)."""

import asyncio
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from typing import Final

import pytest
from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.database.tables import TwitchEventScriptRun
from chatbot2k.event_log import record_of_event
from chatbot2k.scripting_engine.compiler import CompileError
from chatbot2k.scripting_engine.compiler import compile_script
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.twitch_events.models import CheerEvent
from chatbot2k.twitch_events.models import FollowEvent
from chatbot2k.twitch_events.models import TwitchEvent
from chatbot2k.twitch_events.models import TwitchUser
from chatbot2k.twitch_events.parsing import parse_notification
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from e2e.helpers import assert_accessible
from e2e.server import E2EAppState

_AT: Final = datetime(2026, 12, 21, 20, 0, tzinfo=UTC)
_BROADCASTER: Final = TwitchUser(user_id="1", login="streamer", display_name="Streamer")
_VIEWER: Final = TwitchUser(user_id="100", login="viewer", display_name="Viewer")


def _in_server(state: E2EAppState, function: Callable[[], None]) -> None:
    """Runs the function in the server's event loop (the change signal lives there)."""
    assert state.server_loop is not None

    async def run() -> None:
        function()

    asyncio.run_coroutine_threadsafe(run(), state.server_loop).result(timeout=5)


def _record(state: E2EAppState, event: TwitchEvent) -> None:
    def record_it() -> None:
        state.database.add_twitch_event(record_of_event(event))
        state.twitch_event_changes.notify()

    _in_server(state, record_it)


def _follow(message_id: str) -> FollowEvent:
    return FollowEvent(message_id=message_id, timestamp=_AT, broadcaster=_BROADCASTER, user=_VIEWER, followed_at=_AT)


def _cheer(message_id: str, bits: int) -> CheerEvent:
    return CheerEvent(
        message_id=message_id,
        timestamp=_AT,
        broadcaster=_BROADCASTER,
        user=_VIEWER,
        bits=bits,
        message="Cheer100 great stream",
        is_anonymous=False,
    )


@pytest.mark.usefixtures("data")
def test_events_show_up_live_and_can_be_filtered(page: Page, e2e_state: E2EAppState) -> None:
    _record(e2e_state, _follow("follow-1"))
    page.goto("/admin/event-log")
    expect(page.get_by_role("heading", name="Event Log", level=1)).to_be_visible()
    live = page.get_by_test_id("events-live")
    expect(live.get_by_test_id("event")).to_have_count(1)
    expect(live.get_by_test_id("event")).to_contain_text("Viewer followed")
    assert_accessible(page)

    _record(e2e_state, _cheer("cheer-1", 100))

    expect(live.get_by_test_id("event")).to_have_count(2)
    expect(live.get_by_test_id("event").first).to_contain_text("Viewer cheered 100 bits")
    expect(live.get_by_test_id("event").first).to_contain_text("Cheer100 great stream")

    page.get_by_label("Kind of event").select_option("follow")

    expect(page).to_have_url("/admin/event-log?kind=follow")
    expect(live.get_by_test_id("event")).to_have_count(1)
    expect(live.get_by_test_id("event")).to_have_attribute("data-kind", "follow")

    # New events keep the filter.
    _record(e2e_state, _cheer("cheer-2", 5))
    _record(e2e_state, _follow("follow-2"))
    expect(live.get_by_test_id("event")).to_have_count(2)
    for event in live.get_by_test_id("event").all():
        expect(event).to_have_attribute("data-kind", "follow")

    page.get_by_label("Kind of event").select_option("raid")
    expect(live.get_by_text("No events of this kind")).to_be_visible()

    page.reload()
    expect(page.get_by_label("Kind of event")).to_have_value("raid")


@pytest.mark.usefixtures("data")
def test_the_navigation_leads_to_the_event_log(page: Page) -> None:
    page.set_viewport_size({"width": 1280, "height": 800})
    page.goto("/admin/")
    page.get_by_role("navigation", name="Admin sections").get_by_role("link", name="Event Log").click()

    expect(page).to_have_url("/admin/event-log")
    expect(page.get_by_text("No events yet")).to_be_visible()


@pytest.mark.usefixtures("data")
def test_the_event_scripts_outcome_is_shown(page: Page, e2e_state: E2EAppState) -> None:
    def record_with_runs() -> None:
        e2e_state.database.add_twitch_event(record_of_event(_cheer("cheer-1", 100)))
        e2e_state.database.set_twitch_event_outcome("cheer-1", "failed")
        e2e_state.database.add_event_script_run(
            TwitchEventScriptRun(
                message_id="cheer-1", script_name="thanks", started_at=_AT, finished_at=_AT, output="Thanks, Viewer!"
            )
        )
        e2e_state.database.add_event_script_run(
            TwitchEventScriptRun(
                message_id="cheer-1",
                script_name="broken",
                started_at=_AT,
                finished_at=_AT,
                error="Events have no field 'nope'.",
                error_line=2,
            )
        )
        e2e_state.twitch_event_changes.notify()

    _in_server(e2e_state, record_with_runs)
    page.goto("/admin/event-log")

    event = page.get_by_test_id("event")
    expect(event.get_by_test_id("event-outcome")).to_have_text("A script failed")
    runs = event.get_by_role("list", name="Event scripts").get_by_role("listitem")
    expect(runs).to_have_count(2)
    expect(runs.first).to_contain_text("thanks ran")
    expect(runs.first).to_contain_text("Output: Thanks, Viewer!")
    expect(runs.last).to_contain_text("broken failed in line 2")
    assert_accessible(page)


_REPLAY_ALERT: Final = "PRINT 'chat_send'('Welcome, ' + 'event_user'() + '!');\nPRINT 'done';"


@pytest.mark.usefixtures("data")
def test_a_late_event_is_replayed_after_confirming(page: Page, e2e_state: E2EAppState) -> None:
    e2e_state.database.store_configuration_setting(ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT, "5")
    assert e2e_state.server_loop is not None
    compiled = asyncio.run_coroutine_threadsafe(
        compile_script("welcome", _REPLAY_ALERT, TriggerKind.EVENT, e2e_state),  # type: ignore[arg-type]
        e2e_state.server_loop,
    ).result(timeout=5)
    assert not isinstance(compiled, CompileError)
    e2e_state.database.add_event_script(
        name="welcome",
        source_code=_REPLAY_ALERT,
        script_json=compiled.script_json,
        stores=compiled.stores,
        event_kinds=["follow"],
    )
    follow = parse_notification(
        subscription_type="channel.follow",
        subscription_version="2",
        message_id="follow-late",
        timestamp=_AT,
        event={
            "user_id": _VIEWER.user_id,
            "user_login": _VIEWER.login,
            "user_name": _VIEWER.display_name,
            "broadcaster_user_id": _BROADCASTER.user_id,
            "broadcaster_user_login": _BROADCASTER.login,
            "broadcaster_user_name": _BROADCASTER.display_name,
            "followed_at": _AT.isoformat(),
        },
    )

    def record_late() -> None:
        e2e_state.database.add_twitch_event(record_of_event(follow))
        e2e_state.database.set_twitch_event_outcome("follow-late", "skipped (late)")
        e2e_state.twitch_event_changes.notify()

    _in_server(e2e_state, record_late)
    e2e_state.use_event_script_handler()
    page.goto("/admin/event-log")
    event = page.get_by_test_id("event")
    expect(event.get_by_test_id("event-outcome")).to_have_text("Skipped (late)")

    # Cancelling runs nothing.
    event.get_by_role("button", name="Replay: Viewer followed").click()
    dialog = page.get_by_role("dialog", name="Replay this event?")
    expect(dialog).to_contain_text("welcome")
    expect(dialog).to_contain_text("real effects")
    assert_accessible(page)
    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_be_hidden()
    assert e2e_state.sent_chat_messages == []

    event.get_by_role("button", name="Replay: Viewer followed").click()
    dialog.get_by_role("button", name="Replay").click()
    expect(page.get_by_role("status").filter(has_text="Replaying the event")).to_be_visible()
    expect(event.get_by_test_id("event-outcome")).to_have_text("Scripts ran")
    expect(event.get_by_test_id("event-script-run")).to_contain_text("Output: done")
    assert e2e_state.sent_chat_messages == ["Welcome, Viewer!"]
    # The runs are marked as a replay (#418).
    replay = event.get_by_test_id("event-replay")
    expect(replay).to_contain_text("Replay")
    expect(replay.get_by_test_id("event-script-run")).to_contain_text("Output: done")
    assert_accessible(page)
