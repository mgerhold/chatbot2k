"""Tests of the statement checker (spec §3.4, §3.7, §4.14): places and mutability, loops, `break`/`continue`,
`return`, unreachable code, every path returns, and every "is an error" sentence of these sections with its message."""

from typing import Final

import pytest

from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.diagnostics import DiagnosticCode
from test.scripting import spec_examples
from test.scripting.checker_helpers import script_error
from test.scripting.checker_helpers import script_errors
from test.scripting.checker_helpers import with_libraries

C: Final = DiagnosticCode

_PRELUDE: Final = """\
record Entry { user: String, amount: Int }
enum Mood { Happy, Sad(reason: String) }
const MAX: Int = 10;
store count: Int = 0;
store scores: Map<String, Int> = [:];
store points: per User Int = 0;
signal ping;
function helper() {}
function main() {}
"""

_PARAMETERS: Final = "n: Int, mutable m: Int, u: User, xs: List<Int>, e: Entry, maybe: Int?, mood: Mood, c: Bool"


def _snippet(body: str) -> str:
    return f"{_PRELUDE}\nfunction f({_PARAMETERS}) {{\n{body}\n}}\n"


def errors(body: str) -> list[tuple[DiagnosticCode, str]]:
    return script_errors(_snippet(body))


def error(body: str) -> tuple[DiagnosticCode, str]:
    return script_error(_snippet(body))


def ok(body: str) -> None:
    assert errors(body) == []


# The spec's examples check without errors (as far as the checks reach: libraries and `scripts.*` come later).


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
        (spec_examples.OPTIONS, [TriggerKind.COMMAND]),
        (spec_examples.SHADOWING, [TriggerKind.COMMAND]),
        (spec_examples.COMMAND_ARGUMENTS, [TriggerKind.COMMAND]),
        (spec_examples.MUTABLE_COMMAND_ARGUMENTS, [TriggerKind.COMMAND]),
        (spec_examples.ALERTS_LIBRARY, []),
        (spec_examples.SIGNALS, [TriggerKind.COMMAND]),
        (spec_examples.SCRIPT_CALLS, [TriggerKind.COMMAND]),
        (spec_examples.REWARD_WITH_SPAWN, [TriggerKind.REWARD]),
    ],
)
def test_spec_examples_check(example: str, kinds: list[TriggerKind]) -> None:
    assert script_errors(example, kinds) == []


# Variables and parameters are immutable unless declared `mutable` (§4.14).


def test_let_mutable_variables_can_be_assigned() -> None:
    ok("let mutable k = 0;\nk = 1;\nk += 2;\nk -= 1;\nk *= 3;\nk /= 2;\nk %= 2;")


def test_let_variables_are_immutable() -> None:
    assert error("let k = 0;\nk = 1;") == (
        C.NOT_ASSIGNABLE,
        "`k` is immutable: declare it with `let mutable k = …` to change it",
    )


def test_compound_assignment_needs_a_mutable_variable_too() -> None:
    assert error("let k = 0;\nk += 1;")[0] is C.NOT_ASSIGNABLE


def test_parameters_are_immutable() -> None:
    assert error("n = 1;") == (
        C.NOT_ASSIGNABLE,
        "the parameter `n` is immutable: declare it `mutable n: Int` to change it",
    )


def test_mutable_parameters_can_be_assigned() -> None:
    ok("m += 1;")


def test_shadowing_may_change_the_mutability() -> None:
    ok("let mutable n = n;\nn += 1;")


def test_loop_variables_are_immutable() -> None:
    assert error("for x in xs {\n    x = 1;\n}") == (C.NOT_ASSIGNABLE, "`x` is a loop variable and can't be assigned")


def test_pattern_bindings_are_immutable() -> None:
    assert error('match mood {\n    Mood::Sad(reason) => { reason = ""; },\n    _ => {},\n}') == (
        C.NOT_ASSIGNABLE,
        "`reason` is bound by a pattern and can't be assigned",
    )
    assert error("if let v = maybe {\n    v = 1;\n}") == (
        C.NOT_ASSIGNABLE,
        "`v` is bound by a pattern and can't be assigned",
    )


def test_lambda_parameters_are_immutable() -> None:
    assert error("let ys = xs.map(|x| {\n    x = 1;\n    x\n});") == (
        C.NOT_ASSIGNABLE,
        "`x` is a lambda parameter and can't be assigned",
    )


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("MAX = 1;", "`MAX` is a constant and can't be assigned"),
        ("helper = 1;", "`helper` is a function and can't be assigned"),
        ("ping = 1;", "`ping` is a signal and can't be assigned"),
    ],
)
def test_other_names_cant_be_assigned(body: str, message: str) -> None:
    assert (C.NOT_ASSIGNABLE, message) in errors(body)


def test_import_aliases_cant_be_assigned() -> None:
    found: Final = script_errors("import lib;\nfunction main() {\n    lib = 1;\n}\n")
    assert (C.NOT_ASSIGNABLE, "`lib` is an import alias and can't be assigned") in found


# Places: elements, stores, per-user stores, records (§3.4, §4.14, §5.6).


def test_element_assignment_needs_a_mutable_place() -> None:
    ok("let mutable ys = xs;\nys[0] = 1;\nys[1] += 2;")
    ok('let mutable by_name: Map<String, Int> = [:];\nby_name["a"] = 1;')
    assert error("xs[0] = 1;") == (
        C.NOT_ASSIGNABLE,
        "the parameter `xs` is immutable: declare it `mutable xs: List<Int>` to change it",
    )
    assert error("let ys = xs;\nys[0] = 1;") == (
        C.NOT_ASSIGNABLE,
        "`ys` is immutable: declare it with `let mutable ys = …` to change it",
    )


def test_stores_are_places() -> None:
    ok('count = count + 1;\ncount += 1;\nscores["a"] = 1;\npoints[u] += 10;')


def test_a_per_user_store_cant_be_assigned_as_a_whole() -> None:
    found: Final = errors("points = 1;")
    assert (
        C.NOT_ASSIGNABLE,
        "`points` is a per-user store and can't be assigned as a whole: index it with a `User`, "
        + "e.g. `points[user] = …`",
    ) in found


def test_a_local_shadowing_a_store_is_assigned_instead_of_the_store() -> None:
    # §4.14's example, with the `mutable` that changing the local needs.
    ok("let mutable count = 0;\ncount += 1;")
    assert error("let count = 0;\ncount += 1;")[1] == (
        "`count` is immutable: declare it with `let mutable count = …` to change it"
    )


def test_records_are_immutable() -> None:
    assert error("e.amount = 1;") == (
        C.NOT_ASSIGNABLE,
        "`e.amount` can't be assigned: records are immutable; build a changed copy, "
        + "e.g. `Entry { amount: …, ..e }`",
    )


def test_library_stores_are_places() -> None:
    source: Final = "import lib;\nfunction main(u: User) {\n    lib.count = 1;\n    lib.points[u] += 1;\n}\n"
    library: Final = "export store count: Int = 0;\nexport store points: per User Int = 0;\n"
    assert script_errors(source, context=with_libraries(source, {"lib": library})) == []


# Statement-level rules (§3.7).


def test_building_a_variant_isnt_a_statement() -> None:
    assert error('Mood::Sad("rain");') == (
        C.NOT_A_STATEMENT,
        "only calls can be statements: `Mood::Sad(…)` builds a value that would be unused",
    )


def test_calls_are_statements() -> None:
    ok('helper();\nchat.send("hi");\nlet _ = xs.length();')


@pytest.mark.parametrize("keyword", ["break", "continue"])
def test_break_and_continue_outside_a_loop(keyword: str) -> None:
    assert error(f"{keyword};") == (
        C.MISPLACED_JUMP,
        f"`{keyword}` outside a loop: it only works inside a `for` or `while` of the same function or lambda",
    )


def test_break_and_continue_inside_loops() -> None:
    ok("for x in xs {\n    if x == 0 { continue; }\n    if x > 5 { break; }\n}")
    ok("while c {\n    match mood {\n        Mood::Happy => { break; },\n        _ => {},\n    }\n}")


def test_break_inside_a_lambda_doesnt_reach_the_outer_loop() -> None:
    found: Final = errors("for x in xs {\n    let ys = xs.map(|y| {\n        break;\n    });\n}")
    assert (
        C.MISPLACED_JUMP,
        ("`break` outside a loop: it only works inside a `for` or `while` of the same function or lambda"),
    ) in found


def test_return_without_value_in_a_function_without_return_type() -> None:
    ok("if c { return; }\nhelper();")
    assert error("return 1;") == (
        C.RETURN_VALUE,
        "`f` returns nothing, so `return` takes no value: write `return;` (or declare a return type with `~>`)",
    )


def test_return_needs_a_value_in_a_function_with_return_type() -> None:
    assert script_error(f"{_PRELUDE}function g(c: Bool) ~> Int {{\n    if c {{ return; }}\n    1\n}}\n") == (
        C.RETURN_VALUE,
        "`g` returns an `Int`, so `return` needs one: write `return value;`",
    )
    assert script_errors(f"{_PRELUDE}function g(c: Bool) ~> Int {{\n    if c {{ return 0; }}\n    1\n}}\n") == []


def test_return_in_a_reward_main() -> None:
    assert script_errors(spec_examples.REWARD_WITH_SPAWN, [TriggerKind.REWARD]) == []


def test_return_in_a_lambda_returns_its_value() -> None:
    ok("let ys = xs.map(|x| {\n    if x > 1 { return 0; }\n    x\n});")
    assert error("let ys = xs.map(|x| {\n    if x > 1 { return; }\n    x\n});") == (
        C.RETURN_VALUE,
        "this lambda returns a value, so `return` needs one: write `return value;`",
    )


# Unreachable code (§3.7).


@pytest.mark.parametrize(
    ("body", "after"),
    [
        ("return;\nhelper();", "`return`"),
        ("for x in xs {\n    break;\n    helper();\n}", "`break`"),
        ("for x in xs {\n    continue;\n    helper();\n}", "`continue`"),
        (
            "if c { return; } else { return; }\nhelper();",
            "code that always ends in `return`, `break` or `continue`",
        ),
    ],
)
def test_code_after_return_break_or_continue_is_unreachable(body: str, after: str) -> None:
    assert error(body) == (C.UNREACHABLE_CODE, f"unreachable code: it comes after {after}")


def test_a_trailing_value_after_return_is_unreachable() -> None:
    found: Final = script_errors(f"{_PRELUDE}function g() ~> Int {{\n    return 1;\n    2\n}}\n")
    assert found == [(C.UNREACHABLE_CODE, "unreachable code: it comes after `return`")]


def test_unreachable_code_is_reported_once_per_block() -> None:
    assert len(errors("return;\nhelper();\nhelper();")) == 1


def test_an_if_without_else_doesnt_end_the_flow() -> None:
    ok("if c { return; }\nhelper();")


# Every path returns.


def _function(body: str) -> str:
    return f"{_PRELUDE}function g(c: Bool, mood: Mood) ~> Int {{\n{body}\n}}\n"


@pytest.mark.parametrize(
    "body",
    [
        "1",
        "if c { 1 } else { 2 }",
        "if c { return 1; }\n2",
        "return 1;",
        "if c { return 1; } else { return 2; }",
        "match mood {\n    Mood::Happy => 1,\n    Mood::Sad(_) => { return 2; },\n}",
    ],
)
def test_every_path_returns(body: str) -> None:
    assert script_errors(_function(body)) == []


@pytest.mark.parametrize("body", ["", "if c { return 1; }", "helper();", "while c { return 1; }"])
def test_a_path_without_a_value_is_an_error(body: str) -> None:
    assert script_error(_function(body)) == (
        C.MISSING_RETURN,
        "`g` must return an `Int` on every path: end its body with a value or `return value;`",
    )


def test_a_reward_main_must_return_a_decision_on_every_path() -> None:
    source: Final = (
        "function main(trigger: Trigger) ~> Decision {\n    if stream.live() { return Decision::Fulfill; }\n}\n"
    )
    assert script_error(source, [TriggerKind.REWARD]) == (
        C.MISSING_RETURN,
        "`main` must return a `Decision` on every path: end its body with a value or `return value;`",
    )
