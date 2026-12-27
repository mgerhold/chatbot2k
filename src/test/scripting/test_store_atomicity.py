"""Store atomicity (PR 15, spec §5.6 "Atomicity", #333): runs of the same script share the live stores, and no update
gets lost when runs interleave."""

import asyncio
from pathlib import Path
from typing import Final

import pytest

from chatbot2k.database.engine import Database
from chatbot2k.scripting.compiler.program import CompiledScript
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.values import NONE
from chatbot2k.scripting.stores import LiveStores
from test.scripting.fake_host import FakeHost
from test.scripting.fake_host import compiled_script
from test.scripting.stores_helpers import ANN
from test.scripting.stores_helpers import database_with_scripts


@pytest.fixture
def database(tmp_path: Path) -> Database:
    return database_with_scripts(tmp_path)


@pytest.fixture
def live(database: Database) -> LiveStores:
    return LiveStores(database)


async def _runs(compiled: CompiledScript, live: LiveStores, count: int, host: FakeHost) -> None:
    """`count` runs of `main` at the same time, as the bot starts them."""
    runs: Final = [host.run(stores=live.for_script(compiled), yield_interval=5) for _ in range(count)]
    await asyncio.gather(*(compiled.run(run) for run in runs))


def test_assignments_whose_right_hand_side_doesnt_wait_are_atomic(live: LiveStores) -> None:
    compiled: Final = compiled_script("""\
store count: Int = 0;
store points: per User Int = 0;
function main(user: User) {
    for _ in 0..<50 {           // Yields every few steps, so the runs interleave.
        count = count + 1;
        points[user] += 1;
    }
}
""")
    host: Final = FakeHost()

    async def go() -> None:
        runs = [host.run(stores=live.for_script(compiled), yield_interval=5) for _ in range(4)]
        await asyncio.gather(*(compiled.run(run, [ANN]) for run in runs))

    asyncio.run(go())
    stores: Final = live.for_script(compiled)
    assert stores.get("count", None) == 200
    assert stores.get("points", ANN) == 200


def test_store_helpers_are_atomic_across_waits(live: LiveStores) -> None:
    compiled: Final = compiled_script("""\
store count: Int = 0;
store recent: List<Int> = [];
function main() {
    for i in 0..<10 {
        time.wait(1ms);         // Another run may write the store meanwhile: the helpers read and write at once.
        let _ = store.add(count, 1);
        store.push(recent, i, 100);
    }
}
""")
    asyncio.run(_runs(compiled, live, 5, FakeHost()))
    stores: Final = live.for_script(compiled)
    assert stores.get("count", None) == 50
    assert len(stores.get("recent", None)) == 50  # type: ignore[arg-type]


_YIELDING: Final = """\
store count: Int = 0;
function main() {
    let items = (0..<1000).to_list();
    // A pure right-hand side that yields (the higher-order call pauses every 100 elements). If another run writes
    // `count` meanwhile, it's evaluated again without yielding (§5.6 rule 1).
    count = count + 1 + items.map(|x| x * 0).sum();
}
"""


def test_a_pure_right_hand_side_that_yielded_is_evaluated_again_if_the_store_changed(live: LiveStores) -> None:
    compiled: Final = compiled_script(_YIELDING)
    asyncio.run(_runs(compiled, live, 3, FakeHost()))
    assert live.for_script(compiled).get("count", None) == 3


def test_without_another_writer_it_is_evaluated_once(live: LiveStores) -> None:
    compiled: Final = compiled_script(_YIELDING)
    run: Final = FakeHost().run(stores=live.for_script(compiled))
    asyncio.run(compiled.run(run))
    assert live.for_script(compiled).get("count", None) == 1
    assert not run.no_yield


def test_a_right_hand_side_that_isnt_pure_is_never_evaluated_again(live: LiveStores) -> None:
    calls: Final[list[str]] = []

    async def twitch(_run: Run, login: str) -> object:
        calls.append(login)
        live.for_script(compiled).set("last", None, NONE)  # Another run writes the store while this one waits.
        await asyncio.sleep(0)
        return NONE

    compiled: Final = compiled_script(
        'store last: User? = none;\nfunction main() { last = users.twitch("someone"); }',
        extra={"users.twitch": twitch},
    )
    asyncio.run(compiled.run(FakeHost().run(stores=live.for_script(compiled))))
    assert calls == ["someone"]  # It waited (and could have had an effect): it doesn't run again.


def test_reading_the_target_in_a_waiting_right_hand_side_is_refused_when_saving() -> None:
    from test.scripting.fake_host import compiled  # noqa: PLC0415

    with pytest.raises(AssertionError, match="can't be atomic"):
        compiled('store count: Int = 0;\nfunction main() { count = count + chat.collect("x", 5s).length(); }')
