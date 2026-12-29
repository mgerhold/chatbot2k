"""Script calls (PR 18, spec §5.8): `scripts.<name>(…)` starts a separate run of a new-language script with the
trigger "called by scripts" and gives a `RunResult`; `spawn scripts.<name>(…)` doesn't wait. Calls are checked against
the callee's `main` when saving, a save that would break a caller is refused, and the called run checks its own
permission setting against the user who started the run tree."""

import asyncio
from collections.abc import Iterator
from collections.abc import Mapping
from collections.abc import Sequence
from pathlib import Path
from typing import Final
from typing import Optional

import pytest
from sqlmodel import SQLModel

from chatbot2k import command_scripts
from chatbot2k.command_scripts import CommandScriptError
from chatbot2k.config import SCRIPTING_V3_ENV_VARIABLE
from chatbot2k.database.engine import Database
from chatbot2k.script_runs.preview_effects import PreviewEffects
from chatbot2k.script_versions import V3SaveError
from chatbot2k.script_versions import remove_v3_triggers
from chatbot2k.script_versions import save_v3_script
from chatbot2k.script_versions import script_name_problem
from chatbot2k.script_versions import suggested_script_name
from chatbot2k.scripting.builtins.host import Origin
from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.builtins.users import user_value
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.checker.declarations import CalledParameter
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.declarations import ScriptInterface
from chatbot2k.scripting.checker.script import check_script
from chatbot2k.scripting.checker.types import PrimitiveType
from chatbot2k.scripting.diagnostics import DiagnosticCode as C
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.runtime.runs import ChatTargets
from chatbot2k.scripting.runtime.runs import CommandStart
from chatbot2k.scripting.runtime.runs import DaemonStart
from chatbot2k.scripting.runtime.runs import EventStart
from chatbot2k.scripting.runtime.runs import RunStart
from chatbot2k.scripting.runtime.runs import V3RunResult
from chatbot2k.scripting.runtime.runs import run_v3_script
from chatbot2k.scripting.runtime.values import UserValue
from chatbot2k.scripting_engine.triggers import TriggerKind as StoredTriggerKind
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from test.scripting import spec_examples
from test.scripting.fake_host import FakeHost
from test.scripting.fake_host import run as run_with_fake_host
from test.scripting.v3_runs import RunAppState
from test.scripting.v3_runs import command
from test.scripting.v3_runs import prepare
from test.test_event_scripts import _follow  # pyright: ignore[reportPrivateUsage]

GREET: Final = 'function main(n: Int(1..=10)) { log("greeted {n}"); }'
CALLER: Final = 'function main() {\n    let result = scripts.greet(3);\n    log("{result:?}");\n}\n'
INT: Final = PrimitiveType("Int")


class _AppState(RunAppState):
    def __init__(self, database: Database) -> None:
        super().__init__()
        self._database = database


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    database.store_configuration_setting(ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT, "5")
    yield database


@pytest.fixture
def app_state(database: Database, monkeypatch: pytest.MonkeyPatch) -> _AppState:
    monkeypatch.setenv(SCRIPTING_V3_ENV_VARIABLE, "1")
    return _AppState(database)


def _add(app_state: _AppState, name: str, source: str, *, called: bool = True, permission: str = "viewer") -> None:
    """A new-language command script `name`, by default also called by scripts."""
    app_state.database.add_script(command=name, source_code="", script_json="", stores=[])
    if called:
        app_state.database.set_called_trigger(name, called=True)
    kinds: Final = [TriggerKind.COMMAND, TriggerKind.CALLED] if called else [TriggerKind.COMMAND]
    save_v3_script(app_state, name, source, kinds, permission=permission)


def _start(level: str = "Regular", *, user_id: str = "1", vip: bool = False) -> CommandStart:
    return CommandStart(command=command("!caller", level=level, user_id=user_id, vip=vip), time_ms=0)


async def _bob_on_twitch(login: str) -> Optional[UserValue]:
    return user_value(Platform.TWITCH, "2", "bob", "Bob") if login == "bob" else None


def _run(
    app_state: _AppState,
    source: str,
    start: Optional[RunStart] = None,
    *,
    kinds: Sequence[TriggerKind] = (TriggerKind.COMMAND,),
    origin: Origin = Origin.LIVE,
) -> V3RunResult:
    """Runs `source` as the script `caller` in the bot (with the preview effects), and waits for the runs it
    spawned."""

    async def ignore(_text: str) -> None:
        pass

    async def go() -> V3RunResult:
        result: Final = await run_v3_script(
            app_state,
            prepare(source, kinds, name="caller"),
            start or _start(),
            targets=ChatTargets(send=ignore),
            effects=PreviewEffects(),
            origin=origin,
            twitch_lookup=_bob_on_twitch,
            timeout_seconds=10,
            max_steps=10_000,
        )
        assert result.tree is not None
        await result.tree.spawned.finish()
        return result

    return asyncio.run(go())


# --- Running (§5.8) ---


def test_a_call_waits_for_the_run_and_gives_finished(app_state: _AppState) -> None:
    _add(app_state, "greet", GREET)
    result: Final = _run(app_state, CALLER)
    assert result.error is None, result.error
    assert result.log == ("greeted 3", "RunResult::Finished")


def test_a_failing_run_gives_failed(app_state: _AppState) -> None:
    _add(app_state, "greet", 'function main(n: Int(1..=10)) { log("{10 / (n - 3)}"); }')
    result: Final = _run(app_state, CALLER)
    assert result.error is None
    assert result.log[-1].startswith('RunResult::Failed("division by zero')


def test_a_computed_argument_out_of_bounds_gives_rejected(app_state: _AppState) -> None:
    _add(app_state, "greet", GREET)
    result: Final = _run(app_state, CALLER.replace("scripts.greet(3)", "scripts.greet(3 * 4)"))
    assert result.log == ('RunResult::Rejected("The argument n is 12, not from 1 to 10.")',)


def test_scripts_without_the_trigger_called_by_scripts_cant_be_called(app_state: _AppState) -> None:
    _add(app_state, "greet", GREET, called=False)
    result: Final = _run(app_state, CALLER)  # Unchecked: `prepare` doesn't know the saved scripts.
    assert result.log == ("RunResult::Failed(\"The script 'greet' doesn't have the trigger “called by scripts”.\")",)


def test_the_called_script_checks_its_permission_against_the_user_who_started_the_tree(app_state: _AppState) -> None:
    _add(app_state, "greet", GREET, permission="moderator")
    viewer: Final = _run(app_state, CALLER)
    moderator: Final = _run(app_state, CALLER, _start("Moderator", user_id="2"))
    assert viewer.log == ("RunResult::Rejected(\"Only members of the role Moderators may run the script 'greet'.\")",)
    assert moderator.log == ("greeted 3", "RunResult::Finished")


def test_the_called_scripts_permission_can_be_any_role(app_state: _AppState) -> None:
    _add(app_state, "greet", GREET, permission="role:3")  # VIPs.
    moderator: Final = _run(app_state, CALLER, _start("Moderator"))
    vip: Final = _run(app_state, CALLER, _start(user_id="2", vip=True))
    broadcaster: Final = _run(app_state, CALLER, _start("Broadcaster", user_id="3"))
    assert moderator.log == ("RunResult::Rejected(\"Only members of the role VIPs may run the script 'greet'.\")",)
    assert vip.log == broadcaster.log == ("greeted 3", "RunResult::Finished")


def test_trees_started_by_events_count_as_permitted(app_state: _AppState) -> None:
    _add(app_state, "greet", GREET, permission="broadcaster")
    source: Final = (
        'function main(_trigger: Trigger) {\n    let result = scripts.greet(3);\n    log("{result:?}");\n}\n'
    )
    result: Final = _run(app_state, source, EventStart(event=_follow()), kinds=[TriggerKind.FOLLOW])
    assert result.log == ("greeted 3", "RunResult::Finished")


def test_daemon_trees_are_checked_as_the_broadcaster(app_state: _AppState) -> None:
    _add(app_state, "greet", GREET, permission="broadcaster")
    broadcaster: Final = user_value(Platform.TWITCH, "9", "streamer", "Streamer")
    result: Final = _run(app_state, CALLER, DaemonStart(broadcaster=broadcaster), kinds=[TriggerKind.DAEMON])
    assert result.log == ("greeted 3", "RunResult::Finished")


def test_scripts_call_runs_scripts_without_arguments_by_a_computed_name(app_state: _AppState) -> None:
    _add(app_state, "greet", GREET)
    _add(app_state, "wave", 'function main() { log("waved"); }')
    source: Final = """\
function main() {
    for name in ["wave", "greet", "nobody"] {
        let result = scripts.call(name);
        log("{result:?}");
    }
}
"""
    result: Final = _run(app_state, source)
    assert result.log == (
        "waved",
        "RunResult::Finished",
        "RunResult::Failed(\"The script 'greet' takes arguments, so `scripts.call` can't run it.\")",
        "RunResult::Failed(\"There is no script 'nobody'.\")",
    )


def test_a_spawned_call_doesnt_wait(app_state: _AppState) -> None:
    _add(app_state, "greet", 'function main(n: Int(1..=10)) { time.wait(1ms); log("greeted {n}"); }')
    result: Final = _run(app_state, 'function main() {\n    spawn scripts.greet(3);\n    log("spawned");\n}\n')
    assert result.error is None
    assert result.tree is not None
    assert result.tree.logged == ["spawned", "greeted 3"]
    assert result.tree.spawned.errors == []


def test_a_spawned_call_that_doesnt_finish_is_logged(app_state: _AppState) -> None:
    _add(app_state, "greet", GREET)
    result: Final = _run(app_state, "function main() { spawn scripts.greet(11 + 0); }\n")
    assert result.tree is not None
    assert result.tree.spawned.errors == ["Rejected: The argument n is 11, not from 1 to 10."]


def test_the_spec_example_calls_and_spawns_scripts(app_state: _AppState) -> None:
    _add(app_state, "shoutout", 'function main(target: User) { log("Go follow {target.name}!"); }')
    _add(app_state, "discord_reminder", 'function main() { log("Join the Discord!"); }')
    start: Final = CommandStart(command=command("!caller bob"), time_ms=0)
    result: Final = _run(app_state, spec_examples.SCRIPT_CALLS, start)
    assert result.error is None, result.error
    assert result.tree is not None
    assert result.tree.spawned.errors == []
    assert result.tree.logged == ["Go follow Bob!", "Join the Discord!"]  # The spawned run ended after the caller.


def test_calls_nest_at_most_100_levels_deep() -> None:
    host: Final = FakeHost()
    with pytest.raises(ScriptFailure, match="more than 100 levels deep"):
        run_with_fake_host("function main() { let _ = scripts.greet(); }", host=host, run_state=host.run(depth=100))
    assert host.script_calls == []
    run_with_fake_host("function main() { let _ = scripts.greet(); }", host=host, run_state=host.run(depth=99))
    assert host.script_calls == [("greet", ())]


# --- Checking calls (§5.8) ---


def _codes(source: str, scripts: Optional[Mapping[str, Optional[ScriptInterface]]]) -> list[C]:
    parsed: Final = parse(source)
    assert not parsed.diagnostics
    found: Final = check_script(parsed.script, CheckContext.for_triggers([TriggerKind.COMMAND], scripts=scripts))
    return [diagnostic.code for diagnostic in found.diagnostics]


GREET_INTERFACE: Final = ScriptInterface(parameters=(CalledParameter(name="n", type=INT, bounds=(1, 10, True)),))


def test_calls_are_checked_against_the_callees_main() -> None:
    scripts: Final = {"greet": GREET_INTERFACE, "broken": None}
    assert _codes("function main() { let _ = scripts.greet(3); }", scripts) == []
    assert _codes("function main() { let _ = scripts.nobody(3); }", scripts) == [C.UNKNOWN_SCRIPT]
    assert _codes('function main() { let _ = scripts.greet("3"); }', scripts) != []
    assert _codes("function main() { let _ = scripts.greet(); }", scripts) != []
    assert _codes("function main() { let _ = scripts.greet(11); }", scripts) == [C.ARGUMENT_OUT_OF_BOUNDS]
    # A callee that doesn't compile isn't checked: the run checks the arguments.
    assert _codes('function main() { let _ = scripts.broken("anything", 1); }', scripts) == []


def test_calls_arent_checked_without_the_saved_scripts() -> None:
    assert _codes("function main() { let _ = scripts.nobody(1, 2); }", None) == []


def test_a_call_gives_a_run_result() -> None:
    source: Final = 'function main() {\n    let result: RunResult = scripts.greet(3);\n    log("{result:?}");\n}\n'
    assert _codes(source, {"greet": GREET_INTERFACE}) == []
    assert _codes("function main() { let n: Int = scripts.greet(3); }", {"greet": GREET_INTERFACE}) != []


# --- Saving and deleting (§5.8) ---


def test_saving_checks_the_calls_against_the_saved_scripts(app_state: _AppState) -> None:
    _add(app_state, "greet", GREET)
    _add(app_state, "caller", CALLER, called=False)
    with pytest.raises(V3SaveError, match="there is no script `nobody`"):
        _add(app_state, "other", CALLER.replace("greet", "nobody"), called=False)


def test_a_save_that_would_break_a_caller_is_refused(app_state: _AppState) -> None:
    _add(app_state, "greet", GREET)
    _add(app_state, "caller", CALLER, called=False)
    kinds: Final = [TriggerKind.COMMAND, TriggerKind.CALLED]
    with pytest.raises(V3SaveError, match="Saving would break this script, which calls it:") as error:
        save_v3_script(app_state, "greet", "function main(name: String) { log(name); }", kinds)
    assert [caller.name for caller in error.value.broken_callers] == ["caller"]
    with pytest.raises(V3SaveError, match="Saving would break this script"):
        save_v3_script(app_state, "greet", GREET, [TriggerKind.COMMAND])  # Without "called by scripts".
    save_v3_script(app_state, "greet", 'function main(n: Int, _m: Int?) { log("{n}"); }', kinds)  # Still fits.


def test_a_called_script_cant_be_deleted_with_its_last_trigger(app_state: _AppState) -> None:
    _add(app_state, "greet", GREET)
    _add(app_state, "caller", CALLER, called=False)
    with pytest.raises(V3SaveError, match="The script 'greet' can't be deleted: caller calls it."):
        remove_v3_triggers(app_state, "greet", StoredTriggerKind.COMMAND)
    assert app_state.database.get_script("greet") is not None
    app_state.database.remove_script("caller")
    assert remove_v3_triggers(app_state, "greet", StoredTriggerKind.COMMAND)
    assert app_state.database.get_script("greet") is None


def test_the_command_editor_refuses_to_delete_a_called_script(app_state: _AppState) -> None:
    _add(app_state, "greet", GREET)
    _add(app_state, "caller", CALLER, called=False)
    with pytest.raises(CommandScriptError, match="The script 'greet' can't be deleted: caller calls it."):
        command_scripts.delete(app_state, "greet")
    assert app_state.database.get_script("greet") is not None


# --- Script names (§5.8) ---


@pytest.mark.parametrize("name", ["greet", "give_points", "raid2", "a_1_b"])
def test_snake_case_script_names_are_accepted(name: str) -> None:
    assert script_name_problem(name) is None


@pytest.mark.parametrize("name", ["give-points", "Greet", "_greet", "greet_", "a__b", "2fast", "", "call", "match"])
def test_other_script_names_are_refused(name: str) -> None:
    assert script_name_problem(name) is not None


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("Give Points!", "give_points"),
        ("!so", "so"),
        ("reward-123", "reward_123"),
        ("50/50", "script_50_50"),
        ("Call", "call_script"),
        ("", "script"),
        ("Überraschung", "uberraschung"),
    ],
)
def test_a_script_name_is_suggested_from_the_command_or_reward_name(text: str, name: str) -> None:
    assert suggested_script_name(text) == name
