"""Exhaustiveness, unreachable arms and irrefutable `let` (spec §3.6, §4.9)."""

from typing import Final

import pytest

from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.diagnostics import DiagnosticCode
from test.scripting import spec_examples
from test.scripting.checker_helpers import script_error
from test.scripting.checker_helpers import script_errors

C: Final = DiagnosticCode

_PRELUDE: Final = """\
enum Mood { Happy, Sad(reason: String), Excited(level: Int, reason: String) }
enum Color { Red, Green, Blue }
record Entry { user: String, amount: Int }
"""

_PARAMETERS: Final = (
    "n: Int, s: String, b: Bool, f: Float, mood: Mood, color: Color, maybe: Int?, e: Entry, t: TtsResult"
)


def _snippet(body: str) -> str:
    return f"{_PRELUDE}\nfunction main() {{}}\n\nfunction f({_PARAMETERS}) {{\n{body}\n}}\n"


def errors(body: str) -> list[tuple[DiagnosticCode, str]]:
    return script_errors(_snippet(body))


def error(body: str) -> tuple[DiagnosticCode, str]:
    return script_error(_snippet(body))


def ok(body: str) -> None:
    assert errors(body) == []


def _match(scrutinee: str, *arms: str) -> str:
    return f"match {scrutinee} {{\n" + "".join(f'    {arm} => log("x"),\n' for arm in arms) + "}"


# Exhaustiveness (§4.9).


def test_the_enum_example_is_exhaustive_and_every_arm_reachable() -> None:
    assert script_errors(spec_examples.ENUMS, [TriggerKind.COMMAND]) == []


def test_every_variant_of_an_enum_is_needed() -> None:
    assert error(_match("color", "Color::Red", "Color::Green")) == (
        C.NON_EXHAUSTIVE_MATCH,
        "this `match` doesn't cover every `Color`: `Color::Blue` is missing (add an arm for it, or a final `_` arm)",
    )
    ok(_match("color", "Color::Red", "Color::Green", "Color::Blue"))
    ok(_match("color", "Color::Red", "_"))


def test_a_missing_variant_with_data_is_shown_with_placeholders() -> None:
    assert error(_match("mood", "Mood::Happy", "Mood::Sad(_)", "Mood::Excited(10, _)")) == (
        C.NON_EXHAUSTIVE_MATCH,
        "this `match` doesn't cover every `Mood`: `Mood::Excited(_, _)` is missing (add an arm for it, or a final "
        + "`_` arm)",
    )


def test_nested_patterns_count() -> None:
    ok(_match("mood", "Mood::Happy", 'Mood::Sad("rain")', "Mood::Sad(_)", "Mood::Excited(_, _)"))
    assert error(_match("mood", "Mood::Happy", 'Mood::Sad("rain")', "Mood::Excited(_, _)"))[0] is (
        C.NON_EXHAUSTIVE_MATCH
    )


def test_option_needs_some_and_none() -> None:
    assert error(_match("maybe", "Option::Some(x)")) == (
        C.NON_EXHAUSTIVE_MATCH,
        "this `match` doesn't cover every `Int?`: `Option::None` is missing (add an arm for it, or a final `_` arm)",
    )
    ok(_match("maybe", "Option::Some(x)", "Option::None"))
    assert error(_match("maybe", "Option::Some(1)", "Option::None"))[1].startswith(
        "this `match` doesn't cover every `Int?`: `Option::Some(_)` is missing"
    )


def test_bool_needs_true_and_false() -> None:
    assert error(_match("b", "true")) == (
        C.NON_EXHAUSTIVE_MATCH,
        "this `match` doesn't cover every `Bool`: `false` is missing (add an arm for it, or a final `_` arm)",
    )
    ok(_match("b", "true", "false"))


def test_built_in_enums_are_known() -> None:
    assert error(_match("t", "TtsResult::Played"))[1].startswith(
        "this `match` doesn't cover every `TtsResult`: `TtsResult::Failed` is missing"
    )


def test_the_trigger_enum_must_be_covered() -> None:
    source: Final = "function main(trigger: Trigger) {\n" + _match("trigger", "Trigger::Follow(e)") + "\n}\n"
    assert script_error(source, [TriggerKind.FOLLOW, TriggerKind.RAID]) == (
        C.NON_EXHAUSTIVE_MATCH,
        "this `match` doesn't cover every `Trigger`: `Trigger::Raid(_)` is missing (add an arm for it, or a final "
        + "`_` arm)",
    )


@pytest.mark.parametrize(
    ("scrutinee", "arms"),
    [
        ("n", ("0", "1..=9")),
        ("s", ('"a"', '"b"')),
        ("f", ("x",)),  # A binding is enough.
        ("e", ("_",)),
    ],
)
def test_open_types_need_a_final_wildcard_or_binding(scrutinee: str, arms: tuple[str, ...]) -> None:
    if arms in (("x",), ("_",)):
        ok(_match(scrutinee, *arms))
        return
    assert error(_match(scrutinee, *arms))[1].endswith("add a final `_` or binding arm")
    ok(_match(scrutinee, *arms, "_"))


# Unreachable patterns (§4.9).


def test_an_arm_after_a_wildcard_is_unreachable() -> None:
    assert error(_match("color", "_", "Color::Red")) == (
        C.UNREACHABLE_PATTERN,
        "unreachable pattern: the arms before it already match every value it matches",
    )


def test_a_repeated_variant_is_unreachable() -> None:
    assert error(_match("color", "Color::Red", "Color::Red", "_"))[0] is C.UNREACHABLE_PATTERN


def test_an_arm_after_all_variants_is_unreachable() -> None:
    assert error(_match("b", "true", "false", "_"))[0] is C.UNREACHABLE_PATTERN


def test_int_literals_and_ranges_take_part() -> None:
    # The spec's example (§4.9): `5` is covered by `0..=9`.
    assert error(_match("n", "0..=9", "5", "_"))[0] is C.UNREACHABLE_PATTERN
    assert error(_match("n", "0..<5", "5..=9", "3..=7", "_"))[0] is C.UNREACHABLE_PATTERN
    ok(_match("n", "0..<5", "3..=7", "-3", "_"))
    ok(_match("n", "5", "0..=9", "_"))


def test_an_empty_range_never_matches() -> None:
    assert error(_match("n", "5..=1", "_"))[0] is C.UNREACHABLE_PATTERN


def test_string_literals_take_part() -> None:
    assert error(_match("s", '"a"', "'a'", "_"))[0] is C.UNREACHABLE_PATTERN


def test_nested_patterns_take_part() -> None:
    assert error(_match("mood", "Mood::Excited(_, _)", "Mood::Excited(10, _)", "_"))[0] is C.UNREACHABLE_PATTERN
    assert error(_match("maybe", "Option::Some(_)", "Option::Some(1)", "Option::None"))[0] is C.UNREACHABLE_PATTERN


def test_an_alternative_covered_by_earlier_arms_is_unreachable() -> None:
    assert error(_match("color", "Color::Red", "Color::Red | Color::Green", "Color::Blue")) == (
        C.UNREACHABLE_PATTERN,
        "unreachable pattern: the arms and alternatives before it already match every value it matches",
    )
    assert error(_match("color", "Color::Red | Color::Red", "_"))[0] is C.UNREACHABLE_PATTERN
    ok(_match("color", "Color::Red | Color::Green", "Color::Blue"))


def test_unreachable_arms_in_match_statements_and_values() -> None:
    assert error('let x = match n {\n    _ => 1,\n    0 => 2,\n};\nlog("{x}");')[0] is C.UNREACHABLE_PATTERN


def test_patterns_with_type_errors_arent_checked_again() -> None:
    assert [code for code, _ in errors(_match("color", "Mood::Happy"))] == [C.PATTERN_TYPE]


# Irrefutable `let` (§4.9, §5.2).


def test_let_with_the_only_variant_is_allowed() -> None:
    assert script_errors(spec_examples.TTS_REWARD, [TriggerKind.REWARD]) == []


def test_let_with_a_variant_pattern_must_be_irrefutable() -> None:
    source: Final = (
        'function main(trigger: Trigger) {\n    let Trigger::Follow(e) = trigger;\n    log("{e.user}");\n}\n'
    )
    assert script_error(source, [TriggerKind.FOLLOW, TriggerKind.RAID]) == (
        C.REFUTABLE_LET,
        "`let` needs a pattern that always matches, but `Trigger::Raid(_)` doesn't match it: use `match` or `if let`",
    )
    assert script_errors(source, [TriggerKind.FOLLOW]) == []


def test_let_with_a_nested_refutable_pattern() -> None:
    assert error('let Option::Some(x) = maybe;\nlog("{x}");')[0] is C.REFUTABLE_LET
    assert error('let Mood::Sad("x") = mood;')[0] is C.REFUTABLE_LET


# Pattern syntax rules that the parser checks (§3.6).


def test_alternatives_may_not_bind_names() -> None:
    from chatbot2k.scripting.parser import parse  # noqa: PLC0415

    found: Final = parse(_snippet(_match("mood", "Mood::Sad(r) | Mood::Excited(_, r)", "_"))).diagnostics
    assert {d.code for d in found} == {C.BINDING_IN_ALTERNATIVE}
