"""`spawn` (PR 18, spec §5.7, §7.3, §7.6): own functions, library functions, built-ins and scripts start as runs of
their own, with the arguments evaluated in the spawning run. Spawned runs run on independently with their own budgets
and overlay elements, and share the run tree's caller, origin, effects and chat message limit. A run may spawn at most
20 runs, over at most 4 generations. A spawned run's error ends only that run and is logged."""

import asyncio
import logging
from collections.abc import Sequence
from typing import Final
from typing import Optional

import pytest

from chatbot2k.script_runs.preview_effects import ChatMessageEffect
from chatbot2k.script_runs.preview_effects import PreviewEffects
from chatbot2k.script_runs.redemptions import RedemptionDecision
from chatbot2k.script_runs.redemptions import RedemptionDecisionKind
from chatbot2k.scripting.builtins.host import Origin
from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.builtins.users import user_value
from chatbot2k.scripting.catalogue.records import BUILTIN_RECORDS
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.script import check_script
from chatbot2k.scripting.compiler.program import compile_script
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.runtime.runs import ChatTargets
from chatbot2k.scripting.runtime.runs import CommandStart
from chatbot2k.scripting.runtime.runs import V3RunResult
from chatbot2k.scripting.runtime.runs import decision_of
from chatbot2k.scripting.runtime.runs import run_v3_script
from chatbot2k.scripting.runtime.signals import Signals
from chatbot2k.scripting.runtime.spawn import MAX_SPAWNS_PER_RUN
from chatbot2k.scripting.runtime.spawn import RunTree
from chatbot2k.scripting.runtime.values import record_class
from chatbot2k.scripting.runtime.values import variant_value
from chatbot2k.stage.assets import Asset
from chatbot2k.stage.assets import AssetKind
from chatbot2k.stage.script_effects import SoundEffect
from test.scripting import spec_examples
from test.scripting.fake_host import NOW
from test.scripting.fake_host import FakeHost
from test.scripting.fake_host import FakeStores
from test.scripting.fake_host import output
from test.scripting.test_libraries import compiled as compiled_with_libraries
from test.scripting.v3_runs import RunAppState
from test.scripting.v3_runs import command
from test.scripting.v3_runs import prepare

ANN: Final = user_value(Platform.TWITCH, "1", "ann", "Ann")


def execute(
    source: str,
    arguments: Sequence[object] = (),
    *,
    host: Optional[FakeHost] = None,
    kinds: Sequence[TriggerKind] = (TriggerKind.COMMAND,),
    trigger: Optional[tuple[str, tuple[object, ...]]] = None,
) -> object:
    """Runs `main` of `source` with the fake host, then waits for the runs it spawned."""
    host_: Final = host or FakeHost()
    parsed: Final = parse(source)
    assert not parsed.diagnostics, parsed.diagnostics
    context: Final = CheckContext.for_triggers(kinds)
    check: Final = check_script(parsed.script, context)
    assert not check.diagnostics, check.diagnostics
    compiled: Final = compile_script("test", parsed.script, check, host_.natives())
    assert compiled.script is not None, compiled.diagnostics
    script: Final = compiled.script
    if trigger is not None:
        assert context.trigger is not None
        arguments = [variant_value(context.trigger, trigger[0], trigger[1]), *arguments]

    async def go() -> object:
        try:
            return await script.run(host_.run(stores=FakeStores(dict(script.store_initial_values))), arguments)
        finally:
            await host_.finish()

    return asyncio.run(go())


# --- What can be spawned ---


def test_own_functions_start_as_runs_of_their_own() -> None:
    source: Final = """\
function main() {
    spawn count_to(3);
    log("main goes on");
    time.wait(1ms);
    log("main ends");
}

function count_to(n: Int) {
    for i in 1..=n { log("{i}"); }
}
"""
    assert output(source) == ["main goes on", "1", "2", "3", "main ends"]


def test_arguments_are_evaluated_in_the_spawning_run() -> None:
    source: Final = """\
function main() {
    let mutable n = 1;
    spawn show(n * 10);
    n = 2;
    log("main: {n}");
}

function show(n: Int) { log("spawned: {n}"); }
"""
    assert output(source) == ["main: 2", "spawned: 10"]


def test_a_failing_argument_fails_the_spawning_run() -> None:
    host: Final = FakeHost()
    source: Final = 'function main(n: Int) {\n    spawn show(10 / n);\n}\n\nfunction show(n: Int) { log("{n}"); }\n'
    with pytest.raises(ScriptFailure):
        execute(source, [0], host=host)
    assert host.spawned_calls == []


def test_ufcs_calls_library_functions_built_ins_and_store_helpers_can_be_spawned() -> None:
    host: Final = FakeHost()
    library: Final = 'export function confetti() { log("confetti"); }\n'
    script: Final = compiled_with_libraries(
        """\
import alerts;

store count: Int = 1;

function _f() {
    let n = 2;
    spawn n.shout();
    spawn alerts.confetti();
    spawn log("logged");
    spawn store.reset(count);
}

function shout(n: Int) { log("shout {n}"); }
""",
        {"alerts": library},
    )

    async def go() -> None:
        await script.run(host.run(stores=FakeStores(dict(script.store_initial_values))), (), "_f")
        await host.finish()

    asyncio.run(go())
    assert host.spawned_calls == ["n.shout", "alerts.confetti", "log", "store.reset"]
    assert host.output == ["shout 2", "confetti", "logged"]


def test_the_spec_example_spawns_built_ins_and_scripts_without_waiting() -> None:
    host: Final = FakeHost()
    source: Final = (
        spec_examples.SPAWNS.replace("    spawn alerts.confetti();         // library function\n", "")
        + '\nfunction fireworks(n: Int) { log("fireworks {n}"); }\n'
    )
    execute(source, [ANN], host=host)
    assert host.spawned_calls == ["fireworks", "tts.say"]
    assert host.script_calls == [("shoutout", (ANN,))]
    assert host.output == ["fireworks 3"]


# --- Running on independently ---


def test_spawned_runs_go_on_after_the_spawning_run_failed() -> None:
    host: Final = FakeHost()
    source: Final = """\
function main(n: Int) {
    spawn later();
    let _ = 1 / n;
}

function later() {
    time.wait(1ms);
    log("still here");
}
"""
    with pytest.raises(ScriptFailure):
        execute(source, [0], host=host)
    assert host.output == ["still here"]


def test_an_error_ends_only_the_spawned_run_and_names_where_it_was_spawned() -> None:
    host: Final = FakeHost()
    source: Final = """\
function main() {
    spawn broken(0);
    time.wait(1ms);
    log("main finished");
}

function broken(n: Int) {
    log("{10 / n}");
}
"""
    execute(source, host=host)
    assert host.output == ["main finished"]
    assert len(host.spawned.errors) == 1
    error: Final = host.spawned.errors[0]
    assert "line 8" in error
    assert "broken" in error
    assert "line 2" in error


# --- Limits (§7.3) ---


def test_a_run_may_spawn_at_most_20_runs() -> None:
    source: Final = "function main(n: Int) { for _ in 0..<n { spawn helper(); } }\n\nfunction helper() {}\n"
    execute(source, [MAX_SPAWNS_PER_RUN])
    with pytest.raises(ScriptFailure, match=r"A run may spawn at most 20 runs\."):
        execute(source, [MAX_SPAWNS_PER_RUN + 1])


def test_spawned_runs_may_spawn_again_up_to_4_generations() -> None:
    host: Final = FakeHost()
    source: Final = """\
function main() { spawn again(1); }

function again(n: Int) {
    log("{n}");
    spawn again(n + 1);
}
"""
    execute(source, host=host)
    assert host.output == ["1", "2", "3", "4"]
    assert len(host.spawned.errors) == 1
    assert host.spawned.errors[0].startswith(
        "Spawned runs may spawn again only up to 4 generations; this run is spawned 4 times over."
    )


def test_scripts_count_towards_the_spawn_limit() -> None:
    source: Final = "function main(n: Int) { for _ in 0..<n { spawn scripts.helper(); } }\n"
    with pytest.raises(ScriptFailure, match=r"A run may spawn at most 20 runs\."):
        execute(source, [MAX_SPAWNS_PER_RUN + 1])


# --- In the bot (`run_v3_script`) ---


def _in_bot(source: str, *, effects: Optional[PreviewEffects] = None, max_steps: int = 10_000) -> V3RunResult:
    """A live run in the bot (with the preview effects), and the runs it spawned."""

    async def ignore(_text: str) -> None:
        pass

    async def go() -> V3RunResult:
        result: Final = await run_v3_script(
            RunAppState(),
            prepare(source),
            CommandStart(command=command("!test"), time_ms=0),
            targets=ChatTargets(send=ignore),
            effects=effects or PreviewEffects(),
            origin=Origin.LIVE,
            timeout_seconds=10,
            max_steps=max_steps,
        )
        assert result.tree is not None
        await result.tree.spawned.finish()
        return result

    return asyncio.run(go())


def test_spawned_runs_have_their_own_step_budget() -> None:
    source: Final = """\
function main() {
    spawn busy();
    busy();
}

function busy() {
    let mutable total = 0;
    for i in 0..<100 { total += i; }
    log("{total}");
}
"""
    result: Final = _in_bot(source, max_steps=500)
    assert result.error is None, result.error
    assert result.tree is not None
    assert result.tree.spawned.errors == []
    assert result.tree.logged == ["4950", "4950"]


def test_spawned_runs_share_the_chat_message_limit_of_the_run_tree() -> None:
    source: Final = """\
function main() {
    chat.send("1");
    chat.send("2");
    chat.send("3");
    spawn more();
}

function more() {
    chat.send("4");
    chat.send("5");
    chat.send("6");
}
"""
    effects: Final = PreviewEffects()
    result: Final = _in_bot(source, effects=effects)
    assert result.error is None
    sent: Final = [effect for effect in effects.recorded if isinstance(effect, ChatMessageEffect)]
    assert len(sent) == 5
    assert result.tree is not None
    assert len(result.tree.spawned.errors) == 1


def test_spawned_errors_are_logged_with_the_script_name(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        result: Final = _in_bot("function main() { spawn broken(); }\n\nfunction broken() { let _ = [1][5]; }\n")
    assert result.error is None
    assert "A spawned run of the script 'test' failed: " in caplog.text


def test_further_runs_of_a_live_tree_get_their_own_overlay() -> None:
    effects: Final = PreviewEffects()
    own: Final = PreviewEffects()
    live: Final = RunTree(
        caller=None,
        platform=Platform.TWITCH,
        origin=Origin.LIVE,
        effects=effects,
        signals=Signals(),
        new_stage=lambda: own.stage,
    )
    assert live.run_effects().stage is own.stage
    preview: Final = RunTree(
        caller=None, platform=Platform.TWITCH, origin=Origin.TEST_PREVIEW, effects=effects, signals=Signals()
    )
    assert preview.run_effects().stage is effects.stage


# --- The spec's reward example (§7.6) ---


def _redemption() -> object:
    return record_class(BUILTIN_RECORDS["Redemption"])((ANN, "Confetti", 100, "", "", NOW))


REWARD: Final = spec_examples.REWARD_WITH_SPAWN.replace('"celebration"', '"toast"')


def test_the_reward_decides_and_its_spawned_follow_up_keeps_running() -> None:
    host: Final = FakeHost()
    host.live = True
    host.assets["confetti"] = Asset(id="as_confetti", name="confetti", kind=AssetKind.SOUND, url="/a/confetti.mp3")
    decision: Final = execute(REWARD, host=host, kinds=[TriggerKind.REWARD], trigger=("Reward", (_redemption(),)))
    assert decision_of(decision) == RedemptionDecision(RedemptionDecisionKind.FULFILL)
    assert host.spawned_calls == ["celebrate"]
    assert host.spawned.errors == []
    assert SoundEffect(asset="confetti", url="/a/confetti.mp3") in host.preview.recorded


def test_the_reward_refunds_without_spawning_while_offline() -> None:
    host: Final = FakeHost()
    decision: Final = execute(REWARD, host=host, kinds=[TriggerKind.REWARD], trigger=("Reward", (_redemption(),)))
    assert decision_of(decision) == RedemptionDecision(RedemptionDecisionKind.REFUND, "The stream is offline.")
    assert host.spawned_calls == []
