"""Tests for the moderators' TTS queue page (/moderation/tts, #322): what it shows, skipping and removing texts, the
switch, the live updates' signal. The moderator check itself: test_moderators.py."""

import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_web_access
from chatbot2k.moderation.reviews import ReviewBoard
from chatbot2k.routes import admin
from chatbot2k.routes import admin_reward_scripts
from chatbot2k.routes import commands as commands_routes
from chatbot2k.routes import moderation
from chatbot2k.routes import moderation_tts
from chatbot2k.routes import viewer
from chatbot2k.script_runs.live_effects import LiveEffects
from chatbot2k.tts.player import TtsRequest
from chatbot2k.tts.player import TtsRequestInfo
from chatbot2k.tts.state import is_tts_enabled
from chatbot2k.tts.types import TtsOutcome
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from chatbot2k.utils.changes import ChangeSignal
from chatbot2k.utils.changes import wait_for_any
from test.fake_twitch_rewards import FakeTwitchRewardsApi
from test.html_helpers import find_all_by_test_id
from test.tts_fakes import RecordingPlayer
from test.web_access_fakes import moderator_access

_MODERATOR: Final = UserInfo(id="2", login="a_mod", display_name="A_Mod")
_HTMX: Final = {"HX-Request": "true"}
_ALICE: Final = TtsRequestInfo(redemption_id="redemption-1", user_display_name="Alice", reward_title="Read my message")
_BOB: Final = TtsRequestInfo(redemption_id="redemption-2", user_display_name="Bob", reward_title="Read my message")


class _AppState:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.review_board = ReviewBoard()
        self.recording = RecordingPlayer()
        self.tts_player = self.recording.player


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


@pytest.fixture
def app_state(database: Database) -> _AppState:
    return _AppState(database)


def _client(app_state: _AppState, *, is_broadcaster: bool) -> TestClient:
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
    return TestClient(app, follow_redirects=False)


@pytest.fixture
def client(app_state: _AppState) -> TestClient:
    return _client(app_state, is_broadcaster=False)


@pytest.fixture
def broadcaster_client(app_state: _AppState) -> TestClient:
    return _client(app_state, is_broadcaster=True)


def test_the_page_shows_the_waiting_texts(client: TestClient, app_state: _AppState) -> None:
    empty: Final = client.get("/moderation/tts")
    assert "Nothing is being read out right now." in empty.text
    assert "No texts are waiting." in empty.text
    assert "checked" in find_all_by_test_id(empty.text, "tts-switch")[0]
    # Live updates: the page knows where to listen and what to reload.
    assert 'data-events-url="/moderation/tts/events"' in empty.text

    app_state.tts_player.enqueue("Hello <b>stream</b>!", info=_ALICE)
    app_state.tts_player.enqueue("Not from a redemption.")
    queue: Final = client.get("/moderation/tts/queue")

    items: Final = find_all_by_test_id(queue.text, "tts-waiting-item")
    assert len(items) == 2
    assert "Alice" in queue.text
    # Viewers' texts are escaped.
    assert "Hello &lt;b&gt;stream&lt;/b&gt;!" in queue.text
    assert "Not from a redemption" in queue.text


def test_a_moderator_removes_a_waiting_text(client: TestClient, app_state: _AppState) -> None:
    removed: Final = app_state.tts_player.enqueue("Remove me.", info=_ALICE)
    kept: Final = app_state.tts_player.enqueue("Keep me.", info=_BOB)

    response: Final = client.post(f"/moderation/tts/{removed.id}/skip", headers=_HTMX)

    assert response.status_code == 200
    assert "Skipped Alice's text." in response.headers["HX-Trigger"]
    assert removed.outcome == TtsOutcome.SKIPPED
    assert removed.skipped_by == "A_Mod"
    assert kept.outcome is None
    (waiting,) = find_all_by_test_id(response.text, "tts-waiting-item")
    assert waiting["data-request"] == str(kept.id)
    (recent,) = find_all_by_test_id(response.text, "tts-recent-item")
    assert recent["data-outcome"] == "skipped"
    assert "Skipped by A_Mod" in response.text


def test_skipping_a_text_that_has_ended_skips_nothing(client: TestClient, app_state: _AppState) -> None:
    ended: Final = app_state.tts_player.enqueue("Ended.", info=_ALICE)
    other: Final = app_state.tts_player.enqueue("Other.", info=_BOB)
    assert client.post(f"/moderation/tts/{ended.id}/skip", headers=_HTMX).status_code == 200

    response: Final = client.post(f"/moderation/tts/{ended.id}/skip", headers=_HTMX)

    assert "isn't waiting or being read out anymore" in response.headers["HX-Trigger"]
    assert other.outcome is None


def test_a_moderator_turns_tts_off_and_on(client: TestClient, app_state: _AppState, database: Database) -> None:
    waiting: Final = app_state.tts_player.enqueue("Waiting.", info=_ALICE)

    off: Final = client.post("/moderation/tts/switch", data={}, headers=_HTMX)

    assert off.status_code == 200
    assert not is_tts_enabled(database)
    assert waiting.outcome == TtsOutcome.SKIPPED
    assert "checked" not in find_all_by_test_id(off.text, "tts-switch")[0]
    assert "TTS is off" in off.headers["HX-Trigger"]

    on: Final = client.post("/moderation/tts/switch", data={"is_enabled": "on"}, headers=_HTMX)

    assert is_tts_enabled(database)
    assert "checked" in find_all_by_test_id(on.text, "tts-switch")[0]


def test_the_admin_workspace_has_its_own_page(broadcaster_client: TestClient, app_state: _AppState) -> None:
    app_state.tts_player.enqueue("Hello stream!", info=_ALICE)

    response: Final = broadcaster_client.get("/admin/tts")

    assert response.status_code == 200
    # In the admin layout and navigation (sidebar and "More" sheet), with the entry marked (#495).
    assert 'aria-label="Admin sections"' in response.text
    assert 'aria-label="Moderator sections"' not in response.text
    assert response.text.count('href="/admin/tts" aria-current="page"') == 2
    assert "Broadcaster / Live" in response.text
    # The same content, live updates and controls as the moderators' page.
    assert len(find_all_by_test_id(response.text, "tts-waiting-item")) == 1
    assert 'data-events-url="/moderation/tts/events"' in response.text
    assert 'hx-get="/moderation/tts/queue"' in response.text
    assert find_all_by_test_id(response.text, "tts-switch")


def test_the_moderators_page_keeps_the_moderator_layout(broadcaster_client: TestClient) -> None:
    response: Final = broadcaster_client.get("/moderation/tts")

    assert 'aria-label="Moderator sections"' in response.text
    assert 'aria-label="Admin sections"' not in response.text
    assert "Moderators / Text-to-speech" in response.text


def test_without_htmx_the_controls_lead_back_to_the_page_they_were_used_on(
    broadcaster_client: TestClient, app_state: _AppState
) -> None:
    first: Final = app_state.tts_player.enqueue("First.", info=_ALICE)
    second: Final = app_state.tts_player.enqueue("Second.", info=_BOB)
    from_admin: Final = {"Referer": "http://testserver/admin/tts"}

    skipped: Final = broadcaster_client.post(f"/moderation/tts/{first.id}/skip", headers=from_admin)
    assert skipped.status_code == 303
    assert skipped.headers["location"].endswith("/admin/tts")
    switched: Final = broadcaster_client.post("/moderation/tts/switch", data={"is_enabled": "on"}, headers=from_admin)
    assert switched.headers["location"].endswith("/admin/tts")
    decided: Final = broadcaster_client.post("/moderation/reviews/unknown/allow", headers=from_admin)
    assert decided.headers["location"].endswith("/admin/tts")

    from_moderation: Final = broadcaster_client.post(
        f"/moderation/tts/{second.id}/skip", headers={"Referer": "http://testserver/moderation/tts"}
    )
    assert from_moderation.headers["location"].endswith("/moderation/tts")
    assert broadcaster_client.post("/moderation/reviews/unknown/allow").headers["location"].endswith("/moderation/tts")


@pytest.mark.asyncio
async def test_live_effects_tell_the_player_where_a_text_comes_from() -> None:
    recording: Final = RecordingPlayer()

    async def send_chat_message(text: str) -> None:
        pass

    effects: Final = LiveEffects(send_chat_message=send_chat_message, tts_player=recording.player, tts_info=_ALICE)
    # The player isn't running: the text waits.
    saying: Final = asyncio.create_task(effects.say("Hello!", None))
    await asyncio.sleep(0)

    (waiting,) = recording.player.queue_state().waiting
    assert waiting.info == _ALICE
    saying.cancel()


@pytest.mark.asyncio
async def test_change_signals() -> None:
    first: Final = ChangeSignal()
    second: Final = ChangeSignal()
    since: Final = [(first, first.version), (second, second.version)]

    assert not await wait_for_any(since, timeout_seconds=0.01)

    waiting: Final = asyncio.create_task(wait_for_any(since, timeout_seconds=5))
    await asyncio.sleep(0)
    second.notify()
    assert await waiting
    # A change before waiting counts as well.
    assert await wait_for_any(since, timeout_seconds=5)
    assert await first.wait(since=-1, timeout_seconds=5) == first.version


def test_the_text_being_read_out_shows_its_progress(app_state: _AppState) -> None:
    request: Final = TtsRequest("One. Two. Three.", None, 1.0, _ALICE)
    assert moderation_tts._queue_card(request, app_state).progress is None  # type: ignore[reportPrivateUsage, arg-type]

    request.chunk_count = 3
    request.chunks_started = 2
    assert moderation_tts._queue_card(request, app_state).progress == "Sentence 2 of 3"  # type: ignore[reportPrivateUsage, arg-type]

    # A short text, read out at once.
    request.chunk_count = 1
    assert moderation_tts._queue_card(request, app_state).progress is None  # type: ignore[reportPrivateUsage, arg-type]
