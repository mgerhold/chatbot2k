"""Tests of the expression checker (spec §2.7, §4.5–§4.8, §4.10, §4.13): every operator row, every inference rule and
every "is an error" sentence of the covered sections, with its message."""

from typing import Final
from typing import Optional

import pytest

from chatbot2k.scripting import ast
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.checker.declarations import AssetIds
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.declarations import LibraryInterface
from chatbot2k.scripting.checker.declarations import check_declarations
from chatbot2k.scripting.checker.expressions import ExpressionCheck
from chatbot2k.scripting.checker.expressions import check_expressions
from chatbot2k.scripting.checker.types import INT
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.checker.types import Field
from chatbot2k.scripting.checker.types import RecordType
from chatbot2k.scripting.checker.types import Variant
from chatbot2k.scripting.checker.types import describe
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.diagnostics import DiagnosticCode
from chatbot2k.scripting.parser import parse
from test.scripting import spec_examples
from test.scripting.checker_helpers import SCRIPT

C: Final = DiagnosticCode

# Declarations that the snippets below may use.
_PRELUDE: Final = """\
record Entry { user: String, amount: Int, time: Timestamp }
record Point { x: Int, y: Int }
enum Mood { Happy, Sad(reason: String), Excited(level: Int, reason: String) }
enum Color { Red, Green }
store points: per User Int = 0;
store count: Int = 0;
signal ping;
function greet(user: User, note: String?, loud: Bool?) {}
function twice(n: Int) ~> Int { n * 2 }
"""

# Parameters that the snippets below may use.
_PARAMETERS: Final = (
    "n: Int, m: Int, f: Float, g: Float, s: String, t: String, b: Bool, c: Bool, d: Duration, ts: Timestamp, "
    + "u: User, maybe: Int?, name: String?, xs: List<Int>, ys: List<Int?>, words: List<String>, "
    + "scores: Map<String, Int>, e: Entry, me: Entry?, mood: Mood, color: Color, r: Range, asset: Asset, "
    + "el: Element, mu: User?"
)


def _run(source: str, context: CheckContext = SCRIPT) -> tuple[ast.Script, ExpressionCheck, list[Diagnostic]]:
    parsed: Final = parse(source)
    if parsed.diagnostics:
        raise AssertionError(parsed.diagnostics)
    declarations: Final = check_declarations(parsed.script, context)
    expressions: Final = check_expressions(parsed.script, declarations, context)
    found: Final = sorted([*declarations.diagnostics, *expressions.diagnostics], key=lambda d: (d.line, d.column))
    return parsed.script, expressions, found


def _snippet(body: str) -> str:
    return f"{_PRELUDE}\nfunction main({_PARAMETERS}) {{\n{body}\n}}\n"


def errors(body: str, context: CheckContext = SCRIPT) -> list[tuple[DiagnosticCode, str]]:
    """The diagnostics of `body` inside `main` (with the prelude and parameters), as (code, message)."""
    return [(d.code, d.message) for d in _run(_snippet(body), context)[2]]


def error(body: str, context: CheckContext = SCRIPT) -> tuple[DiagnosticCode, str]:
    found: Final = errors(body, context)
    if len(found) != 1:
        raise AssertionError(found)
    return found[0]


def ok(body: str, context: CheckContext = SCRIPT) -> None:
    assert errors(body, context) == []


def type_of(expression: str, annotation: Optional[str] = None) -> str:
    """The type of `expression` as the initializer of a `let` (with `annotation`, the wrapped value's own type)."""
    written: Final = "" if annotation is None else f": {annotation}"
    script, result, found = _run(_snippet(f"let _{written} = {expression};"))
    if found:
        raise AssertionError(found)
    main = script.items[-1]
    assert isinstance(main, ast.FunctionDeclaration)
    let = main.body.statements[0]
    assert isinstance(let, ast.LetStatement)
    return describe(result.types[let.value])


def let_error(expression: str, annotation: Optional[str] = None) -> tuple[DiagnosticCode, str]:
    written: Final = "" if annotation is None else f": {annotation}"
    return error(f"let _{written} = {expression};")


# §4.7 rule 2: synthesis from literals.


@pytest.mark.parametrize(
    ("expression", "expected"),
    [("1", "Int"), ("1.0", "Float"), ('"a"', "String"), ("'raw'", "String"), ("5s", "Duration"), ("true", "Bool")],
)
def test_literals_have_fixed_types(expression: str, expected: str) -> None:
    assert type_of(expression) == expected


def test_no_literal_polymorphism() -> None:
    # §2.6: `let f: Float = 1;` is an error (write `1.0`).
    assert let_error("1", "Float") == (C.TYPE_MISMATCH, "expected `Float`, found `Int`: write `1.0`")


# §4.8: one test per operator row.


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("n + m", "Int"),
        ("n - m", "Int"),
        ("n * m", "Int"),
        ("f + g", "Float"),
        ("f - g", "Float"),
        ("f * g", "Float"),
        ("n / m", "Int"),
        ("f / g", "Float"),
        ("n % m", "Int"),
        ("f % g", "Float"),
        ("s + t", "String"),
        ("xs + xs", "List<Int>"),
        ("xs + [1]", "List<Int>"),
        ("ys + [none]", "List<Int?>"),
        ("d + d", "Duration"),
        ("d - 5s", "Duration"),
        ("d * 2", "Duration"),
        ("2 * d", "Duration"),
        ("ts + d", "Timestamp"),
        ("ts - d", "Timestamp"),
        ("ts - ts", "Duration"),
        ("-n", "Int"),
        ("-f", "Float"),
        ("-d", "Duration"),
        ("n == m", "Bool"),
        ("s != t", "Bool"),
        ("n < m", "Bool"),
        ("f <= g", "Bool"),
        ("s > t", "Bool"),
        ("d >= 1s", "Bool"),
        ("ts < ts", "Bool"),
        ("b and c", "Bool"),
        ("b or c", "Bool"),
        ("not b", "Bool"),
        ("maybe ?? 0", "Int"),
        ("maybe ?? maybe", "Int?"),
        ("0..<n", "Range"),
        ("1..=n", "Range"),
    ],
)
def test_operator_rows(expression: str, expected: str) -> None:
    assert type_of(expression) == expected


def test_mixing_int_and_float_is_an_error() -> None:
    assert let_error("n * 1.5") == (
        C.INVALID_OPERANDS,
        "`*` can't mix `Int` and `Float`: convert one side with `as<Float>(…)` or `as<Int>(…)`",
    )
    assert type_of("as<Float>(n) * 1.5") == "Float"


@pytest.mark.parametrize(
    ("expression", "message"),
    [
        ("s - t", "`-` can't be applied to `String` and `String`"),
        ("d + ts", "`+` can't be applied to `Duration` and `Timestamp`"),
        ("d * d", "`*` can't be applied to `Duration` and `Duration`"),
        ("d / 2", "`/` can't be applied to `Duration` and `Int`"),
        ("xs + words", "`+` can't be applied to `List<Int>` and `List<String>`"),
        ("s + n", "`+` can't be applied to `String` and `Int`"),
        ("maybe + 1", "`+` can't be applied to `Int?` and `Int`"),
    ],
)
def test_arithmetic_on_other_types_is_an_error(expression: str, message: str) -> None:
    assert let_error(expression) == (C.INVALID_OPERANDS, message)


def test_unary_operators_on_other_types_are_errors() -> None:
    assert let_error("-s") == (
        C.INVALID_OPERANDS,
        "`-` can't be applied to `String`: it works on `Int`, `Float` and `Duration`",
    )
    assert let_error("not n") == (
        C.INVALID_OPERANDS,
        "`not` needs a `Bool`, found `Int` (`not` binds tightly: `not a == b` is `(not a) == b`; "
        + "write `not (…)` to negate more)",
    )


def test_not_binds_tightly() -> None:
    # §3.8: `not n > 5` with `n: Int` is `(not n) > 5`, an error; `not a == b` with Bools type-checks.
    assert [code for code, _ in errors("let _ = not n > 5;")] == [C.INVALID_OPERANDS, C.INVALID_OPERANDS]
    ok("let _ = not b == c;")


def test_logical_operators_need_bools() -> None:
    assert let_error("n and b") == (C.INVALID_OPERANDS, "`and` needs `Bool` operands, found `Int`")
    assert let_error("b or s") == (C.INVALID_OPERANDS, "`or` needs `Bool` operands, found `String`")


def test_ranges_need_int_bounds() -> None:
    # §4.6: `Float` ranges exist only as bounds of `Float(…)` argument types.
    assert let_error("0..<f") == (C.INVALID_OPERANDS, "range bounds must be `Int`, found `Float`")


def test_compound_assignment_has_the_same_typing() -> None:
    ok("let mutable x = 1; x += 2; let mutable w = 1s; w -= 500ms; w *= 2;")
    assert error("let mutable x = 1; x += 1.5;") == (
        C.INVALID_OPERANDS,
        "`+` can't mix `Int` and `Float`: convert one side with `as<Float>(…)` or `as<Int>(…)`",
    )
    assert error("let mutable w = ts; w -= ts;") == (
        C.TYPE_MISMATCH,
        "`-=` would change the type of the place from `Timestamp` to `Duration`",
    )


# §4.8.1 Equality.


@pytest.mark.parametrize(
    "expression",
    [
        "xs == [1, 2]",
        "scores == [:]",
        "e == e",
        "mood == Mood::Happy",
        "Mood::Sad(s) != mood",
        "u == u",
        "maybe == 3",
        "3 == maybe",
        "maybe == none",
        "none != maybe",
        'asset == "chime"',
        'name == "x"',
        "el == el",
        "ys == [none]",
        "f == g",
    ],
)
def test_equality_works_on_every_type(expression: str) -> None:
    assert type_of(expression) == "Bool"


def test_equality_of_different_types_is_an_error() -> None:
    assert let_error("n == s") == (
        C.INVALID_OPERANDS,
        "can't compare `Int` with `String`: both sides of `==` must have the same type",
    )
    assert let_error("n != f") == (
        C.INVALID_OPERANDS,
        "can't compare `Int` with `Float`: both sides of `!=` must have the same type",
    )
    assert let_error("asset == s") == (
        C.INVALID_OPERANDS,
        "can't compare `Asset` with `String`: both sides of `==` must have the same type",
    )
    assert let_error("n == none") == (C.INVALID_OPERANDS, "can't compare `Int` with `none`: `Int` isn't optional")


# §4.8.2 Ordering.


@pytest.mark.parametrize(
    ("expression", "message"),
    [
        ("b < c", "`<` needs an ordered type (`Int`, `Float`, `String`, `Duration` or `Timestamp`), not `Bool`"),
        (
            "xs <= xs",
            "`<=` needs an ordered type (`Int`, `Float`, `String`, `Duration` or `Timestamp`), not `List<Int>`",
        ),
        ("e > e", "`>` needs an ordered type (`Int`, `Float`, `String`, `Duration` or `Timestamp`), not `Entry`"),
        (
            "color >= color",
            "`>=` needs an ordered type (`Int`, `Float`, `String`, `Duration` or `Timestamp`), not `Color`",
        ),
        ("maybe < 3", "can't compare `Int?` with `Int`: options aren't ordered; unwrap with `??` or `if let` first"),
        ("n < f", "can't compare `Int` with `Float`: convert one side with `as<Float>(…)` or `as<Int>(…)`"),
        (
            "scores < scores",
            "`<` needs an ordered type (`Int`, `Float`, `String`, `Duration` or `Timestamp`), not `Map<String, Int>`",
        ),
    ],
)
def test_only_ordered_types_are_ordered(expression: str, message: str) -> None:
    assert let_error(expression) == (C.INVALID_OPERANDS, message)


# §4.5 Option: `none`, wrapping, explicit variants.


def test_none_needs_an_expected_type() -> None:
    assert let_error("none") == (
        C.NEEDS_EXPECTED_TYPE,
        "`none` needs an expected type: annotate it, e.g. `let x: Int? = none;`",
    )
    assert type_of("none", "Int?") == "Int?"


def test_none_where_no_option_is_expected() -> None:
    assert let_error("none", "Int") == (C.TYPE_MISMATCH, "expected `Int`, found `none`")


@pytest.mark.parametrize(
    ("body", "where"),
    [
        ("let x: Int? = 1;", "annotation"),
        ('greet(u, "hi");', "parameter type"),
        ("greet(u, s, true);", "parameter types"),
        ("let p = Point { x: 1, y: 2 }; let _: Point? = p;", "annotation with a record"),
        ("let _: List<Int?> = [1, none];", "element type of an annotated list"),
        ('let _: Map<String, Int?> = ["a": 1, "b": none];', "value type of an annotated map"),
        ("let mutable o: Int? = none; o = 3;", "assignment target"),
        ("let _: Int? = if b { 1 } else { none };", "if arms with an expected type"),
        ('let _: String? = match mood { Mood::Happy => "yay", _ => none };', "match arms with an expected type"),
    ],
)
def test_implicit_wrapping(body: str, where: str) -> None:
    ok(body)


def test_wrapping_is_recorded() -> None:
    _, result, found = _run(_snippet("let _: Int? = 1;"))
    assert found == []
    assert [type(expression).__name__ for expression in result.wrapped] == ["IntLiteral"]


def test_wrapping_is_the_only_conversion() -> None:
    # A `List<Int>` value isn't a `List<Int?>`: only literals take their element type from the expected type.
    assert let_error("xs", "List<Int?>") == (C.TYPE_MISMATCH, "expected `List<Int?>`, found `List<Int>`")
    assert let_error("maybe", "Int") == (C.TYPE_MISMATCH, "expected `Int`, found `Int?`")
    assert let_error("1", "Option<Option<Int>>") == (C.TYPE_MISMATCH, "expected `Option<Int?>`, found `Int`")


def test_the_option_example_wraps_through_the_return_type() -> None:
    _, _, found = _run(spec_examples.OPTIONS)
    assert found == []


def test_explicit_some_without_an_expected_type() -> None:
    assert type_of("Option::Some(1)") == "Int?"


def test_needless_some_is_an_error() -> None:
    assert let_error("Option::Some(1)", "Int?") == (C.NEEDLESS_SOME, "needless `Option::Some`: write `1`")
    assert error("greet(u, Option::Some(s));") == (C.NEEDLESS_SOME, "needless `Option::Some`: write `s`")
    assert let_error("maybe == Option::Some(3)") == (C.NEEDLESS_SOME, "needless `Option::Some`: write `3`")


def test_some_that_doesnt_just_wrap_isnt_needless() -> None:
    # `x: Int` against `Int??` isn't wrapped twice, so `Option::Some(x)` is needed; `Option::Some(none)` isn't `none`.
    ok("let _: Option<Option<Int>> = Option::Some(n);")
    ok("let _: Option<Option<Int>> = Option::Some(none);")
    ok("let _ = maybe ?? Option::Some(1);")


def test_some_checks_its_value_against_the_expected_type() -> None:
    assert let_error("Option::Some(s)", "Int?") == (C.TYPE_MISMATCH, "expected `Int`, found `String`")


def test_option_none_is_like_none() -> None:
    assert let_error("Option::None") == (
        C.NEEDS_EXPECTED_TYPE,
        "`Option::None` needs an expected type: annotate it, e.g. `let x: Int? = none;`",
    )
    assert type_of("Option::None", "String?") == "String?"


def test_option_variants_have_their_shapes() -> None:
    assert let_error("Option::Some", "Int?") == (C.VARIANT_DATA, "`Option::Some` has data: write `Option::Some(x)`")
    assert let_error("Option::None(1)", "Int?") == (C.VARIANT_DATA, "`Option::None` has no data: write `none`")
    assert let_error("Option::Maybe", "Int?") == (C.UNKNOWN_VARIANT, "`Option` has the variants `Some` and `None`")


def test_coalesce() -> None:
    assert type_of('name ?? "nobody"') == "String"
    assert type_of("maybe ?? none") == "Int?"
    assert type_of("maybe ?? maybe ?? 0") == "Int"  # Right-associative: `maybe ?? (maybe ?? 0)`.
    assert let_error("n ?? 0") == (C.NOT_OPTIONAL, "`??` needs an optional value on its left, but `n` is `Int`")
    assert let_error('maybe ?? "0"') == (
        C.TYPE_MISMATCH,
        "the default after `??` must be `Int` (or `Int?`), found `String`",
    )


def test_optional_chaining() -> None:
    assert type_of("me?.amount") == "Int?"
    assert type_of("me?.user.length()") == "Int?"  # The chain short-circuits: `.length()` only runs with a value.
    assert type_of("mu?.name") == "String?"
    assert type_of("xs.first()?.abs()") == "Int?"
    assert type_of("ys.first()?.unwrap_or(0)") == "Int?"  # `first()` of a `List<Int?>` is `Int??`.


def test_optional_chaining_doesnt_wrap_an_optional_result_again() -> None:
    # `User?` → `?.nickname: String?` gives `String?`, not `String??` (§4.5).
    _, _, found = _run(
        "record Profile { nickname: String? }\nfunction main(p: Profile?) { let _: String? = p?.nickname; }"
    )
    assert found == []


def test_optional_chaining_on_a_non_optional_value_is_an_error() -> None:
    assert let_error("e?.amount") == (C.NOT_OPTIONAL, "`?.` needs an optional value, but `e` is `Entry`: write `.`")


def test_field_access_on_an_optional_needs_optional_chaining() -> None:
    assert let_error("me.amount") == (
        C.OPTIONAL_ACCESS,
        "`me` is `Entry?` and may be `none`: use `?.amount`, `if let` or `??`",
    )
    assert type_of("maybe.is_some()") == "Bool"  # Methods of `Option` itself.


def test_if_let() -> None:
    ok('if let v = maybe { let _: Int = v; } else { chat.send("none"); }')
    ok("if let Mood::Sad(reason) = mood { log(reason); }")
    assert error('if let v = n { log("x"); }') == (
        C.NOT_OPTIONAL,
        "`if let v = …` needs an optional value, but `n` is `Int`: use `let`",
    )


def test_no_narrowing() -> None:
    # §4.5: after `if x != none { … }`, `x` is still `T?`.
    assert error("if maybe != none { let _: Int = maybe; }") == (C.TYPE_MISMATCH, "expected `Int`, found `Int?`")


# §4.7 rules 1 and 3: annotations win; expected types flow inward.


def test_annotations_win() -> None:
    assert let_error('"a"', "Int") == (C.TYPE_MISMATCH, "expected `Int`, found `String`")


@pytest.mark.parametrize(
    "body",
    [
        "let _: List<Int> = [];",  # let with annotation
        "let mutable l = xs; l = [];",  # assignment target
        "greet(u, none);",  # call argument
        "let _ = Entry { user: s, amount: 1, time: ts };",  # record fields
        'let _: Map<String, List<Int>> = ["a": []];',  # map values when the map's type is expected
        "let _: List<Int> = xs.map(|x| x + 1);",  # lambda bodies when the method says what they return
        "let _ = xs.filter(|x| x > 0);",
    ],
)
def test_expected_types_flow_inward(body: str) -> None:
    ok(body)


def test_return_values_and_the_last_expression_get_the_return_type() -> None:
    _, _, found = _run("function f(b: Bool) ~> Int? {\n    if b { return none; }\n    none\n}")
    assert found == []
    _, _, found = _run('function f() ~> Int {\n    "x"\n}')
    assert [(d.code, d.message) for d in found] == [(C.TYPE_MISMATCH, "expected `Int`, found `String`")]


def test_constant_and_store_initializers_get_their_declared_types() -> None:
    _, _, found = _run("const NAMES: List<String> = [];\nstore last: Timestamp? = none;\nstore bad: Int = 1.0;")
    assert [(d.code, d.message) for d in found] == [
        (C.TYPE_MISMATCH, "expected `Int`, found `Float`: convert with `as<Int>(…)`")
    ]


# §4.7 rule 4: things that need an expected type.


@pytest.mark.parametrize(
    ("expression", "message"),
    [
        ("[]", "`[]` needs an expected type: annotate it, e.g. `let xs: List<Int> = [];`"),
        ("[:]", "`[:]` needs an expected type: annotate it, e.g. `let m: Map<String, Int> = [:];`"),
        ("none", "`none` needs an expected type: annotate it, e.g. `let x: Int? = none;`"),
    ],
)
def test_things_that_need_an_expected_type(expression: str, message: str) -> None:
    assert let_error(expression) == (C.NEEDS_EXPECTED_TYPE, message)


def test_an_empty_collection_against_another_type() -> None:
    assert let_error("[]", "Int") == (C.TYPE_MISMATCH, "expected `Int`, found an empty list")


def test_lambdas_need_a_built_in_that_takes_them() -> None:
    message = "lambdas can only be arguments of built-in functions and methods that take them"
    assert let_error("|x| x") == (C.MISPLACED_LAMBDA, message)
    assert error("let _ = twice(|x| x);") == (
        C.MISPLACED_LAMBDA,
        "lambdas can only be passed to built-ins; `twice` is a function of the script",
    )
    assert error("let _ = xs.get(|x| x);") == (C.MISPLACED_LAMBDA, "`get` doesn't take a lambda here")


# §4.7 rule 5: lists and maps without an expected type.


def test_list_takes_the_type_of_its_first_element() -> None:
    assert type_of("[1, 2, 3]") == "List<Int>"
    assert type_of("[[1], []]") == "List<List<Int>>"  # The first element is the expected type for the rest.
    assert type_of('["a": 1, "b": 2]') == "Map<String, Int>"
    assert type_of('["a": [1], "b": []]') == "Map<String, List<Int>>"


def test_first_some_sets_an_optional_element_type() -> None:
    assert type_of("[Option::Some(1), none]") == "List<Int?>"


def test_mixed_list_without_annotation_is_an_error() -> None:
    assert let_error("[1, none]") == (
        C.TYPE_MISMATCH,
        "expected `Int`, found `none` (the first element sets the type `Int`: annotate the collection with "
        + "`Int?` to mix values and `none`)",
    )
    assert type_of("[1, none]", "List<Int?>") == "List<Int?>"
    assert let_error('[1, "a"]') == (
        C.TYPE_MISMATCH,
        "expected `Int`, found `String` (the first element sets the type `Int`)",
    )


def test_map_keys_must_be_valid() -> None:
    assert let_error("[1.5: 1]") == (
        C.INVALID_MAP_KEY,
        "`Float` can't be a map key: keys are `String`, `Int` or an enum without data",
    )
    assert type_of("[Color::Red: 1]") == "Map<Color, Int>"


# §4.7 rule 6: `if`/`match` arms.


def test_arms_must_have_the_same_type() -> None:
    assert type_of('if b { "a" } else { "b" }') == "String"
    assert let_error('if b { 1 } else { "b" }') == (
        C.ARM_TYPES,
        "the branches of this `if` have different types, `Int` and `String`; they must have the same type",
    )
    assert let_error("match mood { Mood::Happy => 1, _ => 1.0 }") == (
        C.ARM_TYPES,
        "the arms of this `match` have different types, `Int` and `Float`; they must have the same type",
    )


def test_arms_dont_give_each_other_an_expected_type() -> None:
    # `let b = if c { 1 } else { none };` is an error, with an annotation it's fine.
    assert let_error("if c { 1 } else { none }") == (
        C.NEEDS_EXPECTED_TYPE,
        "`none` needs an expected type: annotate it, e.g. `let x: Int? = none;`",
    )
    assert let_error("if c { 1 } else { maybe }") == (
        C.ARM_TYPES,
        "the branches of this `if` have different types, `Int` and `Int?`; they must have the same type: "
        + "annotate the expected type (e.g. `let x: Int? = …`) to wrap the others",
    )
    ok("let b: Int? = if c { 1 } else { none };")
    ok("let b: Int? = if c { 1 } else if b { maybe } else { none };")


def test_arms_that_end_the_flow_take_no_part() -> None:
    ok('let v = match maybe { Option::Some(v) => v, Option::None => { chat.send("no"); return; } };\nlet _: Int = v;')


def test_if_without_else_has_no_value() -> None:
    assert let_error("if b { 1 }") == (C.NO_VALUE, "an `if` without `else` has no value: add an `else` branch")


def test_calls_returning_nothing_have_no_value() -> None:
    assert let_error('log("x")') == (C.NO_VALUE, "`log(…)` returns nothing, so it has no value")
    assert let_error('{ log("x"); }', "Int") == (C.NO_VALUE, "this block has no value (expected `Int`)")


def test_if_condition_must_be_bool() -> None:
    assert error('if n { log("x"); }') == (C.TYPE_MISMATCH, "a condition must be a `Bool`, found `Int`")
    assert error("while s { }") == (C.TYPE_MISMATCH, "a condition must be a `Bool`, found `String`")


# §4.7 rules 7 and 8: generic built-ins and lambdas.


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ('scores.get("a")', "Int?"),
        ("xs.fold(0, |acc, x| acc + x)", "Int"),
        ('xs.fold("", |acc, x| acc + "{x}")', "String"),
        ("xs.map(|x| x * 2).sum()", "Int"),
        ('xs.map(|x| "{x}")', "List<String>"),
        ("random.choice(words)", "String?"),
        ("words.sort_by_key(|w| w.length())", "List<String>"),
        ("maybe.map(|v| v > 1)", "Bool?"),
        ("maybe.unwrap_or(0)", "Int"),
        ("scores.map_values(|v| v * 2)", "Map<String, Int>"),
        ('scores.filter(|k, v| v > 1 and k != "x")', "Map<String, Int>"),
        ('words.join(", ")', "String"),
        ("words.join()", "String"),
        ("s.split()", "List<String>"),
        ("xs.sort()", "List<Int>"),
        ("store.add(points[u], 1)", "Int"),
        ("store.add(count, 5)", "Int"),
        ("store.top(points, 3)", "List<StoreEntry<Int>>"),
        ("store.update(count, |c| c + 1)", "Int"),
        ("xs.find(|x| x > 2)", "Int?"),
        ("r.to_list()", "List<Int>"),
    ],
)
def test_generic_built_ins_are_instantiated(expression: str, expected: str) -> None:
    assert type_of(expression) == expected


def test_lambda_parameters_come_from_the_method() -> None:
    assert error("let _ = xs.map(|x| x.length());") == (C.UNKNOWN_METHOD, "`Int` has no method `length`")
    assert error("let _ = words.map(|w| w.lenght());") == (
        C.UNKNOWN_METHOD,
        "`String` has no method `lenght`: did you mean `length`?",
    )


def test_lambda_with_the_wrong_number_of_parameters() -> None:
    assert error("let _ = xs.fold(0, |x| x);") == (
        C.LAMBDA_PARAMETERS,
        "the lambda of `fold` takes 2 parameters (`|a, b| …`), not 1",
    )


def test_lambda_body_is_checked_against_the_result() -> None:
    assert error("let _ = xs.filter(|x| x + 1);") == (C.TYPE_MISMATCH, "expected `Bool`, found `Int`")
    assert error("let _ = xs.fold(0, |acc, x| acc > x);") == (C.TYPE_MISMATCH, "expected `Int`, found `Bool`")


def test_restricted_receivers_and_bounds() -> None:
    assert error('let _ = xs.join(", ");') == (C.TYPE_BOUND, "`join` needs a `List<String>`, but `xs` is `List<Int>`")
    assert error("let _ = words.sum();") == (
        C.TYPE_BOUND,
        "`sum` needs a `List<T: Int | Float>`, but `words` is `List<String>`",
    )
    assert error("let _ = [b].sort();") == (
        C.TYPE_BOUND,
        "`sort` needs a `List<T: Int | Float | String | Duration | Timestamp>`, but `[b]` is `List<Bool>`",
    )
    assert error("let _ = xs.sort_by_key(|x| x > 1);") == (
        C.TYPE_BOUND,
        "`sort_by_key` needs `Int`, `Float`, `String`, `Duration` or `Timestamp` for `K`, not `Bool`",
    )
    assert error("let _ = store.add(count, 1.5);") == (
        C.TYPE_MISMATCH,
        "expected `Int`, found `Float`: convert with `as<Int>(…)`",
    )


def test_argument_counts() -> None:
    assert error("let _ = xs.get();") == (
        C.WRONG_ARGUMENT_COUNT,
        "`get` needs 1 argument, but 0 were given: `index` is missing",
    )
    assert error("let _ = s.upper(1);") == (C.WRONG_ARGUMENT_COUNT, "`upper` takes 0 arguments, but 1 were given")
    assert error("let _ = twice(1, 2);") == (C.WRONG_ARGUMENT_COUNT, "`twice` takes 1 argument, but 2 were given")


def test_trailing_optional_parameters_may_be_left_out() -> None:
    ok('greet(u); greet(u, "hi"); greet(u, "hi", true); greet(u, none, true);')
    assert error("greet();") == (
        C.WRONG_ARGUMENT_COUNT,
        "`greet` needs 1 argument, but 0 were given: `user` is missing",
    )


def test_argument_types_are_checked() -> None:
    assert error("let _ = twice(s);") == (C.TYPE_MISMATCH, "expected `Int`, found `String`")
    assert error("chat.send(n);") == (C.TYPE_MISMATCH, "expected `String`, found `Int`")


def test_unknown_methods_and_namespace_functions() -> None:
    assert error("let _ = xs.lenght();") == (
        C.UNKNOWN_METHOD,
        "`List<Int>` has no method `lenght`: did you mean `length`?",
    )
    assert error('chat.sned("x");') == (
        C.UNKNOWN_NAME,
        "the namespace `chat` has no function `sned`: did you mean `send`?",
    )


def test_ufcs_on_own_functions() -> None:
    assert type_of("3.twice()") == "Int"


def test_only_functions_can_be_called() -> None:
    assert error("let _ = n(1);") == (C.NOT_CALLABLE, "`n` is a parameter of type `Int`, not a function")
    assert error("let twice = 1; let _ = twice(2);") == (
        C.NOT_CALLABLE,
        "`twice` is a variable of type `Int`, not a function",
    )


def test_functions_and_namespaces_are_not_values() -> None:
    assert let_error("twice") == (C.NOT_A_VALUE, "`twice` is a function, not a value: call it, e.g. `twice(…)`")
    assert let_error("chat") == (C.NOT_A_VALUE, "`chat` is a built-in namespace, not a value: use one of its functions")
    assert let_error("chat.send") == (C.NOT_A_VALUE, "`chat.send` is a built-in function, not a value: call it")
    assert let_error("xs.length") == (
        C.NOT_A_VALUE,
        "`length` is a method of `List<Int>`, not a field: call it, e.g. `.length()`",
    )


# Records (§4.3).


def test_record_literal() -> None:
    assert type_of("Entry { user: s, amount: 1, time: ts }") == "Entry"
    assert type_of("Entry { amount: 2, ..e }") == "Entry"


def test_field_shorthand() -> None:
    ok("let x = 1; let y = 2; let _ = Point { x, y };")
    assert error("let user = 1; let _ = Entry { user, amount: 1, time: ts };") == (
        C.TYPE_MISMATCH,
        "expected `String`, found `Int`",
    )


def test_record_literal_errors() -> None:
    assert let_error("Entry { user: s, amount: 1 }") == (
        C.MISSING_FIELD,
        "`Entry` needs every field: `time` is missing",
    )
    assert let_error("Point { x: 1 }") == (C.MISSING_FIELD, "`Point` needs every field: `y` is missing")
    assert let_error("Point { x: 1, y: 2, z: 3 }") == (C.UNKNOWN_FIELD, "`Point` has no field `z`")
    assert let_error("Point { x: 1, y: 2, x: 3 }") == (C.DUPLICATE_FIELD, "the field `x` is given twice")
    assert let_error("Point { x: 1, y: 1.5 }") == (
        C.TYPE_MISMATCH,
        "expected `Int`, found `Float`: convert with `as<Int>(…)`",
    )
    assert let_error("Point { x: 1, ..e }") == (
        C.TYPE_MISMATCH,
        "expected `Point`, found `Entry` (`..` copies the other fields from a `Point`)",
    )
    assert let_error("Entry { amont: 1, ..e }") == (
        C.UNKNOWN_FIELD,
        "`Entry` has no field `amont`: did you mean `amount`?",
    )


def test_records_are_nominal() -> None:
    _, _, found = _run("record A { x: Int }\nrecord B { x: Int }\nfunction f(a: A) { let _: B = a; }")
    assert [(d.code, d.message) for d in found] == [(C.TYPE_MISMATCH, "expected `B`, found `A`")]


def test_built_in_records_cant_be_constructed() -> None:
    assert let_error('User { key: "k", platform: Platform::Twitch, id: "1", login: "a", name: "a" }') == (
        C.NOT_CONSTRUCTIBLE,
        "`User` is a built-in record: scripts can read it but not build it",
    )


def test_record_type_names_are_resolved() -> None:
    assert let_error("Entyr { user: s }") == (C.UNKNOWN_TYPE, "unknown type `Entyr`: did you mean `Entry`?")
    assert let_error("Mood { x: 1 }") == (
        C.UNKNOWN_TYPE,
        "`Mood` isn't a record: write one of its variants, e.g. `Mood::…`",
    )


def test_fields() -> None:
    assert type_of("e.amount") == "Int"
    assert type_of("u.platform") == "Platform"
    assert let_error("e.amout") == (C.UNKNOWN_FIELD, "`Entry` has no field `amout`: did you mean `amount`?")
    assert let_error("n.x") == (C.UNKNOWN_FIELD, "`Int` has no fields")


# Enums (§4.4).


def test_variants() -> None:
    assert type_of("Mood::Happy") == "Mood"
    assert type_of('Mood::Sad("Rain")') == "Mood"
    assert type_of("Animation::SlideIn(Side::Left)") == "Animation"
    assert type_of("Decision::Fulfill") == "Decision"


def test_variant_errors() -> None:
    # `Mood::Sad` alone (without arguments) is an error.
    assert let_error("Mood::Sad") == (
        C.VARIANT_DATA,
        "`Mood::Sad` has data: call it like a function, e.g. `Mood::Sad(reason)`",
    )
    assert let_error("Mood::Happy(1)") == (C.VARIANT_DATA, "`Mood::Happy` has no data: write it without `(…)`")
    assert let_error("Mood::Excited(1)") == (
        C.WRONG_ARGUMENT_COUNT,
        "`Mood::Excited` needs 2 arguments, but 1 were given",
    )
    assert let_error("Mood::Sad(1)") == (C.TYPE_MISMATCH, "expected `String`, found `Int`")
    assert let_error("Mood::Hapy") == (C.UNKNOWN_VARIANT, "`Mood` has no variant `Hapy`: did you mean `Happy`?")
    assert let_error("Mod::Happy") == (C.UNKNOWN_TYPE, "unknown type `Mod`: did you mean `Mood`?")
    assert let_error("Entry::Happy") == (C.UNKNOWN_TYPE, "`Entry` isn't an enum: build it with `Entry { … }`")


def test_trigger_values_cant_be_built() -> None:
    assert let_error("Trigger::Command") == (
        C.NOT_CONSTRUCTIBLE,
        "`Trigger` values come from the script's triggers and can't be built in code",
    )


# Patterns: variant names, binding types, literal patterns.


def test_pattern_bindings_get_their_types() -> None:
    ok(
        "match mood {\n"
        + '    Mood::Happy => log("yay"),\n'
        + "    Mood::Sad(reason) => log(reason),\n"
        + "    Mood::Excited(7..=9, reason) => log(reason),\n"
        + "    Mood::Excited(level, _) => { let _: Int = level; }\n"
        + "}"
    )
    ok("match maybe { Option::Some(v) => { let _: Int = v; } Option::None => {} }")
    ok('match s { "a" | "b" => {} _ => {} }')
    ok("match b { true => {} false => {} }")


def test_pattern_errors() -> None:
    assert error("match mood { Color::Red => {} _ => {} }") == (
        C.PATTERN_TYPE,
        "this pattern matches `Color`, but the value is `Mood`",
    )
    assert error('match n { "a" => {} _ => {} }') == (
        C.PATTERN_TYPE,
        "a `String` pattern can't match a value of type `Int`",
    )
    assert error("match s { 1..=5 => {} _ => {} }") == (
        C.PATTERN_TYPE,
        "a `Int` pattern can't match a value of type `String`",
    )
    assert error("match mood { Mood::Sad => {} _ => {} }") == (
        C.VARIANT_DATA,
        "`Mood::Sad` has data: write `Mood::Sad(_)` to ignore it",
    )
    assert error("match mood { Mood::Happy(x) => {} _ => {} }") == (
        C.VARIANT_DATA,
        "`Mood::Happy` has no data: write it without `(…)`",
    )
    assert error("match mood { Mood::Excited(x) => {} _ => {} }") == (
        C.VARIANT_DATA,
        "`Mood::Excited` has 2 values, but the pattern has 1",
    )
    assert error("match n { Option::Some(x) => {} _ => {} }") == (
        C.PATTERN_TYPE,
        "`Option::Some` matches an optional value, but this value is `Int`",
    )
    assert error("match mood { Mood::Glad => {} _ => {} }") == (C.UNKNOWN_VARIANT, "`Mood` has no variant `Glad`")


def test_let_with_a_variant_pattern() -> None:
    _, _, found = _run(spec_examples.REWARD_WITH_SPAWN, CheckContext.for_triggers([TriggerKind.REWARD]))
    assert found == []


# §2.7 Interpolation and §4.10 text forms.


@pytest.mark.parametrize("value", ["s", "n", "f", "b", "d", "ts", "u", "asset", "color", "Color::Red"])
def test_text_like_types_interpolate(value: str) -> None:
    ok(f'log("{{{value}}}");')


@pytest.mark.parametrize(
    ("value", "written"),
    [
        ("xs", "List<Int>"),
        ("scores", "Map<String, Int>"),
        ("e", "Entry"),
        ("mood", "Mood"),
        ("r", "Range"),
        ("el", "Element"),
    ],
)
def test_other_types_need_the_debug_form(value: str, written: str) -> None:
    assert error(f'log("{{{value}}}");') == (
        C.NOT_TEXT_LIKE,
        f"`{written}` can't be interpolated in plain form: write `{{{value}:?}}`",
    )
    ok(f'log("{{{value}:?}}");')


def test_option_isnt_text_like() -> None:
    assert error('log("{maybe}");') == (
        C.NOT_TEXT_LIKE,
        "`Int?` isn't text-like and can't be interpolated in plain form: write `{maybe ?? …}` or `{maybe:?}`",
    )
    ok('log("{maybe ?? 0} {maybe:?} {name ?? "nobody"}");')


def test_interpolation_of_nothing() -> None:
    assert error('log("{log("x")}");') == (C.NO_VALUE, "`log(…)` returns nothing, so it has no value")


def test_interpolation_examples() -> None:
    _, _, found = _run(spec_examples.INTERPOLATIONS.replace("entry: Entry", "entry: Int"))
    assert found == []


# Name types (§4.2).


_NAMES: Final = CheckContext(
    trigger=SCRIPT.trigger,
    managed_names={"Template": frozenset({"alert", "Banner"}), "Asset": AssetIds({"chime": "as_chime"})},
)


def test_string_literals_are_accepted_as_name_types() -> None:
    ok('let _ = overlay.show("alert", "hi"); sound.play("as_chime");', _NAMES)
    ok('let _ = overlay.show("banner");', _NAMES)  # Names compare case-insensitively.
    assert type_of('"as_chime"', "Asset") == "Asset"
    ok('let _: Asset? = "as_chime";', _NAMES)


def test_unknown_names_are_errors_when_saving() -> None:
    assert error('sound.play("chimes");', _NAMES) == (
        C.UNKNOWN_MANAGED_NAME,
        "there is no asset with the ID `chimes`: did you mean `as_chime` (chime)?",
    )


def test_an_asset_name_where_an_id_is_expected_has_a_quick_fix() -> None:
    """Scripts refer to assets by their IDs (#704): a name is an error, with its ID as the suggestion."""
    (diagnostic,) = _run(_snippet('sound.play("Chime");'), _NAMES)[2]
    assert diagnostic.code == C.ASSET_NAME_NOT_ID
    assert diagnostic.message == (
        '`Chime` is an asset\'s name, but assets are referred to by their ID: write `"as_chime"`'
    )
    assert diagnostic.suggestion == '"as_chime"'


def test_a_string_value_isnt_a_name() -> None:
    assert error("sound.play(s);") == (
        C.TYPE_MISMATCH,
        "expected `Asset`, found `String`: a `Asset` is written as a string literal (checked when saving) "
        + "or computed with `parse<Asset>(…)`",
    )
    assert error('sound.play("{s}");') == (
        C.TYPE_MISMATCH,
        "a `Asset` name must be a plain string literal: for a computed name, use `parse<Asset>(…)`",
    )
    ok('sound.play(parse<Asset>(s) ?? "chime");')


# §4.13 Casts and parsing.


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("as<Float>(n)", "Float"),
        ("as<Int>(f)", "Int"),
        ("as<Int>(b)", "Int"),
        ("as<String>(n)", "String"),
        ("as<String>(asset)", "String"),
        ("as<String>(u)", "String"),
        ("as<String>(color)", "String"),
        ("as<String>(d)", "String"),
    ],
)
def test_casts(expression: str, expected: str) -> None:
    assert type_of(expression) == expected


@pytest.mark.parametrize(
    ("expression", "code", "message"),
    [
        ("as<Int>(n)", C.NEEDLESS_CAST, "needless cast: `n` already is `Int`"),
        ("as<Int>(d)", C.INVALID_CAST, "`as` can't convert a `Duration`: use `d.total_ms()` or `d.total_seconds()`"),
        ("as<Float>(d)", C.INVALID_CAST, "`as` can't convert a `Duration`: use `d.total_ms()` or `d.total_seconds()`"),
        ("as<Int>(s)", C.INVALID_CAST, "`as` can't convert `String` to `Int`: use `parse<Int>(…)`, which gives `Int?`"),
        (
            "as<String>(xs)",
            C.INVALID_CAST,
            "`List<Int>` has no plain text form: use the debug form `{x:?}` in a string",
        ),
        ("as<String>(maybe)", C.INVALID_CAST, "`Int?` has no plain text form: use the debug form `{x:?}` in a string"),
        ("as<Bool>(n)", C.INVALID_CAST, "`as` can't convert `Int` to `Bool`"),
    ],
)
def test_cast_errors(expression: str, code: DiagnosticCode, message: str) -> None:
    assert let_error(expression) == (code, message)


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("Int", "Int?"),
        ("Float", "Float?"),
        ("Bool", "Bool?"),
        ("Duration", "Duration?"),
        ("Asset", "Asset?"),
        ("Color", "Color?"),
    ],
)
def test_parse_targets(target: str, expected: str) -> None:
    assert type_of(f"parse<{target}>(s)") == expected


@pytest.mark.parametrize(
    ("target", "message"),
    [
        ("String", "`parse<String>` isn't needed: the text already is a `String`"),
        ("User", "`User` can't be parsed: use `users.known(…)` or `users.twitch(…)`"),
        (
            "Mood",
            "`parse` can't produce `Mood`: it parses `Int`, `Float`, `Bool`, `Duration`, the name types and "
            + "enums without data",
        ),
        (
            "List<Int>",
            "`parse` can't produce `List<Int>`: it parses `Int`, `Float`, `Bool`, `Duration`, the name types and "
            + "enums without data",
        ),
    ],
)
def test_parse_target_errors(target: str, message: str) -> None:
    assert let_error(f"parse<{target}>(s)") == (C.INVALID_PARSE_TARGET, message)


def test_parse_takes_a_string() -> None:
    assert let_error("parse<Int>(n)") == (C.TYPE_MISMATCH, "expected `String`, found `Int`")


# Indexing and loops.


def test_indexing() -> None:
    assert type_of("xs[0]") == "Int"
    assert type_of('scores["a"]') == "Int"
    assert type_of("points[u]") == "Int"
    assert let_error('xs["a"]') == (C.TYPE_MISMATCH, "expected `Int`, found `String`")
    assert let_error("s[0]") == (C.NOT_INDEXABLE, "a `String` can't be indexed: use `char_at` or `substring`")
    assert let_error("points[s]") == (C.TYPE_MISMATCH, "expected `User`, found `String`")
    assert let_error("points") == (
        C.NOT_A_VALUE,
        "`points` is a per-user store: index it with a `User`, e.g. `points[user]`",
    )


def test_loop_variables_get_their_types() -> None:
    ok(
        "for x in xs { let _: Int = x; } for k, v in scores { let _: String = k; let _: Int = v; } "
        + "for i in 0..<n { let _: Int = i; }"
    )
    assert error("for c in s { }") == (C.NOT_ITERABLE, "a `String` can't be iterated: use `s.chars()`")
    assert error("for k in scores { }") == (
        C.NOT_ITERABLE,
        "a map is iterated with two variables: `for key, value in m` (or use `m.keys()`)",
    )


def test_assignments_are_checked_against_the_place() -> None:
    ok("count = 2; points[u] = 3; let mutable l = xs; l[0] = 1;")
    assert error('count = "x";') == (C.TYPE_MISMATCH, "expected `Int`, found `String`")
    assert error("points[u] = 1.5;") == (C.TYPE_MISMATCH, "expected `Int`, found `Float`: convert with `as<Int>(…)`")


def test_signals() -> None:
    ok("signal.send(ping); let _: Bool = signal.wait(ping, 5s);")


# The spec's examples check without expression errors (libraries and `scripts.<name>` come later).


@pytest.mark.parametrize(
    ("example", "kinds"),
    [
        (spec_examples.GIVE_POINTS, [TriggerKind.COMMAND]),
        (spec_examples.TTS_REWARD, [TriggerKind.REWARD]),
        (spec_examples.EVENT_ALERTS, [TriggerKind.FOLLOW, TriggerKind.CHEER, TriggerKind.RESUB_MESSAGE]),
        (spec_examples.EVENT_HISTORY_LIBRARY, []),
        (spec_examples.RAID_ALERT, [TriggerKind.RAID]),
        (spec_examples.SHOUTOUT, [TriggerKind.COMMAND, TriggerKind.CALLED]),
        (spec_examples.TRIVIA, [TriggerKind.COMMAND]),
        (spec_examples.RECORDS, [TriggerKind.COMMAND]),
        (spec_examples.ENUMS, [TriggerKind.COMMAND]),
        (spec_examples.SHADOWING, [TriggerKind.COMMAND]),
        (spec_examples.SIGNALS, [TriggerKind.COMMAND]),
        (spec_examples.SCRIPT_CALLS, [TriggerKind.COMMAND]),
        (spec_examples.REWARD_WITH_SPAWN, [TriggerKind.REWARD]),
    ],
)
def test_spec_examples_check(example: str, kinds: list[TriggerKind]) -> None:
    _, _, found = _run(example, CheckContext.for_triggers(kinds))
    assert found == []


def test_library_variants_and_records() -> None:
    kind = EnumType("Kind", library="history")
    kind.variants = (Variant("Follow", None), Variant("Raid", (Field("viewers", INT),)))
    entry = RecordType("Entry", library="history")
    entry.fields = (Field("kind", kind),)
    context = CheckContext(
        trigger=SCRIPT.trigger, libraries={"event_history": LibraryInterface(types={"Kind": kind, "Entry": entry})}
    )
    source = "import event_history as history;\nfunction main() {\n{body}\n}\n"

    def found(body: str) -> list[tuple[DiagnosticCode, str]]:
        return [(d.code, d.message) for d in _run(source.replace("{body}", body), context)[2]]

    assert found("let k: history.Kind = history.Kind::Raid(3);\nlet _ = history.Entry { kind: k };") == []
    assert found('match history.Kind::Follow { history.Kind::Raid(n) => log("{n}"), _ => {} }') == []
    assert found("let _ = history.Kind::Gift;") == [
        (C.UNKNOWN_VARIANT, "`history.Kind` has no variant `Gift`"),
    ]
    assert found("let _ = histroy.Kind::Follow;") == [
        (C.UNKNOWN_LIBRARY, "unknown library `histroy`: import it first (`import histroy;`)"),
    ]


# Decisions on PR 7 (#491, 2026-12-27).


@pytest.mark.parametrize(
    ("target", "expected"),
    [("Platform", "Platform?"), ("Language", "Language?"), ("TtsResult", "TtsResult?")],
)
def test_parse_accepts_built_in_enums_without_data(target: str, expected: str) -> None:
    assert type_of(f"parse<{target}>(s)") == expected


@pytest.mark.parametrize("target", ["Trigger", "RunResult", "Animation"])
def test_parse_refuses_trigger_and_enums_with_data(target: str) -> None:
    assert let_error(f"parse<{target}>(s)") == (
        C.INVALID_PARSE_TARGET,
        f"`parse` can't produce `{target}`: it parses `Int`, `Float`, `Bool`, `Duration`, the name types and "
        + "enums without data",
    )


def test_parse_accepts_library_enums_without_data() -> None:
    kind = EnumType("Kind", library="history")
    kind.variants = (Variant("Follow", None), Variant("Raid", None))
    mood = EnumType("Mood", library="history")
    mood.variants = (Variant("Sad", (Field("reason", INT),)),)
    context = CheckContext(
        trigger=SCRIPT.trigger, libraries={"event_history": LibraryInterface(types={"Kind": kind, "Mood": mood})}
    )
    source = "import event_history as history;\nfunction main(s: String) {\n{body}\n}\n"

    def found(body: str) -> list[tuple[DiagnosticCode, str]]:
        return [(d.code, d.message) for d in _run(source.replace("{body}", body), context)[2]]

    assert found("let _: history.Kind? = parse<history.Kind>(s);") == []
    assert [code for code, _ in found("let _ = parse<history.Mood>(s);")] == [C.INVALID_PARSE_TARGET]


def test_arms_of_statements_may_differ_in_type() -> None:
    ok('match mood { Mood::Happy => log("a"), _ => overlay.wait(el) }')
    ok('match mood { Mood::Happy => log("a"), _ => overlay.wait(el) };')
    ok('if b { log("a"); } else if c { n } else { s }')
    ok('if b { twice(1) } else { overlay.wait(el) }\nlog("after");')


def test_arms_of_a_body_without_return_type_may_differ() -> None:
    _, _, found = _run('function f(b: Bool) {\n    if b { 1 } else { "one" }\n}')
    assert found == []


def test_arms_must_agree_where_the_value_is_used() -> None:
    message = "the arms of this `match` have different types, `nothing` and `Bool`; they must have the same type"
    assert let_error('match mood { Mood::Happy => log("a"), _ => overlay.wait(el) }') == (C.ARM_TYPES, message)
    assert error('log("{match mood { Mood::Happy => 1, _ => 1.0 }}");') == (
        C.ARM_TYPES,
        "the arms of this `match` have different types, `Int` and `Float`; they must have the same type",
    )
    _, _, found = _run('function f(b: Bool) ~> Int {\n    if b { 1 } else { "one" }\n}')
    assert [(d.code, d.message) for d in found] == [(C.TYPE_MISMATCH, "expected `Int`, found `String`")]
    # The trailing value of a block whose value is used.
    assert let_error('{ if b { 1 } else { "one" } }') == (
        C.ARM_TYPES,
        "the branches of this `if` have different types, `Int` and `String`; they must have the same type",
    )


def test_discarded_arm_values_are_recorded_for_the_unused_result_rules() -> None:
    # PR 9 checks that a dropped outcome enum or `Decision` in a statement's arm is an error.
    _, result, found = _run(
        _snippet('match mood { Mood::Happy => Decision::Fulfill, _ => { log("x"); tts.say("hi") } }')
    )
    assert found == []
    assert [describe(result.types[expression]) for expression in result.discarded] == [
        "Decision",
        "nothing",
        "TtsResult",
    ]


def test_diverging_statement_arms_end_the_flow() -> None:
    ok("let v = if b { 1 } else { if c { return; } else { return; } };\nlet _: Int = v;")
