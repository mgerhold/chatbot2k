"""Tests of the naming rules (spec §2.3) and the reserved namespace names (§2.4, §6.1)."""

import pytest

from chatbot2k.scripting.checker.names import NameKind
from chatbot2k.scripting.checker.names import convert
from chatbot2k.scripting.checker.names import fits
from chatbot2k.scripting.diagnostics import DiagnosticCode
from test.scripting.checker_helpers import LIBRARY
from test.scripting.checker_helpers import clean
from test.scripting.checker_helpers import diagnostics
from test.scripting.checker_helpers import single_diagnostic

# The forms (§2.3 table).


@pytest.mark.parametrize(
    ("text", "kind", "expected"),
    [
        ("Int", NameKind.TYPE, True),
        ("TtsResult", NameKind.TYPE, True),
        ("TTSResult", NameKind.TYPE, True),  # Acronyms as words are style only.
        ("Entry2", NameKind.TYPE, True),
        ("entry", NameKind.TYPE, False),
        ("Tts_Result", NameKind.TYPE, False),
        ("_Entry", NameKind.TYPE, False),
        ("Played", NameKind.VARIANT, True),
        ("played", NameKind.VARIANT, False),
        ("MAX_LEN", NameKind.CONSTANT, True),
        ("QUESTIONS", NameKind.CONSTANT, True),
        ("MAX", NameKind.CONSTANT, True),
        ("MAX", NameKind.TYPE, True),  # Fits both forms: valid for both kinds.
        ("MAX__LEN", NameKind.CONSTANT, False),
        ("MAX_", NameKind.CONSTANT, False),
        ("MaxLen", NameKind.CONSTANT, False),
        ("points", NameKind.VALUE, True),
        ("show_card", NameKind.VALUE, True),
        ("_unused", NameKind.VALUE, True),
        ("_", NameKind.VALUE, True),
        ("x2", NameKind.VALUE, True),
        ("showCard", NameKind.VALUE, False),
        ("__x", NameKind.VALUE, False),
        ("show__card", NameKind.VALUE, False),
        ("show_card_", NameKind.VALUE, False),
        ("Points", NameKind.VALUE, False),
    ],
)
def test_forms(text: str, kind: NameKind, expected: bool) -> None:
    assert fits(text, kind) is expected


@pytest.mark.parametrize(
    ("text", "kind", "expected"),
    [
        ("questionEntry", NameKind.TYPE, "QuestionEntry"),
        ("question_entry", NameKind.TYPE, "QuestionEntry"),
        ("tts_result", NameKind.TYPE, "TtsResult"),
        ("_Entry", NameKind.TYPE, "Entry"),
        ("happy", NameKind.VARIANT, "Happy"),
        ("maxLen", NameKind.CONSTANT, "MAX_LEN"),
        ("max_len", NameKind.CONSTANT, "MAX_LEN"),
        ("MaxLen", NameKind.CONSTANT, "MAX_LEN"),
        ("showCard", NameKind.VALUE, "show_card"),
        ("ShowCard", NameKind.VALUE, "show_card"),
        ("TTSResult", NameKind.VALUE, "tts_result"),
        ("MAX_LEN", NameKind.VALUE, "max_len"),
        ("_unusedValue", NameKind.VALUE, "_unused_value"),
        ("__x", NameKind.VALUE, "_x"),
        ("_", NameKind.TYPE, None),
    ],
)
def test_conversions(text: str, kind: NameKind, expected: str | None) -> None:
    assert convert(text, kind) == expected


# Every kind of declaration is checked, with the converted name as the suggestion.


@pytest.mark.parametrize(
    ("source", "message", "suggestion"),
    [
        ("record questionEntry {}", "type names are UpperCamelCase: write `QuestionEntry`", "QuestionEntry"),
        ("enum mood { Happy }", "type names are UpperCamelCase: write `Mood`", "Mood"),
        ("enum Mood { happy }", "variant names are UpperCamelCase: write `Happy`", "Happy"),
        ("record Entry { userName: String }", "field names are snake_case: write `user_name`", "user_name"),
        ("enum Mood { Sad(Reason: String) }", "field names are snake_case: write `reason`", "reason"),
        ("const maxLen: Int = 5;", "constant names are SCREAMING_SNAKE_CASE: write `MAX_LEN`", "MAX_LEN"),
        ("function showCard() {}", "function names are snake_case: write `show_card`", "show_card"),
        ("store Points: Int = 0;", "store names are snake_case: write `points`", "points"),
        ("signal cardLeft;", "signal names are snake_case: write `card_left`", "card_left"),
        ("function f(Amount: Int) {}", "parameter names are snake_case: write `amount`", "amount"),
        ("function f() { let myCount = 1; }", "variable names are snake_case: write `my_count`", "my_count"),
        ("function f() { for Item in g() {} }\nfunction g() {}", "variable names are snake_case: write `item`", "item"),
        (
            "function f(m: Mood) { let Mood::Sad(myWhy) = m; }\nenum Mood { Sad(why: String) }",
            "variable names are snake_case: write `my_why`",
            "my_why",
        ),
        ("import eventHistory;", "library names are snake_case: write `event_history`", "event_history"),
        ("import timers as T;", "import alias names are snake_case: write `t`", "t"),
        (
            "record _Entry {}",
            "type names are UpperCamelCase (a leading `_` is only allowed on snake_case names): write `Entry`",
            "Entry",
        ),
    ],
)
def test_naming_errors(source: str, message: str, suggestion: str) -> None:
    diagnostic = single_diagnostic(source)
    assert diagnostic.code is DiagnosticCode.INVALID_NAME
    assert diagnostic.message == message
    assert diagnostic.suggestion == suggestion


def test_naming_error_points_at_the_name() -> None:
    diagnostic = single_diagnostic("function f() {}\nfunction showCard() {}")
    assert (diagnostic.line, diagnostic.column) == (2, 10)
    assert (diagnostic.end.line, diagnostic.end.column) == (2, 18)


def test_a_misnamed_declaration_is_still_declared() -> None:
    # Only the naming error, no follow-up "unknown" errors at the uses.
    found = diagnostics("record entry {}\nfunction f(e: entry) { g(); }\nfunction G() {}")
    codes = [DiagnosticCode.INVALID_NAME, DiagnosticCode.UNKNOWN_NAME, DiagnosticCode.INVALID_NAME]
    assert [d.code for d in found] == codes
    found = diagnostics("record entry {}\nfunction f(e: entry) { showCard(); }\nfunction showCard() {}")
    assert [d.code for d in found] == [DiagnosticCode.INVALID_NAME, DiagnosticCode.INVALID_NAME]


def test_valid_names() -> None:
    clean(
        """\
record TTSEntry { user_name: String, x2: Int }
enum Mood { Happy, Sad(reason: String) }
const MAX: Int = 3;
record MAX {}
store _unused_store: Int = 0;
signal card_left;
function show_card(_ignored: Int, _: String) {
    let _ = show_card;
    let _first = 1;
}
"""
    )


def test_wildcard_only_names_bindings() -> None:
    found = diagnostics("function _() {}\nstore _: Int = 0;\nrecord R { _: Int }")
    assert [d.message for d in found] == [
        "`_` alone is the wildcard and can't be read, so it can't name a function",
        "`_` alone is the wildcard and can't be read, so it can't name a store",
        "`_` alone is the wildcard and can't be read, so it can't name a field",
    ]
    clean("function f(_: Int, _: Int) { for _ in g() {} }\nfunction g() {}")


# Reserved namespace names.


@pytest.mark.parametrize(
    ("source", "what"),
    [
        ("function chat() {}", "a function"),
        ("store text: Int = 0;", "a store"),
        ("signal sound;", "a signal"),
        ("import timers as time;", "an import alias"),
        ("import tts;", "a library"),
        ("function f(random: Int) {}", "a parameter"),
        ("function f() { let users = 1; }", "a variable"),
        ("function f() { for run in g() {} }\nfunction g() {}", "a variable"),
        ("function f(o: Option<Int>) { let Option::Some(store) = o; }", "a variable"),
    ],
)
def test_namespace_names_are_refused(source: str, what: str) -> None:
    diagnostic = single_diagnostic(source)
    assert diagnostic.code is DiagnosticCode.RESERVED_NAME
    name = diagnostic.message.split("`")[1]
    assert diagnostic.message == (
        f"`{name}` is the name of a built-in namespace and can't be used as {what} name: choose another name"
    )


def test_namespace_names_are_allowed_as_fields() -> None:
    clean("record Entry { time: Timestamp, text: String }\nenum Said { Message(text: String, chat: Bool) }")


def test_built_in_type_names_are_refused() -> None:
    found = diagnostics("record User {}\nenum Option { A }\nrecord List {}\nrecord Int {}")
    assert [d.code for d in found] == [DiagnosticCode.RESERVED_NAME] * 4
    assert found[0].message == "`User` is a built-in type and can't be declared again: choose another name"


def test_trigger_is_reserved_in_scripts_with_triggers() -> None:
    diagnostic = single_diagnostic("enum Trigger { A }")
    assert diagnostic.code is DiagnosticCode.RESERVED_NAME
    assert diagnostic.message.startswith("`Trigger` is reserved in scripts with triggers")
    clean("enum Trigger { A }", LIBRARY)  # A library may use the name.
