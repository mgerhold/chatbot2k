"""Tests for the admin page "Reward Scripts" (/admin/reward-scripts): listing, adding, editing and keeping in sync."""

from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Final
from typing import cast
from typing import override

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k.channel_connection import ChannelConnectionManager
from chatbot2k.channel_connection import ChannelConnectionState
from chatbot2k.database.engine import Database
from chatbot2k.database.tables import RewardRedemption
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.reward_scripts import RewardScriptService
from chatbot2k.routes import admin
from chatbot2k.routes import admin_reward_scripts
from chatbot2k.routes import commands as commands_routes
from chatbot2k.routes import moderation
from chatbot2k.routes import viewer
from chatbot2k.routes.admin_visual_scripts import include_scripting_v3_routes
from chatbot2k.tts.player import TtsPlayer
from chatbot2k.tts.state import is_tts_enabled
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from test.fake_twitch_rewards import FakeTwitchRewardsApi
from test.html_helpers import find_all_by_test_id
from test.scripting.test_language_version import _AppState as LanguageAppState  # pyright: ignore[reportPrivateUsage]
from test.tts_fakes import RecordingPlayer
from test.web_access_fakes import grant_all_to_broadcaster

_BROADCASTER: Final = UserInfo(id="1", login="streamer", display_name="Streamer")
_HTMX: Final = {"HX-Request": "true"}
_SOURCE: Final = "function main() ~> Decision {\n    Decision::Fulfill\n}\n"
_FIELDS: Final = {
    "title": "Hydrate!",
    "cost": "100",
    "prompt": "Remind me to drink water.",
    "background_color": "#00c7ac",
    "global_cooldown_seconds": "",
    "max_per_stream": "",
    "max_per_user_per_stream": "",
    "source_code": _SOURCE,
}


class _ChannelConnection:
    def __init__(self) -> None:
        self.state = ChannelConnectionState.CONNECTED

    def status(self) -> SimpleNamespace:
        return SimpleNamespace(state=self.state)


class _AppState(LanguageAppState):
    """With a channel connection whose state the tests change."""

    def __init__(self, database: Database) -> None:
        super().__init__(database)
        self._channel_connection: Final = _ChannelConnection()
        self._recording_player: Final = RecordingPlayer().player

    @property
    @override
    def channel_connection(self) -> ChannelConnectionManager:
        return cast(ChannelConnectionManager, self._channel_connection)

    @property
    @override
    def tts_player(self) -> TtsPlayer:
        return self._recording_player


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


@pytest.fixture
def app_state(database: Database) -> _AppState:
    return _AppState(database)


@pytest.fixture
def twitch() -> FakeTwitchRewardsApi:
    return FakeTwitchRewardsApi()


@pytest.fixture
def client(app_state: _AppState, twitch: FakeTwitchRewardsApi) -> TestClient:
    app = FastAPI()
    app.include_router(admin.router)
    app.include_router(viewer.router)
    app.include_router(commands_routes.router)
    app.include_router(moderation.router)
    include_scripting_v3_routes(app)
    service: Final = RewardScriptService(database=app_state.database, rewards_api=twitch, app_state=app_state)
    app.dependency_overrides[get_app_state] = lambda: app_state
    app.dependency_overrides[get_broadcaster_user] = lambda: _BROADCASTER
    grant_all_to_broadcaster(app)
    app.dependency_overrides[admin_reward_scripts.get_reward_script_service] = lambda: service
    app.dependency_overrides[admin_reward_scripts.get_rewards_api] = lambda: twitch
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


def _add(client: TestClient) -> None:
    response: Final = client.post("/admin/reward-scripts/add", data=_FIELDS, headers=_HTMX)
    assert response.status_code == 204, response.text


def _only_id(database: Database) -> str:
    (reward_script,) = database.get_reward_scripts()
    return reward_script.id


def test_the_page_lists_the_reward_scripts(client: TestClient, twitch: FakeTwitchRewardsApi) -> None:
    twitch.other_rewards = 2
    _add(client)

    response: Final = client.get("/admin/reward-scripts")

    assert response.status_code == 200
    cards: Final = find_all_by_test_id(response.text, "reward-script")
    assert len(cards) == 1
    assert "Hydrate!" in response.text
    assert "100 points" in response.text
    assert "Hidden" in response.text
    assert "3 of 50" in response.text


def test_the_page_asks_for_connecting_the_channel(client: TestClient, app_state: _AppState) -> None:
    app_state._channel_connection.state = ChannelConnectionState.NOT_CONNECTED  # type: ignore[reportPrivateUsage]

    response: Final = client.get("/admin/reward-scripts")

    assert response.status_code == 200
    assert "Connect your Twitch channel first" in response.text
    assert 'href="/admin/twitch-channel"' in response.text


def test_the_new_editor_starts_with_an_example_script(client: TestClient) -> None:
    response: Final = client.get("/admin/reward-scripts/new", headers=_HTMX)

    assert response.status_code == 200
    assert "Add reward" in response.text
    assert "Decision::Fulfill" in response.text
    # Visibility is only offered once the reward exists.
    assert 'name="is_enabled"' not in response.text


def test_each_limit_has_a_no_limit_button(client: TestClient) -> None:
    """#468: switching a limit off doesn't depend on clearing a number input by hand."""
    response: Final = client.get("/admin/reward-scripts/new")

    for field_id in ("reward-cooldown", "reward-max-per-stream", "reward-max-per-user", "reward-max-input-length"):
        assert f'data-clear-target="{field_id}"' in response.text


def test_clearing_the_limits_switches_them_off(
    client: TestClient, database: Database, twitch: FakeTwitchRewardsApi
) -> None:
    limits: Final = {"global_cooldown_seconds": "30", "max_per_stream": "10", "max_per_user_per_stream": "2"}
    response: Final = client.post("/admin/reward-scripts/add", data=_FIELDS | limits, headers=_HTMX)
    assert response.status_code == 204, response.text
    reward_script_id: Final = _only_id(database)

    cleared: Final = client.post(
        f"/admin/reward-scripts/{reward_script_id}/update",
        data=_FIELDS | dict.fromkeys(limits, ""),
        headers=_HTMX,
    )

    assert cleared.status_code == 204, cleared.text
    settings: Final = twitch.rewards["reward-1"]
    assert (settings.global_cooldown_seconds, settings.max_per_stream, settings.max_per_user_per_stream) == (
        None,
        None,
        None,
    )
    stored: Final = database.get_reward_script(reward_script_id)
    assert stored is not None
    assert (stored.global_cooldown_seconds, stored.max_per_stream, stored.max_per_user_per_stream) == (None, None, None)


def test_adding_creates_the_reward_hidden_on_twitch(
    client: TestClient, database: Database, twitch: FakeTwitchRewardsApi
) -> None:
    response: Final = client.post("/admin/reward-scripts/add", data=_FIELDS, headers=_HTMX)

    assert response.status_code == 204
    assert "created on Twitch" in response.headers["HX-Trigger"]
    reward_script: Final = database.get_reward_scripts()[0]
    # On to the new reward's editor page.
    assert response.headers["HX-Redirect"] == f"/admin/reward-scripts/{reward_script.id}/edit"
    assert reward_script.twitch_reward_id is not None
    settings: Final = twitch.rewards[reward_script.twitch_reward_id]
    assert settings.title == "Hydrate!"
    assert settings.background_color == "#00C7AC"
    assert not settings.is_enabled


def test_the_new_editor_discloses_the_computer_voice_and_its_script_compiles(
    client: TestClient, database: Database, twitch: FakeTwitchRewardsApi
) -> None:
    response: Final = client.get("/admin/reward-scripts/new", headers=_HTMX)

    assert admin_reward_scripts.NEW_REWARD_PROMPT in response.text
    # The text checks are on by default.
    for name in ("check_terms", "remove_links", "remove_noise"):
        assert f'name="{name}" value="on" checked' in response.text
    added: Final = client.post(
        "/admin/reward-scripts/add",
        data=_FIELDS | {"source_code": admin_reward_scripts.NEW_V3_REWARD_SCRIPT_SOURCE},
        headers=_HTMX,
    )
    assert added.status_code == 204, added.text


def test_the_text_checks_are_saved(client: TestClient, database: Database) -> None:
    response: Final = client.post(
        "/admin/reward-scripts/add",
        data=_FIELDS | {"max_input_length": "120", "check_terms": "on", "remove_noise": "on"},
        headers=_HTMX,
    )

    assert response.status_code == 204, response.text
    (reward_script,) = database.get_reward_scripts()
    assert (
        reward_script.max_input_length,
        reward_script.check_terms,
        reward_script.remove_links,
        reward_script.remove_noise,
    ) == (120, True, False, True)
    too_long: Final = client.post(
        f"/admin/reward-scripts/{reward_script.id}/update", data=_FIELDS | {"max_input_length": "501"}, headers=_HTMX
    )
    assert too_long.status_code == 422
    assert "Use at most 500." in too_long.text


def test_invalid_fields_come_back_in_the_editor(client: TestClient, database: Database) -> None:
    response: Final = client.post(
        "/admin/reward-scripts/add",
        data=_FIELDS | {"title": "", "cost": "0", "source_code": _SOURCE},
        headers=_HTMX,
    )

    assert response.status_code == 422
    assert "Enter a title." in response.text
    assert "Enter a whole number of at least 1." in response.text
    assert database.get_reward_scripts() == []


def test_a_script_without_a_decision_is_refused(client: TestClient, database: Database) -> None:
    response: Final = client.post(
        "/admin/reward-scripts/add",
        data=_FIELDS | {"source_code": 'function main() {\n    chat.send("hello");\n}\n'},
        headers=_HTMX,
    )

    assert response.status_code == 422
    assert "returns the redemption&#39;s decision" in response.text
    assert database.get_reward_scripts() == []


def test_twitch_errors_are_shown_in_the_editor(client: TestClient, twitch: FakeTwitchRewardsApi) -> None:
    twitch.error = "Twitch can't be reached right now. Try again later."

    response: Final = client.post("/admin/reward-scripts/add", data=_FIELDS, headers=_HTMX)

    assert response.status_code == 422
    assert "Twitch can&#39;t be reached right now." in response.text


def test_editing_updates_the_reward(client: TestClient, database: Database, twitch: FakeTwitchRewardsApi) -> None:
    _add(client)
    reward_script_id: Final = _only_id(database)

    editor: Final = client.get(f"/admin/reward-scripts/{reward_script_id}/edit", headers=_HTMX)
    assert editor.status_code == 200
    assert 'value="Hydrate!"' in editor.text
    assert 'name="is_enabled"' in editor.text

    response: Final = client.post(
        f"/admin/reward-scripts/{reward_script_id}/update",
        data=_FIELDS | {"title": "Drink water", "cost": "200", "is_enabled": "on"},
        headers=_HTMX,
    )

    # Saved: the page stays as it is.
    assert response.status_code == 204
    assert "changesSaved" in response.headers["HX-Trigger"]
    assert "HX-Redirect" not in response.headers
    reward_script: Final = database.get_reward_script(reward_script_id)
    assert reward_script is not None
    assert reward_script.title == "Drink water"
    assert reward_script.twitch_reward_id is not None
    settings: Final = twitch.rewards[reward_script.twitch_reward_id]
    assert (settings.title, settings.cost, settings.is_enabled) == ("Drink water", 200, True)


def test_unknown_reward_scripts_are_not_found(client: TestClient) -> None:
    assert client.get("/admin/reward-scripts/nope/edit", headers=_HTMX).status_code == 404
    assert client.post("/admin/reward-scripts/nope/delete", headers=_HTMX).status_code == 404


def test_deleting_removes_the_reward_on_twitch(
    client: TestClient, database: Database, twitch: FakeTwitchRewardsApi
) -> None:
    _add(client)

    response: Final = client.post(f"/admin/reward-scripts/{_only_id(database)}/delete", headers=_HTMX)

    assert response.status_code == 204
    assert response.headers["HX-Redirect"] == "/admin/scripts?trigger=reward"
    assert database.get_reward_scripts() == []
    assert twitch.rewards == {}


def test_a_failed_delete_shows_an_error_toast(
    client: TestClient, database: Database, twitch: FakeTwitchRewardsApi
) -> None:
    _add(client)
    twitch.error = "Twitch can't be reached right now. Try again later."

    response: Final = client.post(f"/admin/reward-scripts/{_only_id(database)}/delete", headers=_HTMX)

    assert response.status_code == 502
    assert "Twitch can't be reached right now." in response.headers["HX-Trigger"]
    assert len(database.get_reward_scripts()) == 1


def test_changes_on_twitch_are_shown_and_can_be_resolved(
    client: TestClient, database: Database, twitch: FakeTwitchRewardsApi
) -> None:
    _add(client)
    reward_script_id: Final = _only_id(database)
    reward_script: Final = database.get_reward_script(reward_script_id)
    assert reward_script is not None and reward_script.twitch_reward_id is not None
    twitch.change_on_twitch(reward_script.twitch_reward_id, cost=1000)

    page: Final = client.get("/admin/reward-scripts")
    assert "Changed on Twitch" in page.text
    assert "Changed in the Twitch dashboard: Cost." in page.text

    response: Final = client.post(f"/admin/reward-scripts/{reward_script_id}/use-twitch-settings", headers=_HTMX)

    assert response.status_code == 200
    assert "Changed on Twitch" not in response.text
    updated: Final = database.get_reward_script(reward_script_id)
    assert updated is not None and updated.cost == 1000


def test_a_reward_deleted_on_twitch_can_be_recreated(
    client: TestClient, database: Database, twitch: FakeTwitchRewardsApi
) -> None:
    _add(client)
    reward_script_id: Final = _only_id(database)
    twitch.rewards.clear()

    page: Final = client.get("/admin/reward-scripts")
    assert "Missing on Twitch" in page.text
    assert "Recreate on Twitch" in page.text

    response: Final = client.post(f"/admin/reward-scripts/{reward_script_id}/apply-bot-settings", headers=_HTMX)

    assert response.status_code == 200
    assert len(twitch.rewards) == 1
    recreated: Final = database.get_reward_script(reward_script_id)
    assert recreated is not None and recreated.twitch_reward_id in twitch.rewards


def test_the_page_lists_recent_redemptions(client: TestClient, database: Database) -> None:
    assert "No redemptions yet" in client.get("/admin/reward-scripts").text
    database.add_reward_redemption(
        RewardRedemption(
            id="redemption-1",
            twitch_reward_id="reward-1",
            reward_script_id=None,
            reward_title="Read my message",
            cost=500,
            user_id="7",
            user_login="viewer",
            user_display_name="Viewer",
            user_input="Hello <stream>!",
            redeemed_at=datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
            status="refunded",
            reason="Sorry, that did not work (rejected).",
            error="Something broke.",
        )
    )

    response: Final = client.get("/admin/reward-scripts")

    (redemption,) = find_all_by_test_id(response.text, "redemption")
    assert redemption["data-status"] == "refunded"
    assert "Viewer" in response.text
    assert "“Hello &lt;stream&gt;!”" in response.text
    assert "Refunded: Sorry, that did not work (rejected)." in response.text
    assert "Something broke." in response.text
    assert 'datetime="2026-12-20T12:00:00+00:00"' in response.text

    # The list reloads live (#319): the events and the list alone, with the errors for the broadcaster.
    (live,) = find_all_by_test_id(response.text, "redemptions-live")
    assert live["data-events-url"] == "/moderation/redemptions/events"
    assert live["hx-get"] == "/admin/reward-scripts/redemptions"
    only_the_list: Final = client.get("/admin/reward-scripts/redemptions", headers=_HTMX)
    assert only_the_list.status_code == 200
    assert "<html" not in only_the_list.text
    assert len(find_all_by_test_id(only_the_list.text, "redemption")) == 1
    assert "Something broke." in only_the_list.text


_TTS_SOURCE: Final = 'function main() ~> Decision {\n    let _ = tts.say("hi");\n    Decision::Fulfill\n}\n'


def _add_visible_tts_reward(client: TestClient, database: Database) -> str:
    fields: Final = _FIELDS | {"title": "Read my message", "source_code": _TTS_SOURCE, "is_user_input_required": "on"}
    assert client.post("/admin/reward-scripts/add", data=fields, headers=_HTMX).status_code == 204
    reward_script_id: Final = _only_id(database)
    response: Final = client.post(
        f"/admin/reward-scripts/{reward_script_id}/update", data=fields | {"is_enabled": "on"}, headers=_HTMX
    )
    assert response.status_code == 204, response.text
    return reward_script_id


def test_the_page_has_the_tts_switch_and_marks_tts_rewards(client: TestClient, database: Database) -> None:
    _add_visible_tts_reward(client, database)

    html: Final = client.get("/admin/reward-scripts").text

    (tts_switch,) = find_all_by_test_id(html, "tts-switch")
    assert "checked" in tts_switch
    assert "Reads texts out" in html
    assert len(find_all_by_test_id(html, "tts-queue-link")) == 1


def test_turning_tts_off_and_on_on_the_page(
    client: TestClient, database: Database, twitch: FakeTwitchRewardsApi
) -> None:
    reward_script_id: Final = _add_visible_tts_reward(client, database)

    response = client.post("/admin/reward-scripts/tts", data={}, headers=_HTMX)

    assert response.status_code == 200
    assert not is_tts_enabled(database)
    (tts_switch,) = find_all_by_test_id(response.text, "tts-switch")
    assert "checked" not in tts_switch
    # The reward list is replaced out of band: the reward is paused now.
    assert 'id="reward-script-list"' in response.text
    assert "Paused while TTS is off" in response.text
    assert "TTS is off" in response.headers["HX-Trigger"]
    reward_script = database.get_reward_script(reward_script_id)
    assert reward_script is not None and reward_script.twitch_reward_id is not None
    assert twitch.rewards[reward_script.twitch_reward_id].is_paused
    assert "checked" not in find_all_by_test_id(client.get("/admin/reward-scripts").text, "tts-switch")[0]

    response = client.post("/admin/reward-scripts/tts", data={"is_enabled": "on"}, headers=_HTMX)

    assert response.status_code == 200
    assert is_tts_enabled(database)
    assert not twitch.rewards[reward_script.twitch_reward_id].is_paused


def test_turning_tts_off_tells_which_rewards_twitch_did_not_pause(
    client: TestClient, database: Database, twitch: FakeTwitchRewardsApi
) -> None:
    _add_visible_tts_reward(client, database)
    twitch.error = "Twitch can't be reached right now."

    response: Final = client.post("/admin/reward-scripts/tts", data={}, headers=_HTMX)

    assert response.status_code == 200
    assert not is_tts_enabled(database)
    assert "didn't update every reward" in response.headers["HX-Trigger"]
    assert "Read my message" in response.headers["HX-Trigger"]
