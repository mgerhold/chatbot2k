"""Test runs of new-language scripts in the script editors (#491, PR 20; spec §7.7, §6.3.11): the Test section's
endpoint runs the editor's code with its unsaved settings for a fake trigger of every kind (chat command with arguments,
call by another script, redemption with the moderator's decision, Twitch events, chat message), from a sender with a
chosen platform and roles, and answers with the timeline: effects, `log` lines, waits, spawned runs, called scripts,
signals, store changes and the decision. Only fakes: nothing reaches Twitch or Discord."""

import re
from html import unescape
from types import SimpleNamespace
from typing import Final

import pytest
from fastapi.testclient import TestClient

from chatbot2k.config import SCRIPTING_V3_ENV_VARIABLE
from chatbot2k.script_test_runs import FakeSender
from chatbot2k.script_test_runs import sender_choices
from chatbot2k.script_test_runs import sender_facts
from chatbot2k.script_test_runs import sender_user
from chatbot2k.script_test_runs import value_text
from chatbot2k.script_versions import save_v3_script
from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.builtins.users import user_value
from chatbot2k.scripting.catalogue.triggers import TriggerKind as V3TriggerKind
from chatbot2k.scripting.runtime.values import NONE
from chatbot2k.types.sender_facts import DiscordMemberFacts
from chatbot2k.types.sender_facts import TwitchBadgeFacts
from test import test_admin_scripts_v3 as editors
from test.html_helpers import find_all_by_test_id
from test.html_helpers import find_by_test_id
from test.scripting.test_language_version import _AppState  # pyright: ignore[reportPrivateUsage]

# The fixtures of the editors' tests: the app with the new language's routes, its database and the developer flag.
database = editors.database
app_state = editors.app_state
flag = editors.flag
twitch = editors.twitch
client = editors.client

_HTMX: Final = {"HX-Request": "true"}
_COMMAND_TEST: Final = {
    "command": "greet",
    "v3_test_triggers": "command",
    "test_trigger": "command",
    "sender_name": "Alice",
    "sender_platform": "Twitch",
    "test_mode": "preview",
    "permission": "none",
}


def _entries(html: str) -> list[tuple[str, str]]:
    """The timeline as (kind, text without markup) pairs."""
    found: Final = re.findall(
        r'<li class="flex gap-3" data-testid="fake-redeem-entry" data-kind="([a-z_]+)">(.*?)</li>', html, re.DOTALL
    )
    return [(kind, " ".join(unescape(re.sub(r"<[^>]+>", " ", body)).split())) for kind, body in found]


def _kinds(html: str) -> list[str]:
    return [kind for kind, _ in _entries(html)]


def _errors(html: str) -> list[str]:
    return [unescape(text) for text in re.findall(r'<li class="break-words whitespace-pre-line">(.*?)</li>', html)]


def _test(client: TestClient, source: str, **fields: str | list[str]) -> str:
    response: Final = client.post(
        "/admin/scripts/v3/test", data={**_COMMAND_TEST, "source_code": source, **fields}, headers=_HTMX
    )
    assert response.status_code == 200, response.text
    return response.text


# --- Chat commands ---


def test_a_command_test_runs_the_editors_code_with_the_arguments_as_a_preview(client: TestClient) -> None:
    source: Final = """\
function main(name: String) {
    log("greeting {name}");
    chat.reply("Hello, {name}!");
    chat.send("Welcome!");
}
"""
    html: Final = _test(client, source, command_arguments='"Bob B"')
    entries: Final = _entries(html)
    assert [kind for kind, _ in entries] == ["command", "log", "chat_message", "chat_message", "finished"]
    assert entries[0][1].startswith('Alice sends the command “!greet "Bob B"”')
    assert "From Alice on Twitch (no roles)." in entries[0][1]
    assert "greeting Bob B" in entries[1][1]
    assert entries[2][1] == "The script answers “Hello, Bob B!”"
    assert entries[3][1] == "The script sends a chat message “Welcome!”"
    assert 'aria-label="What would happen"' in html


def test_arguments_that_dont_fit_show_the_usage_line_and_the_script_doesnt_run(client: TestClient) -> None:
    html: Final = _test(client, 'function main(amount: Int) {\n    log("{amount}");\n}\n', command_arguments="x")
    entries: Final = _entries(html)
    assert [kind for kind, _ in entries] == ["command", "refused"]
    assert "Usage: !greet <amount: whole number>" in entries[1][1]


def test_an_unclosed_quote_or_a_script_with_errors_keeps_the_test_from_running(client: TestClient) -> None:
    assert _errors(_test(client, "function main() {}\n", command_arguments='"open')) == [
        "Arguments: a quote isn't closed."
    ]
    errors: Final = _errors(_test(client, "function main() {\n    let x = ;\n}\n"))
    assert len(errors) == 1 and errors[0].startswith("Script: Line 2, column 13:")


def test_the_permission_setting_is_checked_against_the_senders_roles(client: TestClient) -> None:
    source: Final = 'function main() {\n    chat.send("Done.");\n}\n'
    refused: Final = _entries(_test(client, source, permission="role:4", sender_roles="role:3"))
    assert [kind for kind, _ in refused] == ["command", "refused"]
    assert "Only members of the role Moderators may run this script." in refused[1][1]
    assert "From Alice on Twitch (roles: VIPs)." in refused[0][1]
    allowed: Final = _kinds(_test(client, source, permission="role:4", sender_roles=["role:3", "role:4"]))
    assert allowed == ["command", "chat_message", "finished"]
    only_the_broadcaster: Final = _entries(_test(client, source, permission="broadcaster", sender_roles="role:4"))
    assert "Only the broadcaster may run this script." in only_the_broadcaster[1][1]
    broadcaster: Final = _entries(_test(client, source, permission="broadcaster", sender_roles="broadcaster"))
    assert [kind for kind, _ in broadcaster] == ["command", "chat_message", "finished"]
    assert "From Alice on Twitch (the broadcaster)." in broadcaster[0][1]


def test_a_sender_role_that_isnt_one_keeps_the_test_from_running(client: TestClient) -> None:
    source: Final = "function main() {}\n"
    assert _errors(_test(client, source, sender_roles="moderator")) == ["Sender: 'moderator' isn't a role."]
    assert _errors(_test(client, source, sender_roles="role:99")) == ["Sender: a chosen role doesn't exist anymore."]
    assert _errors(_test(client, source, permission="role:99")) == [
        "Script: The role of the permission setting doesn't exist anymore. Choose another one."
    ]


@pytest.mark.parametrize(
    ("platform", "roles", "facts"),
    [
        ("Twitch", ["broadcaster"], "broadcaster true, Twitch moderator false, Discord admin false"),
        ("Twitch", ["role:4"], "broadcaster false, Twitch moderator false, Discord admin false"),
        ("Discord", ["role:4"], "broadcaster false, Twitch moderator false, Discord admin false"),
    ],
)
def test_the_sender_is_the_runs_caller_on_the_chosen_platform(
    client: TestClient, platform: str, roles: list[str], facts: str
) -> None:
    # Its roles don't come with made-up badges: `users.*` sees a viewer without any (`has_role`: `test_v3_runs.py`).
    source: Final = """\
function main() {
    log("{run.caller():?} {run.origin():?}");
    if let u = run.caller() {
        log("broadcaster {u.is_broadcaster()}, Twitch moderator {users.is_twitch_moderator(u)}, "
            + "Discord admin {users.is_discord_admin(u)}");
    }
}
"""
    html: Final = _test(client, source, sender_platform=platform, sender_roles=roles)
    entries: Final = _entries(html)
    assert f"platform: Platform::{platform}" in entries[1][1]
    assert 'name: "Alice"' in entries[1][1] and "RunOrigin::TestPreview" in entries[1][1]
    assert f"“{facts}”" in entries[2][1]


def test_user_arguments_are_looked_up_on_the_senders_platform(client: TestClient) -> None:
    # Discord: only the message's mentions and known members; a test message has none, so nobody is found.
    html: Final = _test(
        client,
        'function main(target: User) {\n    log("{target}");\n}\n',
        command_arguments="Bob",
        sender_platform="Discord",
    )
    entries: Final = _entries(html)
    assert [kind for kind, _ in entries] == ["command", "refused"]
    assert "Usage: !greet <target" in entries[1][1]


def test_an_unknown_platform_is_refused(client: TestClient) -> None:
    response: Final = client.post(
        "/admin/scripts/v3/test", data={**_COMMAND_TEST, "source_code": "", "sender_platform": "Irc"}, headers=_HTMX
    )
    assert response.status_code == 422


# --- The timeline ---


def test_stored_values_change_only_in_the_test(client: TestClient, app_state: _AppState) -> None:
    source: Final = """\
store count: Int = 41;
store points: per User Int = 0;

function main() {
    count += 1;
    if let user = run.caller() {
        points[user] += 5;
    }
}
"""
    app_state.database.add_script(command="greet", source_code="", script_json="", stores=[])
    save_v3_script(app_state, "greet", source, [V3TriggerKind.COMMAND])
    html: Final = _test(client, source, v3_test_script="greet")
    entries: Final = _entries(html)
    assert [kind for kind, _ in entries] == ["command", "store_changes", "finished"]
    assert "count 41 → 42" in entries[1][1]
    assert "points[Alice] 0 → 5" in entries[1][1]
    row: Final = app_state.database.get_script_store(script_name="greet", store_name="count")
    assert row is not None and '"value":41' in row.value_json


def test_waits_spawned_runs_and_signals_show_in_the_order_they_happened(client: TestClient) -> None:
    source: Final = """\
signal ping;

function main() {
    spawn helper();
    signal.send(ping);
    let _ = signal.wait(ping, 5s);
    time.wait(5s);
    let _ = chat.wait("!join", 10s);
    chat.send("done");
}

function helper() {
    log("helper ran");
}
"""
    entries: Final = _entries(_test(client, source))
    assert [kind for kind, _ in entries] == [
        "command",
        "spawned",
        "signal",
        "signal",
        "wait",
        "wait",
        "chat_message",
        "log",
        "finished",
    ]
    assert "`spawn helper`" in entries[1][1]
    assert "`signal.send` of `ping`" in entries[2][1]
    assert "returns true at once" in entries[3][1]
    assert "`time.wait` for 5s: not waited in this test." in entries[4][1]
    assert "not waited in this test; no message arrives." in entries[5][1]
    assert "helper ran" in entries[7][1]


def test_a_failing_spawned_run_and_a_failing_script_show_their_errors(client: TestClient) -> None:
    source: Final = """\
function main() {
    spawn broken();
    let n = 0;
    log("{10 / n}");
}

function broken() {
    let xs: List<Int> = [];
    log("{xs[3]}");
}
"""
    entries: Final = _entries(_test(client, source))
    assert [kind for kind, _ in entries] == ["command", "spawned", "error", "error"]
    # A preview waits for the spawned runs, so their errors come before the script's (at the end).
    assert entries[2][1].startswith("A spawned run failed")
    assert entries[3][1].startswith("The script failed (line 4)")


def test_a_call_of_another_script_runs_in_the_test_and_shows_its_result(
    client: TestClient, app_state: _AppState
) -> None:
    app_state.database.add_script(command="helper", source_code="", script_json="", stores=[])
    save_v3_script(
        app_state, "helper", 'function main() {\n    log("helper");\n}\n', [V3TriggerKind.COMMAND, V3TriggerKind.CALLED]
    )
    app_state.database.set_called_trigger("helper", called=True)
    source: Final = "function main() {\n    let _ = scripts.helper();\n}\n"
    entries: Final = _entries(_test(client, source))
    assert [kind for kind, _ in entries] == ["command", "call", "log", "call", "finished"]
    assert "scripts.helper(…)" in entries[1][1]
    assert "In the script “helper”." in entries[2][1]
    assert "returns `RunResult::Finished`" in entries[3][1]


def test_store_changes_of_called_and_spawned_scripts_show_with_their_names(
    client: TestClient, app_state: _AppState
) -> None:
    helper_source: Final = "store calls: Int = 7;\n\nfunction main() {\n    calls += 1;\n}\n"
    app_state.database.add_script(command="helper", source_code="", script_json="", stores=[])
    save_v3_script(app_state, "helper", helper_source, [V3TriggerKind.COMMAND, V3TriggerKind.CALLED])
    app_state.database.set_called_trigger("helper", called=True)
    source: Final = "function main() {\n    let _ = scripts.helper();\n    spawn scripts.helper();\n}\n"
    entries: Final = _entries(_test(client, source))
    changes: Final = [text for kind, text in entries if kind == "store_changes"]
    assert len(changes) == 1
    # Each run works on a copy of its own, so both start from the saved value.
    assert changes[0].count("helper: calls 7 → 8") == 2
    assert "Each called script works on a copy of its own." in changes[0]
    row: Final = app_state.database.get_script_store(script_name="helper", store_name="calls")
    assert row is None or '"value":7' in row.value_json


def test_a_test_on_stream_needs_the_running_bot(client: TestClient) -> None:
    assert _errors(_test(client, "function main() {}\n", test_mode="on_stream")) == [
        "The bot isn't running, so nothing can happen on stream. Try again in a moment."
    ]


# --- Other trigger kinds ---


def test_a_call_test_checks_the_permission_against_the_user_who_started_the_run(client: TestClient) -> None:
    source: Final = """\
function main(trigger: Trigger, amount: Int) {
    match trigger {
        Trigger::Command(_) => log("command {amount}"),
        Trigger::Called(call) => log("called by {call.script} with {amount}"),
    }
}
"""
    called: Final = {"test_trigger": "called", "called_by_scripts": "called", "caller_script": "shop"}
    entries: Final = _entries(_test(client, source, command_arguments="5", **called))
    assert [kind for kind, _ in entries] == ["call", "log", "finished"]
    assert entries[0][1].startswith("The script “shop” calls it")
    assert "called by shop with 5" in entries[1][1]
    refused: Final = _entries(_test(client, source, command_arguments="5", permission="broadcaster", **called))
    assert [kind for kind, _ in refused] == ["call", "refused"]


def test_a_trigger_that_isnt_on_cant_be_tested(client: TestClient) -> None:
    assert _errors(_test(client, "function main() {}\n", test_trigger="called")) == [
        "The script has no trigger “Called by a script”: turn it on first."
    ]


def test_an_event_test_runs_for_a_fake_event_with_its_fields(client: TestClient) -> None:
    source: Final = """\
function main(trigger: Trigger) {
    match trigger {
        Trigger::Raid(event) => chat.send("Welcome, {event.user.name} with {event.viewers}!"),
    }
}
"""
    fields: Final = {"v3_test_triggers": "", "event_kinds": ["raid"], "test_trigger": "raid", "name": "raid_alert"}
    html: Final = _test(client, source, test_user="Raider", test_viewers="42", **fields)
    entries: Final = _entries(html)
    assert [kind for kind, _ in entries] == ["event", "chat_message", "finished"]
    assert "Raider" in entries[0][1]
    assert entries[1][1] == "The script sends a chat message “Welcome, Raider with 42!”"


@pytest.mark.parametrize(
    ("decision", "expected"),
    [
        ("Decision::Fulfill", ["redeemed", "text_check", "log", "fulfilled"]),
        ('Decision::Refund("No.")', ["redeemed", "text_check", "log", "refunded", "chat_message"]),
    ],
)
def test_a_reward_test_checks_the_text_runs_the_script_and_applies_its_decision(
    client: TestClient, app_state: _AppState, monkeypatch: pytest.MonkeyPatch, decision: str, expected: list[str]
) -> None:
    def translation(key: object) -> str:
        return f"{key}: {{reason}}"

    translations: Final = SimpleNamespace(get_translation=translation)
    monkeypatch.setattr(type(app_state), "translations_manager", property(lambda _: translations))
    source: Final = f"""\
function main(trigger: Trigger) ~> Decision {{
    let Trigger::Reward(redemption) = trigger;
    log("{{redemption.user.name}}: {{redemption.input}}");
    {decision}
}}
"""
    fields: Final = {
        "v3_test_triggers": "reward",
        "test_trigger": "reward",
        "title": "Say it",
        "cost": "100",
        "is_user_input_required": "on",
        "check_terms": "on",
        "fake_user": "Viewer1",
        "fake_text": "hello there",
        "fake_review": "allowed",
    }
    entries: Final = _entries(_test(client, source, **fields))
    assert [kind for kind, _ in entries] == expected
    assert entries[0][1].startswith("Viewer1 redeems “Say it” (100 points)")
    assert "Viewer1: hello there" in entries[2][1]


def test_a_reward_test_without_the_required_text_cant_run(client: TestClient) -> None:
    fields: Final = {
        "v3_test_triggers": "reward",
        "test_trigger": "reward",
        "title": "Say it",
        "is_user_input_required": "on",
    }
    source: Final = "function main(trigger: Trigger) ~> Decision {\n    let _ = trigger;\n    Decision::Fulfill\n}\n"
    assert _errors(_test(client, source, **fields)) == [
        "Viewer's text: enter a text (viewers must enter one for this reward)."
    ]


# --- The editors ---


@pytest.mark.parametrize(
    ("path", "kind"),
    [
        ("/admin/scripts/command/new?language=3", "command"),
        ("/admin/scripts/event/new?language=3", "follow"),
        ("/admin/reward-scripts/new?language=3", "reward"),
    ],
)
def test_the_editors_have_the_test_section_of_the_new_language(client: TestClient, path: str, kind: str) -> None:
    html: Final = client.get(path).text
    assert len(find_all_by_test_id(html, "script-v3-test")) == 1
    assert find_by_test_id(html, "v3-test-fields")["data-kind"] == kind
    # "Called by a script" can always be chosen, except for a reward script (spec §5.3/§6.5).
    assert ('<option value="called"' in html) == (kind != "reward")
    for old in ("command-script-test", "event-script-test", "fake-redeem"):
        assert find_all_by_test_id(html, old) == []


def test_the_fields_follow_the_chosen_trigger(client: TestClient, app_state: _AppState) -> None:
    command: Final = client.get("/admin/scripts/v3/test-fields", params={"test_trigger": "command"}).text
    assert 'name="sender_name"' in command and 'name="command_arguments"' in command
    choices: Final = sender_choices(app_state)
    assert choices == [
        ("broadcaster", "Broadcaster"),
        ("role:1", "Everyone"),
        ("role:2", "Subscribers"),
        ("role:3", "VIPs"),
        ("role:4", "Moderators"),
    ]
    for value, label in choices:  # The sender's checkboxes are fed by the list, the broadcaster checked.
        checked = " checked" if value == "broadcaster" else ""
        assert f'name="sender_roles" value="{value}"{checked}>' in command and label in command
    pattern: Final = client.get("/admin/scripts/v3/test-fields", params={"test_trigger": "chat_pattern"}).text
    assert 'name="chat_message"' in pattern
    raid: Final = client.get("/admin/scripts/v3/test-fields", params={"test_trigger": "raid"}).text
    assert 'name="test_viewers"' in raid
    reward: Final = client.get("/admin/scripts/v3/test-fields", params={"test_trigger": "reward"}).text
    assert 'name="fake_review"' in reward
    assert client.get("/admin/scripts/v3/test-fields", params={"test_trigger": "nope"}).status_code == 422


def test_without_the_flag_the_test_endpoints_dont_exist(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(SCRIPTING_V3_ENV_VARIABLE, raising=False)
    html: Final = client.get("/admin/scripts/command/new").text
    assert find_all_by_test_id(html, "script-v3-test") == []
    assert len(find_all_by_test_id(html, "command-script-test")) == 1


# --- Helpers ---


def test_the_sender_is_a_fake_user_with_the_chosen_roles_and_platform() -> None:
    sender: Final = FakeSender.of_choices("Some One", Platform.DISCORD, ["role:4", "role:3"])
    assert isinstance(sender, FakeSender)
    assert sender == FakeSender(
        name="Some One", platform=Platform.DISCORD, is_broadcaster=False, roles=frozenset({3, 4})
    )
    user: Final = sender_user(sender)
    assert user == user_value(Platform.DISCORD, "test-some_one", "some_one", "Some One")
    assert value_text(user).endswith('name: "Some One" }')
    facts: Final = sender_facts(sender)
    assert isinstance(facts, DiscordMemberFacts) and not facts.is_administrator  # No made-up facts (R9).
    badges: Final = sender_facts(FakeSender(name="x"))
    assert isinstance(badges, TwitchBadgeFacts) and not badges.is_broadcaster  # Never taken for the real one.
    assert not badges.is_moderator and not badges.is_vip
    assert FakeSender.of_choices("x", Platform.TWITCH, ["broadcaster"]) == FakeSender(name="x")
    assert FakeSender.of_choices("x", Platform.TWITCH, ["none"]) == "Sender: 'none' isn't a role."


def test_values_show_in_their_debug_form() -> None:
    assert value_text(NONE) == "none"
    assert value_text('a"b') == '"a\\"b"'
    assert value_text((1, 2.5, True)) == "[1, 2.5, true]"
    assert value_text({}) == "[:]"
    assert value_text({"a": 1}) == '["a": 1]'
