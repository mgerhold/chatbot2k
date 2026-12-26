"""Tests of the canonical printer and of comment attachment (spec §2.2, §3; implementation plan PR 4).

Every example of the spec round-trips: printing is idempotent, the printed text parses to the same tree, and no
comment is lost.
"""

import dataclasses
from typing import Final
from typing import cast

import pytest

from chatbot2k.scripting import ast
from chatbot2k.scripting.lexer import DurationValue
from chatbot2k.scripting.lexer import tokenize
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.printer import print_expression
from chatbot2k.scripting.printer import print_script
from chatbot2k.scripting.source import Source
from chatbot2k.scripting.source import Span
from test.scripting.spec_examples import ALL_EXAMPLES


def _parse(source: str) -> ast.Script:
    result: Final = parse(source)
    assert result.diagnostics == (), result.diagnostics
    return result.script


def _format(source: str) -> str:
    return print_script(_parse(source))


def _shape(node: object) -> object:
    """A node without its positions, for comparing trees. `semicolon` is left out too: the printer drops needless `;`
    after block-like statements."""
    if dataclasses.is_dataclass(node) and not isinstance(node, type):
        return (
            type(node).__name__,
            tuple(
                (field.name, _shape(getattr(node, field.name)))
                for field in dataclasses.fields(node)
                if field.name not in {"span", "semicolon"}
            ),
        )
    if isinstance(node, tuple):
        return tuple(_shape(item) for item in cast(tuple[object, ...], node))
    return node


def _comment_texts(source: str) -> list[str]:
    return sorted(trivia.text for token in tokenize(source).tokens for trivia in token.leading_trivia)


def _in_function(code: str) -> str:
    return f"function f() {{\n{code}\n}}\n"


def _function_body(printed: str) -> str:
    """The body lines of a printed `function f() { … }`, without their indentation."""
    lines: Final = printed.splitlines()
    assert lines[0] == "function f() {"
    assert lines[-1] == "}"
    return "\n".join(line.removeprefix("    ") for line in lines[1:-1])


def _expression(code: str) -> str:
    """`code` parsed as the value of a `let` and printed."""
    function: Final = _parse(f"function f() {{ let v = {code}; }}").items[0]
    assert isinstance(function, ast.FunctionDeclaration)
    statement: Final = function.body.statements[0]
    assert isinstance(statement, ast.LetStatement)
    return print_expression(statement.value)


# Round trips of the spec examples.


@pytest.mark.parametrize("example", ALL_EXAMPLES)
def test_spec_example_printing_is_idempotent(example: str) -> None:
    printed: Final = _format(example)
    assert _format(printed) == printed


@pytest.mark.parametrize("example", ALL_EXAMPLES)
def test_spec_example_printed_parses_to_the_same_tree(example: str) -> None:
    assert _shape(_parse(_format(example))) == _shape(_parse(example))


@pytest.mark.parametrize("example", ALL_EXAMPLES)
def test_spec_example_keeps_its_comments(example: str) -> None:
    assert _comment_texts(_format(example)) == _comment_texts(example)


@pytest.mark.parametrize(
    "example",
    [
        "function main() {}\n",
        "export record Entry { user: String, amount: Int }\n",
        "enum Mood { Happy, Sad(reason: String) }\n",
        "import event_history as history;\n\nconst MAX: Int = 10;\nstore points: per User Int = 0;\nsignal done;\n",
    ],
)
def test_canonical_text_prints_unchanged(example: str) -> None:
    assert _format(example) == example


def test_empty_script_prints_as_empty_text() -> None:
    assert _format("") == ""
    assert _format("  \n\n") == ""


# Layout.


def test_layout_is_normalized() -> None:
    source: Final = "function   f( a :Int,b: List< Int > )~>Int{let x=a+1;\n\n\n\nx}"
    assert _format(source) == "function f(a: Int, b: List<Int>) ~> Int {\n    let x = a + 1;\n\n    x\n}\n"


def test_blank_lines_collapse_to_one_and_none_follow_an_opening_brace() -> None:
    source: Final = "\n\nfunction f() {\n\n\n    a();\n\n\n\n    b();\n\n}\n\n\n\nfunction g() {}\n"
    assert _format(source) == "function f() {\n    a();\n\n    b();\n}\n\nfunction g() {}\n"


def test_a_block_with_only_a_value_stays_on_one_line_if_it_fits() -> None:
    assert _expression("if c {1} else {\n2\n}") == "if c { 1 } else { 2 }"
    assert _expression("{ a }") == "{ a }"


def test_function_and_loop_bodies_are_always_broken() -> None:
    assert _format("function f() ~> Int { 1 }") == "function f() ~> Int {\n    1\n}\n"
    assert _function_body(_format(_in_function("for x in xs { go(x); } while c { go(1); }"))) == (
        "for x in xs {\n    go(x);\n}\nwhile c {\n    go(1);\n}"
    )


def test_match_is_always_broken_and_arms_end_with_a_comma_unless_block_like() -> None:
    source: Final = _in_function(
        "match x { 1 => a, 2 => { b }, 3 => if c { d } else { e }, 4 => match y { _ => f }, 5 => if c { g(); } }"
    )
    assert _function_body(_format(source)) == (
        "match x {\n"
        + "    1 => a,\n"
        + "    2 => { b }\n"
        + "    3 => if c { d } else { e }\n"
        + "    4 => match y {\n"
        + "        _ => f,\n"
        + "    }\n"
        + "    5 => if c {\n"
        + "        g();\n"
        + "    },\n"
        + "}"
    )


def test_block_like_statements_drop_needless_semicolons() -> None:
    source: Final = _in_function("if c { a(); }; match x { _ => b(), }; { c(); };\nlet y = 1;")
    assert _function_body(_format(source)) == (
        "if c {\n    a();\n}\nmatch x {\n    _ => b(),\n}\n{\n    c();\n}\nlet y = 1;"
    )


def test_a_block_like_last_statement_keeps_its_semicolon() -> None:
    # Without the `;`, these would become the block's value.
    printed: Final = _format(_in_function("match x { _ => b() };"))
    assert printed.endswith("    };\n}\n")
    assert _format(_in_function("if c { 1 } else if d { 2 };")).endswith("};\n}\n")
    # An `if` without `else` is always a statement.
    assert _format(_in_function("if c { a(); }")).endswith("    }\n}\n")


def test_long_argument_lists_wrap_first_onto_one_line_then_one_per_line() -> None:
    long_text: Final = "x" * 80
    two_steps: Final = _format(_in_function(f'overlay.show("banner", "{long_text}", Animation::Pop);'))
    assert _function_body(two_steps) == f'overlay.show(\n    "banner", "{long_text}", Animation::Pop\n);'
    three_steps: Final = _format(_in_function(f'f("{long_text}", "{long_text}");'))
    assert _function_body(three_steps) == f'f(\n    "{long_text}",\n    "{long_text}",\n);'


def test_long_record_literals_put_one_field_per_line() -> None:
    long_text: Final = "x" * 100
    printed: Final = _format(_in_function(f'let e = Entry {{ user: "{long_text}", amount: 1, ..base }};'))
    assert _function_body(printed) == f'let e = Entry {{\n    user: "{long_text}",\n    amount: 1,\n    ..base\n}};'


def test_a_trailing_lambda_block_lines_up_with_the_statement() -> None:
    source: Final = _in_function("xs.each(|x| { log(x); });")
    assert _function_body(_format(source)) == "xs.each(|x| {\n    log(x);\n});"


def test_code_in_interpolations_stays_on_one_line() -> None:
    arguments: Final = ", ".join(f"argument_{i}" for i in range(20))
    printed: Final = _format(_in_function(f'chat.send("{{f({arguments})}}");'))
    assert f'    "{{f({arguments})}}",\n' in printed


# Parentheses (§3.8).


@pytest.mark.parametrize(
    ("source", "printed"),
    [
        ("(a + b) * c", "(a + b) * c"),
        ("a + (b * c)", "a + b * c"),
        ("(a - b) - c", "a - b - c"),
        ("a - (b - c)", "a - (b - c)"),
        ("a ?? (b ?? c)", "a ?? b ?? c"),
        ("(a ?? b) ?? c", "(a ?? b) ?? c"),
        ("(x ?? 0) > 5", "x ?? 0 > 5"),
        ("x ?? (0 > 5)", "x ?? (0 > 5)"),
        ("(a == b) == c", "(a == b) == c"),
        ("a == (b == c)", "a == (b == c)"),
        ("0..<(n + 1)", "0..<n + 1"),
        ("(0..<n) == r", "0..<n == r"),
        ("(a or b) and c", "(a or b) and c"),
        ("a or (b and c)", "a or b and c"),
        ("not (a == b)", "not (a == b)"),
        ("(not a) == b", "not a == b"),
        ("-(x.abs())", "-x.abs()"),
        ("(-x).abs()", "(-x).abs()"),
        ("-(-x)", "-(-x)"),
        ("not not x", "not not x"),
        ("-(a + b)", "-(a + b)"),
        ("(a + b).c", "(a + b).c"),
        ("(a?.b)[0]", "a?.b[0]"),
        ("(f)(x)", "f(x)"),
        ("(|x| x)(1)", "(|x| x)(1)"),
        ("a + (|x| x)", "a + (|x| x)"),
        ("xs.map(|x| x + 1)", "xs.map(|x| x + 1)"),
        ("if c { 1 } else { 2 } + 3", "if c { 1 } else { 2 } + 3"),
        ("as<Int>(a + b) * 2", "as<Int>(a + b) * 2"),
    ],
)
def test_minimal_parentheses(source: str, printed: str) -> None:
    assert _expression(source) == printed


def test_record_literals_in_conditions_keep_their_parentheses() -> None:
    source: Final = _in_function(
        "if x == (P { a: 1 }) { go(); } for p in (P { a: 1 }).items() { go(); } match (P { a: 1 }) { _ => go(), }"
    )
    lines: Final = _function_body(_format(source)).splitlines()
    assert lines[0] == "if x == (P { a: 1 }) {"
    assert lines[3] == "for p in (P { a: 1 }).items() {"
    assert lines[6] == "match (P { a: 1 }) {"
    # Elsewhere, no parentheses.
    assert _expression("(P { a: 1 }).a") == "P { a: 1 }.a"


def test_a_block_like_expression_at_the_start_of_a_longer_statement_keeps_its_parentheses() -> None:
    source: Final = _in_function("(match x { _ => y }).f(); { (if c { 1 } else { 2 }) + 1 }")
    assert _function_body(_format(source)) == ("(match x {\n    _ => y,\n}).f();\n{ (if c { 1 } else { 2 }) + 1 }")


def test_a_block_like_arm_body_followed_by_minus_keeps_its_parentheses() -> None:
    # `-` after a block-like arm body starts the next arm's pattern; other operators continue the body.
    source: Final = _in_function("match x { 1 => (if c { 1 } else { 2 }) - 1, _ => (if c { 1 } else { 2 }) + 1 }")
    assert _function_body(_format(source)) == (
        "match x {\n    1 => (if c { 1 } else { 2 }) - 1,\n    _ => if c { 1 } else { 2 } + 1,\n}"
    )


# Literals and patterns.


@pytest.mark.parametrize(
    ("source", "printed"),
    [
        ("1_000_000", "1_000_000"),
        ("1_000.250", "1_000.250"),
        ("0.1", "0.1"),
        ("1_500ms + 2m", "1_500ms + 2m"),
        ("1.max(2)", "1.max(2)"),
        ("[]", "[]"),
        ("[:]", "[:]"),
        ("[1, 2,]", "[1, 2]"),
        ('["a": 1, "b": 2]', '["a": 1, "b": 2]'),
        ("Kind::Follow", "Kind::Follow"),
        ("lib.Kind::Follow", "lib.Kind::Follow"),
        ('Decision::Refund("no")', 'Decision::Refund("no")'),
        ("Entry { user, amount: 1 }", "Entry { user, amount: 1 }"),
        ("lib.Entry {}", "lib.Entry {}"),
        ("Entry { ..e }", "Entry { ..e }"),
        ("|| 1", "|| 1"),
        ("parse<List<Int>?>(s)", "parse<List<Int>?>(s)"),
        ("none ?? true", "none ?? true"),
    ],
)
def test_literals(source: str, printed: str) -> None:
    assert _expression(source) == printed


@pytest.mark.parametrize(
    ("source", "printed"),
    [
        (r'"a\"b\\c\n\t\r\0"', r'"a\"b\\c\n\t\r\0"'),
        (r'"\u{1F600}\u{7}"', '"\U0001f600\\u{7}"'),
        (r'"{{literal}}"', r'"{{literal}}"'),
        (r"'C:\path\{x}'", r"'C:\path\{x}'"),
        ("''", "''"),
        ('""', '""'),
        ('"Hi {user}!"', '"Hi {user}!"'),
        ('"{entry:?}"', '"{entry:?}"'),
        ('"{ {1} }"', '"{ { 1 } }"'),
        ('"{ { a }.b }"', '"{ { a }.b }"'),
        ('"{ if c { "a" } else { "b" } }"', '"{if c { "a" } else { "b" }}"'),
        ('"{"nested {x}"}"', '"{"nested {x}"}"'),
    ],
)
def test_strings(source: str, printed: str) -> None:
    assert _expression(source) == printed


def test_numbers_keep_their_digit_separators() -> None:
    source: Final = (
        "function main(n: Int(-1_000..=1_000_000), f: Float(0.0..<1_000.5)) {\n"
        + "    let x = 1_000_000 + 2_500ms;\n"
        + "    match x {\n        -1_000..=1_000 => go(),\n        10_000 => stop(),\n        _ => {}\n    }\n}\n"
    )
    assert _format(source) == source


def _span() -> Span:
    return Source("").span(0, 0)


@pytest.mark.parametrize(
    ("value", "printed"),
    [
        (1_000.25, "1000.25"),
        (1.0, "1.0"),
        (1e23, "100000000000000000000000.0"),
        (1e-7, "0.0000001"),
    ],
)
def test_floats_built_without_source_text_have_no_exponent(value: float, printed: str) -> None:
    assert print_expression(ast.FloatLiteral(value=value, span=_span())) == printed


def test_numbers_built_without_source_text_have_no_separators() -> None:
    assert print_expression(ast.IntLiteral(value=1_000_000, span=_span())) == "1000000"
    duration: Final = ast.DurationLiteral(value=DurationValue(1_500, "ms"), span=_span())
    assert print_expression(duration) == "1500ms"


def test_records_and_enums_written_over_several_lines_stay_so() -> None:
    source: Final = (
        "record Entry {\n    user: String,\n    amount: Int\n}\nenum Kind {\n    Follow, Raid }\n"
        + 'function f() {\n    let e = Entry {\n        user: "a", amount: 1 };\n    let k = Entry { user: "b", '
        + "amount: 2 };\n}\n"
    )
    assert _format(source) == (
        "record Entry {\n    user: String,\n    amount: Int,\n}\n"
        + "enum Kind {\n    Follow,\n    Raid,\n}\n"
        + 'function f() {\n    let e = Entry {\n        user: "a",\n        amount: 1,\n    };\n'
        + '    let k = Entry { user: "b", amount: 2 };\n}\n'
    )


def test_patterns() -> None:
    source: Final = _in_function(
        "match x { -1 | 0 => a, 1..=5 => b, -9..<-5 => c, \"a\\n{{\" | 'r' => d, "
        + "E::V(a, lib.E::W(_), true) => e, Option::None => f, }"
    )
    assert _function_body(_format(source)) == (
        "match x {\n"
        + "    -1 | 0 => a,\n"
        + "    1..=5 => b,\n"
        + "    -9..<-5 => c,\n"
        + "    \"a\\n{{\" | 'r' => d,\n"
        + "    E::V(a, lib.E::W(_), true) => e,\n"
        + "    Option::None => f,\n"
        + "}"
    )


def test_declarations() -> None:
    source: Final = (
        "export function main(mutable n: Int(-5..=MAX), f: Float(0.0..<1.5), o: Int??, m: Map<String, List<Int?>>) {}"
        + "\nexport const MAX: Int = 10;\nexport store s: lib.Entry? = none;\nexport signal done;"
        + "\nexport enum E { A, B(x: Int, y: Option<E>), }\nimport lib;"
    )
    assert _format(source) == (
        "export function main(mutable n: Int(-5..=MAX), f: Float(0.0..<1.5), o: Int??, m: Map<String, List<Int?>>) {}\n"
        + "export const MAX: Int = 10;\n"
        + "export store s: lib.Entry? = none;\n"
        + "export signal done;\n"
        + "export enum E { A, B(x: Int, y: Option<E>) }\n"
        + "import lib;\n"
    )


def test_statements() -> None:
    source: Final = _in_function(
        "let mutable a: Int = 1; let _ = f(); let E::V(x) = e; a += 1; xs[1][2] -= 3; lib.s[k] = 1; "
        + "for k, v in m { continue; } while true { break; } spawn go(); return;"
    )
    assert _function_body(_format(source)) == (
        "let mutable a: Int = 1;\n"
        + "let _ = f();\n"
        + "let E::V(x) = e;\n"
        + "a += 1;\n"
        + "xs[1][2] -= 3;\n"
        + "lib.s[k] = 1;\n"
        + "for k, v in m {\n    continue;\n}\n"
        + "while true {\n    break;\n}\n"
        + "spawn go();\n"
        + "return;"
    )


def test_if_let_and_else_if() -> None:
    source: Final = _in_function(
        "if let Option::Some(x) = (P { a }).b { go(); } else if c { stop(); } else { wait(); }"
    )
    assert _function_body(_format(source)) == (
        "if let Option::Some(x) = (P { a }).b {\n    go();\n} else if c {\n    stop();\n} else {\n    wait();\n}"
    )


# Comments (§2.2).


def test_comments_attach_to_the_next_declaration_statement_arm_field_or_variant() -> None:
    script: Final = _parse(
        "// a\nfunction f() {\n    // b\n    go();\n    match x {\n        // c\n        _ => 1,\n    }\n}\n"
        + "record R {\n    // d\n    x: Int,\n}\nenum E {\n    // e\n    A,\n}\n"
    )
    function, record, enum = script.items
    assert isinstance(function, ast.FunctionDeclaration)
    assert isinstance(record, ast.RecordDeclaration)
    assert isinstance(enum, ast.EnumDeclaration)
    assert [c.text for c in function.layout.comments_before] == ["// a"]
    (go,) = function.body.statements
    assert [c.text for c in go.layout.comments_before] == ["// b"]
    match: Final = function.body.value
    assert isinstance(match, ast.MatchExpression)
    assert [c.text for c in match.arms[0].layout.comments_before] == ["// c"]
    assert [c.text for c in record.fields[0].layout.comments_before] == ["// d"]
    assert [c.text for c in enum.variants[0].layout.comments_before] == ["// e"]


def test_comments_on_the_same_line_are_trailing_comments() -> None:
    script: Final = _parse("function f() {\n    go(); // a\n    stop(); /* b */ /* c */\n    1 // d\n}  // e\n")
    function: Final = script.items[0]
    assert isinstance(function, ast.FunctionDeclaration)
    assert [c.text for c in function.layout.comments_after] == ["// e"]
    go, stop = function.body.statements
    assert [c.text for c in go.layout.comments_after] == ["// a"]
    assert [c.text for c in stop.layout.comments_after] == ["/* b */", "/* c */"]
    assert [c.text for c in function.body.value_layout.comments_after] == ["// d"]
    assert _format(_in_function("go(); // a\nstop(); /* b */ /* c */\n1 // d")) == (
        "function f() {\n    go();  // a\n    stop();  /* b */ /* c */\n    1  // d\n}\n"
    )


def test_comments_before_a_closing_brace_belong_to_its_end() -> None:
    script: Final = _parse(
        "function f() {\n    go();\n    // a\n}\nrecord R {\n    x: Int,\n    // b\n}\n"
        + "function g() {\n    match x {\n        _ => 1,\n        // c\n    }\n}\n// d\n"
    )
    f, record, g = script.items
    assert isinstance(f, ast.FunctionDeclaration)
    assert isinstance(record, ast.RecordDeclaration)
    assert isinstance(g, ast.FunctionDeclaration)
    assert [c.text for c in f.body.end_comments] == ["// a"]
    assert [c.text for c in record.end_comments] == ["// b"]
    match_statement: Final = g.body.value
    assert isinstance(match_statement, ast.MatchExpression)
    assert [c.text for c in match_statement.end_comments] == ["// c"]
    assert [c.text for c in script.end_comments] == ["// d"]


def test_comments_inside_an_expression_move_before_its_statement() -> None:
    source: Final = _in_function('let x = f(a, // a\n    b /* b */);\nchat.send("{\n    x // c\n}");')
    assert _function_body(_format(source)) == '// a\n/* b */\nlet x = f(a, b);\n// c\nchat.send("{x}");'


def test_comments_in_nested_blocks_stay_in_them() -> None:
    source: Final = _in_function("xs.each(|x| {\n    // a\n    log(x);\n});")
    assert _function_body(_format(source)) == "xs.each(|x| {\n    // a\n    log(x);\n});"


def test_a_comment_forces_a_record_onto_several_lines() -> None:
    assert _format("record R { x: Int, // a\n y: Int }") == "record R {\n    x: Int,  // a\n    y: Int,\n}\n"
    assert _format("record R {} // a\nrecord S { /* b */ }") == "record R {}  // a\nrecord S {\n    /* b */\n}\n"


def test_empty_lines_around_comments_are_kept() -> None:
    source: Final = "// header\n\n\n// more\nfunction f() {\n    // a\n\n    go();\n}\n"
    assert _format(source) == "// header\n\n// more\nfunction f() {\n    // a\n\n    go();\n}\n"


def test_multi_line_block_comments_are_kept_as_written() -> None:
    source: Final = "function f() {\n    /* one\n       two */\n    go();\n}\n"
    assert _format(source) == source


@pytest.mark.parametrize(
    "source",
    [
        "function f() {\n    go(); // a\n\n    // b\n    stop();\n    // c\n}\n// d\n",
        "function f() { if c { a(); } /* a */ else { b(); } }",
        'function f() { let x = "{ { // a\n 1 } }"; }',
        "function f() { match x { /* a */ _ /* b */ => /* c */ 1 /* d */, /* e */ } }",
        "/* a */ function /* b */ f(/* c */) /* d */ {} /* e */",
        "enum E { A /* a */, B(x: /* b */ Int) }",
    ],
)
def test_odd_comment_positions_round_trip(source: str) -> None:
    printed: Final = _format(source)
    assert _format(printed) == printed
    assert _comment_texts(printed) == _comment_texts(source)
