"""Tests for the admin page "Scripts" (/admin/scripts, #337): the filter by trigger, and adding, editing, testing and
deleting scripts with a chat command trigger or Twitch event triggers (#340), with tests for fake events (#343)."""

import json
import re
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Final
from typing import Optional
from typing import cast
from typing import override
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlmodel import SQLModel

from chatbot2k.channel_connection import ChannelConnectionManager
from chatbot2k.channel_connection import ChannelConnectionState
from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.event_script_templates import EVENT_SCRIPT_TEMPLATES
from chatbot2k.reward_scripts import RewardScriptService
from chatbot2k.routes import admin
from chatbot2k.routes import admin_event_log
from chatbot2k.routes import admin_reward_scripts
from chatbot2k.routes import commands as commands_routes
from chatbot2k.routes import moderation
from chatbot2k.routes import viewer
from chatbot2k.routes.admin_visual_scripts import include_scripting_v3_routes
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from test.fake_twitch_rewards import FakeTwitchRewardsApi
from test.html_helpers import find_all_by_test_id
from test.scripting.test_language_version import _AppState as LanguageAppState  # pyright: ignore[reportPrivateUsage]
from test.web_access_fakes import grant_all_to_broadcaster

_BROADCASTER: Final = UserInfo(id="1", login="streamer", display_name="Streamer")
_HTMX: Final = {"HX-Request": "true"}
_COUNTER: Final = 'store count: Int = 0;\nfunction main() {\n    count += 1;\n    chat.reply("Count: {count}");\n}\n'
_FULFILL: Final = "function main() ~> Decision {\n    Decision::Fulfill\n}\n"
# Test runs of the old language (`/admin/scripts/command/test`, `/admin/scripts/event/test`) stay until PR 25 (#531);
# the editors' Test section runs new-language scripts (test_script_test_runs).
_HI: Final = 'function main() {\n    chat.reply("hi");\n}\n'


class _ChannelConnection:
    def status(self) -> SimpleNamespace:
        return SimpleNamespace(state=ChannelConnectionState.CONNECTED)


class _AppState(LanguageAppState):
    """With the chat commands loaded from the database, and a connected channel."""

    @property
    @override
    def channel_connection(self) -> ChannelConnectionManager:
        return cast(ChannelConnectionManager, _ChannelConnection())


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    database.store_configuration_setting(ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT, "5")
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


def _add_command(client: TestClient, command: str = "counter", source_code: str = _COUNTER, **fields: str) -> None:
    response: Final = client.post(
        "/admin/scripts/command/add",
        data={"command": command, "source_code": source_code, "is_code_public": "on"} | fields,
        headers=_HTMX,
    )
    assert response.status_code == 204, response.text


def _add_reward(client: TestClient, title: str = "Hydrate!") -> None:
    response: Final = client.post(
        "/admin/reward-scripts/add",
        data={
            "title": title,
            "cost": "100",
            "background_color": "#00c7ac",
            "source_code": _FULFILL,
        },
        headers=_HTMX,
    )
    assert response.status_code == 204, response.text


def test_the_page_lists_every_script_and_filters_by_trigger(client: TestClient) -> None:
    _add_command(client)
    _add_reward(client)

    everything: Final = client.get("/admin/scripts").text
    assert len(find_all_by_test_id(everything, "command-script")) == 1
    assert len(find_all_by_test_id(everything, "reward-script")) == 1
    (tabs,) = find_all_by_test_id(everything, "script-filter")
    assert tabs is not None

    commands: Final = client.get("/admin/scripts?trigger=command").text
    assert len(find_all_by_test_id(commands, "command-script")) == 1
    assert find_all_by_test_id(commands, "reward-script") == []

    # The rewards alone, also at their old address.
    for path in ("/admin/scripts?trigger=reward", "/admin/reward-scripts"):
        rewards = client.get(path).text
        assert find_all_by_test_id(rewards, "command-script") == []
        assert len(find_all_by_test_id(rewards, "reward-script")) == 1
        assert 'aria-current="page"' in rewards


def test_adding_a_command_script_loads_it_as_a_command(client: TestClient, app_state: _AppState) -> None:
    _add_command(client, "!counter")

    script: Final = app_state.database.get_script("counter")
    assert script is not None and script.is_code_public
    assert [handler.name for handler in app_state.command_handlers] == ["counter"]


@pytest.mark.parametrize(
    ("command", "source_code", "message"),
    [
        ("", _COUNTER, "Enter a command."),
        ("two words", _COUNTER, "A command can&#39;t contain spaces."),
        ("counter", "function main() {\n    let x = ;\n}\n", "Line 2, column"),
    ],
)
def test_problems_come_back_in_the_editor(client: TestClient, command: str, source_code: str, message: str) -> None:
    response: Final = client.post(
        "/admin/scripts/command/add", data={"command": command, "source_code": source_code}, headers=_HTMX
    )

    assert response.status_code == 422
    assert message in response.text


def test_a_command_can_only_be_added_once(client: TestClient) -> None:
    _add_command(client)

    response: Final = client.post(
        "/admin/scripts/command/add", data={"command": "counter", "source_code": _COUNTER}, headers=_HTMX
    )

    assert response.status_code == 422
    assert "A command with this name already exists." in response.text


def _set_count(app_state: _AppState, script_name: str, value: int) -> None:
    app_state.database.update_script_store_value(
        script_name=script_name, store_name="count", value_json=json.dumps({"type": "Int", "value": value})
    )


def _count(app_state: _AppState, script_name: str) -> Optional[int]:
    row: Final = app_state.database.get_script_store(script_name=script_name, store_name="count")
    return None if row is None else json.loads(row.value_json)["value"]


def test_editing_keeps_the_stored_values(client: TestClient, app_state: _AppState) -> None:
    _add_command(client)
    _set_count(app_state, "counter", 41)

    editor: Final = client.get("/admin/scripts/command/edit?name=counter", headers=_HTMX)
    assert editor.status_code == 200
    assert "Edit !counter" in editor.text
    response: Final = client.post(
        "/admin/scripts/command/update",
        data={"name": "counter", "source_code": _COUNTER, "v3_settings": "1", "permission": "role:4"},
        headers=_HTMX,
    )

    # Saved: the page stays as it is.
    assert response.status_code == 204, response.text
    assert "changesSaved" in response.headers["HX-Trigger"]
    script: Final = app_state.database.get_script("counter")
    assert script is not None and not script.is_code_public
    assert _count(app_state, "counter") == 41
    page: Final = client.get("/admin/scripts").text
    assert "Moderators" in page and "Code hidden" in page


def test_adding_a_command_goes_on_to_its_editor_page(client: TestClient) -> None:
    response: Final = client.post(
        "/admin/scripts/command/add", data={"command": "counter", "source_code": _COUNTER}, headers=_HTMX
    )

    assert response.status_code == 204
    assert response.headers["HX-Redirect"] == "/admin/scripts/command/edit?name=counter"
    assert "counter" in response.headers["HX-Trigger"]


@pytest.mark.parametrize(
    "path", ["/admin/scripts/command/new", "/admin/scripts/event/new", "/admin/reward-scripts/new"]
)
def test_the_editors_open_with_the_tab_used_last(client: TestClient, path: str) -> None:
    def initial_view() -> str:
        (editor,) = find_all_by_test_id(client.get(path).text, "blocks-editor")
        return str(editor["data-initial-view"])

    assert initial_view() == "code"
    assert client.post("/admin/scripts/blocks/view", data={"view": "blocks"}).status_code == 204
    assert initial_view() == "blocks"
    assert client.post("/admin/scripts/blocks/view", data={"view": "nope"}).status_code == 422
    assert initial_view() == "blocks"
    assert client.post("/admin/scripts/blocks/view", data={"view": "code"}).status_code == 204
    assert initial_view() == "code"


def test_scripts_named_like_patterns_can_be_edited(client: TestClient, app_state: _AppState) -> None:
    app_state.database.add_script(command=r"anders\+\+", source_code="PRINT 1;", script_json="{}", stores=[])

    page: Final = client.get("/admin/scripts").text
    assert quote(r"anders\+\+", safe="") in page
    editor: Final = client.get("/admin/scripts/command/edit", params={"name": r"anders\+\+"}, headers=_HTMX)

    assert editor.status_code == 200
    assert r"!anders\+\+" in editor.text


def test_deleting_removes_the_script_and_the_command(client: TestClient, app_state: _AppState) -> None:
    _add_command(client)

    response: Final = client.post("/admin/scripts/command/delete", data={"name": "counter"}, headers=_HTMX)

    assert response.status_code == 204
    assert response.headers["HX-Redirect"] == "/admin/scripts?trigger=command"
    assert app_state.database.get_scripts() == []
    assert app_state.command_handlers == []


def test_a_test_run_of_a_new_script_passes_the_arguments(client: TestClient) -> None:
    response: Final = client.post(
        "/admin/scripts/command/test",
        data={"command": "hello", "source_code": "PARAMS a, b; PRINT b + a;", "test_arguments": "x 'y z'"},
        headers=_HTMX,
    )

    assert "y zx" in response.text


def test_a_test_run_reports_problems(client: TestClient) -> None:
    response: Final = client.post(
        "/admin/scripts/command/test",
        data={"command": "hello", "source_code": "PARAMS a; PRINT a;", "test_arguments": ""},
        headers=_HTMX,
    )

    assert "The script failed" in response.text
    assert "expects 1 arguments" in response.text


def test_a_test_run_on_stream_needs_the_running_bot(client: TestClient) -> None:
    client.app.dependency_overrides[admin_event_log.get_event_script_handler] = lambda: None  # type: ignore[attr-defined]

    response: Final = client.post(
        "/admin/scripts/command/test",
        data={"command": "hello", "source_code": "PRINT 'hi';", "test_mode": "on_stream"},
        headers=_HTMX,
    )

    assert "The bot isn&#39;t running, so nothing can happen on stream." in response.text


def test_the_command_editor_offers_tests_on_stream(client: TestClient) -> None:
    response: Final = client.get("/admin/scripts/command/new", headers=_HTMX)

    assert 'name="test_mode" value="on_stream"' in response.text


# --- Scripts with Twitch event triggers (#340) ---

_ALERT: Final = 'store count: Int = 0;\nfunction main() {\n    count += 1;\n    chat.send("Thanks!");\n}\n'
_OLD_ALERT: Final = "STORE count = 0; count = count + 1; PRINT 'chat_send'('Thanks, ' + 'event_user'() + '!');"


def _add_event_script(
    client: TestClient, name: str = "alert", kinds: tuple[str, ...] = ("follow", "cheer"), source_code: str = _ALERT
) -> None:
    response: Final = client.post(
        "/admin/scripts/event/add",
        data={"name": name, "event_kinds": list(kinds), "source_code": source_code},
        headers=_HTMX,
    )
    assert response.status_code == 204, response.text


def test_adding_an_event_script_adds_a_trigger_per_kind_of_event(client: TestClient, app_state: _AppState) -> None:
    # The editor is a page of its own (#436), in the menu's Automation group.
    editor: Final = client.get("/admin/scripts/event/new")
    assert editor.status_code == 200
    assert "chat.send(&#34;Thank you!&#34;)" in editor.text
    assert "Add event script</title>" in editor.text
    assert 'href="/admin/scripts?trigger=event"' in editor.text

    response: Final = client.post(
        "/admin/scripts/event/add",
        data={"name": "alert", "event_kinds": ["follow", "cheer"], "source_code": _ALERT},
        headers=_HTMX,
    )
    # The editor goes on with the new script's page, and shows the toast there.
    assert response.status_code == 204, response.text
    assert response.headers["HX-Redirect"] == "/admin/scripts/event/edit?name=alert"
    trigger: Final = json.loads(response.headers["HX-Trigger"])
    assert trigger["toastAfterRedirect"]["message"] == "alert added."
    assert "changesSaved" in trigger

    (event_script,) = app_state.database.get_event_scripts()
    assert event_script.script.name == "alert"
    assert event_script.event_kinds == ["cheer", "follow"]
    # Its code is never shown on the public Commands page, and it isn't a command.
    assert not event_script.script.is_code_public
    assert app_state.command_handlers == []
    page: Final = client.get("/admin/scripts?trigger=event").text
    (card,) = find_all_by_test_id(page, "event-script")
    assert card["data-search"] == "alert follows cheers"
    assert find_all_by_test_id(page, "command-script") == []
    assert find_all_by_test_id(client.get("/admin/scripts?trigger=command").text, "event-script") == []
    assert len(find_all_by_test_id(client.get("/admin/scripts").text, "event-script")) == 1


@pytest.mark.parametrize(
    ("name", "kinds", "source_code", "message"),
    [
        ("", ("follow",), _ALERT, "Enter a name."),
        ("Sub Alert", ("follow",), _ALERT, "A script name is snake_case"),
        ("alert", (), _ALERT, "Choose at least one event."),
        ("alert", ("nonsense",), _ALERT, "Choose at least one event."),
        ("alert", ("follow",), "function main() {\n    let x = ;\n}\n", "Line 2, column"),
    ],
)
def test_problems_with_an_event_script_come_back_in_the_editor(
    client: TestClient, name: str, kinds: tuple[str, ...], source_code: str, message: str
) -> None:
    response: Final = client.post(
        "/admin/scripts/event/add",
        data={"name": name, "event_kinds": list(kinds), "source_code": source_code},
        headers=_HTMX,
    )

    assert response.status_code == 422
    assert message in response.text
    # Only the editor's form comes back (it is swapped into the page), still with unsaved changes.
    assert "<html" not in response.text
    assert 'data-dirty="true"' in response.text


def test_without_htmx_saving_an_event_script_goes_to_its_page(client: TestClient) -> None:
    added: Final = client.post(
        "/admin/scripts/event/add",
        data={"name": "alert", "event_kinds": ["follow"], "source_code": _ALERT},
        follow_redirects=False,
    )
    assert added.status_code == 303
    assert added.headers["location"].endswith("/admin/scripts/event/edit?name=alert")
    deleted: Final = client.post("/admin/scripts/event/delete", data={"name": "alert"}, follow_redirects=False)
    assert deleted.status_code == 303
    assert deleted.headers["location"].endswith("/admin/scripts?trigger=event")


def test_the_event_scripts_link_to_their_editor_pages(client: TestClient) -> None:
    _add_event_script(client)

    page: Final = client.get("/admin/scripts?trigger=event").text

    assert 'href="/admin/scripts/event/edit?name=alert"' in page
    assert 'href="/admin/scripts/event/new"' in page


def test_an_event_script_name_can_only_be_used_once(client: TestClient) -> None:
    _add_command(client)

    response: Final = client.post(
        "/admin/scripts/event/add",
        data={"name": "counter", "event_kinds": ["follow"], "source_code": _ALERT},
        headers=_HTMX,
    )

    assert response.status_code == 422
    assert "A script with this name already exists." in response.text


def test_editing_an_event_script_changes_its_events_and_keeps_the_stored_values(
    client: TestClient, app_state: _AppState
) -> None:
    _add_event_script(client)
    _set_count(app_state, "alert", 41)
    trigger_ids: Final = {trigger.argument: trigger.id for trigger in app_state.database.get_script_triggers("alert")}

    editor: Final = client.get("/admin/scripts/event/edit?name=alert", headers=_HTMX)
    assert editor.status_code == 200
    assert "Edit alert" in editor.text
    response: Final = client.post(
        "/admin/scripts/event/update",
        data={"name": "alert", "event_kinds": ["follow", "raid"], "source_code": _ALERT + "// Counted.\n"},
        headers=_HTMX,
    )

    # The page stays as it is: nothing is swapped.
    assert response.status_code == 204, response.text
    assert set(json.loads(response.headers["HX-Trigger"])) == {"toast", "changesSaved"}
    (event_script,) = app_state.database.get_event_scripts()
    assert event_script.event_kinds == ["follow", "raid"]
    assert event_script.script.source_code.endswith("// Counted.\n")
    # The trigger that stayed keeps its ID.
    assert {trigger.argument: trigger.id for trigger in app_state.database.get_script_triggers("alert")}[
        "follow"
    ] == trigger_ids["follow"]
    assert _count(app_state, "alert") == 41


def test_an_event_script_needs_an_event_when_it_is_saved(client: TestClient, app_state: _AppState) -> None:
    _add_event_script(client)

    response: Final = client.post(
        "/admin/scripts/event/update", data={"name": "alert", "source_code": _ALERT}, headers=_HTMX
    )

    assert response.status_code == 422
    assert "Choose at least one event." in response.text
    assert app_state.database.get_event_scripts()[0].event_kinds == ["cheer", "follow"]


def test_deleting_an_event_script_removes_it(client: TestClient, app_state: _AppState) -> None:
    _add_event_script(client)

    response: Final = client.post("/admin/scripts/event/delete", data={"name": "alert"}, headers=_HTMX)

    assert response.status_code == 204
    assert response.headers["HX-Redirect"] == "/admin/scripts?trigger=event"
    assert app_state.database.get_scripts() == []
    assert client.get("/admin/scripts/event/edit?name=alert", headers=_HTMX).status_code == 404
    assert client.post("/admin/scripts/event/delete", data={"name": "alert"}, headers=_HTMX).status_code == 404


# --- Tests with fake events (#343) ---


def _test(client: TestClient, **fields: str | list[str]) -> str:
    response: Final = client.post(
        "/admin/scripts/event/test",
        data={"name": "alert", "event_kinds": ["cheer"], "source_code": _OLD_ALERT, "test_kind": "cheer"} | fields,
        headers=_HTMX,
    )
    assert response.status_code == 200, response.text
    return response.text


def test_the_editor_offers_the_fields_of_the_first_chosen_kind(client: TestClient) -> None:
    _add_event_script(client, kinds=("raid", "cheer"))

    editor: Final = client.get("/admin/scripts/event/edit?name=alert", headers=_HTMX)

    assert editor.status_code == 200
    assert '<option value="cheer" selected>' in editor.text
    assert re.search(r'name="test_bits"\s+value="100"', editor.text)
    assert 'name="test_viewers"' not in editor.text


def test_choosing_another_kind_loads_its_fields(client: TestClient) -> None:
    response: Final = client.get("/admin/scripts/event/test-fields?test_kind=resub_message", headers=_HTMX)

    assert response.status_code == 200
    for name in ("test_user", "test_tier", "test_months", "test_streak_months", "test_duration_months", "test_message"):
        assert f'name="{name}"' in response.text
    assert 'name="test_bits"' not in response.text
    offline: Final = client.get("/admin/scripts/event/test-fields?test_kind=stream_offline", headers=_HTMX)
    assert "no fields to fill in" in offline.text


def test_a_new_script_can_be_tested_before_it_is_saved(client: TestClient, app_state: _AppState) -> None:
    text: Final = _test(client, name="new-alert", source_code="PRINT 'event_type'();", test_kind="raid")

    assert "TestRaider raided with 25 viewers" in text
    assert "raid" in text
    assert app_state.database.get_scripts() == []


def test_a_test_reports_problems_with_the_script_and_the_fields(client: TestClient) -> None:
    text: Final = _test(client, source_code="PRINT 'redeem_input'();", test_bits="lots")

    assert "The test can&#39;t run" in text
    assert "Script:" in text
    assert "Bits: enter a whole number." in text


def test_on_stream_needs_the_running_bot(client: TestClient) -> None:
    client.app.dependency_overrides[admin_event_log.get_event_script_handler] = lambda: None  # type: ignore[attr-defined]

    text: Final = _test(client, test_mode="on_stream")

    assert "The bot isn&#39;t running" in text


def test_disabled_scripts_are_flagged_in_the_list_and_the_editor(client: TestClient, app_state: _AppState) -> None:
    _add_command(client, "greet", _HI)
    _add_command(client, "fine", _HI)
    app_state.database.disable_script("greet", compile_error="Script parsing error: nope")

    page: Final = client.get("/admin/scripts?trigger=command").text
    assert page.count("Disabled: doesn&#39;t compile") == 1
    editor: Final = client.get("/admin/scripts/command/edit?name=greet").text
    assert len(find_all_by_test_id(editor, "script-compile-error")) == 1
    assert "Script parsing error: nope" in editor
    assert find_all_by_test_id(client.get("/admin/scripts/command/edit?name=fine").text, "script-compile-error") == []


# --- Switching scripts off and on (#431) ---


def _switch(client: TestClient, name: str, *, on: bool) -> Response:
    response: Final = client.post(
        "/admin/scripts/switch", data={"name": name} | ({"is_on": "on"} if on else {}), headers=_HTMX
    )
    assert response.status_code == 200, response.text
    return response


def test_every_card_has_an_on_off_switch(client: TestClient) -> None:
    _add_command(client)
    _add_event_script(client)
    _add_reward(client)

    page: Final = client.get("/admin/scripts").text

    switches: Final = find_all_by_test_id(page, "script-switch")
    assert len(switches) == 3
    assert all("checked" in switch and switch["role"] == "switch" for switch in switches)
    assert ">Off<" not in page


def test_switching_a_command_off_and_on(client: TestClient, app_state: _AppState) -> None:
    _add_command(client)

    response: Final = _switch(client, "counter", on=False)

    # The list is replaced out of band (#496): the card dimmed, with "Off" and the switch off.
    assert response.headers["HX-Reswap"] == "none"
    assert len(find_all_by_test_id(response.text, "command-script")) == 1
    assert 'id="command-script-list"' in response.text
    assert 'hx-swap-oob="innerHTML"' in response.text
    (switch,) = find_all_by_test_id(response.text, "script-switch")
    assert "checked" not in switch
    assert ">Off<" in response.text
    assert json.loads(response.headers["HX-Trigger"])["toast"]["message"] == "!counter is switched off."
    script = app_state.database.get_script("counter")
    assert script is not None and script.is_switched_off
    assert app_state.command_handlers == []
    assert "!counter" not in client.get("/commands").text
    page: Final = client.get("/admin/scripts?trigger=command").text
    assert ">Off<" in page
    editor: Final = client.get("/admin/scripts/command/edit?name=counter").text
    assert len(find_all_by_test_id(editor, "script-switched-off")) == 1
    assert find_all_by_test_id(editor, "script-compile-error") == []

    _switch(client, "counter", on=True)

    script = app_state.database.get_script("counter")
    assert script is not None and not script.is_switched_off
    assert [handler.name for handler in app_state.command_handlers] == ["counter"]
    assert find_all_by_test_id(client.get("/admin/scripts/command/edit?name=counter").text, "script-switched-off") == []


def _switch_labels(html: str) -> list[Optional[str]]:
    """The switches' labels, in the order of the cards."""
    return [switch["aria-label"] for switch in find_all_by_test_id(html, "script-switch")]


def test_switched_off_scripts_are_listed_after_the_switched_on_ones(client: TestClient, app_state: _AppState) -> None:
    for command in ("alpha", "bravo", "charlie", "delta"):
        _add_command(client, command, _HI)
    _add_event_script(client, "event_a", ("follow",))
    _add_event_script(client, "event_b", ("follow",))
    _add_reward(client, "Reward A")
    _add_reward(client, "Reward B")
    reward_a: Final = next(script for script in app_state.database.get_reward_scripts() if script.title == "Reward A")
    for name in ("alpha", "charlie", "event_a", reward_a.script_name):
        _switch(client, name, on=False)

    # In every filter; inside each group, the order stays (commands, events and rewards by their own order).
    commands: Final = ["Active: !bravo", "Active: !delta", "Active: !alpha", "Active: !charlie"]
    events: Final = ["Active: event_b", "Active: event_a"]
    rewards: Final = ["Active: Reward B", "Active: Reward A"]
    assert _switch_labels(client.get("/admin/scripts").text) == commands + events + rewards
    assert _switch_labels(client.get("/admin/scripts?trigger=command").text) == commands
    assert _switch_labels(client.get("/admin/scripts?trigger=event").text) == events
    assert _switch_labels(client.get("/admin/scripts?trigger=reward").text) == rewards
    assert _switch_labels(client.get("/admin/reward-scripts").text) == rewards

    # Switching a script on moves it back to its place among the switched-on ones: the answer has the list (only the
    # lists the script is in) in the new order.
    switched_on: Final = ["Active: !bravo", "Active: !charlie", "Active: !delta", "Active: !alpha"]
    response: Final = _switch(client, "charlie", on=True)
    assert _switch_labels(response.text) == switched_on
    assert find_all_by_test_id(response.text, "event-script") == []
    assert find_all_by_test_id(response.text, "reward-script") == []
    assert _switch_labels(client.get("/admin/scripts?trigger=command").text) == switched_on
    assert _switch_labels(_switch(client, reward_a.script_name, on=True).text) == [
        "Active: Reward A",
        "Active: Reward B",
    ]


def test_switching_an_event_script_off(client: TestClient, app_state: _AppState) -> None:
    _add_event_script(client)

    response: Final = _switch(client, "alert", on=False)

    assert len(find_all_by_test_id(response.text, "event-script")) == 1
    assert json.loads(response.headers["HX-Trigger"])["toast"]["message"] == "alert is switched off."
    script: Final = app_state.database.get_script("alert")
    assert script is not None and script.is_switched_off
    editor: Final = client.get("/admin/scripts/event/edit?name=alert").text
    assert len(find_all_by_test_id(editor, "script-switched-off")) == 1


def test_switching_a_reward_script_off_pauses_the_reward(
    client: TestClient, app_state: _AppState, twitch: FakeTwitchRewardsApi
) -> None:
    _add_reward(client)
    (reward_script,) = app_state.database.get_reward_scripts()
    assert reward_script.twitch_reward_id is not None
    twitch.change_on_twitch(reward_script.twitch_reward_id, is_enabled=True)

    response: Final = _switch(client, reward_script.script_name, on=False)

    assert len(find_all_by_test_id(response.text, "reward-script")) == 1
    assert json.loads(response.headers["HX-Trigger"])["toast"]["message"] == (
        "“Hydrate!” is switched off. Its reward is paused on Twitch."
    )
    assert twitch.rewards[reward_script.twitch_reward_id].is_enabled
    assert twitch.rewards[reward_script.twitch_reward_id].is_paused
    assert "Paused while switched off" in response.text

    _switch(client, reward_script.script_name, on=True)

    assert not twitch.rewards[reward_script.twitch_reward_id].is_paused


def test_a_reward_twitch_does_not_pause_is_reported(
    client: TestClient, app_state: _AppState, twitch: FakeTwitchRewardsApi
) -> None:
    _add_reward(client)
    (reward_script,) = app_state.database.get_reward_scripts()
    assert reward_script.twitch_reward_id is not None
    twitch.change_on_twitch(reward_script.twitch_reward_id, is_enabled=True)
    twitch.error = "Twitch can't be reached right now."

    response: Final = _switch(client, reward_script.script_name, on=False)

    toast: Final = json.loads(response.headers["HX-Trigger"])["toast"]
    assert toast["kind"] == "warning"
    assert toast["title"] == "“Hydrate!” is switched off, but Twitch didn't pause the reward"
    assert toast["message"] == "Twitch can't be reached right now."


def test_switching_an_unknown_script_fails(client: TestClient) -> None:
    response: Final = client.post("/admin/scripts/switch", data={"name": "nope"}, headers=_HTMX)

    assert response.status_code == 404
    assert response.headers["HX-Reswap"] == "none"


# --- Posting to Discord (#367) ---


def test_an_event_test_for_stream_offline_shows_what_would_be_posted_to_discord(
    client: TestClient, app_state: _AppState
) -> None:
    app_state.database.add_discord_script_channel(
        name="announcements", discord_channel_id=123456789012345678, discord_channel_name="stream-news"
    )
    response: Final = client.post(
        "/admin/scripts/event/test",
        data={
            "name": "offline",
            "event_kinds": ["stream_offline"],
            "source_code": "PRINT 'discord_send'('announcements', 'Thanks for watching!');",
            "test_kind": "stream_offline",
        },
        headers=_HTMX,
    )

    assert response.status_code == 200, response.text
    assert "Would post to Discord #announcements" in response.text
    assert "Thanks for watching!" in response.text


def test_event_scripts_can_start_from_a_template(client: TestClient, app_state: _AppState) -> None:
    page: Final = client.get("/admin/scripts?trigger=event").text
    (templates,) = find_all_by_test_id(page, "event-script-templates")
    assert templates is not None
    for template in EVENT_SCRIPT_TEMPLATES:
        assert f'href="/admin/scripts/event/new?template={template.id}"' in page
    assert find_all_by_test_id(client.get("/admin/scripts?trigger=command").text, "event-script-templates") == []

    editor: Final = client.get("/admin/scripts/event/new?template=cheer_tiers").text
    assert 'value="cheer_tiers"' in editor
    assert 'value="cheer" checked' in editor
    assert "bits &gt;= 1000" in editor
    assert client.get("/admin/scripts/event/new?template=nope").status_code == 404

    # Every template can be saved as it is.
    for template in EVENT_SCRIPT_TEMPLATES:
        response = client.post(
            "/admin/scripts/event/add",
            data={
                "name": template.id,
                "event_kinds": [kind.value for kind in template.event_kinds],
                "source_code": template.source_code,
            },
            headers=_HTMX,
        )
        assert response.status_code == 204, response.text
    assert {event_script.script.name for event_script in app_state.database.get_event_scripts()} == {
        template.id for template in EVENT_SCRIPT_TEMPLATES
    }


# --- Lanes and run modes (#342) ---


def test_every_editor_saves_the_lane_and_run_mode(client: TestClient, app_state: _AppState) -> None:
    _add_command(client, run_mode="queue", lane="alerts")
    _add_event_script(client)
    assert (
        client.post(
            "/admin/scripts/event/update",
            data={
                "name": "alert",
                "event_kinds": ["follow"],
                "source_code": _ALERT,
                "run_mode": "drop_if_busy",
                "lane": "alerts",
            },
            headers=_HTMX,
        ).status_code
        == 204
    )
    _add_reward(client)
    (reward_script,) = app_state.database.get_reward_scripts()
    response: Final = client.post(
        f"/admin/reward-scripts/{reward_script.id}/update",
        data={
            "title": "Hydrate!",
            "cost": "100",
            "background_color": "#00c7ac",
            "source_code": _FULFILL,
            "run_mode": "queue",
            "lane": "rewards",
        },
        headers=_HTMX,
    )
    assert response.status_code == 204, response.text

    saved: Final = {script.name: (script.run_mode, script.lane) for script in app_state.database.get_scripts()}
    assert saved == {
        "counter": ("queue", "alerts"),
        "alert": ("drop_if_busy", "alerts"),
        reward_script.script_name: ("queue", "rewards"),
    }
    # The editors show the settings, and offer the lanes of the other scripts.
    editor: Final = client.get("/admin/scripts/command/edit?name=counter").text
    (fields,) = find_all_by_test_id(editor, "script-run-settings")
    assert fields is not None
    assert '<option value="queue" selected>Queue</option>' in editor
    assert 'value="alerts"' in editor
    assert '<option value="rewards"></option>' in editor


def test_scripts_without_a_lane_run_in_parallel(client: TestClient, app_state: _AppState) -> None:
    _add_command(client)

    script: Final = app_state.database.get_script("counter")
    assert script is not None
    assert (script.run_mode, script.lane) == ("parallel", None)


@pytest.mark.parametrize(
    ("run_mode", "lane", "message"),
    [
        ("queue", "", "Enter the lane, e.g. alerts."),
        ("drop_if_busy", "Alerts!", "Use lowercase letters, digits, - and _"),
        ("parallel", "alerts", "Parallel runs are in no lane."),
    ],
)
def test_problems_with_the_lane_come_back_in_the_editor(
    client: TestClient, app_state: _AppState, run_mode: str, lane: str, message: str
) -> None:
    response: Final = client.post(
        "/admin/scripts/command/add",
        data={"command": "counter", "source_code": _COUNTER, "run_mode": run_mode, "lane": lane},
        headers=_HTMX,
    )

    assert response.status_code == 422
    assert message in response.text
    assert app_state.database.get_script("counter") is None
