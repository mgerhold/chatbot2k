"""The script editors with new-language scripts (#491, PR 19; spec §5.1, §7.1, §7.5, §2.2): creating and saving them
with their settings (triggers, permission, "may control OBS") feeding the checker, the diagnostics with their
positions, the live check, the Format action, and the names that exist (assets, clips, templates, layers)."""

import json
import re
from collections.abc import Iterator
from html import unescape
from pathlib import Path
from typing import Any
from typing import Final
from typing import Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.database.tables import Script
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.reward_scripts import RewardScriptService
from chatbot2k.routes import admin
from chatbot2k.routes import admin_reward_scripts
from chatbot2k.routes import commands as commands_routes
from chatbot2k.routes import moderation
from chatbot2k.routes import viewer
from chatbot2k.routes.admin_scripts import command_script_cards
from chatbot2k.routes.admin_visual_scripts import include_scripting_v3_routes
from chatbot2k.script_versions import managed_names
from chatbot2k.script_versions import permission_choices
from chatbot2k.script_versions import save_v3_script
from chatbot2k.scripting.catalogue.triggers import TriggerKind as V3TriggerKind
from chatbot2k.stage.assets import seed_bundled_assets
from chatbot2k.stage.stored_templates import create_stored_template
from chatbot2k.tts.state import is_tts_reward
from chatbot2k.tts.state import reads_text_out_v3
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from test.fake_twitch_rewards import FakeTwitchRewardsApi
from test.html_helpers import find_all_by_test_id
from test.scripting.test_language_version import _AppState  # pyright: ignore[reportPrivateUsage]
from test.test_stored_templates import _template  # pyright: ignore[reportPrivateUsage]
from test.web_access_fakes import grant_all_to_broadcaster

_BROADCASTER: Final = UserInfo(id="1", login="streamer", display_name="Streamer")
_HTMX: Final = {"HX-Request": "true"}
GREET: Final = 'function main(name: String) {\n    chat.reply("Hello, {name}!");\n}\n'
BROKEN: Final = "function main() {\n    let x = ;\n}\n"
UNKNOWN_NAME: Final = "function main() {\n    let y = 1;\n}\n"
_REWARD_FIELDS: Final = {"title": "Read my message", "cost": "100", "background_color": "#00c7ac"}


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


def _diagnostics(html: str) -> list[str]:
    """The problems as listed below the code: "Line L, column C: message"."""
    return [
        " ".join(unescape(re.sub(r"<[^>]+>", "", item)).split())
        for item in re.findall(r'<li data-testid="script-diagnostic">(.*?)</li>', html, re.DOTALL)
    ]


def _check(client: TestClient, source: str, *triggers: str, **fields: str) -> str:
    response: Final = client.post(
        "/admin/scripts/v3/check",
        data={"source_code": source, "triggers": list(triggers), **fields},
        headers=_HTMX,
    )
    assert response.status_code == 200, response.text
    return response.text


# --- The editors' pages ---


@pytest.mark.parametrize(
    ("path", "source"),
    [
        ("/admin/scripts/command/new", "function main(name: String)"),
        ("/admin/scripts/event/new", "chat.send(&#34;Thank you!&#34;)"),
        ("/admin/reward-scripts/new", "~&gt; Decision"),
    ],
)
def test_a_new_script_in_the_new_language_gets_its_editor(
    client: TestClient, app_state: _AppState, path: str, source: str
) -> None:
    html: Final = client.get(path).text
    assert source in html
    assert len(find_all_by_test_id(html, "script-v3-settings")) == 1
    assert "?language=" not in html  # Since the switch-over, there is no switch back to the old language.
    assert "blocks_editor_v3.bundle.js" in html and "data-script-check" in html
    assert "data-script-format" in html
    # The permission field is fed by the list of choices (#505 R9): no restriction (chosen), the roles, the broadcaster.
    # Not the Everyone role: its rule is the same for everyone, so it means no restriction (#630).
    choices: Final = permission_choices(app_state)
    assert choices == [
        ("none", "Everyone (no restriction)"),
        ("role:2", "Subscribers (and the broadcaster)"),
        ("role:3", "VIPs (and the broadcaster)"),
        ("role:4", "Moderators (and the broadcaster)"),
        ("broadcaster", "Only the broadcaster"),
    ]
    for value, label in choices:
        selected = " selected" if value == "none" else ""
        assert f'<option value="{value}"{selected}>' in html and label in html
    assert "Everyone (and the broadcaster)" not in html


def test_the_editor_of_a_saved_script_has_its_settings_and_other_triggers(
    client: TestClient, app_state: _AppState
) -> None:
    app_state.database.add_script(command="greet", source_code="", stores=[])
    app_state.database.set_event_triggers("greet", ["follow"])
    save_v3_script(
        app_state,
        "greet",
        'function main() { chat.send("Hi!"); }',
        [V3TriggerKind.COMMAND, V3TriggerKind.FOLLOW],
        permission="moderator",
        may_control_obs=True,
    )

    html: Final = client.get("/admin/scripts/command/edit?name=greet").text
    assert '<option value="role:4" selected>' in html  # The Moderators role (#505 R9).
    assert re.search(r'id="command-script-obs"[^>]*checked', html)
    # The checker and the block editor see the command and the script's other triggers.
    assert 'data-triggers="command,follow"' in html
    assert 'data-may-control-obs="true"' in html
    assert 'data-script-name="greet"' in html
    # A setting saved before R9 as an old level shows as its role.
    app_state.database.save_v3_script(
        "greet", source_code='function main() { chat.send("Hi!"); }', permission="moderator", may_control_obs=True
    )
    assert '<option value="role:4" selected>' in client.get("/admin/scripts/command/edit?name=greet").text
    event_editor: Final = client.get("/admin/scripts/event/edit?name=greet").text
    assert 'data-triggers="command"' in event_editor
    assert 'data-trigger-inputs="input[name=&#34;event_kinds&#34;], input[data-called-trigger]"' in event_editor


def test_a_script_that_the_everyone_role_may_run_keeps_it_as_its_choice(
    client: TestClient, app_state: _AppState
) -> None:
    """The Everyone role isn't offered (#630), but a setting that holds it shows it until it's changed."""
    app_state.database.add_script(command="greet", source_code="", stores=[])
    save_v3_script(
        app_state,
        "greet",
        'function main() { chat.send("Hi!"); }',
        [V3TriggerKind.COMMAND],
        permission="role:1",
        may_control_obs=False,
    )

    html: Final = client.get("/admin/scripts/command/edit?name=greet").text
    assert '<option value="role:1" selected>Everyone (and the broadcaster)</option>' in html
    assert '<option value="none">Everyone (no restriction)</option>' in html


def test_a_converted_script_asks_to_be_reviewed_until_it_is_saved(client: TestClient, app_state: _AppState) -> None:
    app_state.database.add_script(command="greet", source_code="", stores=[])
    save_v3_script(
        app_state,
        "greet",
        'function main() { chat.send("Hi!"); }',
        [V3TriggerKind.COMMAND],
        permission="none",
        may_control_obs=False,
    )
    # The switch-over to the new language (migration c7e1a5d9b3f2) leaves notes to review.
    with app_state.database._session() as session:  # type: ignore[reportPrivateUsage]
        script = session.get(Script, "greet")
        assert script is not None
        script.migration_notes = json.dumps(["Line 2: The old `PRINT` replies now."])
        session.add(script)
        session.commit()

    assert [card.is_converted for card in command_script_cards(app_state)] == [True]
    editor: Final = client.get("/admin/scripts/command/edit?name=greet").text
    assert len(find_all_by_test_id(editor, "script-migration-notes")) == 1
    assert "<li>Line 2: The old `PRINT` replies now.</li>" in unescape(editor)
    # Saving removes the notes.
    app_state.database.save_v3_script(
        "greet", source_code='function main() { chat.send("Hi!"); }', permission="none", may_control_obs=False
    )
    assert [card.is_converted for card in command_script_cards(app_state)] == [False]
    assert not find_all_by_test_id(client.get("/admin/scripts/command/edit?name=greet").text, "script-migration-notes")


# --- Saving ---


def test_adding_a_command_script_in_the_new_language(client: TestClient, app_state: _AppState) -> None:
    response: Final = client.post(
        "/admin/scripts/command/add",
        data={
            "command": "greet",
            "source_code": GREET.replace("\n", "\r\n"),
            "language": "3",
            "v3_settings": "1",
            "permission": "moderator",
            "may_control_obs": "on",
            "is_code_public": "on",
        },
        headers=_HTMX,
    )

    assert response.status_code == 204, response.text
    script: Final = app_state.database.get_script("greet")
    assert script is not None
    assert (script.language_version, script.source_code) == (3, GREET)
    # Sent as an old level, saved as the audience (#505 R9).
    assert (script.permission, script.may_control_obs, script.is_code_public) == ("role:4", True, True)
    assert [handler.name for handler in app_state.command_handlers] == ["greet"]
    assert app_state.v3_scripts.cached("greet") is not None


def test_saving_shows_every_diagnostic_with_its_position(client: TestClient, app_state: _AppState) -> None:
    source: Final = 'function main() {\n    let x = 1;\n    sound.play("nope");\n}\n'
    response: Final = client.post(
        "/admin/scripts/command/add",
        data={"command": "broken", "source_code": source, "language": "3", "v3_settings": "1", "permission": "viewer"},
        headers=_HTMX,
    )

    assert response.status_code == 422
    assert _diagnostics(response.text) == [
        "Line 2, column 9: unused variable `x`: use it, or name it `_x` (or `_`) if it's unused on purpose",
        "Line 3, column 16: there is no asset with the ID `nope`",
    ]
    assert re.search(r'data-diagnostic-line="3"\s+data-diagnostic-column="16"', response.text)
    assert re.search(r'id="command-script-source"[^>]*aria-invalid="true"', response.text)
    assert app_state.database.get_script("broken") is None


def test_saving_takes_the_settings_and_keeps_them_without_the_fields(client: TestClient, app_state: _AppState) -> None:
    app_state.database.add_script(command="greet", source_code="", stores=[])
    save_v3_script(app_state, "greet", GREET, [V3TriggerKind.COMMAND])

    def update(**fields: str) -> None:
        response = client.post(
            "/admin/scripts/command/update",
            data={"name": "greet", "source_code": GREET, "is_code_public": "on", **fields},
            headers=_HTMX,
        )
        assert response.status_code == 200, response.text
        # Nothing is swapped but the notices that saving clears (#631).
        assert response.headers["HX-Reswap"] == "none"
        assert response.text == '<div id="script-save-notices" class="contents" hx-swap-oob="true"></div>'

    update(v3_settings="1", permission="broadcaster", may_control_obs="on")
    script = app_state.database.get_script("greet")
    assert script is not None and (script.permission, script.may_control_obs) == ("broadcaster", True)

    update()  # A form without the settings (e.g. from before the flag) keeps them.
    script = app_state.database.get_script("greet")
    assert script is not None and (script.permission, script.may_control_obs) == ("broadcaster", True)

    update(v3_settings="1", permission="viewer")
    script = app_state.database.get_script("greet")
    assert script is not None and (script.permission, script.may_control_obs) == ("none", False)

    response: Final = client.post(
        "/admin/scripts/command/update",
        data={"name": "greet", "source_code": GREET, "v3_settings": "1", "permission": "everyone"},
        headers=_HTMX,
    )
    assert response.status_code == 422
    assert "The permission setting &#39;everyone&#39; is unknown." in response.text


def test_the_obs_setting_feeds_the_checker(client: TestClient, app_state: _AppState) -> None:
    source: Final = 'function main() {\n    let _ = obs.scene("Main");\n}\n'
    fields: Final = {"command": "scene", "source_code": source, "language": "3", "v3_settings": "1"}

    refused: Final = client.post("/admin/scripts/command/add", data=fields, headers=_HTMX)
    assert refused.status_code == 422
    assert any("may control OBS" in diagnostic for diagnostic in _diagnostics(refused.text))

    allowed: Final = client.post("/admin/scripts/command/add", data=fields | {"may_control_obs": "on"}, headers=_HTMX)
    assert allowed.status_code == 204, allowed.text


def test_adding_an_event_script_in_the_new_language(client: TestClient, app_state: _AppState) -> None:
    source: Final = """\
function main(trigger: Trigger) {
    match trigger {
        Trigger::Follow(follow) => chat.send("Thanks, {follow.user.name}!"),
    }
}
"""
    fields: Final = {"source_code": source, "event_kinds": ["follow"], "language": "3", "v3_settings": "1"}

    dashed: Final = client.post("/admin/scripts/event/add", data=fields | {"name": "follow-alert"}, headers=_HTMX)
    assert dashed.status_code == 422
    assert "A script name is snake_case" in unescape(dashed.text)

    wrong_events: Final = client.post(
        "/admin/scripts/event/add",
        data=fields | {"name": "follow_alert", "event_kinds": ["raid"]},
        headers=_HTMX,
    )
    assert wrong_events.status_code == 422
    assert _diagnostics(wrong_events.text)  # The match's arm needs the follow trigger.

    response: Final = client.post("/admin/scripts/event/add", data=fields | {"name": "follow_alert"}, headers=_HTMX)
    assert response.status_code == 204, response.text
    script: Final = app_state.database.get_script("follow_alert")
    assert script is not None and (script.language_version, script.source_code) == (3, source)
    assert [trigger.argument for trigger in app_state.database.get_script_triggers("follow_alert")] == ["follow"]


def test_adding_and_saving_a_reward_script_in_the_new_language(
    client: TestClient, app_state: _AppState, twitch: FakeTwitchRewardsApi
) -> None:
    source: Final = admin_reward_scripts.NEW_V3_REWARD_SCRIPT_SOURCE
    response: Final = client.post(
        "/admin/reward-scripts/add",
        data=_REWARD_FIELDS | {"source_code": source, "language": "3", "v3_settings": "1", "permission": "viewer"},
        headers=_HTMX,
    )
    assert response.status_code == 204, response.text
    (reward_script,) = app_state.database.get_reward_scripts()
    assert (reward_script.language_version, reward_script.source_code) == (3, source)
    assert len(twitch.rewards) == 1
    # It calls `tts.say`, so it's a TTS reward: paused while TTS is off.
    assert is_tts_reward(reward_script, app_state.database)

    app_state.database.store_configuration_setting(ConfigurationSettingKind.TTS_ENABLED, "false")
    saved: Final = client.post(
        f"/admin/reward-scripts/{reward_script.id}/update",
        data=_REWARD_FIELDS | {"source_code": source, "is_enabled": "on", "v3_settings": "1", "permission": "viewer"},
        headers=_HTMX,
    )
    assert saved.status_code == 200, saved.text
    updated: Final = app_state.database.get_reward_script(reward_script.id)
    assert updated is not None and updated.is_paused_for_tts and updated.is_paused

    broken: Final = client.post(
        f"/admin/reward-scripts/{reward_script.id}/update",
        data=_REWARD_FIELDS | {"source_code": BROKEN, "v3_settings": "1", "permission": "viewer"},
        headers=_HTMX,
    )
    assert broken.status_code == 422
    assert [diagnostic.split(":")[0] for diagnostic in _diagnostics(broken.text)] == ["Line 2, column 13"]


# --- The live check and Format ---


def test_the_live_check_finds_what_saving_finds(client: TestClient) -> None:
    assert "No problems found." in _check(client, GREET, "command")
    assert _diagnostics(_check(client, BROKEN, "command")) == ["Line 2, column 13: expected an expression, found `;`"]
    assert _diagnostics(_check(client, UNKNOWN_NAME, "command")) == [
        "Line 2, column 9: unused variable `y`: use it, or name it `_y` (or `_`) if it's unused on purpose"
    ]
    # Problems without a position.
    assert "The script needs a trigger." in _check(client, GREET)
    assert "The permission setting &#39;admin&#39; is unknown." in _check(client, GREET, "command", permission="admin")


def test_the_live_check_uses_the_editors_triggers_and_settings(client: TestClient) -> None:
    follow: Final = """\
function main(trigger: Trigger) {
    match trigger {
        Trigger::Follow(_) => chat.send("Thanks!"),
    }
}
"""
    assert "No problems found." in _check(client, follow, "follow")
    assert _diagnostics(_check(client, follow, "raid"))
    assert "No problems found." in _check(client, follow, "follow", "not-a-trigger")

    obs: Final = 'function main() {\n    let _ = obs.scene("Main");\n}\n'
    assert _diagnostics(_check(client, obs, "command"))
    assert "No problems found." in _check(client, obs, "command", may_control_obs="on")


def test_name_literals_are_checked_against_the_names_that_exist(
    client: TestClient, app_state: _AppState, tmp_path: Path
) -> None:
    seed_bundled_assets(app_state.database, tmp_path / "assets")
    create_stored_template(app_state.database, _template("sub-alert"))
    source: Final = """\
function main() {
    sound.play("as_chime");
    let _ = overlay.show("sub-alert", "hi");
    let _ = overlay.show("toast");
    let _ = overlay.show_texts("sub-alert", ["title": "Hi"]);
}
"""
    assert "No problems found." in _check(client, source, "command")
    assert _diagnostics(_check(client, source.replace('"as_chime"', '"chimes"'), "command")) == [
        "Line 2, column 16: there is no asset with the ID `chimes`: did you mean `as_chime` (chime)?"
    ]
    # Assets are referred to by their IDs (#704): a name gets its ID as the suggestion (the editor's quick fix).
    checked: Final = _check(client, source.replace('"as_chime"', '"chime"'), "command")
    assert _diagnostics(checked) == [
        'Line 2, column 16: `chime` is an asset\'s name, but assets are referred to by their ID: write `"as_chime"`'
    ]
    assert 'data-diagnostic-suggestion="&#34;as_chime&#34;"' in checked
    # The analysis lists the assets for completion (by name, inserting the ID) and hover help.
    assert '{"id": "as_chime", "kind": "Sound", "name": "chime"}' in checked
    assert _diagnostics(_check(client, 'function main() { sound.clip("nope"); }', "command")) == [
        "Line 1, column 30: there is no clip named `nope`"
    ]
    texts: Final = 'function main() {\n    let _ = overlay.show_texts("sub-alrt", ["title": "Hi"]);\n}\n'
    assert _diagnostics(_check(client, texts, "command")) == [
        "Line 2, column 32: there is no template named `sub-alrt`: did you mean `sub-alert`?"
    ]
    names: Final = managed_names(app_state)
    assert set(names) == {"Asset", "Clip", "Template", "Layer"}
    assert {"as_chime", "as_pop", "as_sparkle"} <= names["Asset"]
    assert {"sub-alert", "toast"} <= names["Template"]


def _analysis(html: str) -> Optional[dict[str, Any]]:
    """The code editor's analysis in the live check's answer (#634)."""
    found: Final = re.search(r'<script type="application/json" data-script-analysis>(.*?)</script>', html, re.DOTALL)
    return None if found is None else json.loads(found.group(1))


def test_the_live_check_answers_with_the_code_editors_analysis(client: TestClient, app_state: _AppState) -> None:
    analysis: Final = _analysis(_check(client, GREET, "command"))
    assert analysis is not None
    assert [symbol["detail"] for symbol in analysis["symbols"]] == [
        "function main(name: String)",
        "parameter name: String",
    ]
    assert analysis["calls"][0][4:] == ["built-in function", "chat.reply(text: String)"]
    assert set(analysis["names"]) == {"Asset", "Clip", "Template", "Layer"}
    # Code with problems is analyzed too (as far as it's checked); code that doesn't parse isn't.
    assert _analysis(_check(client, UNKNOWN_NAME, "command")) is not None
    assert _analysis(_check(client, BROKEN, "command")) is None


def test_the_catalogue_lists_the_built_ins(client: TestClient) -> None:
    response: Final = client.get("/admin/scripts/v3/catalogue", headers=_HTMX)
    assert response.status_code == 200
    catalogue: Final = response.json()
    assert "chat" in catalogue["namespaces"]
    assert any(function["text"] == "chat.reply(text: String)" for function in catalogue["functions"])
    assert "String" in catalogue["methods"]


def test_format_writes_the_canonical_code(client: TestClient) -> None:
    messy: Final = 'function main(name:String){chat.reply("Hello, {name}!");}  // greets\r\n'
    response: Final = client.post("/admin/scripts/v3/format", data={"source_code": messy}, headers=_HTMX)
    assert response.status_code == 200
    assert response.json() == {
        "code": 'function main(name: String) {\n    chat.reply("Hello, {name}!");\n}  // greets\n'
    }

    broken: Final = client.post("/admin/scripts/v3/format", data={"source_code": BROKEN}, headers=_HTMX)
    assert broken.status_code == 422
    assert "syntax errors" in broken.json()["error"]


# --- TTS rewards ---


@pytest.mark.parametrize(
    ("source", "reads"),
    [
        ('function main() ~> Decision { let _ = tts.say("hi"); Decision::Fulfill }', True),
        ('function say() { spawn tts.say("hi"); }\nfunction main() ~> Decision { say(); Decision::Fulfill }', True),
        ('function main() ~> Decision { log("tts.say(x)"); Decision::Fulfill }', False),
        ("function main() ~> Decision { Decision::Fulfill }", False),
    ],
)
def test_a_new_language_reward_script_reads_texts_out_if_it_calls_tts_say(source: str, reads: bool) -> None:
    assert reads_text_out_v3(source) is reads


_LIBRARIES: Final = {
    "speech": "export function read(text: String) { spawn tts.say(text); }\nexport function quiet() {}\n",
    "wrapper": "import speech;\nexport function relay(text: String) { speech.read(text); }\n",
    "ping": "import pong;\nexport function a() { pong.b(); }\n",
    "pong": "import ping;\nexport function b() { ping.a(); }\n",
}


@pytest.mark.parametrize(
    ("source", "reads"),
    [
        ('import speech;\nfunction main() ~> Decision { speech.read("hi"); Decision::Fulfill }', True),
        ('import speech as s;\nfunction main() ~> Decision { s.read("hi"); Decision::Fulfill }', True),
        ('import speech;\nfunction main() ~> Decision { "hi".read(); Decision::Fulfill }', True),
        ('import wrapper;\nfunction main() ~> Decision { wrapper.relay("hi"); Decision::Fulfill }', True),
        ("import speech;\nfunction main() ~> Decision { speech.quiet(); Decision::Fulfill }", False),
        ("import ping;\nfunction main() ~> Decision { ping.a(); Decision::Fulfill }", False),
        ('import missing;\nfunction main() ~> Decision { missing.read("hi"); Decision::Fulfill }', False),
    ],
)
def test_tts_detection_follows_the_functions_of_imported_libraries(source: str, reads: bool) -> None:
    assert reads_text_out_v3(source, _LIBRARIES.get) is reads


# --- Script names and "Called by scripts" (PR 18, §5.8) ---

# `chat.reply` needs a chat message: called runs have none, so a called script sends instead.
SEND_GREETING: Final = 'function main(name: String) {\n    chat.send("Hello, {name}!");\n}\n'
_COMMAND_FIELDS: Final = {"source_code": SEND_GREETING, "language": "3", "v3_settings": "1", "permission": "viewer"}


def _kinds(app_state: _AppState, name: str) -> set[str]:
    return {str(trigger.kind) for trigger in app_state.database.get_script_triggers(name)}


def test_a_new_command_script_gets_a_snake_case_name_made_from_its_command(
    client: TestClient, app_state: _AppState
) -> None:
    response: Final = client.post(
        "/admin/scripts/command/add", data=_COMMAND_FIELDS | {"command": "give-points"}, headers=_HTMX
    )
    assert response.status_code == 204, response.text
    assert app_state.database.get_script("give_points") is not None
    assert app_state.database.get_script("give-points") is None
    assert "/admin/scripts/command/edit?name=give_points" in response.headers["HX-Redirect"]
    assert "!give-points added." in unescape(response.headers["HX-Trigger"])
    assert [handler.name for handler in app_state.command_handlers] == ["give-points"]


def test_a_new_command_scripts_name_can_be_entered_and_is_checked(client: TestClient, app_state: _AppState) -> None:
    for name, message in [
        ("Give-Points", "A script name is snake_case"),
        ("call", "The name call is taken"),
    ]:
        refused = client.post(
            "/admin/scripts/command/add", data=_COMMAND_FIELDS | {"command": "gp", "script_name": name}, headers=_HTMX
        )
        assert refused.status_code == 422
        assert message in unescape(refused.text)
    added: Final = client.post(
        "/admin/scripts/command/add", data=_COMMAND_FIELDS | {"command": "gp", "script_name": "points"}, headers=_HTMX
    )
    assert added.status_code == 204, added.text
    assert app_state.database.get_script("points") is not None
    taken: Final = client.post(
        "/admin/scripts/command/add", data=_COMMAND_FIELDS | {"command": "gp2", "script_name": "points"}, headers=_HTMX
    )
    assert taken.status_code == 422
    assert "A script with this name already exists." in unescape(taken.text)


def test_the_new_command_editor_offers_the_script_name_and_called_by_scripts(client: TestClient) -> None:
    html: Final = client.get("/admin/scripts/command/new?language=3").text
    assert 'name="script_name"' in html
    assert re.search(r'name="called_by_scripts"[^>]*value="called"', html) or re.search(
        r'value="called"[^>]*name="called_by_scripts"', html
    )
    assert "input[data-called-trigger]" in html


def test_called_by_scripts_is_set_in_the_editors(client: TestClient, app_state: _AppState) -> None:
    added: Final = client.post(
        "/admin/scripts/command/add",
        data=_COMMAND_FIELDS | {"command": "greet", "called_by_scripts": "called"},
        headers=_HTMX,
    )
    assert added.status_code == 204, added.text
    assert _kinds(app_state, "greet") == {"command", "called"}
    editor: Final = client.get("/admin/scripts/command/edit?name=greet").text
    assert re.search(r'id="command-script-called"[^>]*checked', editor)
    assert 'data-triggers="command"' in editor  # "Called by scripts" comes from the checkbox.

    caller_source: Final = 'function main() {\n    let _ = scripts.greet("Ann");\n}\n'
    caller: Final = client.post(
        "/admin/scripts/command/add",
        data=_COMMAND_FIELDS | {"command": "caller", "source_code": caller_source},
        headers=_HTMX,
    )
    assert caller.status_code == 204, caller.text

    # Switching it off would break the caller.
    refused: Final = client.post(
        "/admin/scripts/command/update", data=_COMMAND_FIELDS | {"name": "greet", "command": "greet"}, headers=_HTMX
    )
    assert refused.status_code == 422
    assert "Saving would break this script, which calls it:" in unescape(refused.text)
    assert _kinds(app_state, "greet") == {"command", "called"}
    # Deleting it too.
    deleted: Final = client.post("/admin/scripts/command/delete", data={"name": "greet"}, headers=_HTMX)
    assert deleted.status_code == 200
    assert "The script &#39;greet&#39; can&#39;t be deleted" in deleted.headers["HX-Trigger"] or (
        "can't be deleted" in unescape(deleted.headers["HX-Trigger"])
    )
    assert app_state.database.get_script("greet") is not None

    client.post("/admin/scripts/command/delete", data={"name": "caller"}, headers=_HTMX)
    switched_off: Final = client.post(
        "/admin/scripts/command/update", data=_COMMAND_FIELDS | {"name": "greet", "command": "greet"}, headers=_HTMX
    )
    assert switched_off.status_code == 200, switched_off.text
    assert _kinds(app_state, "greet") == {"command"}


def test_an_event_script_can_be_called_by_scripts(client: TestClient, app_state: _AppState) -> None:
    source: Final = 'function main(trigger: Trigger) {\n    log("{trigger:?}");\n}\n'
    fields: Final = {"source_code": source, "language": "3", "v3_settings": "1", "permission": "viewer"}
    added: Final = client.post(
        "/admin/scripts/event/add",
        data=fields | {"name": "alert", "event_kinds": ["follow"], "called_by_scripts": "called"},
        headers=_HTMX,
    )
    assert added.status_code == 204, added.text
    assert _kinds(app_state, "alert") == {"event", "called"}
    saved: Final = client.post(
        "/admin/scripts/event/update", data=fields | {"name": "alert", "event_kinds": ["follow"]}, headers=_HTMX
    )
    assert saved.status_code == 200, saved.text
    assert _kinds(app_state, "alert") == {"event"}


def test_a_reward_script_cant_be_called_by_scripts(
    client: TestClient, app_state: _AppState, twitch: FakeTwitchRewardsApi
) -> None:
    # Spec §5.3/§6.5: the reward editor doesn't offer "Called by scripts", and saving refuses it.
    editor: Final = client.get("/admin/reward-scripts/new?language=3").text
    assert 'data-testid="script-v3-settings"' in editor and 'name="called_by_scripts"' not in editor
    fields: Final = _REWARD_FIELDS | {
        "source_code": admin_reward_scripts.NEW_V3_REWARD_SCRIPT_SOURCE,
        "language": "3",
        "v3_settings": "1",
        "permission": "viewer",
    }
    refused: Final = client.post(
        "/admin/reward-scripts/add", data=fields | {"called_by_scripts": "called"}, headers=_HTMX
    )
    assert refused.status_code == 422
    assert "A reward script can't be called by scripts." in unescape(refused.text)
    assert not app_state.database.get_reward_scripts() and not twitch.rewards

    added: Final = client.post("/admin/reward-scripts/add", data=fields, headers=_HTMX)
    assert added.status_code == 204, added.text
    (reward_script,) = app_state.database.get_reward_scripts()
    assert "called" not in _kinds(app_state, reward_script.script_name)
    updated: Final = client.post(
        f"/admin/reward-scripts/{reward_script.id}/update",
        data=fields | {"called_by_scripts": "called"},
        headers=_HTMX,
    )
    assert updated.status_code == 422
    assert "called" not in _kinds(app_state, reward_script.script_name)


def test_a_new_reward_script_gets_a_snake_case_name_made_from_its_title(
    client: TestClient, app_state: _AppState
) -> None:
    response: Final = client.post(
        "/admin/reward-scripts/add",
        data=_REWARD_FIELDS
        | {
            "source_code": admin_reward_scripts.NEW_V3_REWARD_SCRIPT_SOURCE,
            "language": "3",
            "v3_settings": "1",
            "permission": "viewer",
        },
        headers=_HTMX,
    )
    assert response.status_code == 204, response.text
    (reward_script,) = app_state.database.get_reward_scripts()
    assert reward_script.script_name == "read_my_message"
    assert _kinds(app_state, "read_my_message") == {"reward"}
    editor: Final = client.get(f"/admin/reward-scripts/{reward_script.id}/edit").text
    assert 'data-script-name="read_my_message"' in editor
