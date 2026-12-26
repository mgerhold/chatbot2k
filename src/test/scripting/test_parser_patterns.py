"""Tests of the parser: patterns (spec §3.6) in `match` arms, `if let` and `let`."""

from typing import Final

import pytest

from chatbot2k.scripting import ast
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.diagnostics import DiagnosticCode
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.source import Position
from test.scripting.sexpr import sexpr


def _match(code: str) -> ast.MatchExpression:
    result: Final = parse(f"function f() {{ match v {{ {code} }} }}")
    assert result.diagnostics == (), result.diagnostics
    function: Final = result.script.items[0]
    assert isinstance(function, ast.FunctionDeclaration)
    assert isinstance(function.body.value, ast.MatchExpression)
    return function.body.value


def _pattern(code: str) -> ast.Pattern:
    """`code` parsed as the pattern of a `match` arm; fails if there are diagnostics."""
    return _match(f"{code} => 0,").arms[0].pattern


def _arm_diagnostics(code: str) -> tuple[Diagnostic, ...]:
    """The diagnostics of `match v { <code> => 0, _ => 1 }`; the arm starts at line 2, column 1."""
    return parse(f"function f() {{ match v {{\n{code} => 0,\n_ => 1 }} }}").diagnostics


def _single_arm_diagnostic(code: str) -> Diagnostic:
    diagnostics: Final = _arm_diagnostics(code)
    assert len(diagnostics) == 1, diagnostics
    return diagnostics[0]


@pytest.mark.parametrize(
    ("code", "tree"),
    [
        ("_", "_"),
        ("reason", "reason"),
        ("_unused", "_unused"),
        ("TtsResult::Played", "TtsResult::Played"),
        ("Trigger::Follow(event)", "(Trigger::Follow event)"),
        ("history.Kind::Raid", "history.Kind::Raid"),
        ("Option::Some(x)", "(Option::Some x)"),
        ("Option::None", "Option::None"),
        ("Mood::Excited(10, _)", "(Mood::Excited 10 _)"),
        ("Mood::Excited(7..=9, reason,)", "(Mood::Excited 7..=9 reason)"),
        ("Option::Some(Mood::Sad(r))", "(Option::Some (Mood::Sad r))"),
        ("0", "0"),
        ("-5", "-5"),
        ('"yes"', '"yes"'),
        ('"a\\tb"', '"a\tb"'),
        ("'C:\\path'", "'C:\\path'"),
        ("true", "true"),
        ("false", "false"),
        ("1..=5", "1..=5"),
        ("0..<10", "0..<10"),
        ("-10..<-1", "-10..<-1"),
        ("TtsResult::Blocked | TtsResult::Uncertain", "(| TtsResult::Blocked TtsResult::Uncertain)"),
        ("1 | 2 | 10..=20", "(| 1 2 10..=20)"),
        ("Option::Some(1 | 2)", "(Option::Some (| 1 2))"),
    ],
)
def test_pattern_forms(code: str, tree: str) -> None:
    assert sexpr(_pattern(code)) == tree


def test_variant_pattern_parts_and_span() -> None:
    pattern: Final = _pattern("history.Kind::Raid")
    assert isinstance(pattern, ast.VariantPattern)
    assert pattern.library is not None
    assert (pattern.library.text, pattern.enum.text, pattern.variant.text) == ("history", "Kind", "Raid")
    assert pattern.arguments is None
    assert (pattern.span.start.column, pattern.span.end.column) == (26, 44)


def test_range_pattern_parts() -> None:
    pattern: Final = _pattern("-3..<7")
    assert pattern == ast.RangePattern(low=-3, high=7, inclusive=False, low_text="3", high_text="7", span=pattern.span)
    assert (pattern.span.start.column, pattern.span.end.column) == (26, 32)


def test_string_pattern_kinds() -> None:
    normal: Final = _pattern('"x"')
    raw: Final = _pattern("'x'")
    assert isinstance(normal, ast.StringPattern)
    assert isinstance(raw, ast.StringPattern)
    assert (normal.raw, raw.raw) == (False, True)
    empty: Final = _pattern('""')
    assert isinstance(empty, ast.StringPattern)
    assert empty.value == ""


def test_the_spec_s_mood_match() -> None:
    match: Final = _match(
        """Mood::Happy => "yay",
        Mood::Sad(reason) => "sad: {reason}",
        Mood::Excited(10, _) => "beside myself",
        Mood::Excited(7..=9, reason) => "very excited: {reason}",
        Mood::Excited(_, reason) => "excited: {reason}","""
    )
    assert [sexpr(arm.pattern) for arm in match.arms] == [
        "Mood::Happy",
        "(Mood::Sad reason)",
        "(Mood::Excited 10 _)",
        "(Mood::Excited 7..=9 reason)",
        "(Mood::Excited _ reason)",
    ]


def test_patterns_in_if_let_and_let() -> None:
    result: Final = parse(
        """function f() {
    if let 1..=5 | 10 = n { go(); }
    let Trigger::Reward(redemption) = trigger;
    let _ = tts.say(line);
}"""
    )
    assert result.diagnostics == ()


# Errors (§3.6).


def test_none_isn_t_a_pattern() -> None:
    diagnostic: Final = _single_arm_diagnostic("none")
    assert diagnostic.code is DiagnosticCode.INVALID_PATTERN
    assert diagnostic.message == "`none` isn't a pattern: write `Option::None`"
    assert diagnostic.suggestion == "Option::None"
    assert (diagnostic.start, diagnostic.end) == (Position(2, 1), Position(2, 5))


@pytest.mark.parametrize("code", ["1.5", "-0.5", "1.0..=2.0"])
def test_float_literals_aren_t_patterns(code: str) -> None:
    diagnostic: Final = _single_arm_diagnostic(code)
    assert diagnostic.code is DiagnosticCode.INVALID_PATTERN
    assert diagnostic.message == "Float literals aren't patterns: only Int, String and Bool literals and Int ranges are"


def test_interpolated_strings_aren_t_patterns() -> None:
    diagnostic: Final = _single_arm_diagnostic('"hi {name}"')
    assert diagnostic.code is DiagnosticCode.INVALID_PATTERN
    assert diagnostic.message == "interpolated strings aren't patterns: match a plain string literal"
    assert (diagnostic.start, diagnostic.end) == (Position(2, 1), Position(2, 12))


@pytest.mark.parametrize("code", ["1 | b", "Option::Some(x) | Option::None", "Option::Some(1 | x)"])
def test_alternatives_can_t_bind_names(code: str) -> None:
    diagnostic: Final = _single_arm_diagnostic(code)
    assert diagnostic.code is DiagnosticCode.BINDING_IN_ALTERNATIVE
    name: Final = "b" if code.startswith("1") else "x"
    assert diagnostic.message == f"alternatives (`A | B`) can't bind names, but `{name}` would: use separate arms"


def test_alternatives_may_use_wildcards() -> None:
    assert sexpr(_pattern("Option::Some(_) | Option::None")) == "(| (Option::Some _) Option::None)"


def test_there_are_no_guards() -> None:
    diagnostic: Final = _single_arm_diagnostic("Option::Some(x) if x > 1")
    assert diagnostic.code is DiagnosticCode.MATCH_GUARD


def test_an_upper_camel_case_name_without_colon_colon_is_an_error() -> None:
    diagnostic: Final = _single_arm_diagnostic("Played")
    assert diagnostic.code is DiagnosticCode.UNQUALIFIED_VARIANT
    assert diagnostic.message == (
        "a bare `Played` isn't a pattern: write a variant qualified with its enum (`Enum::Played`), "
        + "or a binding in snake_case"
    )


def test_an_unqualified_variant_in_alternatives_is_reported_once() -> None:
    assert _single_arm_diagnostic("A::B | C").code is DiagnosticCode.UNQUALIFIED_VARIANT


def test_a_variant_pattern_without_fields_has_no_parentheses() -> None:
    assert _single_arm_diagnostic("Decision::Fulfill()").message == (
        "a variant pattern without fields has no parentheses: write `Decision::Fulfill`"
    )


@pytest.mark.parametrize(
    ("code", "message"),
    [
        ("5s", "expected a pattern, found `5s`"),
        ("1..", "expected `=>` after the pattern, found `..`"),
        ("1..=", "expected an Int in the pattern, found `=>`"),
        ("-x", "expected an Int in the pattern, found `x`"),
        ("(x)", "expected a pattern, found `(`"),
    ],
)
def test_malformed_patterns(code: str, message: str) -> None:
    assert _single_arm_diagnostic(code).message == message


@pytest.mark.parametrize("target", ["5", '"x"', "A::B | A::C", "1..=3"])
def test_let_takes_a_name_a_wildcard_or_a_variant(target: str) -> None:
    diagnostics: Final = parse(f"function f() {{\nlet {target} = x;\n}}").diagnostics
    assert len(diagnostics) == 1, diagnostics
    assert diagnostics[0].code is DiagnosticCode.INVALID_LET_TARGET
    assert diagnostics[0].message == (
        "`let` takes a name, `_` or a variant pattern (`let Enum::Variant(x) = …;`); match other patterns with "
        + "`match` or `if let`"
    )
