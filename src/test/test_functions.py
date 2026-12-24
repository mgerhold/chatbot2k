"""Tests for functions and library scripts (#331): `FUNCTION`, `RETURN`, `IMPORT`, calls of functions, and the checks
when saving."""

from typing import Final
from typing import Optional

import pytest

from chatbot2k.database.engine import Database
from chatbot2k.scripting_engine.analysis import check_script
from chatbot2k.scripting_engine.compiler import CompiledScript
from chatbot2k.scripting_engine.compiler import CompileError
from chatbot2k.scripting_engine.compiler import compile_script
from chatbot2k.scripting_engine.effects import ChatMessageEffect
from chatbot2k.scripting_engine.effects import PreviewEffects
from chatbot2k.scripting_engine.environment import ExecutionBudget
from chatbot2k.scripting_engine.environment import ExecutionEnvironment
from chatbot2k.scripting_engine.lexer import Lexer
from chatbot2k.scripting_engine.lexer import LexerError
from chatbot2k.scripting_engine.libraries import database_library_resolver
from chatbot2k.scripting_engine.libraries import importers
from chatbot2k.scripting_engine.parser import FunctionCallError
from chatbot2k.scripting_engine.parser import FunctionDeclarationError
from chatbot2k.scripting_engine.parser import LibraryContentError
from chatbot2k.scripting_engine.parser import LibraryImportError
from chatbot2k.scripting_engine.parser import MisplacedDeclarationError
from chatbot2k.scripting_engine.parser import MissingReturnError
from chatbot2k.scripting_engine.parser import NameTakenError
from chatbot2k.scripting_engine.parser import NoValueError
from chatbot2k.scripting_engine.parser import Parser
from chatbot2k.scripting_engine.parser import ReturnError
from chatbot2k.scripting_engine.parser import UnknownNamespaceError
from chatbot2k.scripting_engine.parser import UnknownVariableError
from chatbot2k.scripting_engine.parser import UnreachableCodeError
from chatbot2k.scripting_engine.stores import StoreKey
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.scripting_engine.types.ast import CURRENT_LANGUAGE_VERSION
from chatbot2k.scripting_engine.types.ast import Script
from chatbot2k.scripting_engine.types.execution_error import ExecutionError
from chatbot2k.scripting_engine.types.value import NumberValue
from test.mock_store import MockStore
from test.test_execution import _app_state  # type: ignore[reportPrivateUsage]


def _parse(source: str) -> Script:
    return Parser("!test", Lexer(source).tokenize()).parse()


async def _run(
    source: str, *, database: Optional[Database] = None, store: Optional[MockStore] = None, max_steps: int = 10_000
) -> tuple[Optional[str], list[str]]:
    """Runs a command script (with the libraries of `database`): its output and the chat messages it sent."""
    app_state: Final = _app_state(database)
    script: Final = Parser(
        "!test", Lexer(source).tokenize(), libraries=database_library_resolver(app_state.database)
    ).parse()
    effects: Final = PreviewEffects()

    async def call_script(script_name: str, *args: str, environment: ExecutionEnvironment) -> str:
        raise ExecutionError(f"Script '{script_name}' not found.")

    output: Final = await script.execute(
        [],
        environment=ExecutionEnvironment(
            persistent_store=store if store is not None else MockStore({}),
            effects=effects,
            budget=ExecutionBudget(max_steps=max_steps),
            trigger="command",
        ),
        call_script=call_script,
        app_state=app_state,
    )
    return output, [effect.text for effect in effects.recorded if isinstance(effect, ChatMessageEffect)]


async def _output(source: str, database: Optional[Database] = None) -> Optional[str]:
    output, _ = await _run(source, database=database)
    return output


async def _add_library(database: Database, name: str, source: str) -> Script:
    compiled: Final = await compile_script(name, source, (), _app_state(database), is_library=True)
    assert isinstance(compiled, CompiledScript), compiled
    database.add_library_script(name=name, source_code=source, script_json=compiled.script_json, stores=compiled.stores)
    return compiled.script


@pytest.fixture
def database() -> Database:
    return _app_state().database


# --- Functions ---


@pytest.mark.asyncio
async def test_a_function_with_parameters_and_a_return_value() -> None:
    source: Final = (
        "FUNCTION greet(name: string, times: number) ~> string {\n"
        + "    LET parts = for 1..=times as i yeet 'Hi ' + name;\n"
        + "    RETURN join(parts, ' ');\n"
        + "}\n"
        + "PRINT greet('Bob', 2);"
    )
    assert await _output(source) == "Hi Bob Hi Bob"
    assert _parse(source).language_version == CURRENT_LANGUAGE_VERSION == 5


@pytest.mark.asyncio
async def test_a_function_without_a_value_is_a_call_statement_and_returns_early() -> None:
    source: Final = (
        "FUNCTION show(text: string) {\n"
        + "    IF text == '' {\n"
        + "        RETURN;\n"
        + "    }\n"
        + "    chat.send(text);\n"
        + "}\n"
        + "show('');\nshow('hi');\nPRINT 'done';"
    )
    output, chat = await _run(source)
    assert output == "done"
    assert chat == ["hi"]
    with pytest.raises(NoValueError):
        _parse("FUNCTION f() {\n    chat.send('x');\n}\nPRINT f();")


@pytest.mark.asyncio
async def test_functions_call_each_other_in_any_order_and_recurse() -> None:
    source: Final = (
        "FUNCTION is_even(n: number) ~> bool {\n"
        + "    IF n == 0 {\n        RETURN true;\n    }\n"
        + "    RETURN is_odd(n - 1);\n"
        + "}\n"
        + "FUNCTION is_odd(n: number) ~> bool {\n"
        + "    IF n == 0 {\n        RETURN false;\n    }\n"
        + "    RETURN is_even(n - 1);\n"
        + "}\n"
        + "FUNCTION fact(n: number) ~> number {\n"
        + "    IF n <= 1 {\n        RETURN 1;\n    } ELSE {\n        RETURN n * fact(n - 1);\n    }\n"
        + "}\n"
        + "PRINT #is_even(10) + ' ' + #fact(5);"
    )
    assert await _output(source) == "true 120"


@pytest.mark.asyncio
async def test_recursion_counts_against_the_step_budget_and_the_call_depth() -> None:
    source: Final = "FUNCTION forever(n: number) ~> number {\n    RETURN forever(n + 1);\n}\nPRINT forever(0);"
    with pytest.raises(ExecutionError, match="levels deep"):
        await _run(source, max_steps=100_000)
    with pytest.raises(ExecutionError):
        await _run(source, max_steps=50)


@pytest.mark.asyncio
async def test_what_a_function_prints_belongs_to_the_statement_that_calls_it() -> None:
    source: Final = (
        "FUNCTION f(x: string) ~> string {\n    PRINT '<' + x + '>';\n    RETURN x;\n}\n"
        + "PRINT 'a';\nPRINT f('b') + f('c');\nLET y = f('d');\nPRINT y;"
    )
    assert await _output(source) == "a<b><c>bc<d>d"


@pytest.mark.asyncio
async def test_a_return_inside_a_loop_keeps_the_output_printed_before() -> None:
    source: Final = (
        "FUNCTION first_big(xs: list<number>) ~> number {\n"
        + "    LET i = 0;\n"
        + "    WHILE i < length(xs) {\n"
        + "        PRINT #xs[i];\n"
        + "        IF xs[i] > 10 {\n            RETURN xs[i];\n        }\n"
        + "        i = i + 1;\n"
        + "    }\n"
        + "    RETURN -1;\n"
        + "}\n"
        + "PRINT '=' + #first_big([1, 20, 3]);"
    )
    assert await _output(source) == "120=20"


@pytest.mark.asyncio
async def test_functions_see_their_parameters_and_the_stores_of_their_script() -> None:
    source: Final = (
        "STORE count = 0;\n"
        + "PARAMS who;\n"
        + "FUNCTION bump(by: number) ~> number {\n    count = count + by;\n    by = 0;\n    RETURN count;\n}\n"
        + "LET by = 5;\nPRINT #bump(by) + ' ' + #bump(2) + ' ' + #by;"
    )
    script: Final = _parse(source)
    store: Final = MockStore({StoreKey("!test", "count"): NumberValue(value=1)})
    app_state: Final = _app_state()
    effects: Final = PreviewEffects()

    async def call_script(script_name: str, *args: str, environment: ExecutionEnvironment) -> str:
        raise NotImplementedError

    output: Final = await script.execute(
        ["x"],
        environment=ExecutionEnvironment(persistent_store=store, effects=effects, budget=ExecutionBudget()),
        call_script=call_script,
        app_state=app_state,
    )
    assert output == "6 8 5"
    assert store.read_values({StoreKey("!test", "count")}) == {StoreKey("!test", "count"): NumberValue(value=8)}
    # The script's parameters and top-level variables aren't visible in functions.
    with pytest.raises(UnknownVariableError):
        _parse("PARAMS who;\nFUNCTION f() ~> string {\n    RETURN who;\n}\nPRINT f();")


@pytest.mark.asyncio
async def test_empty_lists_and_maps_get_the_types_of_parameters_and_return_values() -> None:
    source: Final = (
        "FUNCTION size(m: map<string, number>, l: list<string>) ~> number {\n    RETURN length(m) + length(l);\n}\n"
        + "FUNCTION none() ~> list<number> {\n    RETURN [];\n}\n"
        + "PRINT #size([:], []) + #none();"
    )
    assert await _output(source) == "0[]"


@pytest.mark.parametrize(
    ("source", "error"),
    [
        ("FUNCTION f() ~> number {\n    PRINT 1;\n}\nPRINT f();", MissingReturnError),
        (
            "FUNCTION f(x: bool) ~> number {\n    IF x {\n        RETURN 1;\n    }\n}\nPRINT f(true);",
            MissingReturnError,
        ),
        ("FUNCTION f() ~> number {\n    WHILE true {\n        RETURN 1;\n    }\n}\nPRINT f();", MissingReturnError),
        ("FUNCTION f() ~> number {\n    RETURN 1;\n    PRINT 2;\n}\nPRINT f();", UnreachableCodeError),
        ("FUNCTION f() ~> number {\n    RETURN 'x';\n}\nPRINT f();", ReturnError),
        ("FUNCTION f() ~> number {\n    RETURN;\n}\nPRINT f();", ReturnError),
        ("FUNCTION f() {\n    RETURN 1;\n}\nf();", ReturnError),
        ("RETURN;", ReturnError),
        ("FUNCTION length(x: string) ~> number {\n    RETURN 1;\n}\nPRINT 1;", FunctionDeclarationError),
        ("FUNCTION chat_send(x: string) {\n}\nPRINT 1;", FunctionDeclarationError),
        ("FUNCTION f() {\n}\nFUNCTION f() {\n}\nPRINT 1;", FunctionDeclarationError),
        ("FUNCTION f(a: number, a: number) {\n}\nPRINT 1;", FunctionDeclarationError),
        ("STORE f = 1;\nFUNCTION f() {\n}\nPRINT 1;", NameTakenError),
        ("FUNCTION f() {\n}\nLET f = 1;\nPRINT f;", NameTakenError),
        ("FUNCTION f(g: number) {\n}\nFUNCTION g() {\n}\nPRINT 1;", NameTakenError),
        ("FUNCTION f(x: number) {\n}\nf('a');", FunctionCallError),
        ("FUNCTION f(x: number) {\n}\nf(1, 2);", FunctionCallError),
        ("FUNCTION f() {\n}\nSTORE x = 1;\nPRINT 1;", MisplacedDeclarationError),
        ("PRINT 1;\nFUNCTION f() {\n}", Exception),
    ],
)
def test_invalid_functions(source: str, error: type[Exception]) -> None:
    with pytest.raises(error):
        _parse(source)


def test_a_tilde_needs_a_greater_than() -> None:
    with pytest.raises(LexerError, match="'~>'"):
        Lexer("FUNCTION f() ~ number {}").tokenize()


def test_an_if_else_that_returns_on_both_paths_is_enough() -> None:
    _parse(
        "FUNCTION f(x: number) ~> string {\n"
        + "    IF x > 0 {\n        RETURN 'pos';\n    } ELSE IF x < 0 {\n        RETURN 'neg';\n    } ELSE {\n"
        + "        RETURN 'zero';\n    }\n}\nPRINT f(1);"
    )


def test_decision_functions_are_forbidden_in_functions() -> None:
    script: Final = _parse(
        "FUNCTION done() {\n    redeem.fulfill();\n}\nIF redeem.cost() > 0 {\n    redeem.fulfill();\n} ELSE {\n"
        + "    redeem.refund('no');\n}"
    )
    assert check_script(script, TriggerKind.REWARD) == [
        "The function 'done' can't call 'redeem_fulfill': only the reward script itself decides about the redemption."
    ]


def test_built_in_functions_used_by_functions_must_fit_the_triggers() -> None:
    script: Final = _parse("FUNCTION who() ~> string {\n    RETURN redeem.user();\n}\nPRINT 1;")
    assert check_script(script, TriggerKind.COMMAND) == ["'redeem_user' can only be used in reward scripts."]


# --- Library scripts ---


_ALERTS: Final = (
    "TYPE Card = {text: string, seconds: number};\n"
    + "STORE shown = 0;\n"
    + "FUNCTION card(text: string) ~> Card {\n    RETURN Card {text: text, seconds: 5};\n}\n"
    + "FUNCTION show(c: Card) ~> string {\n    shown = shown + 1;\n    PRINT '[' + c.text + ']';\n"
    + "    RETURN #shown;\n}\n"
)


@pytest.mark.asyncio
async def test_a_library_is_imported_and_its_functions_and_types_are_used_qualified(database: Database) -> None:
    library: Final = await _add_library(database, "alerts", _ALERTS)
    assert library.is_library
    assert library.statements == []
    assert str(library.types[0]) == "alerts.Card"
    store: Final = MockStore({StoreKey("alerts", "shown"): NumberValue(value=0)})
    output, _ = await _run(
        "IMPORT alerts;\n"
        + "LET c: alerts.Card = alerts.card('hi');\n"
        + "LET d = alerts.Card {text: 'yo', seconds: 1};\n"
        + "PRINT alerts.show(c) + alerts.show(d) + #c.seconds;",
        database=database,
        store=store,
    )
    assert output == "[hi][yo]125"
    # The library's stores are its own.
    assert store.read_values({StoreKey("alerts", "shown")}) == {StoreKey("alerts", "shown"): NumberValue(value=2)}


@pytest.mark.asyncio
async def test_a_library_can_be_imported_under_another_name(database: Database) -> None:
    await _add_library(database, "alerts", _ALERTS)
    assert await _output("IMPORT alerts AS a;\nPRINT a.card('x').text;", database) == "x"
    with pytest.raises(UnknownNamespaceError):
        await _output("IMPORT alerts AS a;\nPRINT alerts.card('x').text;", database)


@pytest.mark.asyncio
async def test_libraries_import_libraries_but_imports_are_not_transitive(database: Database) -> None:
    await _add_library(database, "base", "FUNCTION twice(x: number) ~> number {\n    RETURN 2 * x;\n}\n")
    await _add_library(
        database,
        "more",
        "IMPORT base;\nFUNCTION four(x: number) ~> number {\n    RETURN base.twice(base.twice(x));\n}\n",
    )
    assert await _output("IMPORT more;\nPRINT more.four(3);", database) == "12"
    with pytest.raises(UnknownNamespaceError):
        await _output("IMPORT more;\nPRINT base.twice(3);", database)
    assert importers("base", database.get_scripts()) == ["more"]


@pytest.mark.parametrize(
    ("source", "message"),
    [
        ("IMPORT nothing;\nPRINT 1;", "There is no library script 'nothing'"),
        ("IMPORT alerts;\nIMPORT alerts AS b;\nPRINT 1;", "imported twice"),
        ("IMPORT chat;\nPRINT 1;", "'chat' is the name of built-in functions"),
        ("IMPORT alerts AS text;\nPRINT 1;", "'text' is the name of built-in functions"),
        ("IMPORT alerts;\nIMPORT other AS alerts;\nPRINT 1;", "Two libraries are imported as 'alerts'"),
        ("IMPORT notalib;\nPRINT 1;", "There is no library script 'notalib'"),
    ],
)
@pytest.mark.asyncio
async def test_invalid_imports(database: Database, source: str, message: str) -> None:
    await _add_library(database, "alerts", _ALERTS)
    await _add_library(database, "other", "FUNCTION f() {\n}\n")
    compiled: Final = await compile_script("notalib", "PRINT 1;", TriggerKind.COMMAND, _app_state(database))
    assert isinstance(compiled, CompiledScript)
    database.add_script(command="notalib", source_code="PRINT 1;", script_json=compiled.script_json, stores=[])
    with pytest.raises(LibraryImportError, match=message):
        await _output(source, database)


@pytest.mark.asyncio
async def test_import_cycles_are_refused(database: Database) -> None:
    await _add_library(database, "a", "FUNCTION f() {\n}\n")
    await _add_library(database, "b", "IMPORT a;\nFUNCTION g() {\n}\n")
    compiled: Final = await compile_script(
        "a", "IMPORT b;\nFUNCTION f() {\n}\n", (), _app_state(database), is_library=True
    )
    assert isinstance(compiled, CompileError)
    assert "cycle" in str(compiled)
    with pytest.raises(LibraryImportError, match="itself"):
        Parser(
            "a", Lexer("IMPORT a;").tokenize(), libraries=database_library_resolver(database), is_library=True
        ).parse()


@pytest.mark.parametrize(
    "source",
    [
        "PERMISSION moderator;\nFUNCTION f() {\n}\n",
        "PARAMS x;\nFUNCTION f() {\n}\n",
        "FUNCTION f() {\n}\nPRINT 1;",
        "STORE x = 1;\nPRINT x;",
    ],
)
def test_libraries_only_declare(source: str) -> None:
    with pytest.raises(LibraryContentError):
        Parser("lib", Lexer(source).tokenize(), is_library=True).parse()


def test_a_library_may_be_empty_but_a_script_needs_statements() -> None:
    assert Parser("lib", Lexer("").tokenize(), is_library=True).parse().statements == []
    with pytest.raises(Exception, match="at least one statement"):
        _parse("FUNCTION f() {\n}\n")


@pytest.mark.asyncio
async def test_library_functions_are_checked_in_the_scripts_that_use_them(database: Database) -> None:
    # A library has no triggers, so it may use any built-in function...
    await _add_library(database, "rewards", "FUNCTION who() ~> string {\n    RETURN redeem.user();\n}\n")
    await _add_library(database, "outer", "IMPORT rewards;\nFUNCTION hi() ~> string {\n    RETURN rewards.who();\n}\n")
    # ... but a script may only call it if its triggers allow the built-ins it uses, also through other libraries.
    compiled: Final = await compile_script(
        "!x", "IMPORT outer;\nPRINT outer.hi();", TriggerKind.COMMAND, _app_state(database)
    )
    assert isinstance(compiled, CompileError)
    assert compiled.messages == ["'redeem_user' can only be used in reward scripts."]


@pytest.mark.asyncio
async def test_a_store_value_cant_call_functions(database: Database) -> None:
    await _add_library(database, "alerts", _ALERTS)
    with pytest.raises(FunctionCallError, match="initial value of a store"):
        await _output("IMPORT alerts;\nSTORE c = alerts.card('x');\nPRINT 1;", database)


@pytest.mark.asyncio
async def test_a_run_reports_a_library_that_is_gone(database: Database) -> None:
    await _add_library(database, "alerts", _ALERTS)
    app_state: Final = _app_state(database)
    script: Final = Parser(
        "!test",
        Lexer("IMPORT alerts;\nPRINT alerts.card('x').text;").tokenize(),
        libraries=database_library_resolver(database),
    ).parse()
    database.remove_script("alerts")

    async def call_script(script_name: str, *args: str, environment: ExecutionEnvironment) -> str:
        raise NotImplementedError

    with pytest.raises(ExecutionError, match="library 'alerts' doesn't exist"):
        await script.execute(
            [],
            environment=ExecutionEnvironment(
                persistent_store=MockStore({}), effects=PreviewEffects(), budget=ExecutionBudget()
            ),
            call_script=call_script,
            app_state=app_state,
        )


def test_code_evaluated_with_an_exclamation_mark_cant_import() -> None:
    with pytest.raises(LibraryImportError, match="saved scripts"):
        _parse("IMPORT alerts;\nPRINT 1;")
