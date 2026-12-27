"""Executing compiled scripts (PR 10): the semantics of spec §4 and the runtime errors of §7.5."""

from typing import Final

import pytest

from chatbot2k.scripting.diagnostics import DiagnosticCode
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.values import NONE
from chatbot2k.scripting.runtime.values import Some
from test.scripting import spec_examples
from test.scripting.fake_host import FakeHost
from test.scripting.fake_host import FakeStores
from test.scripting.fake_host import compiled
from test.scripting.fake_host import compiled_script
from test.scripting.fake_host import failure
from test.scripting.fake_host import output
from test.scripting.fake_host import run


def value_of(expression: str, type_: str = "Int", prelude: str = "") -> object:
    """The value of `expression` (of type `type_`), returned by a function."""
    return run(f"{prelude}function main() {{}}\nexport function f() ~> {type_} {{ {expression} }}\n", function="f")


def logged(body: str, prelude: str = "") -> list[str]:
    return output(f"{prelude}function main() {{\n{body}\n}}\n")


# Operators (§4.8).


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("7 / 2", 3),
        ("-7 / 2", -4),
        ("7 % 2", 1),
        ("-7 % 2", 1),
        ("7 % -2", -1),
        ("2 + 3 * 4", 14),
        ("(2 + 3) * 4", 20),
        ("-(3 - 5)", 2),
        ("1_000_000 * 1_000_000", 10**12),
    ],
)
def test_int_arithmetic_rounds_down(expression: str, expected: int) -> None:
    assert value_of(expression) == expected


@pytest.mark.parametrize(
    ("expression", "expected"),
    [("7.0 / 2.0", 3.5), ("-7.5 % 2.0", 0.5), ("0.1 + 0.2", 0.1 + 0.2), ("-(1.5)", -1.5)],
)
def test_float_arithmetic(expression: str, expected: float) -> None:
    assert value_of(expression, "Float") == expected


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("1 < 2 and 2 <= 2", True),
        ('"a" < "b"', True),
        ("1.5 > 2.5", False),
        ("not true == false", True),  # `not` binds tightly (§3.8).
        ("[1, 2] == [1, 2]", True),
        ('["a": 1, "b": 2] == ["b": 2, "a": 1]', True),  # Maps: order doesn't matter.
        ("5s > 500ms", True),
        ("1m == 60s", True),
        ("(0..<3) == (0..=2)", True),
        ("false or 1 / 1 == 1", True),
    ],
)
def test_comparisons_and_logic(expression: str, expected: bool) -> None:  # noqa: FBT001
    assert value_of(expression, "Bool") is expected


def test_and_or_short_circuit() -> None:
    assert value_of("false and 1 / 0 == 0", "Bool") is False
    assert value_of("true or 1 / 0 == 0", "Bool") is True


def test_strings_lists_and_durations() -> None:
    assert value_of('"ab" + "cd"', "String") == "abcd"
    assert value_of("[1] + [2, 3]", "List<Int>") == (1, 2, 3)
    assert logged('log("{1m + 30s} {2 * 1500ms} {-(5s)} {1h - 1ms}");') == ["1m 30s 3s -5s 59m 59s 999ms"]


def test_timestamps() -> None:
    assert logged('let t = time.now(); log("{t} {t + 1h - t} {t - 1s < t}");') == ["2025-12-25 14:03:07 UTC 1h true"]


@pytest.mark.parametrize("expression", ["1 / 0", "1 % 0"])
def test_int_division_by_zero_fails_the_run(expression: str) -> None:
    error: Final = failure(f'function main() {{ let zero = 0; log("{{{expression.replace("0", "zero")}}}"); }}')
    assert error.message == "division by zero"


@pytest.mark.parametrize("expression", ["1.0 / zero", "1.0 % zero"])
def test_float_division_by_zero_fails_the_run(expression: str) -> None:
    assert failure(f'function main() {{ let zero = 0.0; log("{{{expression}}}"); }}').message == "division by zero"


def test_nan_and_infinity_fail_the_run() -> None:
    error: Final = failure(
        "function main() {\n    let mutable f = 10.0;\n    while true {\n        f = f * f;\n    }\n}\n"
    )
    assert error.message == "the result isn't a finite number (it's NaN or infinite)"
    assert error.span is not None and (error.span.start.line, error.span.start.column) == (4, 13)


def test_int_limit() -> None:
    source: Final = """\
export function power(times: Int) ~> Int {
    let mutable x = 1;
    for _ in 0..<times { x *= 2; }
    x
}
function main() {}
"""
    assert run(source, [4096], function="power") == 2**4096
    assert run(source.replace("x *= 2", "x = -(x * 2)"), [4096], function="power") == 2**4096
    error: Final = failure(source, [4097], function="power")
    assert error.message == "the result is too large: whole numbers can have at most 2^4096 in magnitude"


def test_int_to_float_beyond_the_float_range_fails() -> None:
    source: Final = """\
export function big(times: Int) ~> Float {
    let mutable x = 1;
    for _ in 0..<times { x *= 2; }
    as<Float>(x)
}
function main() {}
"""
    assert run(source, [10], function="big") == 1024.0
    assert failure(source, [2000], function="big").message.startswith("the result isn't a finite number")


@pytest.mark.parametrize(
    ("expression", "type_", "expected"),
    [
        ("as<Float>(3)", "Float", 3.0),
        ("as<Int>(-2.7)", "Int", -2),
        ("as<Int>(true)", "Int", 1),
        ("as<String>(1.0)", "String", "1.0"),
        ("as<String>(90s)", "String", "1m 30s"),
        ('parse<Int>(" 42 ") ?? 0', "Int", 42),
        ('parse<Int>("x") ?? 7', "Int", 7),
    ],
)
def test_casts_and_parsing(expression: str, type_: str, expected: object) -> None:
    assert value_of(expression, type_) == expected


# Control flow.


def test_loops_break_continue_and_return() -> None:
    source: Final = """\
export function first_square_above(limit: Int) ~> Int {
    let mutable i = 0;
    while true {
        i += 1;
        if i % 2 == 0 { continue; }
        if i * i > limit { return i; }
    }
    -1
}
function main() {}
"""
    assert run(source, [50], function="first_square_above") == 9


def test_for_over_lists_maps_and_ranges() -> None:
    body: Final = """\
    let mutable parts: List<String> = [];
    for x in [3, 1] { parts = parts + ["{x}"]; }
    for key, value in ["a": 1, "b": 2] { parts = parts + ["{key}={value}"]; }
    for i in 0..=2 { parts = parts + ["{i}"]; }
    for _ in 5..<1 { parts = parts + ["never"]; }
    for i in 0..<10 {
        if i == 2 { break; }
        for j in 0..<10 {
            if j > i { break; }
            parts = parts + ["{i}{j}"];
        }
    }
    log("{parts:?}");
"""
    assert logged(body) == ['["3", "1", "a=1", "b=2", "0", "1", "2", "00", "10", "11"]']


def test_each_loop_iteration_has_a_fresh_scope() -> None:
    body: Final = """\
    let mutable total = 0;
    for i in 1..=3 {
        let doubled = i * 2;
        total += doubled;
    }
    log("{total}");
"""
    assert logged(body) == ["12"]


def test_if_and_blocks_as_values() -> None:
    assert value_of('if 1 > 2 { "a" } else if 2 > 1 { "b" } else { "c" }', "String") == "b"
    assert value_of("{ let a = 2; let b = 3; a * b }") == 6


def test_diverging_arms_in_value_position() -> None:
    source: Final = """\
export function classify(n: Int) ~> String {
    let sign = if n > 0 { "positive" } else { return "not positive"; };
    let size = match n { 1..=9 => "small", _ => { return "big {sign}"; } };
    "{size} {sign}"
}
export function loop_value() ~> Int {
    let mutable i = 0;
    while true {
        i += 1;
        let _ = if i < 3 { i } else { break; };
    }
    i
}
function main() {}
"""
    assert run(source, [5], function="classify") == "small positive"
    assert run(source, [50], function="classify") == "big positive"
    assert run(source, [-1], function="classify") == "not positive"
    assert run(source, function="loop_value") == 3


def test_shadowing() -> None:
    body: Final = """\
    let n = 1;
    let n = n + 1;
    {
        let n = n * 10;
        log("{n}");
    }
    log("{n}");
"""
    assert logged(body) == ["20", "2"]


def test_trailing_optional_parameters_can_be_omitted() -> None:
    source: Final = """\
function greet(name: String, note: String?, loud: Bool?) ~> String {
    let line = "hi {name}{if let n = note { " ({n})" } else { "" }}";
    if loud ?? false { line.upper() } else { line }
}
function main() {
    log(greet("a"));
    log(greet("b", "x"));
    log(greet("c", none, true));
}
"""
    assert output(source) == ["hi a", "hi b (x)", "HI C"]


def test_parameters_are_values() -> None:
    source: Final = """\
function bump(mutable xs: List<Int>) ~> Int {
    xs[0] = 99;
    xs[0]
}
function main() {
    let xs = [1, 2];
    log("{bump(xs)} {xs:?}");
}
"""
    assert output(source) == ["99 [1, 2]"]


def test_index_assignment_builds_changed_values() -> None:
    body: Final = """\
    let a = [[1, 2], [3, 4]];
    let mutable b = a;
    b[1][0] = 30;
    b[0][1] += 5;
    let mutable m = ["x": 1];
    m["y"] = 2;
    m["x"] *= 10;
    log("{a:?} {b:?} {m:?}");
"""
    assert logged(body) == ['[[1, 2], [3, 4]] [[1, 7], [30, 4]] ["x": 10, "y": 2]']


def test_ufcs_and_recursion() -> None:
    source: Final = """\
function double(n: Int) ~> Int { n * 2 }
function fib(n: Int) ~> Int { if n < 2 { n } else { fib(n - 1) + fib(n - 2) } }
function main() { log("{3.double().double()} {fib(20)}"); }
"""
    assert output(source) == ["12 6765"]


# Records, enums and options (§4.3–§4.5).


_RECORDS: Final = """\
record Entry { user: String, amount: Int, tags: List<String> }
"""


def test_records() -> None:
    body: Final = """\
    let e = Entry { amount: 1, user: "cozy", tags: ["a"] };
    let bigger = Entry { amount: e.amount + 5, ..e };
    log("{e.user} {bigger.amount} {bigger.user} {e == bigger} {e == Entry { user: "cozy", amount: 1, tags: ["a"] }}");
    log("{bigger:?}");
"""
    assert logged(body, _RECORDS) == [
        "cozy 6 cozy false true",
        'Entry { user: "cozy", amount: 6, tags: ["a"] }',
    ]


_MOOD: Final = """\
enum Mood {
    Happy,
    Sad(reason: String),
    Excited(level: Int, reason: String),
}
"""


def test_enums() -> None:
    body: Final = """\
    let a = Mood::Sad("rain");
    log("{a == Mood::Sad("rain")} {a == Mood::Sad("snow")} {Mood::Happy == Mood::Happy}");
    log("{a:?} {Mood::Happy:?} {Mood::Excited(10, "x"):?}");
    log("{TtsResult::Played} {Decision::Refund("no"):?}");
"""
    assert logged(body, _MOOD) == [
        "true false true",
        'Mood::Sad("rain") Mood::Happy Mood::Excited(10, "x")',
        'Played Decision::Refund("no")',
    ]


def test_match_with_every_pattern_form() -> None:
    source: Final = (
        _MOOD
        + """\
function describe_mood(m: Mood) ~> String {
    match m {
        Mood::Happy => "yay",
        Mood::Sad("rain" | "snow") => "weather",
        Mood::Sad(reason) => "sad: {reason}",
        Mood::Excited(10, _) => "beside myself",
        Mood::Excited(7..=9, reason) => "very excited: {reason}",
        Mood::Excited(-3..<0, _) => "negative",
        Mood::Excited(_, reason) => "excited: {reason}",
    }
}
function describe_number(n: Int, flag: Bool, word: String) ~> String {
    let a = match n { 0 => "zero", 1 | 2 | 3 => "few", 4..<10 => "some", other => "many ({other})" };
    let b = match flag { true => "yes", false => "no" };
    let c = match word { "" => "empty", _ => word };
    "{a} {b} {c}"
}
function describe_option(x: Int?) ~> String {
    match x { Option::Some(0) => "zero", Option::Some(n) => "{n}", Option::None => "none" }
}
function main() {
    let moods = [Mood::Happy, Mood::Sad("rain"), Mood::Sad("x"), Mood::Excited(10, "x"), Mood::Excited(8, "x"),
        Mood::Excited(-1, "x"), Mood::Excited(2, "x")];
    for m in moods { log(describe_mood(m)); }
    log(describe_number(2, true, ""));
    log(describe_number(7, false, "t"));
    log(describe_number(70, false, "t"));
    let options: List<Int?> = [0, 5, none];
    for x in options { log(describe_option(x)); }
}
"""
    )
    assert output(source) == [
        "yay",
        "weather",
        "sad: x",
        "beside myself",
        "very excited: x",
        "negative",
        "excited: x",
        "few yes empty",
        "some no t",
        "many (70) no t",
        "zero",
        "5",
        "none",
    ]


def test_options() -> None:
    source: Final = """\
record Box { label: String?, inner: Box2? }
record Box2 { size: Int }
function find(names: List<String>, wanted: String) ~> String? {
    for name in names { if name == wanted { return name; } }
    none
}
function main() {
    let names = ["a", "b"];
    if let found = find(names, "b") { log("found {found}"); } else { log("no"); }
    if let found = find(names, "c") { log("found {found}"); } else { log("no"); }
    log(find(names, "z") ?? "default");
    let maybe: Int? = 3;
    log("{maybe == 3} {maybe != none} {maybe:?} {find(names, "q"):?}");
    let full = Box { label: "x", inner: Box2 { size: 4 } };
    let empty = Box { label: none, inner: none };
    log("{full.label:?} {full.inner?.size:?} {empty.inner?.size:?} {empty.label ?? "?"}");
    let boxes: List<Box?> = [full, none];
    for b in boxes { log("{b?.inner?.size:?} {b?.label:?}"); }
}
"""
    assert output(source) == [
        "found b",
        "no",
        "default",
        "true true Option::Some(3) Option::None",
        'Option::Some("x") Option::Some(4) Option::None ?',
        'Option::Some(4) Option::Some("x")',
        "Option::None Option::None",
    ]


def test_nested_options_are_boxed() -> None:
    source: Final = """\
function main() {
    let xs: List<Int?> = [none, 2];
    let first = xs.first();
    let empty: List<Int?> = [];
    log("{first:?} {empty.first():?} {[xs[1]].first():?}");
    match first {
        Option::Some(Option::None) => log("a none"),
        Option::Some(Option::Some(n)) => log("{n}"),
        Option::None => log("empty"),
    }
    if let inner = first { log("inner {inner:?}"); }
}
"""
    assert output(source) == [
        "Option::Some(Option::None) Option::None Option::Some(Option::Some(2))",
        "a none",
        "inner Option::None",
    ]
    assert value_of("let xs: List<Int?> = [none]; xs.first()", "Option<Option<Int>>") == Some(NONE)


def test_explicit_option_variants() -> None:
    assert value_of("let xs = [Option::Some(1), none]; xs[0]", "Int?") == 1
    assert value_of("let x: Int? = Option::None; x", "Int?") is NONE


# Interpolation and text forms (§2.7, §4.10).


def test_text_forms() -> None:
    body: Final = """\
    let name = "it's \\"fine\\"";
    log("{name} {name:?} {1.0} {0.1} {100000000000000000000.0} {-7} {true}");
    log("{0s} {500ms} {3723004ms} {["a": 1]:?} {[1, 2]:?} {0..<10:?} {1..=2:?}");
    let braces = "{{}}";
    log("braces {braces} {braces:?}");
"""
    assert logged(body) == [
        'it\'s "fine" "it\'s \\"fine\\"" 1.0 0.1 1e+20 -7 true',
        '0s 500ms 1h 2m 3s 4ms ["a": 1] [1, 2] 0..<10 1..=2',
        'braces {} "{{}}"',
    ]


# Lambdas (through stub built-ins).


def test_lambdas() -> None:
    source: Final = """\
function triple(n: Int) ~> Int {
    let mutable total = 0;
    for _ in 0..<3 { total += n; }
    total
}
function main() {
    let k = 10;
    let xs = [1, 2, 3];
    log("{xs.map(|x| x * k):?}");
    log("{xs.map(|x| triple(x)):?}");
    log("{xs.fold(0, |acc, x| acc + x)}");
    log("{xs.map(|x| { if x == 2 { return 0; } x }):?}");
    log("{xs.map(|x| xs.map(|y| x * y).sum()):?}");
    log("{"a b".split().map(|w| w.upper()):?}");
}
"""
    assert output(source) == ["[10, 20, 30]", "[3, 6, 9]", "6", "[1, 0, 3]", "[6, 12, 18]", '["A", "B"]']


# Stores (through a fake store access; PR 15 brings the real ones).


def test_store_reads_and_writes() -> None:
    source: Final = """\
store count: Int = 1 + 1;
store names: List<String> = [];
store points: per User Int = 5;
function main(target: User) {
    count += 3;
    names = names + ["x"];
    names[0] = "y";
    points[target] += 10;
    log("{count} {names:?} {points[target]}");
}
"""
    host: Final = FakeHost()
    script: Final = compiled_script(source, host)
    assert script.store_initial_values == {"count": 2, "names": (), "points": 5}
    stores: Final = FakeStores(dict(script.store_initial_values))
    import asyncio  # noqa: PLC0415

    asyncio.run(script.run(host.run(stores=stores), ["someone"]))
    assert host.output == ['5 ["y"] 15']
    assert stores.values["count"] == 5
    assert stores.per_user == {("points", "someone"): 15}


# Constants (§5.1): computed when saving.


def test_constants_are_computed_when_saving() -> None:
    source: Final = """\
const A: Int = 2;
const B: Float = as<Float>(A * 3) / 2.0;
const C: List<String> = "a b".split().map(|w| w.upper());
const D: Int = parse<Int>("4") ?? A;
const E: String = "{B} {C:?}";
function main() { log("{A} {B} {C:?} {D} {E}"); }
"""
    script: Final = compiled_script(source)
    assert script.constants == {"A": 2, "B": 3.0, "C": ("A", "B"), "D": 4, "E": '3.0 ["A", "B"]'}
    assert output(source) == ['2 3.0 ["A", "B"] 4 3.0 ["A", "B"]']


def test_a_failing_initializer_is_a_save_time_error() -> None:
    result: Final = compiled(
        "const ZERO: Int = 0;\nconst BAD: Int = 10 / ZERO;\nconst WORSE: Int = BAD + 1;\n"
        + 'store s: Int = [1][2];\nfunction main() { log("{WORSE}"); }\n'
    )
    assert result.script is None
    assert [(d.code, d.message, d.line, d.column) for d in result.diagnostics] == [
        (DiagnosticCode.INITIALIZER_FAILED, "the constant `BAD` can't be computed: division by zero", 2, 18),
        (
            DiagnosticCode.INITIALIZER_FAILED,
            "the initial value of `s` can't be computed: the index 2 is outside the list (length 1)",
            4,
            16,
        ),
    ]


# Runtime errors (§7.5): position and call chain.


def test_errors_name_the_position_and_the_call_chain() -> None:
    source: Final = """\
function pick(xs: List<Int>, i: Int) ~> Int {
    xs[i]
}
function middle(xs: List<Int>) ~> Int {
    pick(xs, 5) + 1
}
function main() {
    log("{middle([1, 2])}");
}
"""
    error: Final = failure(source)
    assert error.message == "the index 5 is outside the list (length 2)"
    assert str(error) == (
        "the index 5 is outside the list (length 2) (script `test`, line 2, column 5, in `pick`, "
        + "called from `middle` at line 5, column 5, called from `main` at line 8, column 11)"
    )


def test_errors_in_main_and_missing_map_keys() -> None:
    error: Final = failure('function main() {\n    let m = ["a": 1];\n    log("{m["b"]}");\n}\n')
    assert (
        str(error)
        == 'the map has no key "b" (`m.get(key)` gives `none` for a missing key) '
        + "(script `test`, line 3, column 11, in `main`)"
    )


def test_errors_of_built_ins_get_the_position_of_the_call() -> None:
    def boom(_run: Run, text: str) -> None:
        raise ScriptFailure(f"boom: {text}")

    error: Final = failure(
        'function helper() {\n    log("x");\n}\nfunction main() { helper(); }\n', extra={"log": boom}
    )
    assert str(error) == (
        "boom: x (script `test`, line 2, column 5, in `helper`, called from `main` at line 4, column 19)"
    )


def test_errors_inside_lambdas_belong_to_their_function() -> None:
    error: Final = failure('function main() {\n    let xs = [1, 0];\n    log("{xs.map(|x| 10 / x):?}");\n}\n')
    assert str(error) == "division by zero (script `test`, line 3, column 22, in `main`)"


def test_not_yet_supported_constructs_are_reported() -> None:
    result: Final = compiled("function main() { spawn helper(); }\nfunction helper() {}\n")
    assert [(d.code, d.message) for d in result.diagnostics] == [
        (DiagnosticCode.NOT_SUPPORTED_YET, "`spawn` isn't supported yet")
    ]


# The sync/async split (§7.2).


def test_only_code_that_may_suspend_is_async() -> None:
    source: Final = """\
function pure(n: Int) ~> Int { n + 1 }
function calls_pure(n: Int) ~> Int { pure(n) * 2 }
function loops(n: Int) ~> Int { let mutable t = 0; for i in 0..<n { t += i; } t }
function calls_loops() ~> Int { loops(3) }
function recursive(n: Int) ~> Int { if n == 0 { 0 } else { recursive(n - 1) } }
function waits() { time.wait(1s); }
function lambda_calls_loops() ~> List<Int> { [1].map(|x| loops(x)) }
function main() {
    log("{calls_pure(1)} {calls_loops()} {recursive(3)} {lambda_calls_loops():?}");
    waits();
}
"""
    host: Final = FakeHost()
    script: Final = compiled_script(source, host)
    suspends: Final = {name: cell.suspends for name, cell in script.functions.items()}
    assert suspends == {
        "pure": False,
        "calls_pure": False,
        "loops": True,
        "calls_loops": True,
        "recursive": True,
        "waits": True,
        "lambda_calls_loops": True,  # `map` pauses every so many elements (#518).
        "main": True,
    }
    import asyncio  # noqa: PLC0415

    asyncio.run(script.run(host.run()))
    assert host.output == ["4 3 0 [0]"]
    assert host.waited == [1000]


# Examples of the spec that run with the stub built-ins.


@pytest.mark.parametrize(
    ("example", "arguments", "expected"),
    [
        (spec_examples.RECORDS, [], ["cozy__wolf: 1 → 6"]),
        (spec_examples.ENUMS, [], ["sad: Rain"]),
        (spec_examples.OPTIONS, [("ann", "bob")], ["Winner: ann"]),
        (spec_examples.OPTIONS, [()], ["Nobody played."]),
        (spec_examples.SHADOWING, ["42"], ["10"]),
        (spec_examples.SHADOWING, ["x"], ["1"]),
    ],
)
def test_spec_examples(example: str, arguments: list[object], expected: list[str]) -> None:
    assert output(example, arguments) == expected


def test_a_constant_using_a_failing_one_reports_the_error_once() -> None:
    result: Final = compiled(
        'const WORSE: Int = BAD + 1;\nconst BAD: Int = 1 / 0;\nfunction main() { log("{WORSE}"); }\n'
    )
    assert [(d.message, d.line, d.column) for d in result.diagnostics] == [
        ("the constant `WORSE` can't be computed: division by zero", 2, 18)
    ]
