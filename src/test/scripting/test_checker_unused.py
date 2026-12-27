"""Unused names and unused results (spec §4.12)."""

from typing import Final

import pytest

from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.diagnostics import DiagnosticCode
from test.scripting.checker_helpers import script_error
from test.scripting.checker_helpers import script_errors

C: Final = DiagnosticCode


def errors(source: str, kinds: list[TriggerKind] | None = None) -> list[tuple[DiagnosticCode, str]]:
    return script_errors(source, kinds, unused=True)


def error(source: str, kinds: list[TriggerKind] | None = None) -> tuple[DiagnosticCode, str]:
    return script_error(source, kinds, unused=True)


def body(text: str, parameters: str = "") -> str:
    """`text` as the body of `main` (a command script)."""
    return f"function main({parameters}) {{\n{text}\n}}\n"


def unused(what: str, name: str) -> tuple[DiagnosticCode, str]:
    return (C.UNUSED_NAME, f"unused {what} `{name}`: use it, or name it `_{name}` (or `_`) if it's unused on purpose")


# Local names.


def test_an_unused_let_variable_is_an_error() -> None:
    assert error(body("let n = 1;")) == unused("variable", "n")


def test_a_read_variable_is_used() -> None:
    assert errors(body('let n = 1;\nlog("{n}");')) == []


def test_names_starting_with_an_underscore_are_exempt() -> None:
    assert errors(body("let _n = 1;\nlet _ = 2;", "_target: User")) == []


def test_unused_parameters_are_errors_also_in_main() -> None:
    assert error(body("", "target: User")) == unused("parameter", "target")
    assert error("function main(trigger: Trigger) {}\n", [TriggerKind.FOLLOW]) == unused("parameter", "trigger")


def test_unused_parameters_of_other_functions() -> None:
    assert error("function main() { f(1); }\nfunction f(n: Int) {}\n") == unused("parameter", "n")


def test_unused_loop_variables() -> None:
    assert error(body('for i in 0..<3 {\n    log("x");\n}')) == unused("variable", "i")
    assert errors(body('for _ in 0..<3 {\n    log("x");\n}')) == []


def test_unused_pattern_bindings() -> None:
    source: Final = body(
        'match maybe {\n    Option::Some(x) => log("some"),\n    Option::None => log("none"),\n}', "maybe: Int?"
    )
    assert error(source) == unused("variable", "x")
    assert error(body('if let x = maybe {\n    log("some");\n}', "maybe: Int?")) == unused("variable", "x")


def test_unused_lambda_parameters() -> None:
    assert error(body('log("{[1, 2].map(|x| 0).sum()}");')) == unused("parameter", "x")
    assert errors(body('log("{[1, 2].map(|_x| 0).sum()}");')) == []


def test_writing_a_variable_isnt_reading_it() -> None:
    assert error(body("let mutable n = 0;\nn = 1;")) == unused("variable", "n")
    assert error(body("let mutable n = 0;\nn += 1;")) == unused("variable", "n")
    assert error(body("let mutable xs = [1];\nxs[0] = 2;")) == unused("variable", "xs")


def test_a_shadowed_variable_must_have_been_read() -> None:
    assert error(body('let n = 1;\nlet n = 2;\nlog("{n}");')) == unused("variable", "n")
    assert errors(body('let n = 1;\nlet n = n + 1;\nlog("{n}");')) == []


def test_a_mutable_variable_that_is_never_changed() -> None:
    assert error(body('let mutable n = 0;\nlog("{n}");')) == (
        C.NEVER_CHANGED,
        "`n` is never changed: declare it with `let`, not `let mutable`",
    )
    assert errors(body('let mutable n = 0;\nn += 1;\nlog("{n}");')) == []


def test_a_mutable_parameter_that_is_never_changed() -> None:
    assert error(body('log("{n}");', "mutable n: Int")) == (
        C.NEVER_CHANGED,
        "the parameter `n` is never changed: remove `mutable`",
    )
    assert errors(body('n += 1;\nlog("{n}");', "mutable n: Int")) == []


# Private top-level items.


@pytest.mark.parametrize(
    ("declaration", "what", "name"),
    [
        ("function helper() {}", "function", "helper"),
        ("const LIMIT: Int = 3;", "constant", "LIMIT"),
        ("record Entry { n: Int }", "record", "Entry"),
        ("enum Mood { Happy }", "enum", "Mood"),
        ("signal ping;", "signal", "ping"),
        ("import alerts;", "import", "alerts"),
        ("import timers as t;", "import", "t"),
    ],
)
def test_unused_private_items_are_errors(declaration: str, what: str, name: str) -> None:
    assert error(f"{declaration}\nfunction main() {{}}\n") == (C.UNUSED_NAME, f"unused {what} `{name}`: remove it")


def test_in_a_library_the_message_suggests_export() -> None:
    assert error("function helper() {}\n", []) == (C.UNUSED_NAME, "unused function `helper`: remove it, or export it")


def test_stores_and_exported_items_are_exempt() -> None:
    assert errors("store count: Int = 0;\nfunction main() {}\n") == []
    library: Final = (
        "export function f() {}\nexport const N: Int = 1;\nexport record R { n: Int }\nexport enum E { A }\n"
        + "export signal s;\nexport store t: Int = 0;\n"
    )
    assert errors(library, []) == []


def test_uses_count_everywhere_except_in_the_item_itself() -> None:
    source: Final = (
        "const LIMIT: Int = 3;\nrecord Entry { n: Int }\nenum Mood { Happy }\nsignal ping;\n"
        + 'function main() {\n    let e: Entry = Entry { n: LIMIT };\n    log("{e.n} {Mood::Happy}");\n'
        + "    signal.send(ping);\n}\n"
    )
    assert errors(source) == []
    assert error("function f(n: Int) {\n    f(n);\n}\nfunction main() {}\n") == (
        C.UNUSED_NAME,
        "unused function `f`: remove it",
    )
    assert error("record Node { children: List<Node> }\nfunction main() {}\n") == (
        C.UNUSED_NAME,
        "unused record `Node`: remove it",
    )


def test_a_call_by_ufcs_uses_the_function() -> None:
    assert errors('function twice(n: Int) ~> Int { n * 2 }\nfunction main() {\n    log("{2.twice()}");\n}\n') == []


def test_a_type_used_in_a_signature_or_parse_is_used() -> None:
    assert errors('enum Kind { A, B }\nfunction main(k: Kind) {\n    log("{k}");\n}\n') == []
    assert errors('enum Kind { A, B }\nfunction main() {\n    let k = parse<Kind>("a");\n    log("{k:?}");\n}\n') == []


def test_a_shadowed_top_level_item_counts_as_used_if_used_elsewhere() -> None:
    source: Final = (
        "function count() ~> Int { 1 }\n"
        + 'function main() {\n    let count = 2;\n    log("{count}");\n}\nfunction g() ~> Int { count() }\n'
    )
    # `count` is only used by `g`, which nothing reachable uses: both are unused.
    assert [message for _, message in errors(source)] == [
        "unused function `count`: remove it",
        "unused function `g`: remove it",
    ]
    assert errors(source.replace("let count = 2;", "let count = g();")) == []


# Reachability (Rust-like, #491 2026-12-27): roots are `main`, stores and exported items.


def test_a_dead_chain_is_reported_at_once() -> None:
    source: Final = "function main() {}\nfunction a() { b(); }\nfunction b() {}\n"
    assert [message for _, message in errors(source)] == [
        "unused function `a`: remove it",
        "unused function `b`: remove it",
    ]


def test_mutual_recursion_without_a_root_is_unused() -> None:
    source: Final = "function main() {}\nfunction a() { b(); }\nfunction b() { a(); }\n"
    assert len(errors(source)) == 2


def test_types_are_reachable_through_reachable_items() -> None:
    source: Final = (
        "record Inner { n: Int }\nrecord Outer { inner: Inner }\nrecord Lone { outer: Outer }\n"
        + 'function main() {\n    let o = make();\n    log("{o.inner.n}");\n}\n'
        + "function make() ~> Outer { Outer { inner: Inner { n: 1 } } }\n"
    )
    assert [message for _, message in errors(source)] == ["unused record `Lone`: remove it"]


def test_stores_and_their_initializers_are_roots() -> None:
    assert errors("const START: Int = 5;\nstore count: Int = START;\nfunction main() {}\n") == []


def test_exported_items_are_roots_in_libraries() -> None:
    library: Final = (
        "const MAX: Int = 3;\nfunction clamp(n: Int) ~> Int { n.min(MAX) }\n"
        + "export function f(n: Int) ~> Int { clamp(n) }\nfunction dead() {}\n"
    )
    assert errors(library, []) == [(C.UNUSED_NAME, "unused function `dead`: remove it, or export it")]


def test_items_named_with_an_underscore_are_exempt_and_count_as_roots() -> None:
    assert errors("function main() {}\nfunction _later() { helper(); }\nfunction helper() {}\n") == []


def test_the_initializer_of_a_constant_uses_other_constants() -> None:
    assert errors('const A: Int = 1;\nconst B: Int = A + 1;\nfunction main() {\n    log("{B}");\n}\n') == []


# Unused results.


def test_dropping_an_outcome_enum_is_an_error() -> None:
    assert error(body('tts.say("hi");'), [TriggerKind.COMMAND]) == (
        C.UNUSED_RESULT,
        "the `TtsResult` of `tts.say(…)` is dropped: handle it (e.g. with `match`), or discard it with `let _ = …;`",
    )


def test_outcome_enums_can_be_discarded_explicitly_or_spawned() -> None:
    assert errors(body('let _ = tts.say("hi");\nspawn tts.say("hi");')) == []


@pytest.mark.parametrize("call", ['discord.send("x", "hi")', 'scripts.call("x")'])
def test_other_outcome_enums(call: str) -> None:
    assert error(body(f"{call};"))[0] is C.UNUSED_RESULT


def test_other_results_may_be_dropped() -> None:
    source: Final = body('let card = overlay.show("alert");\noverlay.wait(card);\ntext.check("x");')
    assert errors(source) == []


def test_dropping_a_decision_is_an_error() -> None:
    source: Final = (
        "function main(trigger: Trigger) ~> Decision {\n    let Trigger::Reward(r) = trigger;\n    check(r.input);\n"
        + "    Decision::Fulfill\n}\n"
        + 'function check(input: String) ~> Decision {\n    if input.is_empty() { Decision::Refund("empty") } '
        + "else { Decision::Fulfill }\n}\n"
    )
    assert error(source, [TriggerKind.REWARD]) == (
        C.UNUSED_RESULT,
        "the `Decision` of `check(…)` is dropped: return it (`return …;`), or discard it with `let _ = …;`",
    )


def test_arm_values_of_statements_follow_the_rules() -> None:
    source: Final = body('if c {\n    tts.say("a")\n} else {\n    log("b")\n}', "c: Bool")
    assert error(source)[0] is C.UNUSED_RESULT
    match_: Final = body('match c {\n    true => Decision::Fulfill,\n    false => log("x"),\n}', "c: Bool")
    assert error(match_)[0] is C.UNUSED_RESULT


def test_the_last_value_of_a_body_without_a_return_type_is_discarded() -> None:
    assert error(body('tts.say("a")'))[0] is C.UNUSED_RESULT
