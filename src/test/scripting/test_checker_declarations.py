"""Tests of type resolution and declaration checks (spec §3.3, §4.2–§4.4, §3.2 initializer cycles)."""

from typing import Final

import pytest

from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.declarations import DeclarationCheck
from chatbot2k.scripting.checker.declarations import LibraryInterface
from chatbot2k.scripting.checker.scopes import SymbolKind
from chatbot2k.scripting.checker.types import ASSET
from chatbot2k.scripting.checker.types import BUILTIN_TYPES
from chatbot2k.scripting.checker.types import INT
from chatbot2k.scripting.checker.types import STRING
from chatbot2k.scripting.checker.types import USER
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.checker.types import Field
from chatbot2k.scripting.checker.types import ListType
from chatbot2k.scripting.checker.types import MapType
from chatbot2k.scripting.checker.types import OptionType
from chatbot2k.scripting.checker.types import RecordType
from chatbot2k.scripting.checker.types import StoreEntryType
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.checker.types import Variant
from chatbot2k.scripting.checker.types import describe
from chatbot2k.scripting.diagnostics import DiagnosticCode
from test.scripting import spec_examples
from test.scripting.checker_helpers import LIBRARY
from test.scripting.checker_helpers import SCRIPT
from test.scripting.checker_helpers import clean
from test.scripting.checker_helpers import diagnostics
from test.scripting.checker_helpers import single_diagnostic
from test.scripting.checker_helpers import trigger_enum
from test.scripting.spec_examples import GIVE_POINTS

_ENTRY = RecordType("Entry", library="history")
_KIND = EnumType("Kind", library="history")
_KIND.variants = (Variant("Follow", None), Variant("Raid", None))
_HISTORY = CheckContext(
    trigger=trigger_enum(), libraries={"history": LibraryInterface(types={"Entry": _ENTRY, "Kind": _KIND})}
)


def _store_type(result: DeclarationCheck, name: str) -> Type | None:
    symbol = result.scope.lookup_here(name)
    assert symbol is not None
    return symbol.type


def _resolved(type_text: str, context: CheckContext = _HISTORY) -> Type | None:
    result = clean(f"import history;\nfunction f(x: {type_text}) {{}}", context)
    symbol = result.scope.lookup_here("f")
    assert symbol is not None
    assert symbol.signature is not None
    return symbol.signature.parameters[0]


# Spec examples.


def test_spec_example_give_points() -> None:
    result = clean(GIVE_POINTS)
    points = result.scope.lookup_here("points")
    assert points is not None
    assert (points.kind, points.type) == (SymbolKind.STORE, INT)


# Type resolution (§3.3, §4.2).


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("Int", INT),
        ("String", STRING),
        ("Asset", ASSET),
        ("User", USER),
        ("List<Int>", ListType(INT)),
        ("List<List<Int>>", ListType(ListType(INT))),
        ("Map<String, Int>", MapType(STRING, INT)),
        ("Int?", OptionType(INT)),
        ("Option<Int>", OptionType(INT)),
        ("Option<Option<Int>>", OptionType(OptionType(INT))),
        ("Option<Int?>", OptionType(OptionType(INT))),
        ("List<Int?>", ListType(OptionType(INT))),
        ("List<Int>?", OptionType(ListType(INT))),
        ("StoreEntry<Int>", StoreEntryType(INT)),
        ("history.Entry", _ENTRY),
        ("Map<history.Kind, Int>", MapType(_KIND, INT)),
    ],
)
def test_type_resolution(written: str, expected: Type) -> None:
    assert _resolved(written) == expected


def test_describe() -> None:
    assert describe(MapType(STRING, ListType(OptionType(INT)))) == "Map<String, List<Int?>>"
    assert describe(OptionType(OptionType(INT))) == "Option<Int?>"
    assert describe(_ENTRY) == "history.Entry"


def test_name_types_are_marked() -> None:
    assert ASSET.name_type
    assert not STRING.name_type


def test_annotations_are_recorded() -> None:
    result = clean(
        "store recent: List<Int> = recent_default();\n"
        + "function recent_default() ~> List<Int> { recent_default() }\n"
        + "function f(n: Int) { let x: Int? = n; }"
    )
    assert sorted(describe(type_) for type_ in result.annotations.values()) == ["Int", "Int?", "List<Int>", "List<Int>"]


@pytest.mark.parametrize(
    ("written", "message", "suggestion"),
    [
        ("Int??", "`Int??` isn't allowed: write nested options as `Option<Option<Int>>`", "Option<Option<Int>>"),
        ("(Int?)?", "`Int??` isn't allowed: write nested options as `Option<Option<Int>>`", "Option<Option<Int>>"),
        (
            "List<String>??",
            "`List<String>??` isn't allowed: write nested options as `Option<Option<List<String>>>`",
            "Option<Option<List<String>>>",
        ),
    ],
)
def test_nested_option_shorthand_is_an_error(written: str, message: str, suggestion: str) -> None:
    diagnostic = single_diagnostic(f"function f(x: {written}) {{}}")
    assert (diagnostic.code, diagnostic.message, diagnostic.suggestion) == (
        DiagnosticCode.NESTED_OPTION,
        message,
        suggestion,
    )


@pytest.mark.parametrize(
    ("written", "message"),
    [
        ("List", "`List` needs 1 type argument: `List<T>`"),
        ("Map<Int>", "`Map` needs 2 type arguments: `Map<K, V>`"),
        ("Option<Int, Int>", "`Option` needs 1 type argument: `Option<T>`"),
        ("Int<String>", "`Int` doesn't take type arguments"),
        ("Entry<Int>", "`Entry` doesn't take type arguments"),
    ],
)
def test_wrong_number_of_type_arguments(written: str, message: str) -> None:
    diagnostic = single_diagnostic(f"record Entry {{}}\nfunction f(x: {written}) {{}}")
    assert (diagnostic.code, diagnostic.message) == (DiagnosticCode.WRONG_TYPE_ARGUMENTS, message)


def test_unknown_type_with_suggestion() -> None:
    diagnostic = single_diagnostic("record Question {}\nfunction f(q: Questoin) {}")
    assert (diagnostic.code, diagnostic.message, diagnostic.suggestion) == (
        DiagnosticCode.UNKNOWN_TYPE,
        "unknown type `Questoin`: did you mean `Question`?",
        "Question",
    )
    diagnostic = single_diagnostic("function f(s: Strng) {}")
    assert diagnostic.suggestion == "String"


def test_unknown_type_in_a_let_annotation() -> None:
    diagnostic = single_diagnostic("function f(n: Int) { let x: Integer = n; }")
    assert diagnostic.code is DiagnosticCode.UNKNOWN_TYPE


def test_trigger_type() -> None:
    trigger = trigger_enum()
    result = clean("function main(t: Trigger) {}", CheckContext(trigger=trigger))
    assert result.types["Trigger"] is trigger
    diagnostic = single_diagnostic("function f(t: Trigger) {}", LIBRARY)
    assert (diagnostic.code, diagnostic.message) == (
        DiagnosticCode.UNKNOWN_TYPE,
        "`Trigger` only exists in scripts with triggers; this script has none (it's a library)",
    )


# Library types (`lib.Type`).


def test_library_type_needs_an_import() -> None:
    diagnostic = single_diagnostic("function f(e: history.Entry) {}", _HISTORY)
    assert (diagnostic.code, diagnostic.message) == (
        DiagnosticCode.UNKNOWN_LIBRARY,
        "unknown library `history`: import it first (`import history;`)",
    )


def test_library_type_through_an_alias() -> None:
    result = clean("import history as h;\nfunction f(e: h.Entry) {}", _HISTORY)
    symbol = result.scope.lookup_here("f")
    assert symbol is not None
    assert symbol.signature is not None
    assert symbol.signature.parameters == (_ENTRY,)


def test_unknown_library() -> None:
    diagnostic = single_diagnostic("import nowhere;\nfunction f(e: nowhere.Entry) {}", _HISTORY)
    assert (diagnostic.code, diagnostic.message) == (DiagnosticCode.UNKNOWN_LIBRARY, "there is no library `nowhere`")


def test_library_without_the_type() -> None:
    diagnostic = single_diagnostic("import history;\nfunction f(e: history.Entyr) {}", _HISTORY)
    assert (diagnostic.code, diagnostic.message, diagnostic.suggestion) == (
        DiagnosticCode.UNKNOWN_TYPE,
        "library `history` has no exported type `Entyr`: did you mean `Entry`?",
        "Entry",
    )


def test_a_value_is_not_a_library() -> None:
    diagnostic = single_diagnostic("store history: Int = 0;\nfunction f(e: history.Entry) {}", _HISTORY)
    assert diagnostic.message == "`history` is a store here, not an imported library"


# Map keys (§4.2).


def test_map_keys() -> None:
    clean("enum Kind { Follow, Raid }\nfunction f(a: Map<String, Int>, b: Map<Int, Int>, c: Map<Kind, Int>) {}")
    found = diagnostics(
        "function f(a: Map<Float, Int>, b: Map<Mood, Int>, c: Map<Entry, Int>, d: Map<Int?, Int>) {}\n"
        + "enum Mood { Happy, Sad(reason: String) }\nrecord Entry {}"
    )
    assert [(d.code, d.message) for d in found] == [
        (
            DiagnosticCode.INVALID_MAP_KEY,
            f"`{key}` can't be a map key: keys are `String`, `Int` or an enum without data",
        )
        for key in ("Float", "Mood", "Entry", "Int?")
    ]


# Records (§4.3).


def test_record_fields() -> None:
    result = clean("record Entry {\n    user: String,\n    amount: Int,\n    tags: List<String>,\n}")
    entry = result.types["Entry"]
    assert isinstance(entry, RecordType)
    assert entry.fields == (Field("user", STRING), Field("amount", INT), Field("tags", ListType(STRING)))
    assert not entry.builtin


def test_records_are_nominal() -> None:
    result = clean("record A { x: Int }\nrecord B { x: Int }")
    assert result.types["A"] != result.types["B"]


def test_empty_record_is_allowed() -> None:
    result = clean("record Empty {}")
    empty = result.types["Empty"]
    assert isinstance(empty, RecordType)
    assert empty.fields == ()


def test_duplicate_fields() -> None:
    diagnostic = single_diagnostic("record Entry {\n    user: String,\n    user: Int,\n}")
    assert (diagnostic.code, diagnostic.message, diagnostic.line) == (
        DiagnosticCode.DUPLICATE_DECLARATION,
        "the field `user` is already declared on line 2",
        3,
    )


@pytest.mark.parametrize(
    "field_type", ["List<Node>", "Node?", "Option<Node>", "Map<String, Node>", "List<Node>?", "Map<String, Node?>"]
)
def test_records_may_contain_themselves_through_containers(field_type: str) -> None:
    clean(f"record Node {{ value: Int, children: {field_type} }}")


def test_a_record_may_not_contain_itself_directly() -> None:
    diagnostic = single_diagnostic("record Node {\n    value: Int,\n    next: Node,\n}")
    assert (diagnostic.code, diagnostic.line, diagnostic.column) == (DiagnosticCode.UNBUILDABLE_TYPE, 3, 11)
    assert diagnostic.message == (
        "record `Node` can't be built: every value of it needs a value of itself (`Node.next: Node`); break the "
        + "cycle with `List`, `Map`, `Option` or an enum variant without it, e.g. `Node?`"
    )
    assert diagnostic.suggestion == "Node?"


def test_records_may_not_contain_each_other_directly() -> None:
    diagnostic = single_diagnostic("record A { b: B }\nrecord B { c: C }\nrecord C { a: A, d: D }\nrecord D { b: B? }")
    assert diagnostic.code is DiagnosticCode.UNBUILDABLE_TYPE
    assert diagnostic.message.startswith(
        "record `A` can't be built: every value of it needs a value of itself (`A.b: B` → `B.c: C` → `C.a: A`); "
    )
    assert diagnostic.line == 1


def test_a_type_that_only_contains_an_unbuildable_group_gets_no_error_of_its_own() -> None:
    found = diagnostics("record Outer { inner: Node }\nrecord Node { next: Node }")
    assert [(d.code, d.line) for d in found] == [(DiagnosticCode.UNBUILDABLE_TYPE, 2)]


def test_one_error_per_group() -> None:
    found = diagnostics("record A { a: A }\nenum E { X(e: E) }\nrecord R { s: S }\nrecord S { r: R }")
    assert [(d.code, d.line) for d in found] == [(DiagnosticCode.UNBUILDABLE_TYPE, line) for line in (1, 2, 3)]


# Enums (§4.4).


def test_enum_variants() -> None:
    result = clean("enum Mood {\n    Happy,\n    Sad(reason: String),\n    Excited(level: Int, reason: String),\n}")
    mood = result.types["Mood"]
    assert isinstance(mood, EnumType)
    assert mood.variants == (
        Variant("Happy", None),
        Variant("Sad", (Field("reason", STRING),)),
        Variant("Excited", (Field("level", INT), Field("reason", STRING))),
    )
    assert mood.has_data
    assert mood.constructible


def test_duplicate_variants_and_variant_fields() -> None:
    found = diagnostics("enum Mood {\n    Happy,\n    Happy,\n    Sad(reason: String, reason: Int),\n}")
    assert [(d.code, d.message) for d in found] == [
        (DiagnosticCode.DUPLICATE_DECLARATION, "the variant `Happy` is already declared on line 2"),
        (DiagnosticCode.DUPLICATE_DECLARATION, "the field `reason` is already declared on line 4"),
    ]


@pytest.mark.parametrize(
    "source",
    [
        "enum Tree { Leaf, Node(left: Tree, right: Tree) }",
        "enum Tree { Node(left: Tree, right: Tree), Leaf(value: Int) }",
        "record R { e: E }\nenum E { X(r: R), Y }",  # A record-enum cycle with a way out through `E::Y`.
        "record R { e: E }\nenum E { X(r: R), Y(n: Int) }",
        "enum E { X(r: R) }\nrecord R { e: E? }",
        "enum E { X(es: List<E>) }",  # `List`, `Map` and `Option` are always buildable (empty, `none`).
        "enum E { X(m: Map<String, E>, o: E?) }",
        "enum A { X(b: B) }\nenum B { Y(a: A), Z }",
    ],
)
def test_buildable_recursive_types(source: str) -> None:
    clean(source)


def test_an_enum_whose_every_variant_needs_itself_is_an_error() -> None:
    diagnostic = single_diagnostic("enum E {\n    A(e: E),\n    B(n: Int, e: E),\n}")
    assert (diagnostic.code, diagnostic.line, diagnostic.column) == (DiagnosticCode.UNBUILDABLE_TYPE, 2, 10)
    assert diagnostic.message.startswith(
        "enum `E` can't be built: every value of it needs a value of itself (`E::A(e: E)`); "
    )
    assert diagnostic.suggestion == "E?"


def test_a_record_enum_cycle_without_a_way_out_is_an_error() -> None:
    diagnostic = single_diagnostic("record R { e: E }\nenum E { X(r: R) }")
    assert diagnostic.code is DiagnosticCode.UNBUILDABLE_TYPE
    assert diagnostic.message.startswith(
        "record `R` can't be built: every value of it needs a value of itself (`R.e: E` → `E::X(r: R)`); "
    )
    assert (diagnostic.line, diagnostic.suggestion) == (1, "E?")


def test_types_from_elsewhere_are_buildable() -> None:
    clean("import history;\nrecord R { entry: history.Entry, kind: history.Kind }", _HISTORY)
    clean("enum Mood { Happy }\nrecord R { t: Trigger, u: User, m: Mood }")


# Constants, stores and their initializers (§3.2, §5.6).


def test_const_and_store_types() -> None:
    result = clean(
        "const LIMIT: Int = 3;\nstore names: List<String> = defaults();\nstore points: per User Int = LIMIT;\n"
        + "function defaults() ~> List<String> { defaults() }"
    )
    assert _store_type(result, "LIMIT") == INT
    assert _store_type(result, "names") == ListType(STRING)
    assert _store_type(result, "points") == INT
    points = result.scope.lookup_here("points")
    assert points is not None
    assert points.mutable


def test_initializers_may_refer_to_each_other_without_cycles() -> None:
    clean("const B: Int = A;\nconst A: Int = 1;\nstore s: Int = B;")


def test_initializer_referring_to_itself() -> None:
    diagnostic = single_diagnostic("const A: Int = A;")
    assert (diagnostic.code, diagnostic.message) == (
        DiagnosticCode.INITIALIZER_CYCLE,
        "the initializer of `A` refers to itself (`A` → `A`): constant and store initializers can't form cycles",
    )


def test_initializer_cycle() -> None:
    diagnostic = single_diagnostic(
        "store first: Int = SECOND;\nconst SECOND: Int = THIRD;\nconst THIRD: Int = { first };"
    )
    assert (diagnostic.code, diagnostic.line) == (DiagnosticCode.INITIALIZER_CYCLE, 1)
    assert diagnostic.message == (
        "the initializer of `first` refers to itself through other initializers (`first` → `SECOND` → `THIRD` → "
        + "`first`): constant and store initializers can't form cycles"
    )


def test_bounded_parameter_bounds_are_resolved() -> None:
    clean("const MAX_AMOUNT: Int = 100;\nfunction main(amount: Int(1..=MAX_AMOUNT)) {}")
    diagnostic = single_diagnostic("const MAX_AMOUNT: Int = 100;\nfunction main(amount: Int(1..=MAX_AMOUNTS)) {}")
    assert (diagnostic.code, diagnostic.suggestion) == (DiagnosticCode.UNKNOWN_NAME, "MAX_AMOUNT")


def test_function_signature() -> None:
    result = clean("function f(a: Int, b: String?) ~> List<Int> { f(a, b) }", SCRIPT)
    symbol = result.scope.lookup_here("f")
    assert symbol is not None
    assert symbol.signature is not None
    assert symbol.signature.parameters == (INT, OptionType(STRING))
    assert symbol.signature.return_type == ListType(INT)


# Every example of the spec passes the declaration and name checks (§11.1: "the spec is the test plan").

# Stand-ins for the catalogue's built-in enums that the examples write as types (PR 6 provides the real ones).
_CATALOGUE_STANDINS = CheckContext(
    trigger=trigger_enum(),
    builtin_types={
        **BUILTIN_TYPES,
        **{name: EnumType(name, builtin=True) for name in ("Decision", "Platform", "Level", "Language", "TtsResult")},
    },
)

# Snippets that use names they don't declare themselves (the surrounding text declares them).
_SNIPPET_GAPS: dict[int, list[tuple[DiagnosticCode, str]]] = {
    id(spec_examples.INTERPOLATIONS): [(DiagnosticCode.UNKNOWN_TYPE, "Entry")],
    id(spec_examples.STORES): [(DiagnosticCode.UNKNOWN_LIBRARY, "history")],
    id(spec_examples.SPAWNS): [(DiagnosticCode.UNKNOWN_NAME, "fireworks"), (DiagnosticCode.UNKNOWN_NAME, "alerts")],
    # §6.3.4 shows the built-in `Decision` next to its use; a script can't declare it again.
    id(spec_examples.DECISION): [(DiagnosticCode.RESERVED_NAME, "Decision")],
}

# §6.2 lists the definitions of built-in records and enums; they aren't code a script may contain.
_BUILT_IN_LISTINGS: Final = (spec_examples.BUILT_IN_USER, spec_examples.BUILT_IN_ENUMS)


@pytest.mark.parametrize(
    "source", [example for example in spec_examples.ALL_EXAMPLES if example not in _BUILT_IN_LISTINGS]
)
def test_spec_examples_pass_the_declaration_checks(source: str) -> None:
    found = diagnostics(source, _CATALOGUE_STANDINS)
    expected = _SNIPPET_GAPS.get(id(source), [])
    assert [(d.code, d.message.split("`")[1]) for d in found] == expected
