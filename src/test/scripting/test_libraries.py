"""Libraries and imports (PR 17, spec §4.11, §5.5): `import`/`export`, qualified access, UFCS on library types, the
rules of exported items, import cycles, the library interface in the checks of importers, library code in runs,
library stores, saving a library (importers are compiled against it; breaking changes are refused), deleting an
imported library, and the cache keyed by library versions."""

import asyncio
import json
from collections.abc import Iterator
from collections.abc import Mapping
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from typing import Final
from typing import Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k.config import SCRIPTING_V3_ENV_VARIABLE
from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.routes.admin_visual_scripts import v3_router
from chatbot2k.script_versions import V3SaveError
from chatbot2k.script_versions import compiled_v3_script
from chatbot2k.script_versions import delete_v3_library
from chatbot2k.script_versions import importers_of
from chatbot2k.script_versions import recompile_v3_scripts
from chatbot2k.script_versions import save_v3_script
from chatbot2k.scripting.blocks.palette import palette
from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.builtins.users import user_value
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.checker.script import check_script
from chatbot2k.scripting.compiled_scripts import CompiledScripts
from chatbot2k.scripting.compiled_scripts import ScriptSettings
from chatbot2k.scripting.compiler.program import CompiledScript
from chatbot2k.scripting.compiler.program import compile_script
from chatbot2k.scripting.diagnostics import DiagnosticCode
from chatbot2k.scripting.libraries import BrokenLibrary
from chatbot2k.scripting.libraries import ImportRefused
from chatbot2k.scripting.libraries import Library
from chatbot2k.scripting.libraries import LibraryCache
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.runtime.runs import Permission
from chatbot2k.scripting.runtime.runs import V3Script
from chatbot2k.scripting.runtime.values import NONE
from chatbot2k.scripting.runtime.values import EnumValue
from chatbot2k.scripting.stores import LiveStores
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from test.scripting import spec_examples
from test.scripting.checker_helpers import STAND_INS
from test.scripting.checker_helpers import script_errors
from test.scripting.checker_helpers import with_libraries
from test.scripting.fake_host import FakeHost
from test.scripting.fake_host import FakeStores
from test.scripting.test_language_version import _AppState  # pyright: ignore[reportPrivateUsage]
from test.scripting.test_language_version import _send  # pyright: ignore[reportPrivateUsage]

C: Final = DiagnosticCode
K: Final = TriggerKind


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
def flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """The developer flag is on."""
    monkeypatch.setenv(SCRIPTING_V3_ENV_VARIABLE, "1")


ADA: Final = user_value(Platform.TWITCH, "1", "ada", "Ada")

# The spec's examples (§1.4 example 4, §5.5) with stand-ins for built-ins of later PRs (`signal.send`).
SPEC_LIBRARIES: Final = {
    "event_history": spec_examples.EVENT_HISTORY_LIBRARY,
    "alerts": spec_examples.ALERTS_LIBRARY,
    "timers": spec_examples.TIMERS_LIBRARY,
}

MATH: Final = """\
export const LIMIT: Int = 3 * 4;
export store total: Int = 0;
export store points: per User Int = 0;
export signal changed;
export enum Mood { Happy, Sad }
export record Pair { a: Int, b: Int }

export function sum(pair: Pair) ~> Int { pair.a + pair.b }
export function swap(pair: Pair) ~> Pair { Pair { a: pair.b, b: pair.a } }
export function scaled(n: Int, factor: Int?) ~> Int { n * (factor ?? 2) }
export function add(n: Int) ~> Int {
    total += n;
    total
}
export function squares(n: Int) ~> Int {
    let mutable result = 0;
    for i in 0..<n { result += i * i; }
    result
}
export function label(mood: Mood) ~> String {
    match mood {
        Mood::Happy => "happy",
        Mood::Sad => "sad",
    }
}
"""


def with_main(source: str, kinds: Optional[list[TriggerKind]]) -> str:
    """`source` with an empty `main` if a script with triggers has none: the tested code is in `_f`, because the
    `main` of a command can't return a value."""
    if kinds == [] or "function main(" in source:
        return source
    return source + "function main() {}\n"


def errors(
    source: str, libraries: Optional[Mapping[str, str]] = None, kinds: Optional[list[TriggerKind]] = None
) -> list[tuple[DiagnosticCode, str]]:
    """The checker's diagnostics of `source` (a command script by default) with `libraries` (`MATH` as `math`)."""
    found: Final = {"math": MATH} if libraries is None else libraries
    source = with_main(source, kinds)
    return script_errors(source, kinds, with_libraries(source, found, kinds), unused=True)


def error(source: str, libraries: Optional[Mapping[str, str]] = None, kinds: Optional[list[TriggerKind]] = None) -> str:
    found: Final = errors(source, libraries, kinds)
    assert len(found) == 1, found
    return found[0][1]


def compiled(
    source: str, libraries: Optional[Mapping[str, str]] = None, kinds: Optional[list[TriggerKind]] = None
) -> CompiledScript:
    """`source` compiled against its libraries (`MATH` as `math` by default), with the real built-ins."""
    host: Final = FakeHost()
    natives: Final = host.natives(STAND_INS)
    session: Final = LibraryCache(natives).session(({"math": MATH} if libraries is None else libraries).get)
    parsed: Final = parse(with_main(source, kinds))
    imports: Final = session.imports(parsed.script)
    check: Final = check_script(parsed.script, imports.context([K.COMMAND] if kinds is None else kinds))
    assert not check.diagnostics, check.diagnostics
    result: Final = compile_script("script", parsed.script, check, natives, imports.compiled())
    assert result.script is not None, result.diagnostics
    return result.script


def run(
    source: str,
    arguments: Sequence[object] = (),
    *,
    stores: Optional[FakeStores] = None,
    libraries: Optional[Mapping[str, str]] = None,
) -> tuple[object, FakeHost, FakeStores]:
    """Runs `_f` of `source`; its value, the host (with the output) and the stores."""
    script: Final = compiled(source, libraries)
    host: Final = FakeHost()
    stores_: Final = stores or FakeStores(dict(script.store_initial_values))
    value: Final = asyncio.run(script.run(host.run(stores=stores_), arguments, "_f"))
    return value, host, stores_


# --- The spec's examples ---


@pytest.mark.parametrize(
    ("source", "kinds"),
    [
        (spec_examples.HISTORY_EVENTS, [K.FOLLOW, K.GIFT_SUBS, K.CHEER, K.RAID]),
        (spec_examples.LAST_EVENT, [K.COMMAND]),
        (spec_examples.IMPORTS, [K.COMMAND]),
    ],
)
def test_the_spec_examples_check_and_compile(source: str, kinds: list[TriggerKind]) -> None:
    assert errors(source, SPEC_LIBRARIES, kinds) == []
    compiled(source, SPEC_LIBRARIES, kinds)


def test_the_spec_libraries_compile_with_their_interfaces() -> None:
    session: Final = LibraryCache(FakeHost().natives(STAND_INS)).session(SPEC_LIBRARIES.get)
    history: Final = session.library("event_history")
    assert isinstance(history, Library)
    interface: Final = history.interface
    assert set(interface.types) == {"Kind", "Entry"}
    assert set(interface.functions) == {"add", "describe"}
    assert set(interface.stores) == {"entries"} and interface.signals == {"entry_added"}
    assert not interface.constants  # `MAX_ENTRIES` is private.
    assert interface.functions["describe"].impure is None
    assert interface.functions["add"].impure is not None
    assert {builtin.qualified_name for builtin in interface.functions["add"].builtins} >= {"store.push", "time.now"}
    alerts: Final = session.library("alerts")
    assert isinstance(alerts, Library) and set(alerts.interface.constants) == {"DEFAULT_TEMPLATE"}


def test_the_last_event_example_runs_with_the_library_store() -> None:
    history_events: Final = compiled(spec_examples.LAST_EVENT, SPEC_LIBRARIES)
    library: Final = history_events.cell("main", sync=False)
    assert library.name == "main"
    host: Final = FakeHost()
    stores: Final = FakeStores({})
    asyncio.run(history_events.run(host.run(stores=stores)))
    assert host.output[-1] == "Nothing happened yet."


# --- Qualified access and calls (§5.5) ---


def test_a_library_is_imported_once() -> None:
    source: Final = """\
import math;
import math as m;
"""
    assert (
        C.DUPLICATE_IMPORT,
        "the library `math` is already imported on line 1: a library can be imported once per script",
    ) in errors(source)


def test_constants_stores_signals_records_and_variants() -> None:
    source: Final = """\
import math as m;

function _f(u: User) ~> String {
    let pair = m.Pair { a: m.LIMIT, b: 1 };
    m.total = m.total + m.sum(pair);
    m.points[u] += 5;
    let _same = m.changed == m.changed;
    "{m.total} {m.label(m.Mood::Sad)} {m.swap(pair).a}"
}
"""
    assert errors(source) == []
    value, _, stores = run(source, [ADA])
    assert value == "13 sad 1"
    assert stores.libraries["math"].values["total"] == 13


def test_omitted_trailing_optional_parameters_of_library_functions() -> None:
    value, _, _ = run("import math;\nfunction _f() ~> Int { math.scaled(5) + math.scaled(1, 10) }\n")
    assert value == 20


def test_library_code_writes_its_own_stores_and_they_are_shared_by_runs() -> None:
    source: Final = "import math;\nfunction _f() ~> Int { math.add(2) }\n"
    first, _, stores = run(source)
    second, _, _ = run(source, stores=stores)
    assert (first, second) == (2, 4)


def test_store_helpers_on_library_stores() -> None:
    source: Final = """\
import math;
function _f(u: User) ~> Int {
    let _ = store.add(math.total, 7);
    let _ = store.add(math.points[u], 3);
    store.reset(math.points[u]);
    let _ = store.add(math.points[u], 1);
    math.total + store.top(math.points, 1).length()
}
"""
    assert errors(source) == []
    value, _, _ = run(source, [ADA])
    assert value == 8


def test_library_functions_with_loops_from_async_code_and_lambdas() -> None:
    source: Final = """\
import math;
function _f() ~> Int {
    let direct = math.squares(4);
    let mapped = [1, 2, 3].map(|n| math.squares(n)).sum();
    direct + mapped
}
"""
    value, _, _ = run(source)
    assert value == 14 + (0 + 1 + 5)


def test_parse_and_lists_of_library_enums() -> None:
    source: Final = 'import math;\nfunction _f() ~> math.Mood? { parse<math.Mood>("happy") }\n'
    value, _, _ = run(source)
    assert value is not NONE and isinstance(value, EnumValue) and value.variant.name == "Happy"


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("let _ = math.totl;", "the library `math` has no exported `totl`: did you mean `total`?"),
        ("let _ = math.MAX_ENTRIES;", "the library `math` has no exported `MAX_ENTRIES`"),
        ("let _ = math.sum;", "`math.sum` is a library function, not a value: call it, e.g. `math.sum(…)`"),
        ("let _ = math.points;", "`math.points` is a per-user store: index it with a `User`, e.g. `math.points[user]`"),
        ("let _ = math.Mood;", "`math.Mood` is a type, not a value"),
        ("let _ = math.LIMIT(1);", "`math.LIMIT` isn't a function"),
        ("let _ = math.nope(1);", "the library `math` has no exported `nope`"),
        ("math.LIMIT = 1;", "`math.LIMIT` is a constant and can't be assigned"),
        ("math.changed = 1;", "`math.changed` isn't a store and can't be assigned"),
        ("math.totals = 1;", "the library `math` has no exported store `totals`: did you mean `total`?"),
        (
            "math.points = 1;",
            "`math.points` is a per-user store and can't be assigned as a whole: index it with a "
            + "`User`, e.g. `math.points[user] = …`",
        ),
        ('let _ = math.sum(math.Pair { a: 1, b: "x" });', "expected `Int`, found `String`"),
        ("let _ = math.sum();", "`math.sum` needs 1 argument, but 0 were given: `pair` is missing"),
        ("let _ = math.sum(|x| x);", "lambdas can only be passed to built-ins; `math.sum` is a library function"),
    ],
)
def test_errors_in_qualified_access(body: str, message: str) -> None:
    assert error(f"import math;\nfunction main() {{\n    {body}\n}}\n") == message


def test_library_types_are_described_with_the_library_name() -> None:
    assert error("import math as m;\nfunction main() {\n    let _x: Int = m.Mood::Happy;\n}\n") == (
        "expected `Int`, found `math.Mood`"
    )


# --- UFCS on library types (§4.11) ---


def test_ufcs_finds_the_exported_functions_of_the_library_that_declares_the_type() -> None:
    source: Final = """\
import math;
function _f() ~> String {
    let pair = math.Pair { a: 1, b: 2 };
    "{pair.sum()} {pair.swap().a} {math.Mood::Happy.label()}"
}
"""
    assert run(source)[0] == "3 2 happy"


def test_ufcs_prefers_the_scripts_own_function() -> None:
    source: Final = """\
import math;
function sum(pair: math.Pair) ~> Int { pair.a * pair.b }
function _f() ~> Int { math.Pair { a: 3, b: 4 }.sum() }
"""
    assert run(source)[0] == 12


def test_ufcs_reaches_libraries_imported_by_libraries() -> None:
    wrapper: Final = "import math;\nexport function pair() ~> math.Pair { math.Pair { a: 5, b: 6 } }\n"
    source: Final = "import wrapper;\nfunction _f() ~> Int { wrapper.pair().sum() }\n"
    assert run(source, libraries={"math": MATH, "wrapper": wrapper})[0] == 11


def test_an_import_used_only_by_ufcs_counts_as_used() -> None:
    wrapper: Final = "import math;\nexport function pair() ~> math.Pair { math.Pair { a: 5, b: 6 } }\n"
    source: Final = "import math;\nimport wrapper;\nfunction _f() ~> Int { wrapper.pair().sum() }\n"
    assert errors(source, {"math": MATH, "wrapper": wrapper}) == []
    assert errors("import math;\nfunction main() {}\n") == [(C.UNUSED_NAME, "unused import `math`: remove it")]


def test_ufcs_without_a_matching_function() -> None:
    found: Final = error("import math;\nfunction main() {\n    let _ = math.Pair { a: 1, b: 2 }.nothing();\n}\n")
    assert found == "`math.Pair` has no method `nothing`"


# --- Exports (§5.1, §5.5) ---


def test_scripts_with_triggers_may_not_export() -> None:
    assert script_errors("export function f() {}\nfunction main() {}\n", [K.COMMAND]) == [
        (
            C.EXPORT_IN_SCRIPT,
            "`export` only works in libraries (scripts without triggers), and this script has triggers: remove "
            + "`export`",
        )
    ]


@pytest.mark.parametrize(
    ("source", "message"),
    [
        (
            "record R { n: Int }\nexport function f() ~> R { R { n: 1 } }\n",
            "the exported function `f` mentions the private record `R`, which importers can't see: export `R` too, "
            + "or don't export `f`",
        ),
        ("enum E { A }\nexport function f(_e: E?) {}\n", "the exported function `f` mentions the private enum `E`"),
        ("record R { n: Int }\nexport const X: List<R> = [];\n", "the exported constant `X` mentions"),
        ("record R { n: Int }\nexport store s: Map<String, R> = [:];\n", "the exported store `s` mentions"),
        ("record R { n: Int }\nexport record S { r: R }\n", "the exported record `S` mentions"),
        ("record R { n: Int }\nexport enum E { A(r: R) }\n", "the exported enum `E` mentions"),
    ],
)
def test_exported_items_may_not_mention_private_types(source: str, message: str) -> None:
    found: Final = script_errors(source, [], unused=True)
    assert [code for code, _ in found] == [C.PRIVATE_TYPE_IN_EXPORT]
    assert found[0][1].startswith(message)


def test_exported_items_may_mention_exported_and_library_types() -> None:
    source: Final = "import math;\nexport record R { n: Int }\nexport function f(r: R, _p: math.Pair) ~> R { r }\n"
    assert errors(source, kinds=[]) == []


# --- Imports that fail (§5.5) ---


def test_importing_a_missing_library() -> None:
    assert errors("import nowhere;\nfunction main() {\n    nowhere.f();\n}\n") == [
        (C.IMPORT_FAILED, "there is no library `nowhere`")
    ]


def test_importing_a_script_with_triggers() -> None:
    cache: Final = LibraryCache()
    session: Final = cache.session(lambda _name: ImportRefused("`greet` has triggers, so it isn't a library"))
    parsed: Final = parse("import greet;\nfunction main() {\n    greet.f();\n}\n")
    imports: Final = session.imports(parsed.script)
    assert imports.import_errors == {"greet": "`greet` has triggers, so it isn't a library"}
    assert imports.versions == (("greet", "refused: `greet` has triggers, so it isn't a library"),)


def test_importing_a_library_with_errors() -> None:
    found: Final = error(
        "import bad;\nfunction main() {\n    bad.f();\n}\n", {"bad": "export function f() { let _ = x; }\n"}
    )
    assert found.startswith("the library `bad` has errors, so it can't be used (line 1, column 31: unknown name")


def test_import_cycles_are_errors() -> None:
    a: Final = "import b;\nexport function f() ~> Int { b.g() }\n"
    b: Final = "import a;\nexport function g() ~> Int { 1 }\nexport function h() ~> Int { a.f() }\n"
    session: Final = LibraryCache().session({"a": a, "b": b}.get)
    found: Final = session.library("a")
    assert isinstance(found, BrokenLibrary)
    assert (
        found.diagnostics[0].message == "import cycle: `a` → `b` → `a`: libraries can't import each other in a circle"
    )
    assert found.cycle == ("a", "b", "a")
    # A script importing `a` sees a broken library, not the cycle.
    assert error("import a;\nfunction main() {\n    let _ = a.f();\n}\n", {"a": a, "b": b}).startswith(
        "the library `a` has errors"
    )


def test_a_library_importing_itself() -> None:
    session: Final = LibraryCache().session({"a": "import a;\nexport function f() {}\n"}.get)
    found: Final = session.library("a")
    assert isinstance(found, BrokenLibrary)
    assert found.diagnostics[0].message == "import cycle: `a` → `a`: libraries can't import each other in a circle"


def test_imports_are_not_transitive() -> None:
    wrapper: Final = "import math;\nexport function f() ~> Int { math.LIMIT }\n"
    source: Final = "import wrapper;\nfunction main() {\n    let _ = math.LIMIT;\n}\n"
    assert C.UNKNOWN_NAME in [code for code, _ in errors(source, {"math": MATH, "wrapper": wrapper})]


# --- The importer's checks look into library functions ---


def test_lambdas_may_only_call_pure_library_functions() -> None:
    found: Final = error("import math;\nfunction main() {\n    let _ = [1].map(|n| math.add(n));\n}\n")
    assert found == "lambdas must be pure, but `math.add` isn't pure (it assigns the store `total`)"


def test_non_atomic_assignments_through_library_functions() -> None:
    library: Final = "export store total: Int = 0;\nexport function slow() ~> Int {\n    time.wait(1s);\n    total\n}\n"
    found: Final = errors("import lib;\nfunction main() {\n    lib.total = lib.slow() + 1;\n}\n", {"lib": library})
    assert [code for code, _ in found] == [C.NON_ATOMIC_STORE_ASSIGNMENT]
    assert found[0][1].startswith("this assignment to the store `lib.total` can't be atomic: it reads `lib.total`")


def test_constant_initializers_may_use_library_constants_but_not_stores() -> None:
    assert errors("import math;\nconst TWICE: Int = math.LIMIT * 2;\nfunction _f() ~> Int { TWICE }\n") == []
    assert errors("import math;\nconst T: Int = math.total;\nfunction _f() ~> Int { T }\n") == [
        (
            C.CONSTANT_INITIALIZER,
            "a constant can't do this: it reads the store `math.total`; it's computed when saving, so it can only use "
            + "literals, constants, operators, `as`/`parse` and methods of built-in types",
        )
    ]
    assert run("import math;\nconst TWICE: Int = math.LIMIT * 2;\nfunction _f() ~> Int { TWICE }\n")[0] == 24


def test_trigger_rules_look_through_library_functions() -> None:
    library: Final = "import inner;\nexport function greet() { inner.reply(); }\n"
    inner: Final = (
        'export function reply() { chat.reply("hi"); }\nexport function scene() { let _ = obs.scene("x"); }\n'
    )
    libraries: Final = {"lib": library, "inner": inner}
    assert errors("import lib;\nfunction main() {\n    lib.greet();\n}\n", libraries) == []
    assert errors("import lib;\nfunction main(_trigger: Trigger) {\n    lib.greet();\n}\n", libraries, [K.FOLLOW]) == [
        (
            C.TRIGGER_NOT_ALLOWED,
            "`lib.greet` (it calls `chat.reply`) can't be used in this script: its event trigger doesn't allow it "
            + "(only command and chat pattern triggers do)",
        )
    ]
    assert errors("import inner;\nfunction main() {\n    inner.scene();\n}\n", libraries) == [
        (
            C.OBS_NOT_ALLOWED,
            '`inner.scene` (through `obs.scene`) controls OBS: turn on the script setting "may control '
            + 'OBS" to use it',
        )
    ]


# --- Saving, deleting and caching (§5.5, §7.1) ---


def _add_library(app_state: _AppState, name: str, source: str) -> None:
    """A library (a script without triggers), saved in the new language (needs the flag)."""
    app_state.database.add_event_script(name=name, source_code="", script_json="", stores=[], event_kinds=[])
    save_v3_script(app_state, name, source, [], library=True)


def _add_command(app_state: _AppState, name: str, source: str) -> None:
    app_state.database.add_script(command=name, source_code="", script_json="", stores=[])
    save_v3_script(app_state, name, source, [K.COMMAND])
    app_state.reload_command_handlers()


GREETING: Final = """\
export const GREETING: String = "Hello";
export function greet(name: String) ~> String { "{GREETING}, {name}!" }
"""
HELLO: Final = "import greeting;\nfunction main(name: String) { chat.reply(greeting.greet(name)); }\n"


def test_a_command_uses_a_saved_library(app_state: _AppState, flag: None) -> None:
    _add_library(app_state, "greeting", GREETING)
    _add_command(app_state, "hello", HELLO)
    chat: Final = asyncio.run(_send(app_state, "!hello Ada"))
    assert chat.sent == [("Hello, Ada!", True)]


def test_saving_a_library_recompiles_its_importers(app_state: _AppState, flag: None) -> None:
    _add_library(app_state, "greeting", GREETING)
    _add_command(app_state, "hello", HELLO)
    before: Final = app_state.v3_scripts.cached("hello")
    save_v3_script(app_state, "greeting", GREETING.replace('"Hello"', '"Hi"'), [], library=True)
    after: Final = app_state.v3_scripts.cached("hello")
    assert isinstance(before, V3Script) and isinstance(after, V3Script) and after is not before
    assert asyncio.run(_send(app_state, "!hello Ada")).sent == [("Hi, Ada!", True)]


def test_saving_a_library_that_would_break_an_importer_is_refused(app_state: _AppState, flag: None) -> None:
    _add_library(app_state, "greeting", GREETING)
    _add_command(app_state, "hello", HELLO)
    with pytest.raises(V3SaveError) as raised:
        save_v3_script(
            app_state, "greeting", GREETING.replace("greet(name: String)", "welcome(name: String)"), [], library=True
        )
    assert str(raised.value).startswith("Saving would break this script, which import it:\nhello: Line 2, column")
    assert [importer.name for importer in raised.value.broken_importers] == ["hello"]
    script: Final = app_state.database.get_script("greeting")
    assert script is not None and script.source_code == GREETING  # Not saved.


def test_importers_through_other_libraries_are_checked_too(app_state: _AppState, flag: None) -> None:
    _add_library(app_state, "greeting", GREETING)
    _add_library(
        app_state,
        "polite",
        "import greeting;\nexport function hello(name: String) ~> String { greeting.greet(name) }\n",
    )
    _add_command(
        app_state, "hello", "import polite;\nfunction main(name: String) { chat.reply(polite.hello(name)); }\n"
    )
    assert importers_of(app_state, "greeting") == ["polite"]
    assert importers_of(app_state, "greeting", transitive=True) == ["hello", "polite"]
    with pytest.raises(V3SaveError) as raised:
        save_v3_script(app_state, "greeting", "export function other() {}\n", [], library=True)
    # `hello` breaks too, because `polite` would.
    assert [importer.name for importer in raised.value.broken_importers] == ["hello", "polite"]
    save_v3_script(app_state, "greeting", GREETING.replace("Hello", "Hey"), [], library=True)
    assert asyncio.run(_send(app_state, "!hello Bo")).sent == [("Hey, Bo!", True)]


def test_an_importer_that_was_broken_before_doesnt_block_saving(app_state: _AppState, flag: None) -> None:
    _add_library(app_state, "greeting", GREETING)
    _add_command(app_state, "hello", HELLO)
    app_state.database.save_v3_script("hello", source_code=HELLO + "x", permission="viewer", may_control_obs=False)
    save_v3_script(app_state, "greeting", "export function other() {}\n", [], library=True)


def test_a_library_with_errors_isnt_saved(app_state: _AppState, flag: None) -> None:
    app_state.database.add_event_script(name="lib", source_code="", script_json="", stores=[], event_kinds=[])
    with pytest.raises(V3SaveError) as raised:
        save_v3_script(app_state, "lib", "function main() {}\n", [], library=True)
    assert raised.value.diagnostics and raised.value.diagnostics[0].code is C.MAIN_IN_LIBRARY


def test_giving_an_imported_library_triggers_is_refused(app_state: _AppState, flag: None) -> None:
    _add_library(app_state, "greeting", GREETING)
    _add_command(app_state, "hello", HELLO)
    with pytest.raises(V3SaveError) as raised:
        save_v3_script(app_state, "greeting", "function main() {}\n", [K.FOLLOW])
    assert [importer.name for importer in raised.value.broken_importers] == ["hello"]


def test_deleting_an_imported_library_is_refused(app_state: _AppState, database: Database, flag: None) -> None:
    _add_library(app_state, "greeting", GREETING)
    _add_command(app_state, "hello", HELLO)
    with pytest.raises(V3SaveError, match="The library 'greeting' can't be deleted: hello imports it."):
        delete_v3_library(app_state, "greeting")
    assert database.get_script("greeting") is not None
    database.remove_script("hello")
    delete_v3_library(app_state, "greeting")
    assert database.get_script("greeting") is None


def test_the_cache_compiles_again_when_a_library_changes() -> None:
    sources: Final = {"greeting": GREETING}
    cache: Final = CompiledScripts()
    settings: Final = ScriptSettings.of([K.COMMAND], permission=Permission.VIEWER, may_control_obs=False)
    first: Final = cache.get("hello", HELLO, settings, sources.get)
    assert isinstance(first, V3Script)
    assert cache.get("hello", HELLO, settings, sources.get) is first
    sources["greeting"] = GREETING.replace("Hello", "Hi")
    second: Final = cache.get("hello", HELLO, settings, sources.get)
    assert isinstance(second, V3Script) and second is not first
    # A library that disappears: the script doesn't compile anymore.
    del sources["greeting"]
    assert isinstance(cache.get("hello", HELLO, settings, sources.get), tuple)


def test_a_run_keeps_the_library_version_it_started_with(app_state: _AppState, flag: None) -> None:
    _add_library(app_state, "greeting", GREETING)
    _add_command(app_state, "hello", HELLO)
    script: Final = app_state.database.get_script("hello")
    assert script is not None
    old: Final = compiled_v3_script(app_state, script)
    save_v3_script(app_state, "greeting", GREETING.replace("Hello", "Hi"), [], library=True)
    new: Final = compiled_v3_script(app_state, script)
    assert isinstance(old, V3Script) and isinstance(new, V3Script)
    assert old.compiled.constants == {} and old is not new
    host: Final = FakeHost()
    asyncio.run(old.compiled.run(host.run(stores=FakeStores({})), ["Ada"]))
    asyncio.run(new.compiled.run(host.run(stores=FakeStores({})), ["Ada"]))
    assert host.output == ["Hello, Ada!", "Hi, Ada!"]


def test_library_stores_are_live_and_keep_their_values_when_the_library_is_saved(
    app_state: _AppState, flag: None
) -> None:
    library: Final = "export enum Kind { A, B }\nexport store last: Kind = Kind::A;\nexport store count: Int = 0;\n"
    _add_library(app_state, "state", library)
    _add_command(
        app_state,
        "bump",
        "import state;\nfunction main() {\n    state.count += 1;\n    state.last = state.Kind::B;\n"
        + '    match state.last {\n        state.Kind::A => chat.reply("A {state.count}"),\n'
        + '        state.Kind::B => chat.reply("B {state.count}"),\n    }\n}\n',
    )
    assert asyncio.run(_send(app_state, "!bump")).sent == [("B 1", True)]
    save_v3_script(app_state, "state", library + "export const X: Int = 1;\n", [], library=True)
    # The new compiled version recognises the kept enum value and the count goes on.
    assert asyncio.run(_send(app_state, "!bump")).sent == [("B 2", True)]
    live: Final = app_state.live_stores
    assert isinstance(live, LiveStores)
    app_state.live_stores.flush()
    row: Final = app_state.database.get_script_store(script_name="state", store_name="count")
    assert row is not None and '"value":2' in row.value_json


def test_startup_compiles_libraries_and_disables_broken_ones(
    app_state: _AppState, database: Database, flag: None
) -> None:
    _add_library(app_state, "greeting", GREETING)
    _add_command(app_state, "hello", HELLO)
    database.save_v3_script("greeting", source_code="export function f( {", permission="viewer", may_control_obs=False)
    fresh: Final = _AppState(database)
    summary: Final = asyncio.run(recompile_v3_scripts(fresh))
    assert sorted(summary.disabled) == ["greeting", "hello"]
    greeting: Final = database.get_script("greeting")
    hello: Final = database.get_script("hello")
    assert greeting is not None and greeting.compile_error is not None
    assert (
        hello is not None
        and hello.compile_error is not None
        and "the library `greeting` has errors" in hello.compile_error
    )


# --- The block palette (§8.3) ---


def test_the_palette_offers_the_exported_functions_of_imported_libraries() -> None:
    source: Final = "import math as m;\nfunction main() {}\n"
    found: Final[Any] = json.loads(json.dumps(palette(parse(source).script, with_libraries(source, {"math": MATH}))))
    libraries: Final = found["libraries"]
    assert [library["alias"] for library in libraries] == ["m"]
    names: Final = [function["name"] for function in libraries[0]["functions"]]
    assert "sum" in names and "scaled" in names
    assert {"name": "points", "type": "Int", "perUser": True} in libraries[0]["stores"]
    categories: Final = {category["name"]: category["contents"] for category in found["toolbox"]["contents"]}
    calls: Final = [block["fields"] for block in categories["Libraries"] if block.get("type") == "v3_call"]
    assert {"NAMESPACE": "m", "NAME": "sum"} in calls


def test_the_palette_endpoint_loads_the_saved_libraries(app_state: _AppState, flag: None) -> None:
    _add_library(app_state, "greeting", GREETING)
    app: Final = FastAPI()
    app.include_router(v3_router)
    app.dependency_overrides[get_app_state] = lambda: app_state
    found: Final = TestClient(app).post("/scripts/v3/blocks/palette", json={"source": HELLO, "triggers": ["command"]})
    assert found.status_code == 200
    libraries: Final = found.json()["libraries"]
    assert [(library["alias"], [f["name"] for f in library["functions"]]) for library in libraries] == [
        ("greeting", ["greet"])
    ]
    assert libraries[0]["constants"] == [{"name": "GREETING", "type": "String"}]
