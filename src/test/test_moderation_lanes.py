"""Tests for the Lanes page of the moderator area (/moderation/lanes, #342): what it shows, clearing a lane, and the
broadcaster's limits."""

import asyncio
import json
from collections.abc import AsyncIterator
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_web_access
from chatbot2k.lanes import LaneDroppedError
from chatbot2k.lanes import LaneManager
from chatbot2k.lanes import RunMode
from chatbot2k.lanes import RunOrigin
from chatbot2k.lanes import RunSettings
from chatbot2k.lanes import lane_limits_of
from chatbot2k.moderation.reviews import ReviewBoard
from chatbot2k.routes import admin
from chatbot2k.routes import admin_reward_scripts
from chatbot2k.routes import commands as commands_routes
from chatbot2k.routes import moderation
from chatbot2k.routes import viewer
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from test.fake_twitch_rewards import FakeTwitchRewardsApi
from test.html_helpers import find_all_by_test_id
from test.web_access_fakes import moderator_access

_MODERATOR: Final = UserInfo(id="2", login="a_mod", display_name="A_Mod")
_HTMX: Final = {"HX-Request": "true"}
_QUEUE: Final = RunSettings(RunMode.QUEUE, "alerts")


class _AppState:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.review_board = ReviewBoard()
        self.lanes = LaneManager(lambda lane: lane_limits_of(database, lane))


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    database.add_script(command="alert", source_code="PRINT 1;", script_json="{}", stores=[])
    database.set_script_run_settings("alert", run_mode="queue", lane="alerts")
    database.add_script(command="sparkles", source_code="PRINT 1;", script_json="{}", stores=[])
    database.set_script_run_settings("sparkles", run_mode="drop_if_busy", lane="effects")
    database.add_script(command="hello", source_code="PRINT 1;", script_json="{}", stores=[])
    yield database


@pytest.fixture
def app_state(database: Database) -> _AppState:
    return _AppState(database)


def _app(app_state: _AppState, *, is_broadcaster: bool) -> FastAPI:
    app = FastAPI()
    app.include_router(moderation.router)
    app.include_router(admin.router)
    app.include_router(viewer.router)
    app.include_router(commands_routes.router)
    app.dependency_overrides[get_app_state] = lambda: app_state
    app.dependency_overrides[get_web_access] = moderator_access(_MODERATOR)
    if is_broadcaster:
        app.dependency_overrides[get_broadcaster_user] = lambda: _MODERATOR
    app.dependency_overrides[admin_reward_scripts.get_rewards_api] = FakeTwitchRewardsApi
    app.dependency_overrides[get_common_context] = lambda: CommonContext(
        bot_name="TestBot",
        author_name="Tester",
        copyright_year=2026,
        current_user=_MODERATOR,
        profile_image_url=None,
        is_broadcaster=is_broadcaster,
        pending_clips_count=0,
        unread_notifications_count=0,
        total_notifications_count=0,
    )
    return app


@pytest_asyncio.fixture
async def client(app_state: _AppState) -> AsyncIterator[httpx.AsyncClient]:
    transport: Final = httpx.ASGITransport(app=_app(app_state, is_broadcaster=False))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest_asyncio.fixture
async def broadcaster_client(app_state: _AppState) -> AsyncIterator[httpx.AsyncClient]:
    transport: Final = httpx.ASGITransport(app=_app(app_state, is_broadcaster=True))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


def _toast(response: httpx.Response) -> str:
    return json.loads(response.headers["HX-Trigger"])["toast"]["message"]


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


def _start(app_state: _AppState, name: str, user: str, release: asyncio.Event) -> "asyncio.Task[None]":
    async def work() -> None:
        await release.wait()

    return asyncio.create_task(app_state.lanes.run(_QUEUE, RunOrigin(name, "Event: follow", user), work))


@pytest.mark.asyncio
async def test_the_page_lists_the_lanes_of_the_scripts(client: httpx.AsyncClient) -> None:
    response: Final = await client.get("/moderation/lanes")

    assert response.status_code == 200
    lanes: Final = find_all_by_test_id(response.text, "lane")
    assert [lane["data-lane"] for lane in lanes] == ["alerts", "effects"]
    assert "alert (Queue)" in response.text
    assert "sparkles (Drop if busy)" in response.text
    assert len(find_all_by_test_id(response.text, "lane-idle")) == 2
    assert 'data-events-url="/moderation/lanes/events"' in response.text
    assert "No runs were dropped since the bot started." in response.text
    # Moderators see the limits, but only the broadcaster changes them.
    limits: Final = find_all_by_test_id(response.text, "lane-limits-item")
    assert [item["data-lane"] for item in limits] == ["alerts", "effects"]
    assert "At most 20 waiting runs, each for at most 300 seconds (the defaults)." in " ".join(response.text.split())
    assert "Save limits" not in response.text


@pytest.mark.asyncio
async def test_the_page_shows_what_runs_and_waits_and_a_moderator_clears_the_lane(
    client: httpx.AsyncClient, app_state: _AppState, database: Database
) -> None:
    release: Final = asyncio.Event()
    running: Final = _start(app_state, "alert", "Alice", release)
    await _settle()
    waiting: Final = _start(app_state, "alert", "Bob", release)
    await _settle()

    content: Final = await client.get("/moderation/lanes/content")
    (running_card,) = find_all_by_test_id(content.text, "lane-running")
    assert running_card["data-run"] == str(app_state.lanes.view("alerts").running.id)  # type: ignore[union-attr]
    assert "Alice" in content.text
    (waiting_card,) = find_all_by_test_id(content.text, "lane-waiting-item")
    assert waiting_card["data-run"] == str(app_state.lanes.view("alerts").waiting[0].id)

    response: Final = await client.post("/moderation/lanes/clear", data={"lane": "alerts"}, headers=_HTMX)

    assert response.status_code == 200
    assert _toast(response) == "Lane “alerts” cleared: 1 waiting run dropped and the running run cancelled."
    for task in (running, waiting):
        with pytest.raises(LaneDroppedError):
            await task
    after: Final = await client.get("/moderation/lanes/content")
    assert find_all_by_test_id(after.text, "lane-running") == []
    assert len(find_all_by_test_id(after.text, "lanes-dropped-item")) == 2
    assert "Cancelled: the lane “alerts” was cleared." in after.text
    activities: Final = database.get_recent_moderator_activities(limit=5)
    assert [activity.description for activity in activities] == ["cleared the lane “alerts”"]


@pytest.mark.asyncio
async def test_clearing_an_idle_lane_says_so(client: httpx.AsyncClient) -> None:
    response: Final = await client.post("/moderation/lanes/clear", data={"lane": "alerts"}, headers=_HTMX)

    assert response.status_code == 200
    assert _toast(response) == "Nothing runs or waits in the lane “alerts”."


@pytest.mark.asyncio
async def test_the_broadcaster_changes_the_limits_of_a_lane(
    broadcaster_client: httpx.AsyncClient, database: Database
) -> None:
    page: Final = await broadcaster_client.get("/moderation/lanes")
    assert page.text.count("Save limits") == 2

    invalid: Final = await broadcaster_client.post(
        "/moderation/lanes/limits",
        data={"lane": "alerts", "max_waiting_runs": "0", "max_age_seconds": "60"},
        headers=_HTMX,
    )
    assert invalid.status_code == 422
    assert "Enter a whole number of at least 1." in invalid.text
    assert database.get_lane_limits("alerts") is None

    saved: Final = await broadcaster_client.post(
        "/moderation/lanes/limits",
        data={"lane": "alerts", "max_waiting_runs": "5", "max_age_seconds": "60"},
        headers=_HTMX,
    )
    assert saved.status_code == 200
    assert _toast(saved) == "Limits of the lane “alerts” saved."
    limits: Final = lane_limits_of(database, "alerts")
    assert (limits.max_waiting_runs, limits.max_age_seconds) == (5, 60)

    bad_name: Final = await broadcaster_client.post(
        "/moderation/lanes/limits",
        data={"lane": "Not a lane!", "max_waiting_runs": "5", "max_age_seconds": "60"},
        headers=_HTMX,
    )
    assert bad_name.status_code == 400


@pytest.mark.asyncio
async def test_the_admin_workspace_has_its_own_page(broadcaster_client: httpx.AsyncClient) -> None:
    response: Final = await broadcaster_client.get("/admin/lanes")

    assert response.status_code == 200
    # In the admin layout and navigation (sidebar and "More" sheet), with the entry marked (#495).
    assert 'aria-label="Admin sections"' in response.text
    assert 'aria-label="Moderator sections"' not in response.text
    assert response.text.count('href="/admin/lanes" aria-current="page"') == 2
    # The same content and live updates as the moderators' page, and the broadcaster's limits.
    assert [lane["data-lane"] for lane in find_all_by_test_id(response.text, "lane")] == ["alerts", "effects"]
    assert 'data-events-url="/moderation/lanes/events"' in response.text
    assert 'hx-get="/moderation/lanes/content"' in response.text
    assert response.text.count("Save limits") == 2

    moderators_page: Final = await broadcaster_client.get("/moderation/lanes")
    assert 'aria-label="Moderator sections"' in moderators_page.text
    assert 'aria-label="Admin sections"' not in moderators_page.text


@pytest.mark.asyncio
async def test_without_htmx_the_forms_lead_back_to_the_page_they_were_sent_from(
    broadcaster_client: httpx.AsyncClient,
) -> None:
    from_admin: Final = {"Referer": "http://test/admin/lanes"}
    limits: Final = {"lane": "alerts", "max_waiting_runs": "5", "max_age_seconds": "60"}

    cleared: Final = await broadcaster_client.post(
        "/moderation/lanes/clear", data={"lane": "alerts"}, headers=from_admin
    )
    assert cleared.status_code == 303
    assert cleared.headers["location"].endswith("/admin/lanes")
    saved: Final = await broadcaster_client.post("/moderation/lanes/limits", data=limits, headers=from_admin)
    assert saved.headers["location"].endswith("/admin/lanes")

    from_moderation: Final = await broadcaster_client.post("/moderation/lanes/clear", data={"lane": "alerts"})
    assert from_moderation.headers["location"].endswith("/moderation/lanes")
