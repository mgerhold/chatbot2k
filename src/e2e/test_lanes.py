"""End-to-end tests for the lanes and run modes of scripts (#342): the editors' Lane field, and the Lanes page (live
runs, clearing a lane, the broadcaster's limits)."""

import asyncio
import re
from collections.abc import Callable
from collections.abc import Coroutine
from typing import Any
from typing import Final

import pytest
from playwright.sync_api import Locator
from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.lanes import LaneDroppedError
from chatbot2k.lanes import RunMode
from chatbot2k.lanes import RunOrigin
from chatbot2k.lanes import RunSettings
from chatbot2k.types.user_info import DiscordUserInfo
from chatbot2k.types.user_info import LoginPlatform
from chatbot2k.types.user_info import UserInfo
from chatbot2k.types.user_info import Viewer
from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.helpers import dismiss_toasts
from e2e.server import E2EAppState

_COUNTER: Final = 'store count: Int = 0;\nfunction main() {\n    count += 1;\n    chat.reply("{count}");\n}\n'
_QUEUE: Final = RunSettings(RunMode.QUEUE, "alerts")


def _in_server[T](state: E2EAppState, coroutine: Coroutine[Any, Any, T]) -> T:
    """Runs the coroutine in the server's event loop (the lanes live there)."""
    assert state.server_loop is not None
    return asyncio.run_coroutine_threadsafe(coroutine, state.server_loop).result(timeout=5)


class _Runs:
    """Runs in the lane "alerts" that last until the test ends them, started in the server's event loop."""

    def __init__(self, state: E2EAppState) -> None:
        self._state: Final = state
        self._release: asyncio.Event | None = None
        self.outcomes: list[str] = []

    def start(self, script_name: str, user: str) -> None:
        async def start() -> None:
            if self._release is None:
                self._release = asyncio.Event()
            release: Final = self._release

            async def work() -> None:
                await release.wait()

            async def run() -> None:
                try:
                    await self._state.lanes.run(_QUEUE, RunOrigin(script_name, "Event: follow", user), work)
                    self.outcomes.append("ran")
                except LaneDroppedError as e:
                    self.outcomes.append(str(e))

            asyncio.get_running_loop().create_task(run())

        _in_server(self._state, start())

    def end(self) -> None:
        async def end() -> None:
            if self._release is not None:
                self._release.set()

        _in_server(self._state, end())


def _add_script_in_lane(data: E2EData, name: str, mode: str = "queue", lane: str = "alerts") -> None:
    data.database.add_script(command=name, source_code="PRINT 1;", script_json="{}", stores=[])
    data.database.set_script_run_settings(name, run_mode=mode, lane=lane)


def test_the_editor_sets_the_lane_and_run_mode_of_a_script(page: Page, data: E2EData) -> None:
    _add_script_in_lane(data, "alert")
    page.goto("/admin/scripts/command/new")
    editor = page.get_by_test_id("command-script-editor")
    editor.get_by_label("Chat command").fill("!counter")
    editor.get_by_label("Script", exact=True).fill(_COUNTER)
    settings = editor.get_by_test_id("script-run-settings")
    expect(settings.get_by_label("Run mode")).to_have_value("parallel")
    assert_accessible(page)

    # A queue needs a lane.
    settings.get_by_label("Run mode").select_option("queue")
    editor.get_by_role("button", name="Add command").click()
    expect(settings.get_by_text("Enter the lane, e.g. alerts.")).to_be_visible()
    assert_accessible(page)

    settings.get_by_label("Lane").fill("alerts")
    editor.get_by_role("button", name="Add command").click()
    expect(page).to_have_url(re.compile(r"/admin/scripts/command/edit\?name=counter$"))
    expect(page.get_by_role("status").filter(has_text="!counter added.")).to_be_visible()
    settings = page.get_by_test_id("script-run-settings")
    expect(settings.get_by_label("Run mode")).to_have_value("queue")
    expect(settings.get_by_label("Lane")).to_have_value("alerts")
    script = data.database.get_script("counter")
    assert script is not None
    assert (script.run_mode, script.lane) == ("queue", "alerts")

    # Back to parallel: the lane goes (the hidden field isn't sent, #494).
    settings.get_by_label("Run mode").select_option("parallel")
    expect(settings.get_by_label("Lane")).to_be_hidden()
    page.get_by_role("button", name="Save command").click()
    expect(page.get_by_role("status").filter(has_text="!counter saved.")).to_be_visible()
    script = data.database.get_script("counter")
    assert script is not None
    assert (script.run_mode, script.lane) == ("parallel", None)


def _open_command_editor(page: Page, data: E2EData) -> tuple[Locator, str]:
    page.goto("/admin/scripts/command/new")
    editor = page.get_by_test_id("command-script-editor")
    editor.get_by_label("Chat command").fill("!counter")
    editor.get_by_label("Script", exact=True).fill(_COUNTER)
    return editor, "Add command"


def _open_event_editor(page: Page, data: E2EData) -> tuple[Locator, str]:
    page.goto("/admin/scripts/event/new")
    editor = page.get_by_test_id("event-script-editor")
    editor.get_by_label("Name").fill("cheer_alert")
    editor.get_by_label("Cheers").check()
    editor.get_by_label("Script", exact=True).fill('function main() {\n    chat.send("Thanks!");\n}\n')
    return editor, "Add event script"


def _open_reward_editor(page: Page, data: E2EData) -> tuple[Locator, str]:
    # Twitch's consent page sends the browser straight back (see `E2ETwitchOAuth`).
    page.goto("/admin/twitch-channel/connect")
    expect(page).to_have_url("/admin/twitch-channel?result=connected")
    page.goto("/admin/reward-scripts/new")
    editor = page.get_by_test_id("reward-script-editor")
    editor.get_by_label("Title").fill("Hydrate!")
    editor.get_by_label("Cost (channel points)").fill("100")
    editor.get_by_label("Script", exact=True).fill("function main() ~> Decision {\n    Decision::Fulfill\n}\n")
    return editor, "Add reward"


@pytest.mark.parametrize("open_editor", [_open_command_editor, _open_event_editor, _open_reward_editor])
def test_the_lane_field_follows_the_run_mode(
    page: Page, data: E2EData, open_editor: Callable[[Page, E2EData], tuple[Locator, str]]
) -> None:
    editor, add_label = open_editor(page, data)
    settings = editor.get_by_test_id("script-run-settings")
    run_mode = settings.get_by_label("Run mode")
    lane = settings.get_by_label("Lane")

    # Parallel runs are in no lane: no lane field, and the help text says why.
    expect(run_mode).to_have_value("parallel")
    expect(run_mode).to_have_accessible_description(re.compile("Parallel runs are in no lane"))
    expect(lane).to_be_hidden()
    assert_accessible(page)

    # Queue needs a lane: the field appears, required (not "optional").
    run_mode.select_option("queue")
    expect(lane).to_be_visible()
    expect(lane).to_be_editable()
    expect(lane).to_have_attribute("required", "")
    expect(settings.get_by_text("(optional)")).to_have_count(0)
    expect(run_mode).to_have_accessible_description(re.compile("a run waits until the runs before it"))
    assert_accessible(page)

    # The server still validates: no lane, no script.
    editor.get_by_role("button", name=add_label).click()
    settings = page.get_by_test_id("script-run-settings")
    expect(settings.get_by_text("Enter the lane, e.g. alerts.")).to_be_visible()
    expect(settings.get_by_label("Run mode")).to_have_value("queue")
    expect(settings.get_by_label("Lane")).to_have_attribute("required", "")

    # Drop if busy needs one too; back to Parallel, the field goes again.
    settings.get_by_label("Run mode").select_option("drop_if_busy")
    expect(settings.get_by_label("Lane")).to_be_visible()
    expect(settings.get_by_label("Run mode")).to_have_accessible_description(
        re.compile("a run is dropped while the lane is busy")
    )
    settings.get_by_label("Run mode").select_option("parallel")
    expect(settings.get_by_label("Lane")).to_be_hidden()
    expect(settings.get_by_label("Lane")).to_be_disabled()


# The moderators' page, and the admin workspace's own page (#495) with the same live content.
@pytest.mark.parametrize("path", ["/moderation/lanes", "/admin/lanes"])
def test_the_lanes_page_shows_the_runs_live_and_clears_a_lane(
    page: Page, data: E2EData, e2e_state: E2EAppState, path: str
) -> None:
    _add_script_in_lane(data, "alert")
    page.goto(path)
    expect(page.get_by_role("heading", name="Lanes", level=1)).to_be_visible()
    lane = page.get_by_test_id("lane")
    expect(lane).to_have_count(1)
    expect(lane).to_contain_text("alert (Queue)")
    expect(lane.get_by_test_id("lane-idle")).to_be_visible()
    expect(lane.get_by_role("button", name="Clear the lane alerts")).to_be_disabled()
    assert_accessible(page)

    runs: Final = _Runs(e2e_state)
    runs.start("alert", "Alice")
    runs.start("alert", "Bob")
    expect(lane.get_by_test_id("lane-running")).to_contain_text("Alice")
    expect(lane.get_by_test_id("lane-waiting-item")).to_contain_text("Bob")
    expect(lane.get_by_test_id("lane-waiting-count")).to_have_text("1 waiting")
    assert_accessible(page)

    lane.get_by_role("button", name="Clear the lane alerts").click()
    expect(
        page.get_by_role("status").filter(
            has_text="Lane “alerts” cleared: 1 waiting run dropped and the running run cancelled."
        )
    ).to_be_visible()
    expect(lane.get_by_test_id("lane-idle")).to_be_visible()
    dropped = page.get_by_test_id("lanes-dropped-item")
    expect(dropped).to_have_count(2)
    expect(dropped.filter(has_text="Bob")).to_contain_text("Dropped: the lane “alerts” was cleared.")
    expect(dropped.filter(has_text="Alice")).to_contain_text("Cancelled: the lane “alerts” was cleared.")
    runs.end()
    assert sorted(runs.outcomes) == [
        "Cancelled: the lane “alerts” was cleared.",
        "Dropped: the lane “alerts” was cleared.",
    ]
    activities = data.database.get_recent_moderator_activities(limit=5)
    assert [activity.description for activity in activities] == ["cleared the lane “alerts”"]


def test_the_broadcaster_changes_the_limits_of_a_lane(page: Page, data: E2EData) -> None:
    _add_script_in_lane(data, "alert")
    page.goto("/admin/lanes")
    limits = page.get_by_test_id("lane-limits-item")
    expect(limits).to_have_count(1)
    expect(limits.get_by_label("Waiting runs")).to_have_value("20")
    expect(limits.get_by_label("Maximum wait (seconds)")).to_have_value("300")

    limits.get_by_label("Waiting runs").fill("0")
    limits.get_by_role("button", name="Save the limits of alerts").click()
    expect(limits.get_by_text("Enter a whole number of at least 1.")).to_be_visible()
    assert_accessible(page)

    limits.get_by_label("Waiting runs").fill("5")
    limits.get_by_label("Maximum wait (seconds)").fill("60")
    limits.get_by_role("button", name="Save the limits of alerts").click()
    expect(page.get_by_role("status").filter(has_text="Limits of the lane “alerts” saved.")).to_be_visible()
    dismiss_toasts(page)
    saved = data.database.get_lane_limits("alerts")
    assert saved is not None
    assert (saved.max_waiting_runs, saved.max_age_seconds) == (5, 60)


@pytest.fixture
def moderator(e2e_state: E2EAppState, data: E2EData) -> None:
    """Signed in as a moderator (after `data`, which resets the state)."""
    e2e_state.viewer = Viewer(
        logged_in_with=LoginPlatform.DISCORD,
        twitch=UserInfo(id="7", login="a_mod", display_name="A_Mod"),
        discord=DiscordUserInfo(id="70", username="a_mod", display_name="A Mod"),
    )
    e2e_state.is_viewer_a_moderator = True


@pytest.mark.usefixtures("moderator")
def test_moderators_see_the_limits_but_dont_change_them(page: Page, data: E2EData) -> None:
    _add_script_in_lane(data, "sparkles", mode="drop_if_busy", lane="effects")
    page.goto("/moderation/")
    page.get_by_role("link", name="Lanes").first.click()
    expect(page).to_have_url("/moderation/lanes")
    expect(page.get_by_test_id("lane")).to_contain_text("sparkles (Drop if busy)")
    limits = page.get_by_test_id("lane-limits-item")
    expect(limits).to_contain_text("At most 20 waiting runs, each for at most 300 seconds (the defaults).")
    expect(limits.get_by_role("button")).to_have_count(0)
    assert_accessible(page)
