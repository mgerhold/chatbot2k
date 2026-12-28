"""Signals (PR 18, spec §5.7, §6.3.7, §7.7): `signal.send` wakes every run waiting for the signal right now, a signal
sent while nobody waits is lost, `signal.wait` gives `false` on timeout, signals are identified by their declaration
(script or library + name), and a preview test run doesn't wait."""

import asyncio
from typing import Final

from chatbot2k.script_runs.preview_effects import PreviewEffects
from chatbot2k.scripting.builtins.host import Origin
from chatbot2k.scripting.runtime.runs import ChatTargets
from chatbot2k.scripting.runtime.runs import CommandStart
from chatbot2k.scripting.runtime.runs import V3RunResult
from chatbot2k.scripting.runtime.runs import V3Script
from chatbot2k.scripting.runtime.runs import run_v3_script
from chatbot2k.scripting.runtime.signals import Signals
from chatbot2k.scripting.runtime.values import SignalValue
from test.scripting import spec_examples
from test.scripting.fake_host import FakeHost
from test.scripting.fake_host import FakeStores
from test.scripting.fake_host import compiled_script
from test.scripting.fake_host import output
from test.scripting.test_libraries import compiled as compiled_with_libraries
from test.scripting.v3_runs import RunAppState
from test.scripting.v3_runs import command
from test.scripting.v3_runs import prepare
from test.scripting.v3_runs import run

PING: Final = SignalValue("ping", "script")


def test_a_signal_wakes_every_run_waiting_for_it() -> None:
    async def go() -> list[bool]:
        signals: Final = Signals()
        waits: Final = [asyncio.create_task(signals.wait(PING, 5_000)) for _ in range(3)]
        await asyncio.sleep(0)
        assert signals.waiting_count(PING) == 3
        signals.send(PING)
        found: Final = await asyncio.gather(*waits)
        assert signals.waiting_count(PING) == 0
        return list(found)

    assert asyncio.run(go()) == [True, True, True]


def test_a_signal_sent_while_nobody_waits_is_lost() -> None:
    async def go() -> bool:
        signals: Final = Signals()
        signals.send(PING)
        return await signals.wait(PING, 10)

    assert asyncio.run(go()) is False


def test_signals_are_identified_by_their_declaration() -> None:
    assert SignalValue("ping", "a") == SignalValue("ping", "a")
    assert SignalValue("ping", "a") != SignalValue("ping", "b")
    assert SignalValue("ping", "a") != SignalValue("pong", "a")

    async def go() -> bool:
        signals: Final = Signals()
        waiting: Final = asyncio.create_task(signals.wait(SignalValue("ping", "a"), 20))
        await asyncio.sleep(0)
        signals.send(SignalValue("ping", "b"))  # Another script's signal of the same name.
        return await waiting

    assert asyncio.run(go()) is False


def test_a_compiled_signal_belongs_to_its_script() -> None:
    script: Final = compiled_script("signal ping;\nfunction main() { signal.send(ping); }\n")
    assert script.signals["ping"] == SignalValue("ping", "test")


def test_waiting_runs_are_woken_and_timeouts_give_false() -> None:
    source: Final = """\
signal ping;
signal never;

function main() {
    spawn waiter();
    spawn waiter();
    spawn impatient();
    time.wait(10ms);
    signal.send(ping);
}

function waiter() {
    if signal.wait(ping, 5s) { log("woken"); }
}

function impatient() {
    if not signal.wait(never, 1ms) { log("nobody sent it"); }
}
"""
    assert sorted(output(source)) == ["nobody sent it", "woken", "woken"]


def test_the_spec_example_logs_when_nobody_sent_it_in_time() -> None:
    # The run sends before it waits, so nobody waits for the signal; the wait is shortened for the test.
    assert output(spec_examples.SIGNALS.replace("5s", "5ms")) == ["Nobody sent it in time."]


def test_a_library_signal_is_shared_by_its_importers() -> None:
    library: Final = "export signal ready;\n"
    waiter: Final = compiled_with_libraries(
        'import hub;\nfunction _f() { if signal.wait(hub.ready, 5s) { log("ready"); } }\n', {"hub": library}
    )
    sender: Final = compiled_with_libraries(
        "import hub;\nfunction _f() { signal.send(hub.ready); }\n", {"hub": library}
    )
    host: Final = FakeHost()

    async def go() -> None:
        waiting: Final = asyncio.create_task(waiter.run(host.run(stores=FakeStores({})), (), "_f"))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        await sender.run(host.run(stores=FakeStores({})), (), "_f")
        await waiting

    asyncio.run(go())
    assert host.output == ["ready"]


# --- Previews (§7.7) ---


def test_a_preview_returns_at_once_true_only_if_the_signal_was_sent_in_the_same_test_run() -> None:
    source: Final = """\
signal ping;

function main() {
    log("before: {signal.wait(ping, 10m)}");
    signal.send(ping);
    log("after: {signal.wait(ping, 10m)}");
}
"""
    result: Final = run(prepare(source), _start(), origin=Origin.TEST_PREVIEW)
    assert result.error is None, result.error
    assert result.log == ("before: false", "after: true")
    assert result.warnings == (
        "`signal.wait` for `ping`: not waited in this test; it wasn't sent before in this test.",
    )


def test_a_preview_has_its_own_signals() -> None:
    # A live run waiting for the signal isn't woken by a preview's `signal.send`.
    app_state: Final = RunAppState()
    script: Final = prepare("signal ping;\nfunction main() { signal.send(ping); }\n")

    async def go() -> bool:
        waiting: Final = asyncio.create_task(app_state.script_signals.wait(SignalValue("ping", "test"), 50))
        await asyncio.sleep(0)
        await _run(app_state, script, Origin.TEST_PREVIEW)
        return await waiting

    assert asyncio.run(go()) is False


def test_live_runs_share_the_bots_signals() -> None:
    app_state: Final = RunAppState()
    script: Final = prepare("signal ping;\nfunction main() { signal.send(ping); }\n")

    async def go() -> bool:
        waiting: Final = asyncio.create_task(app_state.script_signals.wait(SignalValue("ping", "test"), 5_000))
        await asyncio.sleep(0)
        await _run(app_state, script, Origin.LIVE)
        return await waiting

    assert asyncio.run(go()) is True


async def _run(app_state: RunAppState, script: V3Script, origin: Origin) -> V3RunResult:
    async def ignore(_text: str) -> None:
        pass

    return await run_v3_script(
        app_state,
        script,
        _start(),
        targets=ChatTargets(send=ignore),
        effects=PreviewEffects(),
        origin=origin,
        timeout_seconds=10,
        max_steps=10_000,
    )


def _start() -> CommandStart:
    return CommandStart(command=command("!test"), time_ms=0)
