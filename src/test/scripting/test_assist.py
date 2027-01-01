"""Tests of the code editor's analysis (#634, `chatbot2k.scripting.assist`): symbols with their scopes, occurrences for
rename, expression types, calls and types for completion and hover help."""

from typing import Final

from chatbot2k.scripting.assist import Json
from chatbot2k.scripting.assist import analyze
from chatbot2k.scripting.assist import catalogue
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.script import check_script
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.triggers import TriggerKind

_SCRIPT: Final = """store count: Int = 0;

function twice(n: Int) ~> Int {
    n * 2
}

function main(name: String) {
    let mutable total = count.twice();
    for x in [1, 2] {
        total += x;
    }
    count += 1;
    let name = name.upper();
    chat.reply("Hi {name} {total}");
}
"""


def _analyze(source: str) -> dict[str, Json]:
    parsed: Final = parse(source)
    assert not parsed.diagnostics
    context: Final = CheckContext.for_triggers([TriggerKind.COMMAND])
    check: Final = check_script(parsed.script, context)
    assert not check.diagnostics, check.diagnostics
    return analyze(parsed.script, check, context)


def _symbols(result: dict[str, Json]) -> list[dict[str, Json]]:
    symbols: Final = result["symbols"]
    assert isinstance(symbols, list)
    return [symbol for symbol in symbols if isinstance(symbol, dict)]


def _occurrences(result: dict[str, Json], index: int) -> list[list[Json]]:
    occurrences: Final = result["occurrences"]
    assert isinstance(occurrences, list)
    return [o[:4] for o in occurrences if isinstance(o, list) and o[4] == index]


def test_symbols_have_kinds_types_details_and_scopes() -> None:
    symbols: Final = {(s["name"], s["kind"]): s for s in _symbols(_analyze(_SCRIPT))}
    assert symbols["count", "store"]["detail"] == "store count: Int"
    assert symbols["count", "store"]["scope"] is None  # Top-level: the whole script.
    assert symbols["twice", "function"]["detail"] == "function twice(n: Int) ~> Int"
    assert symbols["n", "parameter"]["scope"] == [3, 31, 5, 2]  # The function's body.
    assert symbols["total", "variable"]["type"] == "Int"
    assert symbols["total", "variable"]["detail"] == "let mutable total: Int"
    assert symbols["total", "variable"]["scope"] == [8, 39, 15, 2]  # From after the `let` to the block's end.
    assert symbols["x", "variable"]["scope"] == [9, 21, 11, 6]  # The loop's body.


def test_occurrences_follow_the_name_resolution() -> None:
    result: Final = _analyze(_SCRIPT)
    symbols: Final = _symbols(result)
    names: Final = [(s["name"], s["kind"]) for s in symbols]
    # The parameter `name` and the variable `name` that shadows it are different symbols.
    parameter: Final = names.index(("name", "parameter"))
    variable: Final = names.index(("name", "variable"))
    assert _occurrences(result, parameter) == [[7, 15, 7, 19], [13, 16, 13, 20]]
    assert _occurrences(result, variable) == [[13, 9, 13, 13], [14, 21, 14, 25]]
    # `count.twice()` calls the function by UFCS: renaming `twice` renames it there too.
    assert [8, 31, 8, 36] in _occurrences(result, names.index(("twice", "function")))
    # The store is written by `count += 1`.
    assert [12, 5, 12, 10] in _occurrences(result, names.index(("count", "store")))


def test_calls_and_expression_types() -> None:
    result: Final = _analyze(_SCRIPT)
    calls: Final = result["calls"]
    assert isinstance(calls, list)
    assert [13, 21, 13, 26, "method", "String.upper() ~> String"] in calls
    assert [14, 10, 14, 15, "built-in function", "chat.reply(text: String)"] in calls
    expressions: Final = result["expressions"]
    assert isinstance(expressions, list)
    assert [13, 16, 13, 28, "String"] in expressions  # `name.upper()`


def test_types_include_the_trigger_and_the_built_in_records() -> None:
    types: Final = _analyze(_SCRIPT)["types"]
    assert isinstance(types, list)
    by_name: Final = {t["name"]: t for t in types if isinstance(t, dict)}
    assert by_name["Trigger"]["kind"] == "enum"
    assert by_name["User"]["kind"] == "record"


def test_the_catalogue_lists_the_built_ins() -> None:
    result: Final = catalogue()
    functions: Final = result["functions"]
    assert isinstance(functions, list)
    reply: Final = next(f for f in functions if isinstance(f, dict) and f["text"] == "chat.reply(text: String)")
    assert reply["namespace"] == "chat"
    assert reply["flags"] == ["effect"]
    # Its description and where it may be called (#663).
    assert str(reply["description"]).startswith("Answers the chat message")
    assert reply["notes"] == ["Only in chat command and chat pattern scripts."]
    methods: Final = result["methods"]
    assert isinstance(methods, dict)
    assert "upper" in [m["name"] for m in methods["String"] if isinstance(m, dict)]  # pyright: ignore[reportGeneralTypeIssues, reportUnknownVariableType, reportOptionalIterable]


_TYPES_SCRIPT: Final = """record Entry { user: String, amount: Int }
enum Mood { Happy, Sad(reason: String) }

function show(e: Entry) ~> String {
    e.user
}

function main(user: String) {
    let e = Entry { user, amount: 1 };
    let m = Mood::Sad(e.show());
    let line = match m {
        Mood::Happy => "yay",
        Mood::Sad(reason) => reason,
    };
    chat.reply("{line} {e.amount}");
}
"""


def _occurrence_extras(result: dict[str, Json], index: int) -> list[Json]:
    occurrences: Final = result["occurrences"]
    assert isinstance(occurrences, list)
    return [o[5] for o in occurrences if isinstance(o, list) and o[4] == index and len(o) > 5]  # noqa: PLR2004


def test_the_scripts_types_fields_and_variants_are_symbols() -> None:
    result: Final = _analyze(_TYPES_SCRIPT)
    symbols: Final = _symbols(result)
    names: Final = [(s["name"], s["kind"]) for s in symbols]
    entry: Final = names.index(("Entry", "record"))
    # The declaration, the parameter's type and the record literal.
    assert _occurrences(result, entry) == [[1, 8, 1, 13], [4, 18, 4, 23], [9, 13, 9, 18]]
    user_field: Final = names.index(("user", "field"))
    assert symbols[user_field]["detail"] == "Entry.user: String"
    assert symbols[user_field]["siblings"] == ["amount"]
    # The declaration, `e.user` and the shorthand `Entry { user }`; not `e.show()` (UFCS) or the parameter `user`.
    assert _occurrences(result, user_field) == [[1, 16, 1, 20], [5, 7, 5, 11], [9, 21, 9, 25]]
    assert _occurrence_extras(result, user_field) == [{"shorthand": True}]
    # The parameter `user` is the shorthand's value: one occurrence there, not two.
    parameter: Final = names.index(("user", "parameter"))
    assert _occurrences(result, parameter) == [[8, 15, 8, 19], [9, 21, 9, 25]]
    assert _occurrences(result, names.index(("amount", "field"))) == [[1, 30, 1, 36], [9, 27, 9, 33], [15, 27, 15, 33]]
    # Variants in expressions and patterns; the enum's name with them.
    assert _occurrences(result, names.index(("Sad", "variant"))) == [[2, 20, 2, 23], [10, 19, 10, 22], [13, 15, 13, 18]]
    assert len(_occurrences(result, names.index(("Mood", "enum")))) == 4  # noqa: PLR2004
    assert symbols[names.index(("reason", "variant field"))]["detail"] == "Mood::Sad(reason): String"
    # `e.show()` calls `show` by UFCS on an `Entry` (the clash check looks for methods of the receiver's type).
    assert _occurrence_extras(result, names.index(("show", "function"))) == [{"receiver": "Entry"}]
