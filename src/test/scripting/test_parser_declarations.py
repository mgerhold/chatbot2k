"""Tests of the parser: the top level (spec §3.2), types (§3.3) and error recovery between declarations."""

from typing import Final

import pytest

from chatbot2k.scripting import ast
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.diagnostics import DiagnosticCode
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.source import Position
from test.scripting.spec_examples import GIVE_POINTS


def _script(source: str) -> ast.Script:
    """The parsed script; fails if there are diagnostics."""
    result: Final = parse(source)
    assert result.diagnostics == (), result.diagnostics
    return result.script


def _item(source: str) -> ast.TopItem:
    items: Final = _script(source).items
    assert len(items) == 1
    return items[0]


def _diagnostics(source: str) -> tuple[Diagnostic, ...]:
    return parse(source).diagnostics


def _single_diagnostic(source: str) -> Diagnostic:
    diagnostics: Final = _diagnostics(source)
    assert len(diagnostics) == 1, diagnostics
    return diagnostics[0]


def _type(text: str) -> ast.TypeExpression:
    item: Final = _item(f"const X: {text} = 0;")
    assert isinstance(item, ast.ConstDeclaration)
    return item.type


def _named(type_: ast.TypeExpression | ast.ParameterType) -> tuple[str | None, str, tuple[object, ...]]:
    """A compact form of a type for comparisons: `(library, name, arguments)`; options as `("?", inner)`."""
    assert isinstance(type_, ast.NamedType)
    return (
        None if type_.library is None else type_.library.text,
        type_.name.text,
        tuple(_compact(argument) for argument in type_.arguments),
    )


def _compact(type_: ast.TypeExpression) -> object:
    if isinstance(type_, ast.OptionalType):
        return ("?", _compact(type_.inner))
    return _named(type_)


# Spec examples.


def test_the_first_tour_example_parses() -> None:
    script: Final = _script(GIVE_POINTS)
    store, main = script.items
    assert isinstance(store, ast.StoreDeclaration)
    assert store.name.text == "points"
    assert store.per_user
    assert isinstance(main, ast.FunctionDeclaration)
    assert [parameter.name.text for parameter in main.parameters] == ["target", "amount"]
    assert len(main.body.statements) == 2


def test_an_empty_script_has_no_items() -> None:
    assert _script("").items == ()
    assert _script("// only a comment\n").items == ()


def test_items_keep_their_source_order() -> None:
    script: Final = _script(
        """
        function main() { helper(); }
        function helper() {}
        const MAX: Int = 3;
        record Entry { amount: Int }
        enum Kind { A }
        signal done;
        import lib;
        store count: Int = 0;
        """
    )
    assert [type(item) for item in script.items] == [
        ast.FunctionDeclaration,
        ast.FunctionDeclaration,
        ast.ConstDeclaration,
        ast.RecordDeclaration,
        ast.EnumDeclaration,
        ast.SignalDeclaration,
        ast.ImportDeclaration,
        ast.StoreDeclaration,
    ]


# Imports.


def test_import_without_alias() -> None:
    item: Final = _item("import event_history;")
    assert isinstance(item, ast.ImportDeclaration)
    assert item.library.text == "event_history"
    assert item.alias is None


def test_import_with_alias() -> None:
    item: Final = _item("import event_history as history;")
    assert isinstance(item, ast.ImportDeclaration)
    assert item.library.text == "event_history"
    assert item.alias is not None
    assert item.alias.text == "history"


def test_as_is_an_identifier_outside_imports() -> None:
    item: Final = _item("const AS: Int = as;")
    assert isinstance(item, ast.ConstDeclaration)
    assert isinstance(item.value, ast.NameReference)
    assert item.value.name.text == "as"


def test_export_import_is_an_error() -> None:
    diagnostic: Final = _single_diagnostic("export import lib;")
    assert diagnostic.code is DiagnosticCode.EXPORTED_IMPORT
    assert diagnostic.message == "imports can't be exported (they aren't passed on to importers): remove `export`"
    assert diagnostic.start == Position(1, 1)
    assert diagnostic.end == Position(1, 14)
    assert diagnostic.suggestion == "import"
    # The import itself is kept.
    assert isinstance(parse("export import lib;").script.items[0], ast.ImportDeclaration)


# Export.


@pytest.mark.parametrize(
    ("source", "node_type"),
    [
        ("export function f() {}", ast.FunctionDeclaration),
        ("export record R { a: Int }", ast.RecordDeclaration),
        ("export enum E { A }", ast.EnumDeclaration),
        ("export const X: Int = 1;", ast.ConstDeclaration),
        ("export store s: Int = 0;", ast.StoreDeclaration),
        ("export store points: per User Int = 0;", ast.StoreDeclaration),
        ("export signal entry_added;", ast.SignalDeclaration),
    ],
)
def test_every_declaration_can_be_exported(source: str, node_type: type) -> None:
    item: Final = _item(source)
    assert isinstance(item, node_type)
    assert getattr(item, "exported") is True  # noqa: B009 (the node types differ)
    assert item.span.start == Position(1, 1)
    unexported: Final = _item(source.removeprefix("export "))
    assert getattr(unexported, "exported") is False  # noqa: B009


def test_export_needs_a_declaration() -> None:
    diagnostic: Final = _single_diagnostic("export let x = 1;")
    assert diagnostic.code is DiagnosticCode.UNEXPECTED_TOKEN
    assert diagnostic.message == "expected a declaration after `export`, found `let`"


# Functions.


def test_function_without_parameters_and_return_type() -> None:
    item: Final = _item("function main() {}")
    assert isinstance(item, ast.FunctionDeclaration)
    assert item.name.text == "main"
    assert item.parameters == ()
    assert item.return_type is None
    assert item.body.statements == ()
    assert item.body.value is None


def test_function_with_parameters_and_return_type() -> None:
    item: Final = _item("function describe(entry: Entry, mutable n: Int,) ~> String { entry.name }")
    assert isinstance(item, ast.FunctionDeclaration)
    entry, n = item.parameters
    assert (entry.mutable, entry.name.text, _named(entry.type)) == (False, "entry", (None, "Entry", ()))
    assert (n.mutable, n.name.text, _named(n.type)) == (True, "n", (None, "Int", ()))
    assert n.span.start == Position(1, 33)
    assert item.return_type is not None
    assert _named(item.return_type) == (None, "String", ())
    assert isinstance(item.body.value, ast.FieldAccess)


def test_main_with_bounded_and_mutable_parameters() -> None:
    # §5.4.
    item: Final = _item("function main(mutable amount: Int(1..=100), words: List<String>) {}")
    assert isinstance(item, ast.FunctionDeclaration)
    amount, words = item.parameters
    assert amount.mutable
    assert isinstance(amount.type, ast.BoundedType)
    assert amount.type.base.text == "Int"
    assert amount.type.low == ast.NumberBound(value=1, text="1", span=amount.type.low.span)
    assert amount.type.high == ast.NumberBound(value=100, text="100", span=amount.type.high.span)
    assert amount.type.inclusive
    assert _named(words.type) == (None, "List", ((None, "String", ()),))


def test_bounded_types_with_negative_float_and_constant_bounds() -> None:
    item: Final = _item("function main(a: Float(-0.5..<1.5), b: Int(-10..=MAX_AMOUNT)) {}")
    assert isinstance(item, ast.FunctionDeclaration)
    a, b = (parameter.type for parameter in item.parameters)
    assert isinstance(a, ast.BoundedType)
    assert isinstance(a.low, ast.NumberBound)
    assert isinstance(a.high, ast.NumberBound)
    assert (a.base.text, a.low.value, a.high.value, a.inclusive) == ("Float", -0.5, 1.5, False)
    assert a.low.span.start == Position(1, 24)
    assert isinstance(b, ast.BoundedType)
    assert isinstance(b.low, ast.NumberBound)
    assert b.low.value == -10
    assert isinstance(b.high, ast.ConstantBound)
    assert b.high.name.text == "MAX_AMOUNT"


def test_only_int_and_float_can_have_bounds() -> None:
    diagnostic: Final = _single_diagnostic("function main(name: String(1..=3)) {}")
    assert diagnostic.code is DiagnosticCode.INVALID_BOUNDED_TYPE
    assert diagnostic.message == "only `Int` and `Float` can have bounds, not `String`"
    assert diagnostic.start == Position(1, 21)


@pytest.mark.parametrize(
    ("bounds", "message"),
    [
        ("1..", "expected `..=` or `..<` in the bounds, found `..`"),
        ("1..=", "expected an upper bound (both bounds are required): a number or a constant, found `)`"),
        ("..=5", "expected a lower bound: a number or a constant, found `..=`"),
        ("-MAX..=5", "expected a lower bound: a number or a constant, found `MAX`"),
        ("1..=5, 6", "expected `)` after the bounds, found `,`"),
    ],
)
def test_malformed_bounds_are_errors(bounds: str, message: str) -> None:
    diagnostic: Final = _single_diagnostic(f"function main(amount: Int({bounds})) {{}}")
    assert diagnostic.code is DiagnosticCode.UNEXPECTED_TOKEN
    assert diagnostic.message == message


def test_parameters_need_a_type() -> None:
    diagnostic: Final = _single_diagnostic("function f(amount) {}")
    assert diagnostic.message == "parameters need a type: write `amount: Type`"
    assert diagnostic.start == Position(1, 12)
    assert _single_diagnostic("function f(amount Int) {}").start == Position(1, 19)


def test_the_return_arrow_is_a_tilde_arrow() -> None:
    diagnostic: Final = _single_diagnostic("function f() -> Int { 1 }")
    assert diagnostic.message == "the return type arrow is `~>`"
    assert diagnostic.suggestion == "~>"
    assert (diagnostic.start, diagnostic.end) == (Position(1, 14), Position(1, 16))


def test_a_function_needs_a_body() -> None:
    diagnostic: Final = _single_diagnostic("function f();")
    assert diagnostic.message == "expected the function body `{`, found `;`"


# Records and enums.


def test_record_with_fields() -> None:
    item: Final = _item("record Entry {\n    user: String,\n    kind: Kind,\n    time: Timestamp,\n}")
    assert isinstance(item, ast.RecordDeclaration)
    assert item.name.text == "Entry"
    assert [(field.name.text, _named(field.type)[1]) for field in item.fields] == [
        ("user", "String"),
        ("kind", "Kind"),
        ("time", "Timestamp"),
    ]
    assert item.fields[1].span.start == Position(3, 5)
    assert item.span.end == Position(5, 2)


def test_empty_record_is_allowed() -> None:
    item: Final = _item("record Empty {}")
    assert isinstance(item, ast.RecordDeclaration)
    assert item.fields == ()


def test_fields_need_a_type() -> None:
    assert _single_diagnostic("record R { a }").message == "fields need a type: write `a: Type`"


def test_fields_are_separated_by_commas() -> None:
    diagnostic: Final = _single_diagnostic("record R { a: Int b: Int }")
    assert diagnostic.message == "expected `,` or `}` in the record's fields, found `b`"


def test_enum_with_variants_and_data() -> None:
    item: Final = _item("enum Decision { Fulfill, Refund(reason: String, code: Int,), }")
    assert isinstance(item, ast.EnumDeclaration)
    fulfill, refund = item.variants
    assert fulfill.name.text == "Fulfill"
    assert fulfill.fields is None
    assert refund.fields is not None
    assert [field.name.text for field in refund.fields] == ["reason", "code"]


def test_an_enum_needs_a_variant() -> None:
    diagnostic: Final = _single_diagnostic("enum Nothing {}")
    assert diagnostic.code is DiagnosticCode.EMPTY_ENUM
    assert diagnostic.message == "an enum needs at least one variant"
    assert (diagnostic.start, diagnostic.end) == (Position(1, 14), Position(1, 16))


def test_a_variant_without_fields_has_no_parentheses() -> None:
    diagnostic: Final = _single_diagnostic("enum E { A() }")
    assert diagnostic.message == "a variant without fields has no parentheses: write `A`"
    assert diagnostic.suggestion == ""
    item: Final = parse("enum E { A() }").script.items[0]
    assert isinstance(item, ast.EnumDeclaration)
    assert item.variants[0].fields is None


# Constants, stores and signals.


def test_const() -> None:
    item: Final = _item("const MAX_LEN: Int = 200;")
    assert isinstance(item, ast.ConstDeclaration)
    assert item.name.text == "MAX_LEN"
    assert _named(item.type) == (None, "Int", ())
    assert item.value == ast.IntLiteral(value=200, text="200", span=item.value.span)


def test_constants_need_a_type() -> None:
    diagnostic: Final = _single_diagnostic("const MAX = 5;")
    assert diagnostic.message == "constants need a type: write `const MAX: Type = …;`"


def test_store() -> None:
    item: Final = _item('store greeting: String = "hi";')
    assert isinstance(item, ast.StoreDeclaration)
    assert (item.name.text, item.per_user) == ("greeting", False)
    assert isinstance(item.initial_value, ast.StringLiteral)


def test_per_user_store() -> None:
    item: Final = _item("store points: per User Int = 0;")
    assert isinstance(item, ast.StoreDeclaration)
    assert item.per_user
    assert _named(item.type) == (None, "Int", ())


def test_per_is_an_identifier_elsewhere() -> None:
    # A library called `per` in a store's type, and `per` as a value.
    item: Final = _item("store x: per.Entry = per;")
    assert isinstance(item, ast.StoreDeclaration)
    assert not item.per_user
    assert _named(item.type) == ("per", "Entry", ())


def test_per_user_stores_are_keyed_by_user() -> None:
    diagnostic: Final = _single_diagnostic("store points: per Viewer Int = 0;")
    assert diagnostic.message == "per-user stores are written `per User Type`, e.g. `store points: per User Int = 0;`"


def test_stores_need_a_type() -> None:
    assert _single_diagnostic("store count = 0;").message == "stores need a type: write `store count: Type = …;`"


def test_signal() -> None:
    item: Final = _item("signal banner_landed;")
    assert isinstance(item, ast.SignalDeclaration)
    assert item.name.text == "banner_landed"


def test_store_and_signal_are_identifiers_elsewhere() -> None:
    item: Final = _item("function f() { store.add(count, 1); signal.send(done); }")
    assert isinstance(item, ast.FunctionDeclaration)
    assert len(item.body.statements) == 2


# Types.


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Int", (None, "Int", ())),
        ("List<Int>", (None, "List", ((None, "Int", ()),))),
        ("Map<String, Int>", (None, "Map", ((None, "String", ()), (None, "Int", ())))),
        ("List<List<Int>>", (None, "List", ((None, "List", ((None, "Int", ()),)),))),
        ("lib.Entry", ("lib", "Entry", ())),
        ("Option<lib.Entry>", (None, "Option", (("lib", "Entry", ()),))),
        ("(Int)", (None, "Int", ())),
        ("Int?", ("?", (None, "Int", ()))),
        ("List<Int?>?", ("?", (None, "List", (("?", (None, "Int", ())),)))),
        ("(Int?)?", ("?", ("?", (None, "Int", ())))),
    ],
)
def test_types(text: str, expected: object) -> None:
    assert _compact(_type(text)) == expected


def test_double_question_mark_parses_as_nested_option() -> None:
    # `T??` is an error of the checker (spec §3.3); the parser keeps both layers so it can report it.
    assert _compact(_type("Int??")) == ("?", ("?", (None, "Int", ())))
    assert _compact(_type("Int? ?")) == ("?", ("?", (None, "Int", ())))


def test_closing_angle_before_equals_is_split() -> None:
    item: Final = _item("const XS: List<Int>= 0;")
    assert isinstance(item, ast.ConstDeclaration)
    assert _named(item.type) == (None, "List", ((None, "Int", ()),))
    assert item.type.span.end == Position(1, 20)


def test_type_spans() -> None:
    type_: Final = _type("Map<String, lib.Entry?>")
    assert isinstance(type_, ast.NamedType)
    assert (type_.span.start, type_.span.end) == (Position(1, 10), Position(1, 33))
    inner: Final = type_.arguments[1]
    assert isinstance(inner, ast.OptionalType)
    assert (inner.span.start, inner.span.end) == (Position(1, 22), Position(1, 32))


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("List<Int", "expected `>` or `,` in the type arguments, found `=`"),
        ("List<>", "expected a type, found `>`"),
        ("42", "expected a type, found `42`"),
        ("lib.", "expected a type name after `.`, found `=`"),
    ],
)
def test_malformed_types_are_errors(text: str, message: str) -> None:
    diagnostic: Final = _single_diagnostic(f"const X: {text} = 0;")
    assert diagnostic.message == message


# Top-level errors and recovery.


@pytest.mark.parametrize(
    "source",
    ['chat.send("hi");', "let x = 1;", "if ready { go(); }", "x = 1;", "for x in xs {}", "return;"],
)
def test_top_level_code_is_an_error(source: str) -> None:
    diagnostic: Final = _single_diagnostic(source + "\nfunction main() {}")
    assert diagnostic.code is DiagnosticCode.TOP_LEVEL_CODE
    assert diagnostic.message == (
        "code isn't allowed at the top level: a script holds declarations only, put statements into a function "
        + "(e.g. `main`)"
    )
    assert diagnostic.start == Position(1, 1)
    # The declaration after it is still parsed.
    assert [type(item) for item in parse(source + "\nfunction main() {}").script.items] == [ast.FunctionDeclaration]


def test_unexpected_top_level_token() -> None:
    diagnostic: Final = _single_diagnostic("=> function main() {}")
    assert diagnostic.message == (
        "expected a declaration (`function`, `record`, `enum`, `const`, `store`, `signal` or `import`), found `=>`"
    )


def test_stray_semicolon_at_the_top_level() -> None:
    diagnostic: Final = _single_diagnostic("function f() {};")
    assert diagnostic.code is DiagnosticCode.STRAY_SEMICOLON
    assert diagnostic.message == "stray `;`: remove it"
    assert diagnostic.suggestion == ""
    assert diagnostic.start == Position(1, 16)


def test_unmatched_closing_brace_at_the_top_level() -> None:
    diagnostic: Final = _single_diagnostic("function f() {} }")
    assert diagnostic.message == "unmatched `}`"
    assert diagnostic.start == Position(1, 17)


def test_errors_in_several_declarations_are_all_reported() -> None:
    result: Final = parse(
        """
        const A = 1;
        record R { a Int }
        function ok() {}
        enum E {}
        store s: = 0;
        function also_ok() {}
        """
    )
    assert [(d.line, d.code) for d in result.diagnostics] == [
        (2, DiagnosticCode.UNEXPECTED_TOKEN),
        (3, DiagnosticCode.UNEXPECTED_TOKEN),
        (5, DiagnosticCode.EMPTY_ENUM),
        (6, DiagnosticCode.UNEXPECTED_TOKEN),
    ]
    names: Final = [item.name.text for item in result.script.items if isinstance(item, ast.FunctionDeclaration)]
    assert names == ["ok", "also_ok"]


def test_a_function_with_a_broken_header_is_skipped_up_to_the_next_declaration() -> None:
    result: Final = parse("function f(a Int) {\n    let x = 1;\n}\nfunction g() {}")
    assert len(result.diagnostics) == 1
    assert [item.name.text for item in result.script.items if isinstance(item, ast.FunctionDeclaration)] == ["g"]


def test_lexer_and_parser_diagnostics_are_merged_in_order() -> None:
    result: Final = parse("const X = 1;\nconst Y: Int = 01;")
    assert [(d.line, d.code) for d in result.diagnostics] == [
        (1, DiagnosticCode.UNEXPECTED_TOKEN),
        (2, DiagnosticCode.INVALID_NUMBER),
    ]


def test_declaration_spans() -> None:
    script: Final = _script("// comment\nexport function f(a: Int) {\n}\n")
    function: Final = script.items[0]
    assert isinstance(function, ast.FunctionDeclaration)
    assert (function.span.start, function.span.end) == (Position(2, 1), Position(3, 2))
    assert (function.name.span.start, function.name.span.end) == (Position(2, 17), Position(2, 18))
    assert script.span.end == Position(4, 1)
