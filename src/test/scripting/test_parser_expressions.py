"""Tests of the parser: expressions (spec §3.5), the precedence table (§3.8) and interpolation parts (§2.7).

One test (or parametrized group) per precedence row and per ambiguity of the grammar.
"""

from typing import Final

import pytest

from chatbot2k.scripting import ast
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.diagnostics import DiagnosticCode
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.source import Position
from test.scripting.sexpr import sexpr


def _body(code: str) -> ast.Block:
    """The body of `function f() { <code> }`; fails if there are diagnostics."""
    result: Final = parse(f"function f() {{ {code} }}")
    assert result.diagnostics == (), result.diagnostics
    function: Final = result.script.items[0]
    assert isinstance(function, ast.FunctionDeclaration)
    return function.body


def _expression(code: str) -> ast.Expression:
    """`code` parsed as the value of a `let`; fails if there are diagnostics."""
    statement: Final = _body(f"let v = {code};").statements[0]
    assert isinstance(statement, ast.LetStatement)
    return statement.value


def _block_like(code: str) -> ast.Expression:
    """The one statement or trailing value of a function body that holds `code`, as an expression."""
    body: Final = _body(code)
    if body.value is not None:
        assert body.statements == ()
        return body.value
    (statement,) = body.statements
    assert isinstance(statement, ast.ExpressionStatement)
    return statement.expression


def _tree(code: str) -> str:
    return sexpr(_expression(code))


def _diagnostics(code: str) -> tuple[Diagnostic, ...]:
    return parse(f"function f() {{\n{code}\n}}").diagnostics


def _single_diagnostic(code: str) -> Diagnostic:
    diagnostics: Final = _diagnostics(code)
    assert len(diagnostics) == 1, diagnostics
    return diagnostics[0]


# Precedence rows (§3.8), loosest first.


@pytest.mark.parametrize(
    ("code", "tree"),
    [
        ("a or b", "(or a b)"),
        ("a or b or c", "(or (or a b) c)"),
        ("a and b or c and d", "(or (and a b) (and c d))"),
    ],
)
def test_level_1_or_is_left_associative_and_loosest(code: str, tree: str) -> None:
    assert _tree(code) == tree


@pytest.mark.parametrize(
    ("code", "tree"),
    [
        ("a and b and c", "(and (and a b) c)"),
        ("a == b and c != d", "(and (== a b) (!= c d))"),
    ],
)
def test_level_2_and_is_left_associative_and_looser_than_comparisons(code: str, tree: str) -> None:
    assert _tree(code) == tree


@pytest.mark.parametrize("operator", ["==", "!=", "<", "<=", ">", ">="])
def test_level_3_comparisons(operator: str) -> None:
    assert _tree(f"a + 1 {operator} b * 2") == f"({operator} (+ a 1) (* b 2))"


@pytest.mark.parametrize(
    ("code", "first", "second"),
    [("a < b < c", "<", "<"), ("a == b != c", "==", "!="), ("x >= 1 <= 9", ">=", "<=")],
)
def test_level_3_comparisons_are_not_associative(code: str, first: str, second: str) -> None:
    diagnostic: Final = _single_diagnostic(f"let v = {code};")
    assert diagnostic.code is DiagnosticCode.CHAINED_OPERATOR
    assert diagnostic.message == (
        f"comparisons can't be chained: `a {first} b {second} c` is an error; write `a {first} b and b {second} c`"
    )
    # The span covers the whole chain.
    assert (diagnostic.start, diagnostic.end) == (Position(2, 9), Position(2, 9 + len(code)))


def test_level_3_a_parenthesized_comparison_may_be_compared() -> None:
    assert _tree("(a < b) == c") == "(== (< a b) c)"
    assert _tree("a == (b == c)") == "(== a (== b c))"


def test_level_3_separate_comparisons_joined_by_and_are_fine() -> None:
    assert _tree("a < b and b < c") == "(and (< a b) (< b c))"


@pytest.mark.parametrize(
    ("code", "tree"),
    [
        ("0..<n + 1", "(..< 0 (+ n 1))"),  # The spec's example.
        ("1..=3", "(..= 1 3)"),
        ("0..<n == r", "(== (..< 0 n) r)"),
    ],
)
def test_level_4_ranges(code: str, tree: str) -> None:
    assert _tree(code) == tree


def test_level_4_ranges_are_not_associative() -> None:
    diagnostic: Final = _single_diagnostic("let v = 0..<a..=b;")
    assert diagnostic.code is DiagnosticCode.CHAINED_OPERATOR
    assert diagnostic.message == "ranges can't be chained: `a ..< b ..= c` is an error; add parentheses"


@pytest.mark.parametrize(
    ("code", "tree"),
    [
        ("a ?? b ?? c", "(?? a (?? b c))"),  # The spec's examples.
        ("x ?? 0 > 5", "(> (?? x 0) 5)"),
        ("a + b ?? c * d", "(?? (+ a b) (* c d))"),
        ("a ?? 0..<b ?? 9", "(..< (?? a 0) (?? b 9))"),
    ],
)
def test_level_5_coalesce_is_right_associative_between_ranges_and_additions(code: str, tree: str) -> None:
    assert _tree(code) == tree


@pytest.mark.parametrize(
    ("code", "tree"),
    [
        ("a - b - c", "(- (- a b) c)"),
        ("a + b - c", "(- (+ a b) c)"),
        ("a + b * c", "(+ a (* b c))"),
    ],
)
def test_level_6_additive_is_left_associative(code: str, tree: str) -> None:
    assert _tree(code) == tree


@pytest.mark.parametrize(
    ("code", "tree"),
    [
        ("a * b / c % d", "(% (/ (* a b) c) d)"),
        ("a % b * c", "(* (% a b) c)"),
    ],
)
def test_level_7_multiplicative_is_left_associative(code: str, tree: str) -> None:
    assert _tree(code) == tree


@pytest.mark.parametrize(
    ("code", "tree"),
    [
        ("-x.abs()", "(neg (call (. x abs)))"),  # The spec's examples.
        ("not a == b", "(== (not a) b)"),
        ("not xs.is_empty()", "(not (call (. xs is_empty)))"),
        ("not n > 5", "(> (not n) 5)"),
        ("-a * b", "(* (neg a) b)"),
        ("- -a", "(neg (neg a))"),
        ("not not a", "(not (not a))"),
        ("a - -b", "(- a (neg b))"),
        ("-xs[0]", "(neg ([] xs 0))"),
        ("not a and b", "(and (not a) b)"),
    ],
)
def test_level_8_prefix_operators_bind_tighter_than_binary_and_looser_than_postfix(code: str, tree: str) -> None:
    assert _tree(code) == tree


@pytest.mark.parametrize(
    ("code", "tree"),
    [
        ("a.b?.c[d](e)", "(call ([] (?. (. a b) c) d) e)"),
        ("event.user?.name ?? x", "(?? (?. (. event user) name) x)"),
        ("f(a)(b)", "(call (call f a) b)"),
        ("1.max(2)", "(call (. 1 max) 2)"),
        ("(a + b).abs()", "(call (. (+ a b) abs))"),
        ("history.add", "(. history add)"),  # Library and namespace items parse as field accesses.
    ],
)
def test_level_9_postfix_chains_are_left_associative(code: str, tree: str) -> None:
    assert _tree(code) == tree


def test_binary_span_covers_both_operands_and_parentheses() -> None:
    expression: Final = _expression("(a) + b")
    assert isinstance(expression, ast.BinaryExpression)
    assert expression.span.start.column == 24
    assert expression.span.end.column == 31


# Literals and primaries.


def test_literals() -> None:
    assert _tree("[1, 2.5, 5s, true, false, none, \"x\", 'y']") == "(list 1 2.5 5s true false none \"x\" 'y')"


def test_parentheses_aren_t_kept() -> None:
    assert _tree("(a + b) * c") == "(* (+ a b) c)"


# Variants (`::`).


@pytest.mark.parametrize(
    ("code", "tree"),
    [
        ("Decision::Fulfill", "Decision::Fulfill"),
        ('Decision::Refund("Offline")', '(call Decision::Refund "Offline")'),
        ("Animation::SlideIn(Side::Left)", "(call Animation::SlideIn Side::Left)"),
        ("history.Kind::Follow", "history.Kind::Follow"),
        ("Option::Some(x)", "(call Option::Some x)"),
        ("Option::None", "Option::None"),
        ("Option::Some(1).unwrap()", "(call (. (call Option::Some 1) unwrap))"),
        ("[Option::Some(1), none]", "(list (call Option::Some 1) none)"),
    ],
)
def test_variant_references(code: str, tree: str) -> None:
    assert _tree(code) == tree


def test_variant_reference_with_library() -> None:
    expression: Final = _expression("history.Kind::Follow")
    assert isinstance(expression, ast.VariantReference)
    assert expression.library is not None
    assert (expression.library.text, expression.enum.text, expression.variant.text) == ("history", "Kind", "Follow")
    assert (expression.span.start.column, expression.span.end.column) == (24, 44)


def test_colon_colon_only_follows_an_enum_name() -> None:
    diagnostic: Final = _single_diagnostic("let v = a.b.C::D;")
    assert diagnostic.message == "`::` only follows an enum name: `Enum::Variant` or `library.Enum::Variant`"


# Record literals and the no-record rule in conditions.


@pytest.mark.parametrize(
    ("code", "tree"),
    [
        ('Entry { user: "x", amount: 1 }', '(record Entry user:"x" amount:1)'),
        ("Entry { user, amount: 1, }", "(record Entry user amount:1)"),
        ("Entry { amount: e.amount + 5, ..e }", "(record Entry amount:(+ (. e amount) 5) ..e)"),
        ("Entry { ..e }", "(record Entry ..e)"),
        ("Empty {}", "(record Empty)"),
        ("history.Entry { user }", "(record history.Entry user)"),
    ],
)
def test_record_literals(code: str, tree: str) -> None:
    assert _tree(code) == tree


def test_record_field_shorthand_refers_to_the_name() -> None:
    expression: Final = _expression("Entry { user }")
    assert isinstance(expression, ast.RecordLiteral)
    field: Final = expression.fields[0]
    assert field.shorthand
    assert isinstance(field.value, ast.NameReference)
    assert field.value.name.text == "user"


def test_record_base_comes_last() -> None:
    assert _single_diagnostic("let v = Entry { ..e, amount: 1 };").message == (
        "expected `}` after `..` and the base record (it comes last), found `,`"
    )


def test_record_base_needs_a_comma_before_it() -> None:
    diagnostic: Final = _single_diagnostic("let v = Entry { amount: 1 ..e };")
    assert diagnostic.message == "a `,` is needed before `..` and the base record: write `field: value, ..base`"
    assert diagnostic.suggestion == ", .."
    assert (diagnostic.start, diagnostic.end) == (Position(2, 27), Position(2, 29))


@pytest.mark.parametrize(
    ("code", "condition"),
    [
        ("if ready { go(); }", "ready"),
        ("while ready { go(); }", "ready"),
        ("for x in xs { go(); }", "xs"),
        ("match kind { _ => go(), }", "kind"),
        ("if let x = maybe { go(); }", "maybe"),
        ("if lib.ready { go(); }", "(. lib ready)"),
        ("if a == b { go(); }", "(== a b)"),
    ],
)
def test_a_brace_after_a_name_in_a_condition_starts_the_block(code: str, condition: str) -> None:
    body: Final = _body(code)
    node: Final = body.value if body.value is not None else body.statements[0]
    match node:
        case ast.ExpressionStatement(expression=ast.IfExpression(condition=ast.LetCondition(value=value))):
            assert sexpr(value) == condition
        case ast.ExpressionStatement(expression=ast.IfExpression(condition=value)):
            assert not isinstance(value, ast.LetCondition)
            assert sexpr(value) == condition
        case ast.WhileStatement(condition=value) | ast.ForStatement(iterable=value):
            assert sexpr(value) == condition
        case ast.MatchExpression(scrutinee=value):
            assert sexpr(value) == condition
        case _:
            pytest.fail(f"unexpected statement {node}")


@pytest.mark.parametrize(
    "code",
    [
        "if x == (Point { x: 1 }) { go(); }",
        "if f(Point { x: 1 }) { go(); }",
        "if [Point { x: 1 }].is_empty() { go(); }",
        "match (Point { x: 1 }) { _ => go(), }",
        'if "{Point { x: 1 }:?}" == s { go(); }',
    ],
)
def test_a_record_literal_in_a_condition_is_fine_inside_parentheses_brackets_and_arguments(code: str) -> None:
    _body(code)


@pytest.mark.parametrize(
    "code",
    [
        "if x == Point { x: 1 } { go(); }",  # The spec's example.
        "while p != lib.Point { ..q } { go(); }",
    ],
)
def test_a_record_literal_in_a_condition_without_parentheses_is_an_error(code: str) -> None:
    diagnostic: Final = _single_diagnostic(code)
    assert diagnostic.code is DiagnosticCode.RECORD_LITERAL_IN_CONDITION
    assert diagnostic.message == (
        "a record literal here needs parentheses, or its `{` would start the block: write `(Name { … })`"
    )


# Lists and maps.


@pytest.mark.parametrize(
    ("code", "tree"),
    [
        ("[]", "(list)"),
        ("[:]", "(map)"),
        ("[a]", "(list a)"),
        ("[a, b,]", "(list a b)"),
        ('["a": 1]', '(map "a":1)'),
        ('["a": 1, "b": 2,]', '(map "a":1 "b":2)'),
        ("[a ?? b: c]", "(map (?? a b):c)"),
        ("[[]: [:]]", "(map (list):(map))"),
    ],
)
def test_a_map_literal_is_recognized_by_the_colon_after_its_first_expression(code: str, tree: str) -> None:
    assert _tree(code) == tree


def test_a_list_has_no_colons() -> None:
    assert _single_diagnostic("let v = [a, b: 1];").message == (
        "a list's elements have no `:`; in a map literal, every entry is `key: value`"
    )


def test_every_map_entry_has_a_colon() -> None:
    assert _single_diagnostic("let v = [a: 1, b];").message == (
        "expected `:` and a value (in a map literal, every entry is `key: value`), found `]`"
    )


def test_unclosed_list() -> None:
    assert _single_diagnostic("let v = [1, 2;").message == "expected `,` or `]` in the list, found `;`"


# Lambdas.


@pytest.mark.parametrize(
    ("code", "tree"),
    [
        ("xs.map(|x| x + 1)", "(call (. xs map) (lambda (x) (+ x 1)))"),  # The body extends as far as possible.
        (
            "xs.sort_by(|a, b| a.amount < b.amount)",
            "(call (. xs sort_by) (lambda (a b) (< (. a amount) (. b amount))))",
        ),
        ("xs.fold(0, |acc, x| acc + x)", "(call (. xs fold) 0 (lambda (acc x) (+ acc x)))"),
        ("f(|| 1)", "(call f (lambda () 1))"),
        ("f(|x| { x })", "(call f (lambda (x) (block 0 x)))"),
        ("f(|_x| 0)", "(call f (lambda (_x) 0))"),
    ],
)
def test_lambdas(code: str, tree: str) -> None:
    assert _tree(code) == tree


def test_a_lambda_in_a_condition_inside_arguments() -> None:
    _body("if xs.any(|x| x > 0) { go(); }")


# Casts.


@pytest.mark.parametrize(
    ("code", "tree"),
    [
        ("as<Float>(n) * 1.5", "(* (as n) 1.5)"),  # The spec's examples.
        ("as<Int>(-2.7) == -2", "(== (as (neg 2.7)) (neg 2))"),
        ("parse<Int>(count) ?? 1", "(?? (parse count) 1)"),
        ("parse<Asset>(s)", "(parse s)"),
    ],
)
def test_casts(code: str, tree: str) -> None:
    assert _tree(code) == tree


def test_cast_types() -> None:
    expression: Final = _expression("parse<List<Int?>>(s)")
    assert isinstance(expression, ast.Cast)
    assert expression.kind is ast.CastKind.PARSE
    assert isinstance(expression.type, ast.NamedType)
    assert expression.type.name.text == "List"
    assert isinstance(expression.type.arguments[0], ast.OptionalType)


def test_as_and_parse_without_angle_brackets_are_names() -> None:
    assert _tree("parse(x)") == "(call parse x)"
    assert _tree("as") == "as"


def test_a_cast_takes_one_value() -> None:
    assert _single_diagnostic("let v = as<Int>(a, b);").message == "expected `)`: `as<…>(…)` takes one value, found `,`"


# `if` and `match` as expressions.


def test_if_as_a_value_is_an_operand() -> None:
    assert _tree("if c { 1 } else { 2 } + 1") == "(+ (if c (block 0 1) (block 0 2)) 1)"
    assert _tree("if c { 1 } else { none }") == "(if c (block 0 1) (block 0 none))"


def test_if_let() -> None:
    expression: Final = _block_like("if let RunResult::Failed(error) = result { log(error); }")
    assert sexpr(expression) == "(if (let (RunResult::Failed error) result) (block 1))"


def test_else_if_let() -> None:
    expression: Final = _block_like("if a { x(); } else if let Option::Some(v) = b { y(v); } else { z(); }")
    assert sexpr(expression) == "(if a (block 1) (if (let (Option::Some v) b) (block 1) (block 1)))"


def test_if_let_needs_equals() -> None:
    assert _single_diagnostic("if let x { go(); }").message == (
        "expected `=` and the value to match (`if let pattern = value { … }`), found `{`"
    )


def test_match_arms() -> None:
    expression: Final = _expression(
        """match m {
            Mood::Happy => "yay",
            Mood::Sad(reason) => { log(reason); "sad" }
            Mood::Excited(10, _) | Mood::Bored => "x",
            _ => "other"
        }"""
    )
    assert sexpr(expression) == (
        '(match m [Mood::Happy "yay"] [(Mood::Sad reason) (block 1 "sad")] '
        + '[(| (Mood::Excited 10 _) Mood::Bored) "x"] [_ "other"])'
    )


def test_a_block_arm_may_have_a_comma() -> None:
    assert _tree("match m { _ => {}, }") == "(match m [_ (block 0)])"


def test_an_expression_arm_needs_a_comma_before_the_next_arm() -> None:
    diagnostics: Final = _diagnostics('let v = match m {\n    A::B => "b"\n    _ => "c",\n};')
    assert [d.message for d in diagnostics] == ["expected `,` after the match arm, found `_`"]


@pytest.mark.parametrize("comma", ["", ","])
def test_block_like_arms_may_leave_out_the_comma(comma: str) -> None:
    # Like Rust: a block, an `if … else …` or a nested `match` ends the arm (§3.5 `match_arm`, #491).
    tree: Final = _tree(
        f"""match k {{
            Kind::A => if c {{ 1 }} else {{ 2 }}{comma}
            Kind::B => if c {{ 3 }} else if d {{ 4 }} else {{ 5 }}{comma}
            Kind::C => match d {{ _ => 6 }}{comma}
            Kind::D => {{ 7 }}{comma}
            -1 => 8,
        }}"""
    )
    assert tree == (
        "(match k [Kind::A (if c (block 0 1) (block 0 2))] "
        + "[Kind::B (if c (block 0 3) (if d (block 0 4) (block 0 5)))] "
        + "[Kind::C (match d [_ 6])] [Kind::D (block 0 7)] [-1 8])"
    )


def test_an_if_without_else_arm_needs_a_comma() -> None:
    diagnostics: Final = _diagnostics("match m {\n    A::B => if c { go(); }\n    _ => go(),\n}")
    assert [d.message for d in diagnostics] == ["expected `,` after the match arm, found `_`"]
    diagnostics_chain: Final = _diagnostics(
        "match m {\n    A::B => if c { go(); } else if d { go(); }\n    _ => go(),\n}"
    )
    assert [d.message for d in diagnostics_chain] == ["expected `,` after the match arm, found `_`"]


def test_a_block_like_arm_followed_by_an_operator_is_a_longer_expression_and_needs_the_comma() -> None:
    assert _tree("match k { _ => if c { a } else { b }.length() + 1, }") == (
        "(match k [_ (+ (call (. (if c (block 0 a) (block 0 b)) length)) 1)])"
    )
    diagnostics: Final = _diagnostics("let v = match k {\n    A::B => { a } * 2\n    _ => 3,\n};")
    assert [d.message for d in diagnostics] == ["expected `,` after the match arm, found `_`"]


def test_match_arms_have_no_guards() -> None:
    diagnostic: Final = _single_diagnostic("let v = match n {\n    x if x > 5 => 1,\n    _ => 2,\n};")
    assert diagnostic.code is DiagnosticCode.MATCH_GUARD
    assert diagnostic.message == (
        "match arms have no guards (`pattern if condition`): test the condition inside the arm"
    )
    assert (diagnostic.line, diagnostic.column) == (3, 7)


def test_a_match_needs_an_arm() -> None:
    diagnostic: Final = _single_diagnostic("match n {}")
    assert diagnostic.code is DiagnosticCode.EMPTY_MATCH
    assert diagnostic.message == "a `match` needs at least one arm: `pattern => value,`"


def test_a_broken_arm_doesn_t_hide_the_next_ones() -> None:
    result: Final = parse(
        """function f() {
    match n {
        1 => ),
        2 => go(1 2),
        _ => ok(),
    }
    done();
}"""
    )
    assert [(d.line, d.code) for d in result.diagnostics] == [
        (3, DiagnosticCode.UNEXPECTED_TOKEN),
        (4, DiagnosticCode.UNEXPECTED_TOKEN),
    ]
    function: Final = result.script.items[0]
    assert isinstance(function, ast.FunctionDeclaration)
    statement, done = function.body.statements
    assert isinstance(statement, ast.ExpressionStatement)
    assert isinstance(statement.expression, ast.MatchExpression)
    assert [sexpr(arm.pattern) for arm in statement.expression.arms] == ["_"]
    assert isinstance(done, ast.ExpressionStatement)


def test_match_as_a_statement_and_as_a_block_value() -> None:
    body: Final = _body("match a { _ => go(), } match b { _ => 1 }")
    assert len(body.statements) == 1
    assert isinstance(body.statements[0], ast.ExpressionStatement)
    assert isinstance(body.value, ast.MatchExpression)


def test_match_scrutinee_is_any_expression() -> None:
    assert _tree("match scripts.shoutout(t) { _ => 1 }") == "(match (call (. scripts shoutout) t) [_ 1])"


# Interpolation parts (§2.7).


@pytest.mark.parametrize(
    ("code", "tree"),
    [
        ('"Hello {user}!"', '"Hello {user}!"'),  # The spec's examples.
        (
            '"{count} {if count == 1 { "sub" } else { "subs" }}"',
            '"{count} {(if (== count 1) (block 0 "sub") (block 0 "subs"))}"',
        ),
        ('"Total: {xs.map(|x| x * 2).sum()}"', '"Total: {(call (. (call (. xs map) (lambda (x) (* x 2))) sum))}"'),
        ('"Debug: {entry:?}"', '"Debug: {entry:?}"'),
        ('"{Kind::Follow:?}"', '"{Kind::Follow:?}"'),
        ('"{a ?? "nobody"}"', '"{(?? a "nobody")}"'),
        ('"{\n    a /* c */\n}"', '"{a}"'),
        ('"{match k { _ => [1: 2] }}"', '"{(match k [_ (map 1:2)])}"'),
    ],
)
def test_interpolation_parts_are_expressions(code: str, tree: str) -> None:
    assert _tree(code) == tree
