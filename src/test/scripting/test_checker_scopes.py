"""Tests of symbol tables, scopes and shadowing (spec §3.2 "any order", §4.14).

Only declarations and statements that the parser of PR 2 understands are used here; examples that need operators,
`match` or other expression forms are covered by the expression checker's tests (PR 7).
"""

from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.declarations import LibraryInterface
from chatbot2k.scripting.checker.scopes import SymbolKind
from chatbot2k.scripting.checker.types import RecordType
from chatbot2k.scripting.diagnostics import DiagnosticCode
from test.scripting.checker_helpers import checked_with
from test.scripting.checker_helpers import clean
from test.scripting.checker_helpers import diagnostics
from test.scripting.checker_helpers import references
from test.scripting.checker_helpers import single_diagnostic
from test.scripting.checker_helpers import trigger_enum

_CARD = RecordType("Card", library="alerts")
_WITH_ALERTS = CheckContext(trigger=trigger_enum(), libraries={"alerts": LibraryInterface(types={"Card": _CARD})})


# Top level: two namespaces, any order.


def test_top_level_items_may_appear_in_any_order() -> None:
    result = clean(
        """\
function f() {
    g(LIMIT);
    count = 1;
    let e: Entry = make();
}
function g(n: Int) {}
function make() ~> Entry { make() }
const LIMIT: Int = 3;
store count: Int = 0;
record Entry {}
"""
    )
    assert [symbol.kind for symbol in references(result, "g")] == [SymbolKind.FUNCTION]
    assert [symbol.kind for symbol in references(result, "LIMIT")] == [SymbolKind.CONSTANT]
    assert [symbol.kind for symbol in references(result, "count")] == [SymbolKind.STORE]


def test_values_and_types_have_separate_namespaces() -> None:
    result = clean("record MAX {}\nconst MAX: Int = 1;\nfunction f(m: MAX) { g(MAX); }\nfunction g(n: Int) {}")
    assert isinstance(result.types["MAX"], RecordType)
    assert [symbol.kind for symbol in references(result, "MAX")] == [SymbolKind.CONSTANT]


def test_duplicate_top_level_values() -> None:
    found = diagnostics("store points: Int = 0;\n\nfunction points() {}\nsignal points;")
    assert [(d.code, d.message, d.line) for d in found] == [
        (DiagnosticCode.DUPLICATE_DECLARATION, "the name `points` is already declared on line 1", 3),
        (DiagnosticCode.DUPLICATE_DECLARATION, "the name `points` is already declared on line 1", 4),
    ]


def test_duplicate_import_alias_and_function() -> None:
    diagnostic = single_diagnostic("import timers as t;\nfunction t() {}")
    assert diagnostic.message == "the name `t` is already declared on line 1"


def test_duplicate_types() -> None:
    diagnostic = single_diagnostic("record Entry {}\nenum Entry { A }")
    assert (diagnostic.code, diagnostic.message) == (
        DiagnosticCode.DUPLICATE_DECLARATION,
        "the type `Entry` is already declared on line 1",
    )


def test_top_level_names_may_shadow_free_built_ins() -> None:
    result = clean('function f() { log("x"); }')
    assert [symbol.kind for symbol in references(result, "log")] == [SymbolKind.BUILTIN_FUNCTION]
    result = clean('function f() { log("x"); }\nfunction log(message: String) {}')
    assert [symbol.kind for symbol in references(result, "log")] == [SymbolKind.FUNCTION]


# Shadowing (§4.14).


def test_a_local_shadows_a_store() -> None:
    result = clean(
        """\
store count: Int = 0;
function f() {
    {
        let mutable count = 0;
        count += 1;
    }
    count += 1;
}
"""
    )
    local, store = references(result, "count")
    assert (local.kind, local.mutable) == (SymbolKind.VARIABLE, True)
    assert store.kind is SymbolKind.STORE  # Visible again after the local's block.


def test_a_local_shadows_a_function() -> None:
    result = clean("function g() {}\nfunction f() {\n    g();\n    let g = 1;\n    g();\n}")
    assert [symbol.kind for symbol in references(result, "g")] == [SymbolKind.FUNCTION, SymbolKind.VARIABLE]


def test_a_local_shadows_an_import_alias() -> None:
    clean("import alerts;\nfunction f(c: alerts.Card) { let x: alerts.Card = c; }", _WITH_ALERTS)
    diagnostic = single_diagnostic(
        "import alerts;\nfunction f(c: alerts.Card) {\n    let alerts = 1;\n    let x: alerts.Card = c;\n}",
        _WITH_ALERTS,
    )
    assert (diagnostic.code, diagnostic.message, diagnostic.line) == (
        DiagnosticCode.UNKNOWN_LIBRARY,
        "`alerts` is a variable here, not an imported library",
        4,
    )


def test_shadowing_in_the_same_block_starts_with_the_next_statement() -> None:
    # The initializer still sees the old name (§4.14: `let count = parse<Int>(count) ?? 1;`).
    result = clean(
        """\
function main(count: String) {
    let count = to_int(count);
    let count = clamp(count);
    reply(count);
}
function to_int(s: String) ~> Int { 1 }
function clamp(n: Int) ~> Int { n }
function reply(n: Int) {}
"""
    )
    symbols = references(result, "count")
    assert [symbol.kind for symbol in symbols] == [SymbolKind.PARAMETER, SymbolKind.VARIABLE, SymbolKind.VARIABLE]
    assert symbols[1] is not symbols[2]
    assert symbols[1].declaration is not None
    assert symbols[1].declaration.span.start.line == 2


def test_shadowing_may_change_mutability() -> None:
    result = clean("function f(n: Int) {\n    let mutable n = n;\n    n += 1;\n}")
    parameter, local = references(result, "n")
    assert (parameter.kind, parameter.mutable) == (SymbolKind.PARAMETER, False)
    assert (local.kind, local.mutable) == (SymbolKind.VARIABLE, True)


def test_mutable_parameters() -> None:
    result = clean("function f(mutable n: Int) { n += 1; }")
    (parameter,) = references(result, "n")
    assert parameter.mutable


def test_namespaces_can_not_be_shadowed() -> None:
    result = checked_with(DiagnosticCode.RESERVED_NAME, 'function f() {\n    let chat = 1;\n    chat.send("hi");\n}')
    assert [symbol.kind for symbol in references(result, "chat")] == [SymbolKind.NAMESPACE]


# Scopes end with their block.


def test_block_scope_ends() -> None:
    diagnostic = single_diagnostic(
        "function f() {\n    {\n        let inner = 1;\n    }\n    g(inner);\n}\nfunction g(n: Int) {}"
    )
    assert (diagnostic.code, diagnostic.line) == (DiagnosticCode.UNKNOWN_NAME, 5)


def test_if_and_while_blocks_have_their_own_scope() -> None:
    found = diagnostics(
        """\
function f(c: Bool) {
    if c { let a = 1; } else { let b = 2; }
    while c { let w = 3; }
    g(a);
    g(b);
    g(w);
}
function g(n: Int) {}
"""
    )
    assert [(d.code, d.line) for d in found] == [(DiagnosticCode.UNKNOWN_NAME, line) for line in (4, 5, 6)]


def test_loop_variables_are_local_to_the_loop() -> None:
    result = checked_with(
        DiagnosticCode.UNKNOWN_NAME,
        "function f(xs: List<Int>) {\n    for x in xs { g(x); }\n    g(x);\n}\nfunction g(n: Int) {}",
    )
    assert [symbol.kind for symbol in references(result, "x")] == [SymbolKind.VARIABLE]


def test_map_loop_binds_key_and_value() -> None:
    result = clean(
        "function f(m: Map<String, Int>) {\n    for k, v in m { g(k, v); }\n}\nfunction g(k: String, v: Int) {}"
    )
    assert [symbol.kind for symbol in references(result, "v")] == [SymbolKind.VARIABLE]


def test_let_pattern_bindings() -> None:
    result = clean(
        "enum Mood { Excited(level: Int, reason: String) }\n"
        + "function f(m: Mood) {\n    let Mood::Excited(_, reason) = m;\n    g(reason);\n}\n"
        + "function g(s: String) {}"
    )
    assert [symbol.kind for symbol in references(result, "reason")] == [SymbolKind.VARIABLE]


def test_interpolations_are_resolved() -> None:
    diagnostic = single_diagnostic('function f(count: Int) { g("{count} and {cuont}"); }\nfunction g(s: String) {}')
    assert diagnostic.code is DiagnosticCode.UNKNOWN_NAME
    assert diagnostic.message == "unknown name `cuont`: did you mean `count`?"
    assert diagnostic.suggestion == "count"


# Binding the same name twice at once.


def test_duplicate_parameters() -> None:
    diagnostic = single_diagnostic("function f(a: Int, a: String) {}")
    assert (diagnostic.code, diagnostic.message) == (
        DiagnosticCode.DUPLICATE_BINDING,
        "`a` is bound twice in the same parameter list (first on line 1)",
    )


def test_duplicate_loop_variables() -> None:
    diagnostic = single_diagnostic("function f(m: Map<String, Int>) { for a, a in m {} }")
    assert diagnostic.code is DiagnosticCode.DUPLICATE_BINDING


def test_duplicate_pattern_bindings() -> None:
    diagnostic = single_diagnostic("enum P { Two(a: Int, b: Int) }\nfunction f(p: P) { let P::Two(x, x) = p; }")
    assert diagnostic.message == "`x` is bound twice in the same pattern (first on line 2)"


def test_a_parameter_may_be_shadowed_by_a_local() -> None:
    clean("function f(a: Int) { let a = 1; }")


# Unknown names and the wildcard.


def test_unknown_name_with_suggestion() -> None:
    diagnostic = single_diagnostic("store count: Int = 0;\nfunction f() { cuont += 1; }")
    assert (diagnostic.code, diagnostic.message, diagnostic.suggestion) == (
        DiagnosticCode.UNKNOWN_NAME,
        "unknown name `cuont`: did you mean `count`?",
        "count",
    )


def test_unknown_name_without_suggestion() -> None:
    diagnostic = single_diagnostic("function f() { frobnicate(); }")
    assert (diagnostic.message, diagnostic.suggestion) == ("unknown name `frobnicate`", None)


def test_the_wildcard_can_not_be_read() -> None:
    diagnostic = single_diagnostic("function f(_: Int) { g(_); }\nfunction g(n: Int) {}")
    assert (diagnostic.code, diagnostic.message) == (
        DiagnosticCode.WILDCARD_READ,
        "`_` is the wildcard and can't be read",
    )


def test_library_places_resolve_the_alias() -> None:
    result = clean("import alerts as a;\nfunction f() { a.shown_today = 0; }", _WITH_ALERTS)
    (alias,) = references(result, "a")
    assert (alias.kind, alias.library) == (SymbolKind.IMPORT, "alerts")


def test_namespace_references_resolve() -> None:
    result = clean('function f() { chat.send("hi"); time.wait(5s); }')
    assert [symbol.kind for symbol in references(result, "chat")] == [SymbolKind.NAMESPACE]


# Expression forms that bind names (§4.14): `match` arms, `if let`, lambdas.


def test_match_arm_bindings_are_visible_in_their_arm_only() -> None:
    result = checked_with(
        DiagnosticCode.UNKNOWN_NAME,
        """\
enum Mood { Happy, Sad(reason: String) }
function f(m: Mood, reason: Int) {
    let line = match m {
        Mood::Sad(reason) => reason,
        Mood::Happy => as<String>(reason),
    };
    log(why);
}
""",
    )
    assert result.diagnostics[0].line == 7
    assert [symbol.kind for symbol in references(result, "reason")] == [
        SymbolKind.VARIABLE,  # The arm's binding shadows the parameter...
        SymbolKind.PARAMETER,  # ...only in its own arm.
    ]


def test_match_arm_with_a_block_body() -> None:
    result = clean(
        """\
function f(o: Int?) {
    match o {
        Option::Some(n) => {
            let doubled = n * 2;
            log("{doubled}");
        }
        Option::None => {}
    }
}
"""
    )
    assert [symbol.kind for symbol in references(result, "n")] == [SymbolKind.VARIABLE]


def test_if_let_bindings_are_visible_in_the_then_block_only() -> None:
    found = diagnostics(
        """\
enum Outcome { Finished, Failed(error: String) }
function f(result: Outcome) {
    if let Outcome::Failed(error) = result {
        log(error);
    } else {
        log(error);
    }
    log(error);
}
"""
    )
    assert [(d.code, d.line) for d in found] == [(DiagnosticCode.UNKNOWN_NAME, 6), (DiagnosticCode.UNKNOWN_NAME, 8)]


def test_if_let_value_sees_the_outer_name() -> None:
    result = clean('function f(o: Int?) {\n    if let Option::Some(o) = o {\n        log("{o}");\n    }\n}')
    assert [symbol.kind for symbol in references(result, "o")] == [SymbolKind.PARAMETER, SymbolKind.VARIABLE]


def test_lambda_parameters() -> None:
    result = checked_with(
        DiagnosticCode.UNKNOWN_NAME,
        'function f(xs: List<Int>, x: String) {\n    let ys = xs.map(|x| x * 2);\n    log(x);\n    log("{y}");\n}',
    )
    assert [symbol.kind for symbol in references(result, "x")] == [SymbolKind.PARAMETER, SymbolKind.PARAMETER]
    (lambda_parameter, function_parameter) = references(result, "x")
    assert lambda_parameter is not function_parameter
    assert lambda_parameter.declaration is not None
    assert lambda_parameter.declaration.span.start.line == 2


def test_lambda_parameter_names_are_checked() -> None:
    found = diagnostics(
        "function f(xs: List<Int>) {\n    let a = xs.map(|chat| 1);\n    let b = xs.map(|myX, myX| 1);\n}"
    )
    assert [d.code for d in found] == [
        DiagnosticCode.RESERVED_NAME,
        DiagnosticCode.INVALID_NAME,
        DiagnosticCode.INVALID_NAME,
    ]
    diagnostic = single_diagnostic("function f(m: Map<String, Int>) { let a = m.filter(|k, k| true); }")
    assert (diagnostic.code, diagnostic.message) == (
        DiagnosticCode.DUPLICATE_BINDING,
        "`k` is bound twice in the same parameter list (first on line 1)",
    )


def test_duplicate_bindings_in_a_match_arm() -> None:
    diagnostic = single_diagnostic(
        "enum P { Two(a: Int, b: Int) }\nfunction f(p: P) {\n    match p {\n        P::Two(x, x) => {}\n    }\n}"
    )
    assert (diagnostic.code, diagnostic.line) == (DiagnosticCode.DUPLICATE_BINDING, 4)


def test_other_expression_forms_are_resolved() -> None:
    found = diagnostics(
        """\
record Entry { user: String, amount: Int }
function f(user: String, e: Entry, s: String) {
    let a = Entry { user, amount: amuont };
    let b = Entry { amount: 1, ..ee };
    let c = [usr, -1];
    let d = [user: nott];
    let n = parse<Integer>(s) ?? 0;
    let m = not flag and Mood::Happy == Mood::Happy;
}
"""
    )
    assert [(d.code, d.message.split("`")[1]) for d in found] == [
        (DiagnosticCode.UNKNOWN_NAME, "amuont"),
        (DiagnosticCode.UNKNOWN_NAME, "ee"),
        (DiagnosticCode.UNKNOWN_NAME, "usr"),
        (DiagnosticCode.UNKNOWN_NAME, "nott"),
        (DiagnosticCode.UNKNOWN_TYPE, "Integer"),
        (DiagnosticCode.UNKNOWN_NAME, "flag"),
    ]
