"""The methods of built-in types (spec §6.4, PR 12): one test per row of the method tables, the runtime errors of the
methods, the pausing of higher-order methods and the regex literal check."""

import asyncio
import time
from typing import Final

import pytest

from chatbot2k.script_runs.budget import ExecutionBudget
from chatbot2k.script_runs.budget import step_budget_exceeded_message
from chatbot2k.scripting.builtins import pure_natives
from chatbot2k.scripting.catalogue.methods import METHODS as CATALOGUE_METHODS
from chatbot2k.scripting.catalogue.records import BUILTIN_ENUMS
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.script import check_script
from chatbot2k.scripting.checker.types import USER
from chatbot2k.scripting.compiler.program import CompiledScript
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.diagnostics import DiagnosticCode
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.runtime import regexes
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.runtime.run import HIGHER_ORDER_YIELD_ELEMENTS
from chatbot2k.scripting.runtime.values import NONE
from chatbot2k.scripting.runtime.values import Duration
from chatbot2k.scripting.runtime.values import Some
from chatbot2k.scripting.runtime.values import UserValue
from chatbot2k.scripting.runtime.values import record_class
from chatbot2k.scripting.runtime.values import variant_value
from test.scripting.fake_host import FakeHost
from test.scripting.fake_host import compiled_script
from test.scripting.fake_host import failure
from test.scripting.fake_host import run


def value_of(expression: str, type_: str = "Int", prelude: str = "") -> object:
    """The value of `expression` (of type `type_`), returned by a function."""
    return run(f"{prelude}export function f() ~> {type_} {{ {expression} }}\n", function="f")


def error_of(expression: str, type_: str = "Int") -> str:
    found: Final = failure(f"export function f() ~> {type_} {{ {expression} }}\n", function="f")
    return found.message


def diagnostics_of(source: str) -> tuple[Diagnostic, ...]:
    parsed: Final = parse(source)
    if parsed.diagnostics:
        raise AssertionError(parsed.diagnostics)
    return check_script(parsed.script, CheckContext.for_triggers([])).diagnostics


def test_every_method_of_the_catalogue_is_implemented() -> None:
    implemented: Final = set(pure_natives().methods)
    listed: Final = {
        (receiver, name)
        for receiver, table in CATALOGUE_METHODS.items()
        for name, method in table.items()
        if method.in_scripts  # `User.has_role` of role rules: `test_role_rules.py`.
    }
    assert implemented == listed


# `String`.


@pytest.mark.parametrize(("text", "expected"), [('"abc"', 3), ('""', 0), ('"äöü🎉"', 4)])
def test_string_length_counts_code_points(text: str, expected: int) -> None:
    assert value_of(f"{text}.length()") == expected


def test_string_is_empty() -> None:
    assert value_of('"".is_empty()', "Bool") is True
    assert value_of('" ".is_empty()', "Bool") is False


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ('"Hello".upper()', "HELLO"),
        ('"Hello".lower()', "hello"),
        ('"  a b  ".trim()', "a b"),
        ('"  a b  ".trim_start()', "a b  "),
        ('"  a b  ".trim_end()', "  a b"),
    ],
)
def test_string_case_and_trimming(expression: str, expected: str) -> None:
    assert value_of(expression, "String") == expected


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ('"hello world".contains("o w")', True),
        ('"hello".contains("x")', False),
        ('"hello".starts_with("he")', True),
        ('"hello".starts_with("lo")', False),
        ('"hello".ends_with("lo")', True),
        ('"hello".ends_with("he")', False),
    ],
)
def test_string_contains_starts_with_ends_with(expression: str, expected: bool) -> None:  # noqa: FBT001
    assert value_of(expression, "Bool") is expected


def test_string_replace_replaces_all_occurrences() -> None:
    assert value_of('"a-b-c".replace("-", "+")', "String") == "a+b+c"


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ('"  a  b\tc ".split()', ("a", "b", "c")),  # Default: whitespace runs, no empty parts.
        ('"a,b,,c".split(",")', ("a", "b", "", "c")),
        ('"".split()', ()),
    ],
)
def test_string_split(expression: str, expected: tuple[str, ...]) -> None:
    assert value_of(expression, "List<String>") == expected


def test_string_split_with_an_empty_separator_fails_the_run() -> None:
    assert error_of('"abc".split("")', "List<String>") == (
        "`split` needs a separator that isn't empty: use `chars()` to get the characters"
    )


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ('"hello".substring(1)', "ello"),
        ('"hello".substring(1, 3)', "el"),
        ('"hello".substring(-5, 99)', "hello"),  # Clamped like v1.
        ('"hello".substring(4, 2)', ""),
        ('"hello".substring(9)', ""),
    ],
)
def test_string_substring_is_clamped(expression: str, expected: str) -> None:
    assert value_of(expression, "String") == expected


@pytest.mark.parametrize(("index", "expected"), [("0", "h"), ("4", "o"), ("5", NONE), ("-1", NONE)])
def test_string_char_at(index: str, expected: object) -> None:
    assert value_of(f'"hello".char_at({index})', "String?") == expected


def test_string_chars() -> None:
    assert value_of('"a🎉b".chars()', "List<String>") == ("a", "🎉", "b")


@pytest.mark.parametrize(("part", "expected"), [('"l"', 2), ('"lo"', 3), ('"x"', NONE)])
def test_string_index_of(part: str, expected: object) -> None:
    assert value_of(f'"hello".index_of({part})', "Int?") == expected


def test_string_repeat() -> None:
    assert value_of('"ab".repeat(3)', "String") == "ababab"
    assert value_of('"ab".repeat(0)', "String") == ""


def test_string_repeat_counts_the_characters_before_building_them() -> None:
    assert error_of('"ab".repeat(1_000_000_000)', "String") == step_budget_exceeded_message(200_000)


@pytest.mark.parametrize(
    ("expression", "expected"),
    [('"order 66".matches("[0-9]+")', True), ('"no digits".matches("[0-9]+")', False), ('"Ab".matches("^a")', False)],
)
def test_string_matches_uses_re_search(expression: str, expected: bool) -> None:  # noqa: FBT001
    assert value_of(expression, "Bool") is expected


def test_string_matches_with_a_computed_invalid_regex_fails_the_run() -> None:
    message: Final = error_of('"x".matches("(" + "")', "Bool")
    assert message.startswith("`(` isn't a valid regular expression:")


def test_a_match_with_catastrophic_backtracking_is_stopped_by_the_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(regexes, "MATCH_TIMEOUT_SECONDS", 0.01)
    started: Final = time.monotonic()
    # `(a+)+$` is linear in the `regex` package for short inputs; `(a|aa)+$` still backtracks exponentially.
    assert error_of('"{"a".repeat(40)}b".matches("(a|aa)+$")', "Bool") == (
        "The pattern took too long to match (over 10 ms) and was stopped."
    )
    assert error_of('"{"a".repeat(5000)}b".matches("(a+)+$")', "Bool").startswith("The pattern took too long")
    assert time.monotonic() - started < 2


def test_regex_search_helper() -> None:
    assert regexes.search("^ab", "ABC", ignore_case=True)
    assert not regexes.search("^ab", "ABC")
    assert regexes.MATCH_TIMEOUT_SECONDS == 0.05
    with pytest.raises(ScriptFailure) as caught:
        regexes.search("(a|aa)+$", "a" * 40 + "b", timeout_seconds=0.01)
    assert caught.value.message == "The pattern took too long to match (over 10 ms) and was stopped."


def test_the_save_time_check_accepts_the_syntax_of_the_regex_package() -> None:
    # Possessive quantifiers and `\p{…}` exist in `regex` (and not in every Python's `re`).
    source: Final = "export function f(s: String) ~> Bool { s.matches('\\p{L}++') }\n"
    assert diagnostics_of(source) == ()
    assert value_of(""""Grüße".matches('^\\p{L}++$')""", "Bool") is True


def test_a_literal_regex_is_checked_when_saving() -> None:
    source: Final = 'export function f(s: String) ~> Bool { s.matches("(unclosed") }\n'
    found: Final = diagnostics_of(source)
    assert [d.code for d in found] == [DiagnosticCode.INVALID_REGEX]
    assert found[0].message.startswith("`(unclosed` isn't a valid regular expression: missing ) at position 9")
    assert (found[0].line, found[0].column) == (1, 50)


def test_literal_regexes_of_chat_waits_are_checked_when_saving() -> None:
    source: Final = """\
export function f() ~> Int {
    let a = chat.wait_regex("[a-", 5s);
    let b = chat.collect_regex("ok|fine", 5s);
    let c = chat.wait("[a-", 5s);
    (if a == none { 0 } else { 1 }) + b.length() + (if c == none { 0 } else { 1 })
}
"""
    found: Final = diagnostics_of(source)
    assert [(d.code, d.line) for d in found] == [(DiagnosticCode.INVALID_REGEX, 2)]


def test_there_is_no_indexing_of_strings() -> None:
    found: Final = diagnostics_of("export function f(s: String) ~> String { s[0] }\n")
    assert [d.code for d in found] == [DiagnosticCode.NOT_INDEXABLE]


# `Int` and `Float`.


@pytest.mark.parametrize(
    ("expression", "type_", "expected"),
    [("(-5).abs()", "Int", 5), ("(-2.5).abs()", "Float", 2.5), ("5.abs()", "Int", 5)],
)
def test_abs(expression: str, type_: str, expected: object) -> None:
    assert value_of(expression, type_) == expected


@pytest.mark.parametrize(
    ("expression", "type_", "expected"),
    [
        ("3.min(5)", "Int", 3),
        ("3.max(5)", "Int", 5),
        ("1.5.min(0.5)", "Float", 0.5),
        ("1.5.max(0.5)", "Float", 1.5),
    ],
)
def test_min_and_max(expression: str, type_: str, expected: object) -> None:
    assert value_of(expression, type_) == expected


@pytest.mark.parametrize(
    ("expression", "type_", "expected"),
    [
        ("15.clamp(1, 10)", "Int", 10),
        ("(-3).clamp(1, 10)", "Int", 1),
        ("5.clamp(1, 10)", "Int", 5),
        ("2.5.clamp(0.0, 1.0)", "Float", 1.0),
    ],
)
def test_clamp(expression: str, type_: str, expected: object) -> None:
    assert value_of(expression, type_) == expected


def test_int_pow() -> None:
    assert value_of("2.pow(10)") == 1024
    assert value_of("(-3).pow(3)") == -27
    assert value_of("5.pow(0)") == 1


def test_int_pow_with_a_negative_exponent_fails_the_run() -> None:
    assert error_of("2.pow(-1)") == "`pow` of a whole number needs an exponent ≥ 0, got -1"


def test_int_pow_beyond_the_int_limit_fails_the_run_without_computing_it() -> None:
    assert error_of("10.pow(1_000_000_000)").startswith("the result is too large")
    assert error_of("2.pow(4097)").startswith("the result is too large")
    assert value_of("2.pow(4096)") == 2**4096
    assert value_of("1.pow(1_000_000_000)") == 1


def test_float_pow() -> None:
    assert value_of("2.0.pow(0.5)", "Float") == 2.0**0.5
    assert error_of("(-8.0).pow(0.5)", "Float") == "the result isn't a finite number (it's NaN or infinite)"
    assert error_of("10.0.pow(400.0)", "Float") == "the result isn't a finite number (it's NaN or infinite)"


def test_sqrt() -> None:
    assert value_of("16.0.sqrt()", "Float") == 4.0
    assert error_of("(-1.0).sqrt()", "Float") == "`sqrt` of a negative number (-1.0)"


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("2.5.round()", 2),  # Half to even, like Python.
        ("3.5.round()", 4),
        ("(-2.7).round()", -3),
        ("2.7.floor()", 2),
        ("(-2.2).floor()", -3),
        ("2.2.ceil()", 3),
        ("(-2.7).ceil()", -2),
    ],
)
def test_round_floor_ceil(expression: str, expected: int) -> None:
    assert value_of(expression) == expected


@pytest.mark.parametrize(
    ("expression", "expected"),
    [("3.14159.to_fixed(2)", "3.14"), ("2.0.to_fixed(0)", "2"), ("0.5.to_fixed(3)", "0.500")],
)
def test_to_fixed(expression: str, expected: str) -> None:
    assert value_of(expression, "String") == expected


def test_to_fixed_with_negative_digits_fails_the_run() -> None:
    assert error_of("1.0.to_fixed(-1)", "String") == "`to_fixed` needs a number of decimals ≥ 0, got -1"


# `Duration` and `Timestamp`.


def test_duration_total_ms() -> None:
    assert value_of("(1m + 500ms).total_ms()") == 60_500


def test_duration_total_seconds() -> None:
    assert value_of("1500ms.total_seconds()", "Float") == 1.5


def test_timestamp_format_uses_strftime_in_utc() -> None:
    assert value_of('time.now().format("%Y-%m-%d %H:%M")', "String") == "2025-12-25 14:03"


def test_timestamp_format_outside_the_supported_years_fails_the_run() -> None:
    assert error_of('time.from_unix(1_000_000_000_000).format("%Y")', "String") == (
        "the time is outside the years 1 to 9999 and can't be formatted"
    )


def test_timestamp_unix() -> None:
    assert value_of("time.now().unix()") == 1_766_671_387
    assert value_of("time.from_unix(42).unix()") == 42


# `List<T>`.


def test_list_length_and_is_empty() -> None:
    assert value_of("[1, 2, 3].length()") == 3
    assert value_of("[1].is_empty()", "Bool") is False
    assert value_of("let xs: List<Int> = []; xs.is_empty()", "Bool") is True


def test_list_index() -> None:
    assert value_of("[10, 20, 30][1]") == 20
    assert error_of("[10, 20][2]") == "the index 2 is outside the list (length 2)"


@pytest.mark.parametrize(("index", "expected"), [("0", 10), ("1", 20), ("2", NONE), ("-1", NONE)])
def test_list_get(index: str, expected: object) -> None:
    assert value_of(f"[10, 20].get({index})", "Int?") == expected


def test_list_first_and_last() -> None:
    assert value_of("[1, 2, 3].first()", "Int?") == 1
    assert value_of("[1, 2, 3].last()", "Int?") == 3
    assert value_of("let xs: List<Int> = []; xs.first()", "Int?") is NONE
    assert value_of("let xs: List<Int> = []; xs.last()", "Int?") is NONE
    # An element that is an option itself is boxed: `Some(none)` isn't `none`.
    assert value_of("let xs: List<Int?> = [none]; xs.first()", "Option<Option<Int>>") == Some(NONE)


def test_list_contains_and_index_of() -> None:
    assert value_of('["a", "b"].contains("b")', "Bool") is True
    assert value_of('["a", "b"].contains("c")', "Bool") is False
    assert value_of('["a", "b", "b"].index_of("b")', "Int?") == 1
    assert value_of('["a"].index_of("c")', "Int?") is NONE
    assert value_of("[[1], [2]].index_of([2])", "Int?") == 1  # Structural equality (§4.8.1).


def test_list_map() -> None:
    assert value_of("[1, 2, 3].map(|x| x * 2)", "List<Int>") == (2, 4, 6)
    assert value_of('[1, 2].map(|x| "{x}")', "List<String>") == ("1", "2")


def test_list_filter() -> None:
    assert value_of("[1, 2, 3, 4].filter(|x| x % 2 == 0)", "List<Int>") == (2, 4)


def test_list_fold() -> None:
    assert value_of("[1, 2, 3].fold(10, |acc, x| acc + x)") == 16
    assert value_of('["a", "b"].fold("", |acc, s| acc + s)', "String") == "ab"


def test_list_any_and_all() -> None:
    assert value_of("[1, 2, 3].any(|x| x > 2)", "Bool") is True
    assert value_of("[1, 2, 3].any(|x| x > 3)", "Bool") is False
    assert value_of("[1, 2, 3].all(|x| x > 0)", "Bool") is True
    assert value_of("[1, 2, 3].all(|x| x > 1)", "Bool") is False
    assert value_of("let xs: List<Int> = []; xs.all(|x| x > 1)", "Bool") is True


def test_list_any_stops_at_the_first_match() -> None:
    assert value_of("[1, 0].any(|x| 10 / x == 10)", "Bool") is True


def test_list_find() -> None:
    assert value_of("[1, 5, 7].find(|x| x > 3)", "Int?") == 5
    assert value_of("[1].find(|x| x > 3)", "Int?") is NONE


def test_list_count() -> None:
    assert value_of("[1, 5, 7].count(|x| x > 3)") == 2


def test_list_sort() -> None:
    assert value_of("[3, 1, 2].sort()", "List<Int>") == (1, 2, 3)
    assert value_of('["b", "B", "a"].sort()', "List<String>") == ("B", "a", "b")  # By code point.
    assert value_of("[2s, 500ms].sort()", "List<Duration>") == (Duration(500), Duration(2000))
    assert value_of("[1.5, -0.5].sort()", "List<Float>") == (-0.5, 1.5)


def test_sort_of_an_unordered_type_is_an_error() -> None:
    found: Final = diagnostics_of("export function f() ~> List<Bool> { [true, false].sort() }\n")
    assert [d.code for d in found] == [DiagnosticCode.TYPE_BOUND]


_ENTRIES: Final = """\
record Entry { name: String, amount: Int }
"""


def test_list_sort_by_is_stable() -> None:
    expression: Final = (
        '[Entry { name: "a", amount: 2 }, Entry { name: "b", amount: 1 }, Entry { name: "c", amount: 2 }]'
        + '.sort_by(|x, y| x.amount < y.amount).map(|e| e.name).join(",")'
    )
    assert value_of(expression, "String", _ENTRIES) == "b,a,c"
    assert value_of("[5, 3, 9, 1, 4].sort_by(|a, b| a > b)", "List<Int>") == (9, 5, 4, 3, 1)


def test_list_sort_by_key() -> None:
    expression: Final = (
        '[Entry { name: "a", amount: 2 }, Entry { name: "b", amount: 1 }, Entry { name: "c", amount: 2 }]'
        + '.sort_by_key(|e| e.amount).map(|e| e.name).join(",")'
    )
    assert value_of(expression, "String", _ENTRIES) == "b,a,c"


def test_list_reverse() -> None:
    assert value_of("[1, 2, 3].reverse()", "List<Int>") == (3, 2, 1)


def test_list_take_and_skip() -> None:
    assert value_of("[1, 2, 3].take(2)", "List<Int>") == (1, 2)
    assert value_of("[1, 2, 3].take(9)", "List<Int>") == (1, 2, 3)
    assert value_of("[1, 2, 3].take(-1)", "List<Int>") == ()
    assert value_of("[1, 2, 3].skip(2)", "List<Int>") == (3,)
    assert value_of("[1, 2, 3].skip(-1)", "List<Int>") == (1, 2, 3)


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("[1, 2, 3, 4].slice(1)", (2, 3, 4)),
        ("[1, 2, 3, 4].slice(1, 3)", (2, 3)),
        ("[1, 2, 3, 4].slice(-2, 99)", (1, 2, 3, 4)),
        ("[1, 2, 3, 4].slice(3, 1)", ()),
    ],
)
def test_list_slice_is_clamped(expression: str, expected: tuple[int, ...]) -> None:
    assert value_of(expression, "List<Int>") == expected


def test_list_with() -> None:
    assert value_of("[1, 2, 3].with(1, 9)", "List<Int>") == (1, 9, 3)
    assert error_of("[1, 2, 3].with(3, 9)", "List<Int>") == "the index 3 is outside the list (length 3)"


def test_list_join() -> None:
    assert value_of('["a", "b", "c"].join()', "String") == "abc"
    assert value_of('["a", "b", "c"].join(", ")', "String") == "a, b, c"


def test_join_of_a_list_of_numbers_is_an_error() -> None:
    found: Final = diagnostics_of('export function f() ~> String { [1, 2].join(", ") }\n')
    assert [d.code for d in found] == [DiagnosticCode.TYPE_BOUND]


def test_list_sum() -> None:
    assert value_of("[1, 2, 3].sum()") == 6
    assert value_of("[0.5, 0.25].sum()", "Float") == 0.75
    assert value_of("let xs: List<Int> = []; xs.sum()") == 0
    empty_floats: Final = value_of("let xs: List<Float> = []; xs.sum()", "Float")
    assert empty_floats == 0.0 and isinstance(empty_floats, float)


def test_list_min_and_max() -> None:
    assert value_of("[3, 1, 2].min()", "Int?") == 1
    assert value_of("[3, 1, 2].max()", "Int?") == 3
    assert value_of('["b", "a"].min()', "String?") == "a"
    assert value_of("let xs: List<Int> = []; xs.max()", "Int?") is NONE


def test_list_distinct() -> None:
    assert value_of("[3, 1, 3, 2, 1].distinct()", "List<Int>") == (3, 1, 2)
    assert value_of('[["a": 1], ["a": 1], [:]].distinct().length()') == 2  # Maps compare by value, too.


# `Map<K, V>`.


def test_map_length_and_is_empty() -> None:
    assert value_of('["a": 1, "b": 2].length()') == 2
    assert value_of("let m: Map<String, Int> = [:]; m.is_empty()", "Bool") is True


def test_map_index() -> None:
    assert value_of('["a": 1]["a"]') == 1
    assert error_of('["a": 1]["b"]') == 'the map has no key "b" (`m.get(key)` gives `none` for a missing key)'


def test_map_get() -> None:
    assert value_of('["a": 1].get("a")', "Int?") == 1
    assert value_of('["a": 1].get("b")', "Int?") is NONE
    assert value_of('["a": 1].get("b") ?? 7') == 7  # v2's `get(m, k, default)`.


def test_map_has() -> None:
    assert value_of('["a": 1].has("a")', "Bool") is True
    assert value_of('["a": 1].has("b")', "Bool") is False


def test_map_keys_and_values_in_insertion_order() -> None:
    assert value_of('["b": 1, "a": 2].keys()', "List<String>") == ("b", "a")
    assert value_of('["b": 1, "a": 2].values()', "List<Int>") == (1, 2)


def test_map_with_inserts_or_replaces_and_keeps_the_position() -> None:
    assert value_of('["a": 1, "b": 2].with("a", 9).keys()', "List<String>") == ("a", "b")
    assert value_of('["a": 1, "b": 2].with("a", 9)["a"]') == 9
    assert value_of('["a": 1].with("c", 3).keys()', "List<String>") == ("a", "c")


def test_map_without() -> None:
    assert value_of('["a": 1, "b": 2].without("a").keys()', "List<String>") == ("b",)
    assert value_of('["a": 1].without("x").length()') == 1


def test_map_map_values() -> None:
    assert value_of('["a": 1, "b": 2].map_values(|v| v * 10)', "Map<String, Int>") == {"a": 10, "b": 20}


def test_map_filter() -> None:
    assert value_of('["a": 1, "b": 2, "c": 3].filter(|k, v| k != "a" and v < 3)', "Map<String, Int>") == {"b": 2}


def test_maps_with_enum_keys() -> None:
    assert value_of("[Platform::Twitch: 1, Platform::Discord: 2].get(Platform::Discord)", "Int?") == 2


# `Option<T>`.


def test_option_is_some_and_is_none() -> None:
    assert value_of("let x: Int? = 3; x.is_some()", "Bool") is True
    assert value_of("let x: Int? = none; x.is_some()", "Bool") is False
    assert value_of("let x: Int? = none; x.is_none()", "Bool") is True


def test_option_unwrap_or() -> None:
    assert value_of("let x: Int? = 3; x.unwrap_or(0)") == 3
    assert value_of("let x: Int? = none; x.unwrap_or(0)") == 0


def test_option_unwrap() -> None:
    assert value_of("let x: Int? = 3; x.unwrap()") == 3
    assert value_of("let x: Option<Option<Int>> = Option::Some(none); x.unwrap()", "Int?") is NONE
    assert error_of("let x: Int? = none; x.unwrap()") == "`unwrap()` on `none`"


def test_option_map() -> None:
    assert value_of("let x: Int? = 3; x.map(|n| n + 1)", "Int?") == 4
    assert value_of("let x: Int? = none; x.map(|n| n + 1)", "Int?") is NONE


# `Range`.


def test_range_contains() -> None:
    assert value_of("(0..<10).contains(9)", "Bool") is True
    assert value_of("(0..<10).contains(10)", "Bool") is False
    assert value_of("(0..=10).contains(10)", "Bool") is True


def test_range_length() -> None:
    assert value_of("(0..<10).length()") == 10
    assert value_of("(1..=5).length()") == 5
    assert value_of("(5..=1).length()") == 0  # Empty (§4.6).
    assert value_of("(0..<2.pow(100)).length()") == 2**100


def test_range_to_list() -> None:
    assert value_of("(1..=3).to_list()", "List<Int>") == (1, 2, 3)
    assert value_of("(3..=1).to_list()", "List<Int>") == ()


def test_range_rev() -> None:
    assert value_of("(1..=5).rev()", "List<Int>") == (5, 4, 3, 2, 1)


def test_a_huge_range_to_list_fails_on_the_step_budget() -> None:
    assert error_of("(0..<1_000_000_000).to_list()", "List<Int>") == step_budget_exceeded_message(200_000)


# `User`.


def user(level: str) -> UserValue:
    platform: Final = variant_value(BUILTIN_ENUMS["Platform"], "Twitch")
    fields: Final = ("twitch:1", platform, "1", "cozy__wolf", "Cozy_Wolf", variant_value(BUILTIN_ENUMS["Level"], level))
    created: Final = record_class(USER)(fields)
    if not isinstance(created, UserValue):
        raise AssertionError
    return created


_USER_METHODS: Final = """\
export function f(u: User) ~> String {
    "{u.is_moderator()} {u.is_vip()} {u.is_broadcaster()} "
        + "{u.has_level(Level::Regular)} {u.has_level(Level::Vip)} {u.has_level(Level::Moderator)} "
        + "{u.has_level(Level::Broadcaster)}"
}
"""


@pytest.mark.parametrize(
    ("level", "expected"),
    [
        ("Regular", "false false false true false false false"),
        ("Vip", "false true false true true false false"),
        ("Moderator", "true false false true true true false"),
        ("Broadcaster", "true false true true true true true"),
    ],
)
def test_user_methods(level: str, expected: str) -> None:
    assert run(_USER_METHODS, [user(level)], function="f") == expected


def test_user_fields() -> None:
    source: Final = 'export function f(u: User) ~> String { "{u.name} {u.login} {u.key}" }\n'
    assert run(source, [user("Regular")], function="f") == "Cozy_Wolf cozy__wolf twitch:1"


# Lambdas: steps, purity and pausing.


def test_lambdas_and_elements_count_as_steps() -> None:
    host: Final = FakeHost()
    script: Final = compiled_script("function main() { let _ = (1..=10).to_list().filter(|x| x > 5); }", host)
    state: Final = host.run()
    asyncio.run(script.run(state))
    # The statement, 10 elements created by `to_list`, 10 visited by `filter` and 10 lambda calls.
    assert state.steps == 1 + 10 + 10 + 10


def test_sort_by_counts_each_comparison() -> None:
    host: Final = FakeHost()
    script: Final = compiled_script("function main() { let _ = [2, 1].sort_by(|a, b| a < b); }", host)
    state: Final = host.run()
    asyncio.run(script.run(state))
    assert state.steps == 1 + 1 + 1  # The statement, one comparison and its lambda call.


def test_the_step_budget_ends_a_long_lambda_chain() -> None:
    script: Final = compiled_script("function main() { let _ = (1..=1_000).to_list().map(|x| x * 2); }")
    with pytest.raises(ScriptFailure) as caught:
        asyncio.run(script.run(FakeHost().run(budget=ExecutionBudget(max_steps=1_500))))
    assert caught.value.message == step_budget_exceeded_message(1_500)


def test_a_lambda_with_an_effect_is_an_error() -> None:
    found: Final = diagnostics_of('export function f() ~> List<Int> { [1].map(|x| { chat.send("x"); x }) }\n')
    assert DiagnosticCode.IMPURE_LAMBDA in [d.code for d in found]


def test_higher_order_methods_pause_in_async_code() -> None:
    elements: Final = HIGHER_ORDER_YIELD_ELEMENTS * 10
    script: Final = compiled_script(
        f"function main() {{ let _ = (1..={elements}).to_list().map(|x| x * 2).filter(|x| x > 0); }}"
    )
    assert script.functions["main"].suspends  # `map` and `filter` are yield points.
    assert ticks_during(script) >= 2 * 9  # Each of the two calls pauses 9 times.


def ticks_during(script: CompiledScript) -> int:
    """How often another task ran while `main` of `script` ran."""
    ticks: list[int] = []

    async def main() -> None:
        async def ticker() -> None:
            while True:
                ticks.append(1)
                await asyncio.sleep(0)

        task = asyncio.create_task(ticker())
        await asyncio.sleep(0)
        ticks.clear()
        await script.run(FakeHost().run())
        task.cancel()

    asyncio.run(main())
    return len(ticks)


@pytest.mark.parametrize(
    "call",
    [
        "map(|x| x)",
        "filter(|x| x > 0)",
        "fold(0, |a, x| a + x)",
        "any(|x| x < 0)",
        "all(|x| x > 0)",
        "find(|x| x < 0)",
        "count(|x| x > 0)",
        "sort_by(|a, b| a > b)",
        "sort_by_key(|x| -x)",
    ],
)
def test_every_higher_order_list_method_pauses(call: str) -> None:
    elements: Final = HIGHER_ORDER_YIELD_ELEMENTS * 3
    script: Final = compiled_script(f"function main() {{ let _ = (1..={elements}).to_list().{call}; }}")
    assert ticks_during(script) >= 2


@pytest.mark.parametrize("call", ["map_values(|v| v)", "filter(|k, v| k > v)"])
def test_higher_order_map_methods_pause(call: str) -> None:
    elements: Final = HIGHER_ORDER_YIELD_ELEMENTS * 3
    source: Final = f"""\
function main() {{
    let empty: Map<Int, Int> = [:];
    let m = (1..={elements}).to_list().fold(empty, |m, x| m.with(x, x));
    let _ = m.{call};
}}
"""
    assert ticks_during(compiled_script(source)) >= 2 + 2  # `fold` and the map method, each over 300 elements.


def test_higher_order_methods_in_lambdas_and_constants_run_synchronously() -> None:
    source: Final = """\
const DOUBLED: List<Int> = [1, 2, 3].map(|x| x * 2);
export function f() ~> Int { [[1, 2], [3]].map(|xs| xs.map(|x| x + 1).sum()).sum() + DOUBLED.sum() }
"""
    script: Final = compiled_script(source)
    assert script.constants["DOUBLED"] == (2, 4, 6)
    assert asyncio.run(script.run(FakeHost().run(), function="f")) == 9 + 12
