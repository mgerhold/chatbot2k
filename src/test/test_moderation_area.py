"""Tests for the moderator area (#320): the dashboard, the actions moderators share with the broadcaster (recorded with
who did them), and the permission of every route: moderators can't open the broadcaster's pages, everybody else can't
open the moderators'."""

import asyncio
import re
from collections.abc import AsyncIterator
from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from http import HTTPStatus
from pathlib import Path
from types import SimpleNamespace
from typing import Final
from typing import cast
from unittest.mock import AsyncMock
from uuid import UUID
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k import dependencies
from chatbot2k.database.engine import Database
from chatbot2k.database.tables import RewardRedemption
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_current_user
from chatbot2k.dependencies import get_current_viewer
from chatbot2k.dependencies import get_moderator_user
from chatbot2k.models.soundboard_state_event import SoundboardStateEvent
from chatbot2k.moderation.reviews import ReviewBoard
from chatbot2k.moderator_activity import Moderator
from chatbot2k.moderator_activity import record_moderator_activity
from chatbot2k.routes import admin
from chatbot2k.routes import admin_reward_scripts
from chatbot2k.routes import commands as commands_routes
from chatbot2k.routes import moderation
from chatbot2k.routes import viewer
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import DiscordUserInfo
from chatbot2k.types.user_info import LoginPlatform
from chatbot2k.types.user_info import UserInfo
from chatbot2k.types.user_info import Viewer
from chatbot2k.utils.changes import ChangeSignal
from test.fake_twitch_rewards import FakeTwitchRewardsApi
from test.html_helpers import find_all_by_test_id
from test.tts_fakes import RecordingPlayer

_MODERATOR: Final = UserInfo(id="2", login="a_mod", display_name="A_Mod")
_HTMX: Final = {"HX-Request": "true"}


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def reset_entrance_sounds_session(self) -> None:
        self.calls.append("entrance sounds")

    def reset_automatic_shoutouts_session(self) -> None:
        self.calls.append("automatic shoutouts")


class _AppState:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.config = SimpleNamespace(twitch_channel="streamer", smtp_settings=None)
        self.review_board = ReviewBoard()
        self.recording = RecordingPlayer()
        self.tts_player = self.recording.player
        self.is_soundboard_enabled = True
        self.entrance_sound_handler = _Recorder()
        self.automatic_shoutout_handler = self.entrance_sound_handler
        self.soundboard_state_event_queues: dict[UUID, asyncio.Queue[SoundboardStateEvent]] = {}
        self.redemption_changes = ChangeSignal()
        self.twitch_event_changes = ChangeSignal()
        self.is_shutting_down = asyncio.Event()

    @property
    def command_handlers(self) -> list[SimpleNamespace]:
        return [SimpleNamespace(name=command.name) for command in self.database.get_soundboard_commands()]

    def reload_command_handlers(self) -> None:
        pass


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


@pytest.fixture
def app_state(database: Database) -> _AppState:
    return _AppState(database)


def _refuse() -> UserInfo:
    raise HTTPException(status_code=HTTPStatus.FORBIDDEN, detail="Broadcaster access required")


@pytest.fixture
def client(app_state: _AppState) -> TestClient:
    """Signed in as a moderator (not the broadcaster)."""
    app = FastAPI()
    app.include_router(moderation.router)
    app.include_router(admin.router)
    app.include_router(viewer.router)
    app.include_router(commands_routes.router)
    app.dependency_overrides[get_app_state] = lambda: app_state
    app.dependency_overrides[get_moderator_user] = lambda: _MODERATOR
    app.dependency_overrides[get_broadcaster_user] = _refuse
    app.dependency_overrides[admin_reward_scripts.get_rewards_api] = FakeTwitchRewardsApi
    app.dependency_overrides[get_common_context] = lambda: CommonContext(
        bot_name="TestBot",
        author_name="Tester",
        copyright_year=2026,
        current_user=_MODERATOR,
        profile_image_url=None,
        is_broadcaster=False,
        is_moderator=True,
        pending_clips_count=len(app_state.database.get_all_pending_soundboard_clips()),
        unread_notifications_count=0,
        total_notifications_count=0,
    )
    return TestClient(app, follow_redirects=False)


def _activities(database: Database) -> list[tuple[str, str, str]]:
    return [
        (activity.moderator_name, activity.source, activity.description)
        for activity in reversed(database.get_recent_moderator_activities(limit=50))
    ]


def _add_clip(database: Database, name: str) -> int:
    database.add_pending_soundboard_clip(
        name=name,
        filename=f"{name}.mp3",
        uploader_twitch_id="100",
        uploader_twitch_login="viewer",
        uploader_twitch_display_name="Viewer",
        may_persist_uploader_info=True,
    )
    clip_id: Final = next(clip.id for clip in database.get_all_pending_soundboard_clips() if clip.name == name)
    assert clip_id is not None
    return clip_id


def test_the_dashboard_has_the_live_controls(client: TestClient) -> None:
    response: Final = client.get("/moderation/")

    assert response.status_code == 200
    assert "Live controls" in response.text
    assert find_all_by_test_id(response.text, "soundboard-switch")[0]["data-url"] == "/moderation/soundboard/enabled"
    assert "checked" in find_all_by_test_id(response.text, "tts-switch")[0]
    assert 'href="/moderation/pending-clips"' in response.text
    assert 'href="/moderation/tts"' in response.text
    assert "/moderation/entrance-sounds/reset-session?return_to=moderation" in response.text
    assert "No redemptions yet" in response.text
    assert "Nothing yet" in response.text
    # The menu entry (account menu), and no way into the broadcaster's area.
    assert find_all_by_test_id(response.text, "moderation-menu-item")
    assert 'href="/admin/"' not in response.text


def _add_failed_redemption(database: Database) -> None:
    database.add_reward_redemption(
        RewardRedemption(
            id="redemption-1",
            twitch_reward_id="reward-1",
            reward_script_id=None,
            reward_title="Read my message",
            cost=100,
            user_id="100",
            user_login="viewer",
            user_display_name="Viewer",
            user_input="Hello stream",
            redeemed_at=datetime(2026, 12, 20, 20, 0, tzinfo=UTC),
            status="fulfilled",
            error="The script failed in line 3.",
            review_reason="“stream” might be a spoiler",
            review_decision="allowed",
            review_decided_by="A_Mod",
        )
    )


def test_the_dashboard_shows_who_did_what_and_the_redemptions(client: TestClient, database: Database) -> None:
    record_moderator_activity(database, Moderator.in_chat("Other_Mod"), "turned TTS off")
    _add_failed_redemption(database)

    response: Final = client.get("/moderation/")

    [activity] = find_all_by_test_id(response.text, "moderator-activity")
    assert activity is not None
    assert "Other_Mod</span> turned TTS off" in response.text
    assert "in chat" in response.text
    assert len(find_all_by_test_id(response.text, "redemption")) == 1
    assert "— allowed by A_Mod." in response.text
    # Script errors are for the broadcaster.
    assert "The script failed" not in response.text


def test_the_redemptions_reload_live(client: TestClient, database: Database) -> None:
    dashboard: Final = client.get("/moderation/")
    (live,) = find_all_by_test_id(dashboard.text, "redemptions-live")
    assert live["data-events-url"] == "/moderation/redemptions/events"
    assert live["hx-get"] == "/moderation/redemptions"
    assert "data-announce-new" in live
    _add_failed_redemption(database)

    only_the_list: Final = client.get("/moderation/redemptions", headers=_HTMX)

    assert "<html" not in only_the_list.text
    (redemption,) = find_all_by_test_id(only_the_list.text, "redemption")
    assert redemption["data-announcement"] == "Viewer redeemed Read my message"
    assert "The script failed" not in only_the_list.text


@pytest.mark.asyncio
async def test_the_events_say_when_a_redemption_changed(app_state: _AppState) -> None:
    request: Final = SimpleNamespace(is_disconnected=AsyncMock(return_value=False))
    response: Final = await moderation.redemption_events(request, app_state)  # type: ignore[arg-type]
    events: Final = cast(AsyncIterator[bytes], response.body_iterator)

    async def first_event() -> bytes:
        return await anext(events)

    next_event: Final = asyncio.create_task(first_event())
    await asyncio.sleep(0.05)
    app_state.redemption_changes.notify()

    assert await asyncio.wait_for(next_event, timeout=2) == b"event: message\r\ndata: changed\r\n\r\n"
    app_state.is_shutting_down.set()


def test_held_texts_are_counted_in_the_navigation(client: TestClient, app_state: _AppState) -> None:
    async def hold() -> None:
        waiting = asyncio.create_task(app_state.review_board.wait("redemption-1", timeout_seconds=5))
        await asyncio.sleep(0)
        assert app_state.review_board.is_waiting("redemption-1")
        app_state.database.add_reward_redemption(
            RewardRedemption(
                id="redemption-1",
                twitch_reward_id="reward-1",
                reward_script_id=None,
                reward_title="Read my message",
                cost=100,
                user_id="100",
                user_login="viewer",
                user_display_name="Viewer",
                user_input="spoiler",
                redeemed_at=datetime(2026, 12, 20, 20, 0, tzinfo=UTC),
                status="held",
            )
        )
        response = await asyncio.to_thread(client.get, "/moderation/")
        assert "1 text waits for a moderator" in response.text
        assert find_all_by_test_id(response.text, "held-texts-badge")
        app_state.review_board.withdraw("redemption-1")
        await waiting

    asyncio.run(hold())


def test_a_moderator_reviews_clips_on_their_own_page(client: TestClient, database: Database) -> None:
    approved: Final = _add_clip(database, "airhorn")
    rejected: Final = _add_clip(database, "boo")

    page: Final = client.get("/moderation/pending-clips")
    assert page.status_code == 200
    assert "Moderators / Clip review" in page.text
    assert 'aria-label="Moderator sections"' in page.text
    assert len(find_all_by_test_id(page.text, "pending-clip")) == 2

    assert (
        client.post(
            f"/moderation/pending-clips/approve/{approved}", data={"command_name": "horn"}, headers=_HTMX
        ).status_code
        == 200
    )
    assert client.post(f"/moderation/pending-clips/reject/{rejected}", headers=_HTMX).status_code == 200

    assert [command.name for command in database.get_soundboard_commands()] == ["horn"]
    assert _activities(database) == [
        ("A_Mod", "web", "approved the clip !horn (suggested as !airhorn)"),
        ("A_Mod", "web", "rejected the clip !boo"),
    ]


def test_the_live_controls_record_who_used_them(client: TestClient, app_state: _AppState, database: Database) -> None:
    assert client.post("/moderation/soundboard/enabled", json={"is_enabled": False}).status_code == 200
    assert not app_state.is_soundboard_enabled
    reset: Final = client.post("/moderation/entrance-sounds/reset-session?return_to=moderation")
    assert reset.status_code == 303
    assert reset.headers["location"].endswith("/moderation/")
    assert client.post("/moderation/automatic-shoutouts/reset-session", headers=_HTMX).status_code == 200
    switched: Final = client.post("/moderation/tts/switch?view=dashboard", data={}, headers=_HTMX)

    # The dashboard's switch is answered with itself.
    assert switched.status_code == 200
    assert "checked" not in find_all_by_test_id(switched.text, "tts-switch")[0]
    assert "tts-queue" not in switched.text
    assert app_state.entrance_sound_handler.calls == ["entrance sounds", "automatic shoutouts"]
    assert _activities(database) == [
        ("A_Mod", "web", "turned the soundboard off"),
        ("A_Mod", "web", "reset the entrance sounds for this session"),
        ("A_Mod", "web", "reset the automatic shoutouts for this session"),
        ("A_Mod", "web", "turned TTS off"),
    ]


def test_the_activities_are_kept_for_thirty_days(database: Database) -> None:
    first: Final = datetime(2026, 11, 1, tzinfo=UTC)
    record_moderator_activity(database, Moderator.in_chat("A_Mod"), "turned TTS off", now=lambda: first)
    record_moderator_activity(
        database, Moderator.in_chat("A_Mod"), "turned TTS on", now=lambda: datetime(2026, 11, 30, tzinfo=UTC)
    )
    assert len(_activities(database)) == 2

    record_moderator_activity(
        database, Moderator.in_chat("A_Mod"), "turned TTS off", now=lambda: datetime(2026, 12, 2, tzinfo=UTC)
    )

    assert [description for _, _, description in _activities(database)] == ["turned TTS on", "turned TTS off"]


# region Permissions

_PATH_PARAMETER: Final = re.compile(r"{([^}:]+)(:[^}]*)?}")


def _example_path(path: str) -> str:
    def value(match: re.Match[str]) -> str:
        return str(uuid4()) if match.group(1) == "request_id" else "1"

    return _PATH_PARAMETER.sub(value, path)


def _routes(app: FastAPI, prefix: str) -> list[tuple[str, str]]:
    """Every route under `prefix`, as (method, path with example parameters)."""
    routes: Final = [
        (method.upper(), _example_path(path))
        for path, operations in app.openapi()["paths"].items()
        if path.startswith(prefix)
        for method in sorted(operations)
    ]
    assert len(routes) > 5
    return routes


def _permission_client(app_state: _AppState, signed_in: UserInfo, *, platform: LoginPlatform) -> TestClient:
    """The real permission checks, with Twitch's answers replaced (see the monkeypatches)."""
    app = FastAPI()
    app.include_router(moderation.router)
    app.include_router(admin.router)
    signed_in_viewer: Final = Viewer(
        logged_in_with=platform,
        twitch=signed_in,
        discord=DiscordUserInfo(id="99", username="a_mod", display_name="A_Mod")
        if platform == LoginPlatform.DISCORD
        else None,
    )
    app.dependency_overrides[get_app_state] = lambda: app_state
    app.dependency_overrides[get_current_viewer] = lambda: signed_in_viewer
    app.dependency_overrides[get_current_user] = lambda: signed_in
    return TestClient(app, follow_redirects=False)


@pytest.mark.parametrize("platform", [LoginPlatform.TWITCH, LoginPlatform.DISCORD])
def test_moderators_cannot_open_the_broadcasters_pages(
    app_state: _AppState, monkeypatch: pytest.MonkeyPatch, platform: LoginPlatform
) -> None:
    monkeypatch.setattr(dependencies, "is_channel_moderator", AsyncMock(return_value=True))
    monkeypatch.setattr(dependencies, "is_user_broadcaster", AsyncMock(return_value=False))
    client: Final = _permission_client(app_state, _MODERATOR, platform=platform)

    routes: Final = _routes(client.app, "/admin")  # type: ignore[arg-type]
    for method, path in routes:
        assert client.request(method, path).status_code == HTTPStatus.FORBIDDEN, f"{method} {path}"
    # The admin workspace's pages for what the moderator area shows as well (#495) are among them.
    assert {("GET", "/admin/tts"), ("GET", "/admin/lanes")} <= set(routes)


def test_viewers_cannot_open_the_moderators_pages(app_state: _AppState, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dependencies, "is_channel_moderator", AsyncMock(return_value=False))
    client: Final = _permission_client(
        app_state, UserInfo(id="8", login="a_viewer", display_name="A_Viewer"), platform=LoginPlatform.TWITCH
    )

    routes: Final = _routes(client.app, "/moderation")  # type: ignore[arg-type]
    for method, path in routes:
        assert client.request(method, path).status_code == HTTPStatus.FORBIDDEN, f"{method} {path}"
    # The actions the broadcaster's pages share with the moderators are among them.
    paths: Final = {path for _, path in routes}
    assert {"/moderation/soundboard/enabled", "/moderation/pending-clips/approve/1"} <= paths


def test_moderators_who_logged_in_with_discord_get_in(app_state: _AppState, monkeypatch: pytest.MonkeyPatch) -> None:
    is_moderator: Final = AsyncMock(return_value=True)
    monkeypatch.setattr(dependencies, "is_channel_moderator", is_moderator)
    client: Final = _permission_client(app_state, _MODERATOR, platform=LoginPlatform.DISCORD)

    # The answer only depends on the Twitch account (here linked to the Discord login).
    assert client.post("/moderation/soundboard/enabled", json={"is_enabled": False}).status_code == HTTPStatus.OK
    assert is_moderator.await_args is not None
    assert is_moderator.await_args.args[1] == _MODERATOR.id


# endregion
