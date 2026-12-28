"""Tests for the virtual clock of preview test runs (#618, #349 A6): the waits a live run would do advance it instead of
sleeping, every recorded effect gets its time, `time.now()` follows it, and a spawned run gets a clock of its own from
the spawn on."""

from typing import Final

from chatbot2k.script_runs.preview_effects import ChatMessageEffect
from chatbot2k.script_runs.preview_effects import PreviewEffects
from chatbot2k.script_runs.scene import timed_scene
from chatbot2k.script_runs.virtual_time import virtual_time
from chatbot2k.scripting.builtins.host import Origin
from chatbot2k.scripting.runtime.runs import CommandStart
from test.scripting.v3_runs import command
from test.scripting.v3_runs import prepare
from test.scripting.v3_runs import run

_STARTED_AT_MS: Final = 1_800_000_000_000


def _preview(source: str, *, clock: bool = True) -> PreviewEffects:
    effects: Final = PreviewEffects()
    script: Final = prepare(source)
    start: Final = CommandStart(command=command("!test"), time_ms=0)
    if clock:
        with virtual_time(started_at_ms=_STARTED_AT_MS):
            result = run(script, start, effects=effects, origin=Origin.TEST_PREVIEW)
    else:
        result = run(script, start, effects=effects, origin=Origin.TEST_PREVIEW)
    assert result.error is None, result.error
    return effects


def _chat(effects: PreviewEffects) -> list[tuple[int, str]]:
    return [(t, effect.text) for t, effect in effects.timed() if isinstance(effect, ChatMessageEffect)]


def test_waits_advance_the_virtual_clock_and_time_now_follows_it() -> None:
    effects: Final = _preview("""\
function main() {
    let start = time.now();
    chat.send("first");
    time.wait(1500ms);
    chat.send("after {time.since(start)}");
    let _answer = chat.wait("anything", 2s);
    chat.send("then {time.since(start)}");
}
""")
    assert _chat(effects) == [(0, "first"), (1500, "after 1s 500ms"), (3500, "then 3s 500ms")]


def test_a_spawned_run_has_a_clock_of_its_own_from_the_spawn_on() -> None:
    effects: Final = _preview("""\
function main() {
    time.wait(1s);
    spawn later();
    time.wait(2s);
    chat.send("main");
}

function later() {
    time.wait(500ms);
    chat.send("spawned");
}
""")
    # The spawned run ran after `main` (a preview doesn't suspend), but on its own clock: 1 s + 500 ms.
    assert _chat(effects) == [(3000, "main"), (1500, "spawned")]
    assert [event["t_ms"] for event in timed_scene(effects.timed()).events] == [1500, 3000]


def test_without_a_clock_everything_is_at_zero() -> None:
    effects: Final = _preview(
        """\
function main() {
    time.wait(1s);
    chat.send("late");
}
""",
        clock=False,
    )
    assert _chat(effects) == [(0, "late")]
