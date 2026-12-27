"""Stores of new-language scripts (PR 15, spec §5.6, §6.3.6, §7.7): typed JSON values, live stores saved on every
write, per-user stores, keeping values when a script is saved again, the `store.*` helpers and test runs' private
copies."""

import asyncio
import json
from pathlib import Path
from typing import Final

import pytest

from chatbot2k.database.engine import Database
from chatbot2k.scripting.builtins.host import Origin
from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.checker.types import FLOAT
from chatbot2k.scripting.checker.types import INT
from chatbot2k.scripting.checker.types import STRING
from chatbot2k.scripting.checker.types import USER
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.checker.types import Field
from chatbot2k.scripting.checker.types import ListType
from chatbot2k.scripting.checker.types import MapType
from chatbot2k.scripting.checker.types import OptionType
from chatbot2k.scripting.checker.types import RecordType
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.checker.types import Variant
from chatbot2k.scripting.runtime.runs import CommandStart
from chatbot2k.scripting.runtime.values import NONE
from chatbot2k.scripting.runtime.values import Duration
from chatbot2k.scripting.runtime.values import RangeValue
from chatbot2k.scripting.runtime.values import Some
from chatbot2k.scripting.runtime.values import Timestamp
from chatbot2k.scripting.runtime.values import UserValue
from chatbot2k.scripting.runtime.values import record_class
from chatbot2k.scripting.runtime.values import variant_value
from chatbot2k.scripting.stores import LiveStores
from chatbot2k.scripting.stores import PreviewStores
from chatbot2k.scripting.stores import StoreChange
from chatbot2k.scripting.stores import StoreValueError
from chatbot2k.scripting.stores import from_json
from chatbot2k.scripting.stores import save_stores
from chatbot2k.scripting.stores import type_json
from chatbot2k.scripting.stores import value_json
from test.scripting.fake_host import FakeStores
from test.scripting.fake_host import failure
from test.scripting.fake_host import output
from test.scripting.stores_helpers import ANN
from test.scripting.stores_helpers import ANN_ON_DISCORD
from test.scripting.stores_helpers import BOB
from test.scripting.stores_helpers import database_with_scripts
from test.scripting.stores_helpers import live_run
from test.scripting.stores_helpers import run
from test.scripting.stores_helpers import script
from test.scripting.v3_runs import NOW_MS
from test.scripting.v3_runs import RunAppState
from test.scripting.v3_runs import command
from test.scripting.v3_runs import prepare
from test.scripting.v3_runs import run as run_v3


@pytest.fixture
def database(tmp_path: Path) -> Database:
    return database_with_scripts(tmp_path)


@pytest.fixture
def live(database: Database) -> LiveStores:
    return LiveStores(database)


# --- Values as JSON (§5.6: "serialized as JSON (with the type)") ---


def _record(name: str, *fields: tuple[str, Type]) -> RecordType:
    record: Final = RecordType(name)
    record.fields = tuple(Field(field, type_) for field, type_ in fields)
    return record


def _round_trip(value: object, type_: Type) -> object:
    encoded: Final = json.loads(json.dumps(value_json(value, type_)))
    return from_json(encoded, type_, {})


@pytest.mark.parametrize(
    ("value", "type_name"),
    [
        (42, "Int"),
        (2**200, "Int"),
        (-1.5, "Float"),
        (True, "Bool"),
        ("hi ✨", "String"),
        (Duration(1500), "Duration"),
        (Timestamp(NOW_MS), "Timestamp"),
        (RangeValue(1, 5, inclusive=True), "Range"),
        ("alert", "Template"),
        ("element-7", "Element"),
    ],
)
def test_primitive_values_round_trip(value: object, type_name: str) -> None:
    from chatbot2k.scripting.checker.types import BUILTIN_TYPES  # noqa: PLC0415

    assert _round_trip(value, BUILTIN_TYPES[type_name]) == value


def test_lists_maps_options_records_and_enums_round_trip() -> None:
    kind: Final = EnumType("Kind")
    kind.variants = (Variant("Follow", None), Variant("Cheer", (Field("bits", INT),)))
    entry: Final = _record("Entry", ("who", USER), ("kind", kind), ("note", OptionType(STRING)))
    entry_class: Final = record_class(entry)
    entries: Final = (
        entry_class((ANN, variant_value(kind, "Follow"), NONE)),
        entry_class((BOB, variant_value(kind, "Cheer", (100,)), "gg")),
    )
    assert _round_trip(entries, ListType(entry)) == entries
    by_kind: Final = {variant_value(kind, "Follow"): 3}
    assert _round_trip({"b": 2, "a": 1}, MapType(STRING, INT)) == {"b": 2, "a": 1}
    assert list(_round_trip({"b": 2, "a": 1}, MapType(STRING, INT))) == ["b", "a"]  # type: ignore[call-overload]
    assert _round_trip({7: "seven"}, MapType(INT, STRING)) == {7: "seven"}
    assert _round_trip(by_kind, MapType(kind, INT)) == by_kind
    nested: Final = OptionType(OptionType(INT))
    for value in (NONE, Some(NONE), 5):
        assert _round_trip(value, nested) == value
    assert value_json(Some(NONE), nested) == {"some": None}


def test_a_recursive_record_round_trips() -> None:
    node: Final = _record("Node", ("name", STRING))
    node.fields = (*node.fields, Field("children", ListType(node)))
    node_class: Final = record_class(node)
    tree: Final = node_class(("root", (node_class(("leaf", ())),)))
    assert _round_trip(tree, node) == tree
    assert type_json(node) == {
        "record": "Node",
        "fields": [["name", "String"], ["children", {"List": {"record": "Node"}}]],
    }


def test_types_are_compared_structurally() -> None:
    assert type_json(_record("Stats", ("wins", INT))) == type_json(_record("Stats", ("wins", INT)))
    assert type_json(_record("Stats", ("wins", INT))) != type_json(_record("Stats", ("wins", FLOAT)))
    assert type_json(_record("Stats", ("wins", INT))) != type_json(_record("Stats", ("losses", INT)))
    assert type_json(INT) != type_json(INT, per_user=True)


@pytest.mark.parametrize(
    ("data", "type_"),
    [
        ("1", INT),
        (True, INT),  # A `bool` isn't a whole number.
        (1.5, INT),
        ("x", FLOAT),
        ([1, "a"], ListType(INT)),
        ([[1]], MapType(INT, INT)),
        ({"wins": 1, "extra": 2}, _record("Stats", ("wins", INT))),
    ],
)
def test_values_that_dont_fit_the_type_are_refused(data: object, type_: Type) -> None:
    with pytest.raises(StoreValueError):
        from_json(data, type_, {})  # type: ignore[arg-type]


def test_whole_numbers_are_read_as_floats() -> None:
    assert from_json(3, FLOAT, {}) == 3.0


# --- Live stores (§5.6, #333) ---

_COUNTER: Final = """\
store count: Int = 0;
store names: List<String> = [];
function main(name: String) {
    count += 1;
    names = names + [name];
    log("{count} {names:?}");
}
"""


def test_a_store_keeps_its_value_between_runs_and_restarts(database: Database, live: LiveStores) -> None:
    compiled: Final = script(_COUNTER)
    assert live_run(compiled, live, ["a"]).output == ['1 ["a"]']
    assert live_run(compiled, live, ["b"]).output == ['2 ["a", "b"]']
    restarted: Final = LiveStores(database)  # A new bot process: the values come from the database.
    assert live_run(compiled, restarted, ["c"]).output == ['3 ["a", "b", "c"]']
    row: Final = database.get_script_store(script_name="test", store_name="count")
    assert row is not None
    assert json.loads(row.value_json) == {"type": "Int", "value": 3}


def test_runs_share_one_copy(live: LiveStores) -> None:
    compiled: Final = script(_COUNTER)
    first: Final = live.for_script(compiled)
    second: Final = live.for_script(compiled)
    first.set("count", None, 10)
    assert second.get("count", None) == 10


def test_writes_are_saved_right_after_the_runs_step(database: Database, live: LiveStores) -> None:
    compiled: Final = script(_COUNTER)

    async def go() -> list[object]:
        stores = live.for_script(compiled)
        stores.set("count", None, 1)
        stores.set("count", None, 2)
        before = database.get_script_store(script_name="test", store_name="count")
        await asyncio.sleep(0)  # The event loop saves the values written meanwhile, once.
        after = database.get_script_store(script_name="test", store_name="count")
        return [before, None if after is None else json.loads(after.value_json)["value"]]

    assert asyncio.run(go()) == [None, 2]


def test_assignments_before_an_error_stay(database: Database, live: LiveStores) -> None:
    compiled: Final = script('store count: Int = 0;\nfunction main(n: Int) { count = 5; log("{10 / n}"); }')
    with pytest.raises(Exception, match="division by zero"):
        live_run(compiled, live, [0])
    live.flush()
    assert LiveStores(database).for_script(compiled).get("count", None) == 5


def test_listeners_hear_about_changes(live: LiveStores) -> None:
    compiled: Final = script("store points: per User Int = 0;\nfunction main(u: User) { points[u] += 1; }")
    changes: Final[list[StoreChange]] = []
    remove: Final = live.add_listener(changes.append)
    live_run(compiled, live, [ANN])
    remove()
    live_run(compiled, live, [ANN])
    assert changes == [StoreChange("test", "points", "twitch:1")]


def test_values_of_scripts_that_dont_exist_arent_saved(tmp_path: Path) -> None:
    database: Final = database_with_scripts(tmp_path, "other")
    live: Final = LiveStores(database)
    live_run(script(_COUNTER), live, ["a"])  # The script `test` has no row: nothing is saved, nothing fails.
    assert database.get_script_store(script_name="test", store_name="count") is None


# --- Per-user stores (§5.6) ---

_POINTS: Final = """\
store points: per User Int = 0;
function main(target: User, amount: Int) {
    points[target] += amount;
    log("{target.name}: {points[target]}");
}
"""


def test_per_user_stores_keep_one_row_per_user(database: Database, live: LiveStores) -> None:
    compiled: Final = script(_POINTS)
    live_run(compiled, live, [ANN, 10])
    live_run(compiled, live, [BOB, 5])
    assert live_run(compiled, live, [ANN, 1]).output == ["Ann: 11"]
    rows: Final = database.get_user_store_values(script_name="test", store_name="points")
    assert sorted((row.platform, row.user_id, row.login, row.display_name, row.value_json) for row in rows) == [
        ("twitch", "1", "ann", "Ann", "11"),
        ("twitch", "2", "bob", "Bob", "5"),
    ]
    definition: Final = database.get_script_store(script_name="test", store_name="points")
    assert definition is not None and json.loads(definition.value_json) == {"type": {"per User": "Int"}}
    assert LiveStores(database).for_script(compiled).get("points", BOB) == 5


def test_unknown_users_read_the_initial_value_and_platforms_dont_mix(live: LiveStores) -> None:
    compiled: Final = script(_POINTS.replace("= 0", "= 7"))
    stores: Final = live.for_script(compiled)
    assert stores.get("points", ANN) == 7
    stores.set("points", ANN, 100)
    assert stores.get("points", ANN_ON_DISCORD) == 7  # Same user ID, other platform: another entry.


def test_a_row_remembers_the_names_of_the_last_write(database: Database, live: LiveStores) -> None:
    from chatbot2k.scripting.builtins.users import user_value  # noqa: PLC0415

    compiled: Final = script(_POINTS)
    live_run(compiled, live, [ANN, 1])
    live_run(compiled, live, [user_value(Platform.TWITCH, "1", "ann_renamed", "Annie"), 1])
    (row,) = database.get_user_store_values(script_name="test", store_name="points")
    assert (row.login, row.display_name) == ("ann_renamed", "Annie")


def test_forgetting_a_user_also_forgets_unsaved_writes(database: Database, live: LiveStores) -> None:
    compiled: Final = script(_POINTS)
    live_run(compiled, live, [BOB, 1])

    async def go() -> None:
        stores = live.for_script(compiled)
        stores.set("points", ANN, 3)  # Not saved yet when the privacy page deletes the user's values.
        database.delete_user_store_values_by_user(platform="twitch", user_id="1")
        live.forget_user("twitch", "1")
        await asyncio.sleep(0)

    asyncio.run(go())
    assert live.for_script(compiled).get("points", ANN) == 0
    assert [row.user_id for row in database.get_user_store_values(script_name="test", store_name="points")] == ["2"]


# --- `store.*` helpers (§6.3.6) ---


def test_spec_example_1_gives_points(database: Database) -> None:
    source: Final = """\
// Settings: trigger: command !give; permission: moderator.

store points: per User Int = 0;

function main(target: User, amount: Int(1..=100)) {
    let total = store.add(points[target], amount);
    chat.reply("{target} now has {total} points (+{amount}).");
}
"""
    app_state: Final = RunAppState()
    app_state._database = database  # type: ignore[reportPrivateUsage]
    prepared: Final = prepare(source)

    async def cozy(_login: str) -> UserValue:
        from chatbot2k.scripting.builtins.users import user_value  # noqa: PLC0415

        return user_value(Platform.TWITCH, "77", "cozy__wolf", "cozy__wolf")

    from chatbot2k.script_runs.preview_effects import ChatMessageEffect  # noqa: PLC0415
    from chatbot2k.script_runs.preview_effects import PreviewEffects  # noqa: PLC0415

    for expected in ("cozy__wolf now has 25 points (+25).", "cozy__wolf now has 50 points (+25)."):
        effects = PreviewEffects()
        give = command("!give @cozy__wolf 25")
        result = run_v3(
            prepared,
            CommandStart(command=give, time_ms=NOW_MS),
            app_state=app_state,
            effects=effects,
            twitch_lookup=cozy,
        )
        assert result.error is None, result.error
        assert effects.recorded == [ChatMessageEffect(expected, is_reply=True)]
    app_state.live_stores.flush()
    (row,) = database.get_user_store_values(script_name="test", store_name="points")
    assert (row.user_id, row.value_json) == ("77", "50")


def test_store_add_push_update_and_reset() -> None:
    source: Final = """\
record Stats { wins: Int, losses: Int }
store total: Float = 0.5;
store recent: List<Int> = [];
store stats: Stats = Stats { wins: 0, losses: 0 };
store points: per User Int = 0;
function main(user: User) {
    let t = store.add(total, 1.0);
    for i in 1..=5 { store.push(recent, i, 3); }
    let s = store.update(stats, |s| Stats { wins: s.wins + 1, ..s });
    let p = store.add(points[user], 10);
    log("{t} {recent:?} {s.wins} {p}");
    store.reset(total);
    store.reset(points[user]);
    log("{total} {points[user]}");
}
"""
    stores: Final = FakeStores({"total": 0.5, "recent": (), "stats": None, "points": 0})
    compiled: Final = script(source)
    stores.values["stats"] = compiled.store_initial_values["stats"]
    host: Final = run(compiled, stores, [ANN])
    assert host.output == ["1.5 [3, 4, 5] 1 10", "0.5 0"]
    assert stores.per_user == {}  # `store.reset` removes the user's entry.


def test_store_top_ranks_the_highest_values_with_ties_by_user_key(live: LiveStores) -> None:
    from chatbot2k.scripting.builtins.users import user_value  # noqa: PLC0415

    source: Final = """\
store points: per User Int = 0;
function main(n: Int) {
    for entry in store.top(points, n) { log("{entry.user.name} {entry.value} {entry.user.key}"); }
}
"""
    compiled: Final = script(source)
    stores: Final = live.for_script(compiled)
    stores.set("points", ANN, 5)
    stores.set("points", BOB, 9)
    stores.set("points", ANN_ON_DISCORD, 5)
    stores.set("points", user_value(Platform.TWITCH, "3", "cat", "Cat"), 1)
    assert run(compiled, stores, [3]).output == ["Bob 9 twitch:2", "Ann on Discord 5 discord:1", "Ann 5 twitch:1"]
    assert run(compiled, stores, [0]).output == []


_BIG_FLOAT: Final = "179769313486231570" + "0" * 291 + ".0"  # The largest `Float` (no exponent notation, §2.6).


@pytest.mark.parametrize(
    ("call", "message"),
    [
        ("store.push(recent, 1, -1);", "`store.push` needs a `max_length` of 0 or more, not -1."),
        ("let _ = store.top(points, -2);", "`store.top` needs a `count` of 0 or more, not -2."),
        ("let _ = store.add(big, big);", "the result is too large"),
        ("let _ = store.add(huge, huge);", "the result isn't a finite number"),
    ],
)
def test_store_helpers_fail_the_run_on_bad_arguments(call: str, message: str) -> None:
    source: Final = f"""\
store recent: List<Int> = [];
store points: per User Int = 0;
store big: Int = 2.pow(4096);
store huge: Float = {_BIG_FLOAT};
function main() {{ {call} }}
"""
    assert message in failure(source).message


def test_the_spec_store_places_of_5_6() -> None:
    source: Final = """\
store count: Int = 0;
store last_run: Map<String, Timestamp> = [:];
store points: per User Int = 0;
function main(name: String, target: User) {
    count = count + 1;
    count += 1;
    last_run[name] = time.now();
    points[target] += 10;
    log("{count} {last_run.length()} {points[target]}");
}
"""
    compiled: Final = script(source)
    assert compiled.store_initial_values == {"count": 0, "last_run": {}, "points": 0}
    assert compiled.per_user_stores == frozenset({"points"})
    stores: Final = FakeStores(dict(compiled.store_initial_values))
    assert run(compiled, stores, ["x", ANN]).output == ["2 1 10"]


# --- Keeping values when a script is saved again (§5.6) ---


def test_saving_keeps_values_unless_the_type_changed(database: Database, live: LiveStores) -> None:
    first: Final = script(
        "store a: Int = 0;\nstore b: Int = 0;\nstore gone: Int = 0;\n" + "function main() { a = 1; b = 2; gone = 3; }"
    )
    save_stores(live, database, first)
    live_run(first, live)
    second: Final = script(
        'store a: Int = 100;\nstore b: Float = 0.5;\nstore new: Int = 9;\nfunction main() { log("{a} {b} {new}"); }'
    )
    save_stores(live, database, second)
    assert live_run(second, live).output == ["1 0.5 9"]  # `a` kept its value; `b` changed its type.
    assert {row.store_name for row in database.get_script_stores("test")} == {"a", "b", "new"}
    assert live_run(second, LiveStores(database)).output == ["1 0.5 9"]


def test_saving_keeps_per_user_values_unless_the_type_changed(database: Database, live: LiveStores) -> None:
    first: Final = script(_POINTS)
    save_stores(live, database, first)
    live_run(first, live, [ANN, 4])
    save_stores(live, database, script(_POINTS.replace("= 0", "= 1")))  # Only the initial value changed.
    assert len(database.get_user_store_values(script_name="test", store_name="points")) == 1
    changed: Final = script(_POINTS.replace("Int = 0", "Float = 0.0").replace("amount: Int", "amount: Float"))
    save_stores(live, database, changed)
    assert database.get_user_store_values(script_name="test", store_name="points") == []
    assert live_run(changed, live, [ANN, 1.5]).output == ["Ann: 1.5"]


def test_a_changed_record_is_a_changed_type(database: Database, live: LiveStores) -> None:
    first: Final = script("record S { wins: Int }\nstore s: S = S { wins: 0 };\nfunction main() { s = S { wins: 5 }; }")
    save_stores(live, database, first)
    live_run(first, live)
    same: Final = script('record S { wins: Int }\nstore s: S = S { wins: 1 };\nfunction main() { log("{s.wins}"); }')
    save_stores(live, database, same)
    assert live_run(same, live).output == ["5"]
    changed: Final = script(
        "record S { wins: Int, losses: Int }\nstore s: S = S { wins: 1, losses: 0 };\n"
        + 'function main() { log("{s.wins}"); }'
    )
    save_stores(live, database, changed)
    assert live_run(changed, live).output == ["1"]


def test_a_store_that_becomes_per_user_starts_again(database: Database, live: LiveStores) -> None:
    plain: Final = script("store points: Int = 0;\nfunction main() { points = 5; }")
    save_stores(live, database, plain)
    live_run(plain, live)
    per_user: Final = script(_POINTS)
    save_stores(live, database, per_user)
    assert live_run(per_user, live, [ANN, 1]).output == ["Ann: 1"]


def test_an_old_run_after_a_type_change_doesnt_overwrite_the_new_value(database: Database, live: LiveStores) -> None:
    old: Final = script("store x: Int = 0;\nfunction main() { x = 1; }")
    save_stores(live, database, old)
    running: Final = live.for_script(old)
    running.set("x", None, 1)
    new: Final = script('store x: String = "";\nfunction main() { log(x); }')
    save_stores(live, database, new)
    running.set("x", None, 2)  # The old version, still running: its copy is detached.
    live.flush()
    assert live_run(new, live).output == [""]
    row: Final = database.get_script_store(script_name="test", store_name="x")
    assert row is not None and json.loads(row.value_json) == {"type": "String", "value": ""}


# --- Test runs (§7.7): a private copy ---


def test_test_runs_read_the_real_values_but_write_a_private_copy(database: Database, live: LiveStores) -> None:
    compiled: Final = script(_POINTS + "store count: Int = 0;\n")
    real: Final = live.for_script(compiled)
    real.set("points", ANN, 10)
    real.set("points", BOB, 3)
    preview: Final = live.preview(compiled)
    assert isinstance(preview, PreviewStores)
    host: Final = run(compiled, preview, [ANN, 5])
    preview.reset("points", BOB)
    preview.set("count", None, 4)
    assert host.output == ["Ann: 15"]
    assert real.get("points", ANN) == 10 and real.get("points", BOB) == 3
    assert preview.get("points", BOB) == 0
    assert sorted((user, value) for user, value in preview.entries("points")) == [(ANN, 15)]  # type: ignore[type-var]
    changes: Final = {(change.store, change.before, change.after, change.removed) for change in preview.changes()}
    assert changes == {("points", 10, 15, False), ("points", 3, 0, True), ("count", 0, 4, False)}


def test_test_runs_of_run_v3_script_list_their_store_changes(database: Database) -> None:
    app_state: Final = RunAppState()
    app_state._database = database  # type: ignore[reportPrivateUsage]
    prepared: Final = prepare("store count: Int = 0;\nfunction main() { count += 1; }")
    for origin in (Origin.TEST_PREVIEW, Origin.TEST_ON_STREAM):
        result = run_v3(
            prepared, CommandStart(command=command("!count"), time_ms=NOW_MS), app_state=app_state, origin=origin
        )
        assert result.error is None
        assert [(change.store, change.before, change.after) for change in result.store_changes] == [("count", 0, 1)]
    live_result: Final = run_v3(prepared, CommandStart(command=command("!count"), time_ms=NOW_MS), app_state=app_state)
    assert live_result.store_changes == ()
    assert app_state.live_stores.for_script(prepared.compiled).get("count", None) == 1


def test_fake_stores_still_work_for_the_core_tests() -> None:
    assert output('store n: Int = 1;\nfunction main() { n += 1; log("{n}"); }') == ["2"]
