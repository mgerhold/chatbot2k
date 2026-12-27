"""Tests of the rules of `main` (spec §5.1, §5.2, §5.4, §6.5): who declares it, its return type per trigger kinds, the
`Trigger` parameter, command argument types and bounded types."""

from typing import Final

import pytest

from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.declarations import LibraryInterface
from chatbot2k.scripting.checker.types import STRING
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.checker.types import Field
from chatbot2k.scripting.checker.types import Variant
from chatbot2k.scripting.diagnostics import DiagnosticCode
from test.scripting.checker_helpers import script_error
from test.scripting.checker_helpers import script_errors

C: Final = DiagnosticCode
K: Final = TriggerKind

_DECLARATIONS: Final = """\
enum Color { Red, Green }
enum Mood { Happy, Sad(reason: String) }
record Entry { amount: Int }
const MAX: Int = 100;
const RATIO: Float = 0.5;
store count: Int = 0;
"""


def _main(signature: str, body: str = "") -> str:
    return f"{_DECLARATIONS}function main({signature}) {{{body}}}\n"


# Who declares `main` (§5.1).


def test_a_script_with_triggers_needs_main() -> None:
    assert script_error("function helper() {}\n") == (
        C.MISSING_MAIN,
        "a script with triggers needs `function main(…)`, its entry point",
    )


def test_a_library_cant_declare_main() -> None:
    assert script_error("function main() {}\n", []) == (
        C.MAIN_IN_LIBRARY,
        "a library (a script without triggers) can't declare `main`: add a trigger in the settings, or rename the "
        + "function",
    )


def test_a_library_needs_no_main() -> None:
    assert script_errors("export function helper() {}\n", []) == []


# The return type (§5.2, §6.5).


def test_a_reward_main_returns_a_decision() -> None:
    source: Final = "function main() ~> Decision {\n    Decision::Fulfill\n}\n"
    assert script_errors(source, [K.REWARD]) == []


def test_a_reward_main_without_return_type() -> None:
    assert script_error("function main(trigger: Trigger) {}\n", [K.REWARD]) == (
        C.MAIN_SIGNATURE,
        "the `main` of a reward script returns the redemption's decision: "
        + "`function main(trigger: Trigger) ~> Decision`",
    )


def test_a_reward_main_with_another_return_type() -> None:
    assert script_error("function main() ~> Int {\n    1\n}\n", [K.REWARD]) == (
        C.MAIN_SIGNATURE,
        "the `main` of a reward script returns a `Decision`, not `Int`: `function main(trigger: Trigger) ~> Decision`",
    )


@pytest.mark.parametrize("kinds", [[K.COMMAND], [K.FOLLOW, K.RAID], [K.DAEMON], [K.CALLED], [K.CHAT_PATTERN]])
def test_other_mains_return_nothing(kinds: list[TriggerKind]) -> None:
    assert script_errors("function main() {}\n", kinds) == []
    assert script_error("function main() ~> Decision {\n    Decision::Fulfill\n}\n", kinds) == (
        C.MAIN_SIGNATURE,
        "`main` returns nothing (only the `main` of a reward script returns a `Decision`): remove the return type, "
        + "`function main(…) { … }`",
    )


def test_a_reward_trigger_cant_be_combined_with_other_kinds() -> None:
    source: Final = "function main() ~> Decision {\n    Decision::Fulfill\n}\n"
    assert script_error(source, [K.REWARD, K.COMMAND]) == (
        C.CONFLICTING_TRIGGERS,
        "a reward trigger can't be combined with other trigger kinds (here: command): the `main` of a reward script "
        + "returns a `Decision`, the others return nothing",
    )


# The `Trigger` parameter (§5.2).


@pytest.mark.parametrize("signature", ["trigger: Trigger", "t: Trigger", "", "mutable trigger: Trigger"])
def test_the_trigger_parameter_is_optional_and_may_have_any_name(signature: str) -> None:
    assert script_errors(f"function main({signature}) {{}}\n", [K.FOLLOW]) == []


def test_the_trigger_parameter_must_come_first() -> None:
    assert script_error("function main(target: User, trigger: Trigger) {}\n") == (
        C.MAIN_SIGNATURE,
        "the `Trigger` parameter must be `main`'s first parameter",
    )


def test_other_functions_may_take_the_trigger() -> None:
    assert (
        script_errors("function main(trigger: Trigger) {\n    pass_on(trigger);\n}\nfunction pass_on(t: Trigger) {}\n")
        == []
    )


# Command arguments (§5.2, §5.4).


def test_command_arguments_need_command_or_called_triggers() -> None:
    assert script_errors("function main(target: User) {}\n", [K.COMMAND, K.CALLED]) == []
    assert script_errors("function main(target: User) {}\n", [K.CALLED]) == []
    assert script_error("function main(trigger: Trigger, target: User) {}\n", [K.COMMAND, K.FOLLOW]) == (
        C.MAIN_SIGNATURE,
        "`main` takes command arguments only in scripts whose triggers are chat commands or called by scripts; "
        + "this script also has: follow",
    )


@pytest.mark.parametrize(
    "signature",
    [
        "a: String, b: Int, c: Float, d: Bool, e: Duration, f: User",
        "a: Asset, b: Clip, c: Template, d: Layer",
        "color: Color",
        "platform: Platform, level: Level, language: Language, side: Side",
        "colors: List<Color>",
        "amount: Int(1..=100), ratio: Float(0.0..<1.0)",
        "amount: Int(1..=MAX), ratio: Float(-1.5..=RATIO)",
        "target: User, length: Duration, reason: String?",
        "a: Int?, b: Color?",
        "words: List<String>",
        "a: Int, rest: List<User>",
        "mutable amount: Int(1..=100), words: List<String>",
    ],
)
def test_valid_command_arguments(signature: str) -> None:
    assert script_errors(_main(signature)) == []


_ALLOWED: Final = (
    "`String`, `Int`, `Float`, `Bool`, `Duration`, `User`, `Asset`, `Clip`, `Template`, `Layer`, a bounded number "
    + "(`Int(1..=100)`) or an enum without data (optional `T?` at the end, or a final `List<T>`)"
)


@pytest.mark.parametrize(
    "type_",
    [
        "Timestamp",
        "Map<String, Int>",
        "Entry",
        "Mood",
        "Trigger?",
        "Animation",
        "Element",
        "Signal",
        "Range",
        "List<Entry>",
        "List<List<Int>>",
        "Int??",
        "Entry?",
        "List<Int>?",
    ],
)
def test_invalid_command_argument_types(type_: str) -> None:
    written: Final = "Option<Int?>" if type_ == "Int??" else type_
    if type_ == "Int??":
        source = _main("a: Option<Option<Int>>")
    else:
        source = _main(f"a: {type_}")
    assert script_error(source) == (C.INVALID_ARGUMENT_TYPE, f"`{written}` can't be a command argument: use {_ALLOWED}")


def test_library_enums_without_data_are_command_arguments() -> None:
    kind = EnumType("Kind", library="history")
    kind.variants = (Variant("Follow", None), Variant("Raid", None))
    mood = EnumType("Mood", library="history")
    mood.variants = (Variant("Happy", None), Variant("Sad", (Field("reason", STRING),)))
    libraries = {"event_history": LibraryInterface(types={"Kind": kind, "Mood": mood})}
    context = CheckContext.for_triggers([K.COMMAND], libraries)
    prefix = "import event_history as history;\n"
    assert (
        script_errors(f"{prefix}function main(kind: history.Kind, more: List<history.Kind>) {{}}\n", context=context)
        == []
    )
    assert script_error(f"{prefix}function main(mood: history.Mood) {{}}\n", context=context) == (
        C.INVALID_ARGUMENT_TYPE,
        f"`history.Mood` can't be a command argument: use {_ALLOWED}",
    )


def test_optional_arguments_are_trailing() -> None:
    assert script_error(_main("reason: String?, amount: Int")) == (
        C.INVALID_ARGUMENT_TYPE,
        "`reason` is optional, so the command arguments after it must be optional too, but `amount` is `Int`",
    )
    assert script_error(_main("reason: String?, words: List<String>")) == (
        C.INVALID_ARGUMENT_TYPE,
        "`reason` is optional, so the command arguments after it must be optional too, but `words` is `List<String>`",
    )


def test_a_list_argument_is_last() -> None:
    assert script_error(_main("words: List<String>, amount: Int")) == (
        C.INVALID_ARGUMENT_TYPE,
        "`words: List<String>` takes all remaining words, so it must be the last parameter",
    )


# Bounded types (§5.4).


def test_bounded_types_only_in_main() -> None:
    source: Final = "function main() {}\nfunction helper(amount: Int(1..=10)) {}\n"
    assert script_error(source) == (
        C.MISPLACED_BOUNDED_TYPE,
        "bounded types like `Int(…)` are only allowed in `main`'s command arguments: use `Int` and check the value",
    )
    assert script_error("function helper(ratio: Float(0.0..=1.0)) {}\n", [])[0] is C.MISPLACED_BOUNDED_TYPE


@pytest.mark.parametrize(
    ("signature", "message"),
    [
        ("a: Int(1.5..=10)", "the bounds of `Int(…)` are whole numbers, not `1.5`"),
        ("a: Float(0..=1.0)", "the bounds of `Float(…)` are `Float`s: write `0.0`"),
        ("a: Int(1..=RATIO)", "the bounds of `Int(…)` are `Int`s, but `RATIO` is `Float`"),
        ("a: Float(0.0..=MAX)", "the bounds of `Float(…)` are `Float`s, but `MAX` is `Int`"),
        ("a: Int(1..=count)", "a bound is a number or a constant, but `count` is a store"),
        ("a: Int(10..=1)", "the range `10..=1` is empty"),
        ("a: Int(5..<5)", "the range `5..<5` is empty"),
        ("a: Float(1.0..<-1.0)", "the range `1.0..<-1.0` is empty"),
    ],
)
def test_invalid_bounds(signature: str, message: str) -> None:
    assert script_error(_main(signature)) == (C.INVALID_BOUND, message)


def test_a_single_value_range_is_fine() -> None:
    assert script_errors(_main("a: Int(5..=5)")) == []


# `mutable` on `main` (§3.2, §4.14).


def test_mutable_command_arguments_can_be_assigned() -> None:
    assert script_errors(_main("mutable amount: Int(1..=100)", "\n    amount += 1;\n")) == []
    assert script_error(_main("amount: Int(1..=100)", "\n    amount += 1;\n")) == (
        C.NOT_ASSIGNABLE,
        "the parameter `amount` is immutable: declare it `mutable amount: Int` to change it",
    )
