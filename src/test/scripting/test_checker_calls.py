"""Tests of the call rules (spec §4.11, §5.2, §5.7, §6.3.6): trailing `T?` omission, built-in defaults, UFCS lookup
order, no overloading, `main` not callable, store places and `spawn` targets."""

from typing import Final

import pytest

from chatbot2k.scripting.diagnostics import DiagnosticCode
from test.scripting.checker_helpers import script_error
from test.scripting.checker_helpers import script_errors
from test.scripting.checker_helpers import with_libraries

C: Final = DiagnosticCode

_PRELUDE: Final = """\
enum Mood { Happy, Sad(reason: String) }
store count: Int = 0;
store total: Float = 0.0;
store recent: List<String> = [];
store scores: Map<String, Int> = [:];
store points: per User Int = 0;
function greet(user: User, note: String?, loud: Bool?) {}
function pair(a: Int?, b: Int) {}
function double(n: Int) ~> Int { n * 2 }
function length(s: String) ~> String { s }
function shout(line: String) {}
"""


def _snippet(body: str, signature: str = "function main(u: User)") -> str:
    return f"{_PRELUDE}\n{signature} {{\n{body}\n}}\n"


def errors(body: str) -> list[tuple[DiagnosticCode, str]]:
    return script_errors(_snippet(body))


def error(body: str) -> tuple[DiagnosticCode, str]:
    return script_error(_snippet(body))


def ok(body: str) -> None:
    assert errors(body) == []


# Trailing parameters of an optional type may be left out (§4.11).


@pytest.mark.parametrize("call", ["greet(u)", 'greet(u, "hi")', 'greet(u, "hi", true)', "greet(u, none, true)"])
def test_trailing_optional_parameters_may_be_left_out(call: str) -> None:
    ok(f"{call};")


def test_only_a_suffix_of_optional_parameters_can_be_left_out() -> None:
    assert error("pair(1);") == (C.WRONG_ARGUMENT_COUNT, "`pair` needs 2 arguments, but 1 were given: `b` is missing")


def test_to_pass_a_later_optional_parameter_pass_the_earlier_ones_too() -> None:
    assert error("greet(u, true);") == (C.TYPE_MISMATCH, "expected `String?`, found `Bool`")


def test_omission_works_for_ufcs_calls() -> None:
    ok('u.greet();\nu.greet("hi");')


# Built-ins may have other defaults (§4.11).


def test_built_in_defaults() -> None:
    ok('let a = "a b".split();\nlet b = "a,b".split(",");')


# No overloading, no named arguments (§4.11).


def test_no_overloading() -> None:
    found: Final = script_errors(_snippet("", "function double(s: String) ~> String { s }\nfunction main()"))
    assert [code for code, _ in found] == [C.DUPLICATE_DECLARATION]


# UFCS lookup order (§4.11).


def test_ufcs_calls_own_functions() -> None:
    ok("let n = 2.double();\nlet m = 2.double().double();")


def test_built_in_methods_take_precedence_over_ufcs() -> None:
    # `s.length()` is the built-in method (an `Int`), never the script's `length` (a `String`).
    assert error('let s: String = "abc".length();') == (C.TYPE_MISMATCH, "expected `String`, found `Int`")
    ok('let s: String = length("abc");')


def test_ufcs_needs_a_first_parameter_that_accepts_the_receiver() -> None:
    assert error('let n = "x".double();') == (
        C.UNKNOWN_METHOD,
        "`String` has no method `double`, and the script's function `double` doesn't take a `String` as its first "
        + "parameter",
    )


# `main` can't be called (§5.2).


@pytest.mark.parametrize("body", ["main(u);", "spawn main(u);", "u.main();"])
def test_main_cant_be_called(body: str) -> None:
    assert error(body) == (
        C.MAIN_CALLED,
        "`main` is the script's entry point and can't be called by its own code: move the shared code into another "
        + "function",
    )


def test_main_cant_be_called_from_other_functions() -> None:
    found: Final = script_errors(f"{_PRELUDE}function main() {{}}\nfunction again() {{\n    main();\n}}\n")
    assert [code for code, _ in found] == [C.MAIN_CALLED]


def test_other_functions_may_be_recursive() -> None:
    assert (
        script_errors(
            f"{_PRELUDE}function main() {{}}\nfunction down(n: Int) {{\n    if n > 0 {{ down(n - 1); }}\n}}\n"
        )
        == []
    )


# The first argument of a `store.*` helper is a store place (§6.3.6).


@pytest.mark.parametrize(
    "call",
    [
        "store.add(count, 1)",
        "store.add(total, 0.5)",
        "store.add(points[u], 1)",
        'store.push(recent, "x", 10)',
        "store.update(count, |c| c + 1)",
        "store.reset(scores)",
        "store.reset(points[u])",
    ],
)
def test_store_places(call: str) -> None:
    ok(f"let _ = {call};" if not call.startswith(("store.push", "store.reset")) else f"{call};")


def test_library_store_places() -> None:
    source: Final = (
        "import lib;\nfunction main(u: User) {\n    store.reset(lib.count);\n    store.reset(lib.points[u]);\n}\n"
    )
    library: Final = "export store count: Int = 0;\nexport store points: per User Int = 0;\n"
    assert script_errors(source, context=with_libraries(source, {"lib": library})) == []


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        ("let _ = store.add(1, 1);", ""),
        ("let mutable n = 0;\nlet _ = store.add(n, 1);", ": `n` is a variable here"),
        ('let _ = store.add(scores["a"], 1);', ""),
        ("let _ = store.add(u.platform, 1);", ""),
    ],
)
def test_other_arguments_are_no_store_places(body: str, detail: str) -> None:
    expected: Final = (
        C.NOT_A_STORE_PLACE,
        "the first argument of `store.add` must be a store place "
        + f"(`count`, `points[user]`, `lib.count` or `lib.points[user]`){detail}",
    )
    assert expected in errors(body)


def test_a_local_shadowing_a_store_isnt_a_store_place() -> None:
    assert error("let count = 1;\nlet _ = store.add(count, 1);")[1].endswith(": `count` is a variable here")


# `spawn` (§5.7).


@pytest.mark.parametrize(
    "body", ['spawn shout("x");', 'spawn tts.say("Raid!");', "spawn u.greet();", 'spawn log("x");']
)
def test_spawn_takes_function_calls(body: str) -> None:
    ok(body)


def test_spawn_doesnt_take_methods_of_values() -> None:
    assert error('spawn "a b".split();') == (
        C.INVALID_SPAWN,
        "`spawn` can't start the method `split` of a value: methods of built-in types don't wait and have no effect, "
        + "so there is nothing to run on its own",
    )


def test_spawn_doesnt_take_variants() -> None:
    assert error('spawn Mood::Sad("rain");') == (
        C.INVALID_SPAWN,
        "`spawn` starts a function, but `Mood::Sad(…)` builds a value",
    )
