"""Tests for records and maps (#332): `TYPE` declarations, record and map literals, field access, map indexing,
assignments to fields and entries, the map functions, equality, texts, stores holding records and maps, and `event()`
with the built-in record `TwitchEvent`."""

from pathlib import Path
from typing import Final
from typing import Optional

import pytest
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.database.engine import ScriptStoreData
from chatbot2k.scripting_engine.analysis import check_script
from chatbot2k.scripting_engine.database_persistent_store import DatabasePersistentStore
from chatbot2k.scripting_engine.lexer import Lexer
from chatbot2k.scripting_engine.parser import AssignmentTypeError
from chatbot2k.scripting_engine.parser import BuiltinArgumentTypeError
from chatbot2k.scripting_engine.parser import EmptyListLiteralWithoutTypeAnnotationError
from chatbot2k.scripting_engine.parser import InitializationTypeError
from chatbot2k.scripting_engine.parser import MapLiteralError
from chatbot2k.scripting_engine.parser import MisplacedDeclarationError
from chatbot2k.scripting_engine.parser import NameIsATypeError
from chatbot2k.scripting_engine.parser import NotAssignableError
from chatbot2k.scripting_engine.parser import Parser
from chatbot2k.scripting_engine.parser import ParserTypeError
from chatbot2k.scripting_engine.parser import RecordLiteralError
from chatbot2k.scripting_engine.parser import SubscriptOperatorTypeError
from chatbot2k.scripting_engine.parser import TypeDeclarationError
from chatbot2k.scripting_engine.parser import UnknownFieldError
from chatbot2k.scripting_engine.parser import UnknownTypeError
from chatbot2k.scripting_engine.stores import StoreKey
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.scripting_engine.types.ast import CURRENT_LANGUAGE_VERSION
from chatbot2k.scripting_engine.types.ast import Script
from chatbot2k.scripting_engine.types.builtin_types import TWITCH_EVENT_TYPE
from chatbot2k.scripting_engine.types.builtin_types import VIEWER_TYPE
from chatbot2k.scripting_engine.types.data_types import MapType
from chatbot2k.scripting_engine.types.data_types import NumberType
from chatbot2k.scripting_engine.types.data_types import RecordType
from chatbot2k.scripting_engine.types.data_types import StringType
from chatbot2k.scripting_engine.types.execution_error import ExecutionError
from chatbot2k.scripting_engine.types.statements import AssignmentStatement
from chatbot2k.scripting_engine.types.value import MapValue
from chatbot2k.scripting_engine.types.value import NumberValue
from chatbot2k.scripting_engine.types.value import RecordValue
from chatbot2k.scripting_engine.types.value import StringValue
from chatbot2k.scripting_engine.types.value import empty_value
from chatbot2k.twitch_events.models import TwitchEventKind
from test.test_call_statements import _run  # type: ignore[reportPrivateUsage]
from test.test_event_scripts import _anonymous_gift  # type: ignore[reportPrivateUsage]
from test.test_event_scripts import _cheer  # type: ignore[reportPrivateUsage]
from test.test_event_scripts import _follow  # type: ignore[reportPrivateUsage]
from test.test_event_scripts import _Setup as _EventSetup  # type: ignore[reportPrivateUsage]

_ENTRY: Final = "TYPE Entry = {user: string, kind: string, amount: number};\n"


def _parse(source: str) -> Script:
    return Parser("!test", Lexer(source).tokenize()).parse()


async def _output(source: str) -> Optional[str]:
    output, _ = await _run(source)
    return output


# --- Records ---


@pytest.mark.asyncio
async def test_a_record_literal_and_its_fields() -> None:
    source: Final = (
        _ENTRY + "LET e = Entry {user: 'cozy__wolf', kind: 'gift', amount: 1};\n" + "PRINT e.user + ' ' + #e.amount;"
    )
    assert await _output(source) == "cozy__wolf 1"


def test_a_type_declaration_is_part_of_the_ast() -> None:
    script: Final = _parse(_ENTRY + "PRINT 1;")
    assert script.language_version == CURRENT_LANGUAGE_VERSION
    (entry,) = script.types
    assert entry.name == "Entry"
    assert [(field.name, str(field.data_type)) for field in entry.fields] == [
        ("user", "string"),
        ("kind", "string"),
        ("amount", "number"),
    ]
    # The AST is saved as JSON and read back.
    assert Script.model_validate_json(script.model_dump_json()) == script


@pytest.mark.asyncio
async def test_fields_can_be_given_in_any_order_and_with_a_trailing_comma() -> None:
    source: Final = _ENTRY + "LET e = Entry {amount: 2, user: 'x', kind: 'raid',};\nPRINT e;"
    assert await _output(source) == "Entry {user: x, kind: raid, amount: 2}"


@pytest.mark.asyncio
async def test_records_nest_and_hold_lists_and_maps() -> None:
    source: Final = (
        "TYPE Point = {x: number, y: number};\n"
        + "TYPE Shape = {name: string, points: list<Point>, tags: map<string, bool>};\n"
        + "LET s = Shape {name: 'line', points: [Point {x: 1, y: 2}, Point {x: 3, y: 4}], tags: [:]};\n"
        + "PRINT s.points[1].y;\nPRINT length(s.tags);"
    )
    assert await _output(source) == "40"


@pytest.mark.parametrize(
    ("source", "error"),
    [
        ("TYPE entry = {a: number};\nPRINT 1;", TypeDeclarationError),
        ("TYPE Viewer = {a: number};\nPRINT 1;", TypeDeclarationError),
        ("TYPE A = {a: number};\nTYPE A = {b: number};\nPRINT 1;", TypeDeclarationError),
        ("TYPE A = {a: number, a: string};\nPRINT 1;", TypeDeclarationError),
        ("TYPE A = {b: Later};\nTYPE Later = {a: number};\nPRINT 1;", UnknownTypeError),
        ("TYPE A = {a: A};\nPRINT 1;", UnknownTypeError),
        ("STORE x = 1;\nTYPE A = {a: number};\nPRINT 1;", MisplacedDeclarationError),
        ("PARAMS p;\nSTORE x = 1;\nPRINT 1;", MisplacedDeclarationError),
        ("TYPE A = {a: number};\nLET A = 1;\nPRINT A;", NameIsATypeError),
        ("TYPE A = {a: number};\nLET a: B = 1;\nPRINT a;", UnknownTypeError),
    ],
)
def test_invalid_type_declarations(source: str, error: type[Exception]) -> None:
    with pytest.raises(error):
        _parse(source)


@pytest.mark.parametrize(
    ("literal", "error"),
    [
        ("Entry {user: 'x', kind: 'y'}", RecordLiteralError),
        ("Entry {user: 'x', kind: 'y', amount: 1, extra: 2}", UnknownFieldError),
        ("Entry {user: 'x', user: 'x', kind: 'y', amount: 1}", RecordLiteralError),
        ("Entry {user: 1, kind: 'y', amount: 1}", RecordLiteralError),
        ("Viewer {key: ''}", RecordLiteralError),
    ],
)
def test_invalid_record_literals(literal: str, error: type[Exception]) -> None:
    with pytest.raises(error):
        _parse(_ENTRY + f"LET e = {literal};\nPRINT 1;")


def test_unknown_fields_are_found_when_saving() -> None:
    with pytest.raises(UnknownFieldError, match="Its fields are: user, kind, amount"):
        _parse(_ENTRY + "LET e = Entry {user: 'x', kind: 'y', amount: 1};\nPRINT e.months;")
    with pytest.raises(UnknownFieldError, match="has no fields"):
        _parse("LET n = 1;\nPRINT n.x;")


@pytest.mark.asyncio
async def test_an_if_condition_followed_by_a_block_is_not_a_record_literal() -> None:
    assert await _output("LET ready = true;\nIF ready {\n    PRINT 'yes';\n}") == "yes"


@pytest.mark.asyncio
async def test_fields_can_be_assigned_and_values_are_copied() -> None:
    source: Final = (
        _ENTRY
        + "LET a = Entry {user: 'x', kind: 'gift', amount: 1};\n"
        + "LET b = a;\n"
        + "b.amount = b.amount + 1;\n"
        + "PRINT #a.amount + #b.amount;"
    )
    assert await _output(source) == "12"


@pytest.mark.asyncio
async def test_nested_places() -> None:
    source: Final = (
        _ENTRY
        + "LET history: list<Entry> = [Entry {user: 'x', kind: 'gift', amount: 1}];\n"
        + "history[0].amount = 5;\n"
        + "LET by_kind: map<string, list<number>> = ['sub': [1, 2]];\n"
        + "by_kind['sub'][1] = 7;\n"
        + "by_kind['raid'] = [];\n"
        + "PRINT #history[0].amount + ' ' + #by_kind;"
    )
    assert await _output(source) == "5 [sub: [1, 7], raid: []]"


def test_assignments_to_places_are_saved_with_their_path() -> None:
    script: Final = _parse(_ENTRY + "LET e = Entry {user: 'x', kind: 'y', amount: 1};\ne.amount = 2;")
    assignment: Final = script.statements[-1]
    assert isinstance(assignment, AssignmentStatement)
    assert [step.model_dump() for step in assignment.path] == [{"step": "field", "name": "amount"}]
    assert Script.model_validate_json(script.model_dump_json()) == script


@pytest.mark.parametrize(
    ("statement", "error"),
    [
        ("e.amount = 'x';", AssignmentTypeError),
        ("e.nope = 1;", UnknownFieldError),
        ("LET s = 'abc';\ns[0] = 'x';", NotAssignableError),
        ("upper('a') = 'b';", NotAssignableError),
    ],
)
def test_invalid_assignments_to_places(statement: str, error: type[Exception]) -> None:
    with pytest.raises(error):
        _parse(_ENTRY + "LET e = Entry {user: 'x', kind: 'y', amount: 1};\n" + statement)


@pytest.mark.asyncio
async def test_a_list_index_out_of_range_in_a_place_is_an_error() -> None:
    with pytest.raises(ExecutionError, match="out of range"):
        await _output("LET l = [1, 2];\nl[2] = 3;")


# --- Maps ---


@pytest.mark.asyncio
async def test_map_literals_and_indexing() -> None:
    source: Final = (
        "LET texts = ['1000': 'Thanks!', '3000': 'WOW!'];\n"
        + "PRINT texts['3000'];\n"
        + "LET counts: map<string, number> = [:];\n"
        + "counts['follow'] = 1;\n"
        + "counts['raid'] = 2;\n"
        + "counts['follow'] = counts['follow'] + 10;\n"
        + "PRINT ' ' + #counts;"
    )
    assert await _output(source) == "WOW! [follow: 11, raid: 2]"


@pytest.mark.asyncio
async def test_maps_with_number_keys() -> None:
    assert await _output("LET m = [1: 'one', 2: 'two'];\nPRINT m[2];") == "two"


@pytest.mark.asyncio
async def test_a_missing_key_fails() -> None:
    with pytest.raises(ExecutionError, match="has no key 'x'"):
        await _output("LET m = ['a': 1];\nPRINT m['x'];")


@pytest.mark.asyncio
async def test_the_map_functions() -> None:
    source: Final = (
        "LET m = ['b': 2, 'a': 1];\n"
        + "PRINT has(m, 'a');\n"
        + "PRINT has(m, 'z');\n"
        + "PRINT get(m, 'z', 0) + get(m, 'b', 0);\n"
        + "PRINT keys(m);\n"
        + "PRINT values(m);\n"
        + "PRINT without(m, 'b');\n"
        + "PRINT length(m);\n"
        + "PRINT type(m);"
    )
    assert await _output(source) == "truefalse2[b, a][2, 1][a: 1]2map<string, number>"


@pytest.mark.asyncio
async def test_get_with_an_empty_default_gets_the_type_of_the_values() -> None:
    assert await _output("LET m: map<string, list<number>> = [:];\nPRINT get(m, 'x', []);") == "[]"


@pytest.mark.parametrize(
    ("source", "error"),
    [
        ("LET m = [:];\nPRINT 1;", EmptyListLiteralWithoutTypeAnnotationError),
        ("LET m: number = [:];\nPRINT 1;", InitializationTypeError),
        ("LET m = ['a': 1, 2: 2];\nPRINT 1;", MapLiteralError),
        ("LET m = ['a': 1, 'b': 'x'];\nPRINT 1;", MapLiteralError),
        ("LET m = [true: 1];\nPRINT 1;", MapLiteralError),
        ("LET m: map<bool, number> = [:];\nPRINT 1;", MapLiteralError),
        ("LET m = ['a': 1];\nPRINT m[1];", SubscriptOperatorTypeError),
        ("LET m = ['a': 1];\nPRINT has(m, 1);", BuiltinArgumentTypeError),
        ("LET m = ['a': 1];\nPRINT get(m, 'a', 'x');", BuiltinArgumentTypeError),
        ("LET m = ['a': []];\nPRINT 1;", MapLiteralError),
    ],
)
def test_invalid_maps(source: str, error: type[Exception]) -> None:
    with pytest.raises(error):
        _parse(source)


@pytest.mark.asyncio
async def test_a_list_with_a_ternary_stays_a_list_and_a_map_key_with_a_ternary_needs_brackets() -> None:
    assert await _output("LET c = true;\nPRINT [c ? 1 : 2];") == "[1]"
    assert await _output("LET c = false;\nPRINT [(c ? 'x' : 'y'): 1];") == "[y: 1]"


@pytest.mark.asyncio
async def test_lists_of_empty_maps_get_their_type() -> None:
    assert await _output("LET l: list<map<string, number>> = [[:], [:]];\nPRINT l;") == "[[:], [:]]"
    assert await _output("LET l = [['a': 1], [:]];\nPRINT l;") == "[[a: 1], [:]]"


@pytest.mark.asyncio
async def test_map_is_still_a_variable_name() -> None:
    assert await _output("LET map = 3;\nPRINT map;") == "3"


# --- Operators ---


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("comparison", "expected"),
    [
        ("[1, 2] == [1, 2]", "true"),
        ("[1, 2] != [2, 1]", "true"),
        ("['a': 1, 'b': 2] == ['b': 2, 'a': 1]", "true"),
        ("['a': 1] == ['a': 2]", "false"),
        ("Entry {user: 'x', kind: 'y', amount: 1} == Entry {kind: 'y', user: 'x', amount: 1}", "true"),
        ("Entry {user: 'x', kind: 'y', amount: 1} != Entry {user: 'x', kind: 'y', amount: 2}", "true"),
    ],
)
async def test_equality_is_deep(comparison: str, expected: str) -> None:
    assert await _output(_ENTRY + f"PRINT {comparison};") == expected


def test_comparing_different_types_is_an_error() -> None:
    with pytest.raises(ParserTypeError):
        _parse("PRINT [1] == ['a'];")
    with pytest.raises(ParserTypeError):
        _parse("TYPE A = {x: number};\nTYPE B = {x: number};\nPRINT A {x: 1} == B {x: 1};")


@pytest.mark.asyncio
async def test_every_type_has_a_text() -> None:
    source: Final = _ENTRY + "LET e = Entry {user: 'x', kind: 'y', amount: 1.5};\nPRINT #e + ' ' + #[:] + ' ' + #[1];"
    with pytest.raises(ExecutionError, match="Unable to deduce"):
        _parse(source)
    source_typed: Final = (
        _ENTRY
        + "LET e = Entry {user: 'x', kind: 'y', amount: 1.5};\nLET m: map<number, bool> = [1: true];\n"
        + "PRINT #e + ' ' + #m + ' ' + #[1] + ' ' + type(e);"
    )
    assert await _output(source_typed) == "Entry {user: x, kind: y, amount: 1.5} [1: true] [1] Entry"


def test_random_int() -> None:
    _parse("PRINT random_int(1, 6);")


@pytest.mark.asyncio
async def test_random_int_is_whole_and_in_range() -> None:
    output: Final = await _output("LET l = for 1 ..= 50 as i yeet random_int(1, 3);\nPRINT l;")
    assert output is not None
    assert set(output.strip("[]").split(", ")) <= {"1", "2", "3"}
    with pytest.raises(ExecutionError):
        await _output("PRINT random_int(3, 1);")


# --- Stores ---


@pytest.mark.asyncio
async def test_stores_hold_records_and_maps_and_need_an_annotation_when_empty(tmp_path: Path) -> None:
    script: Final = _parse(
        _ENTRY
        + "STORE history: list<Entry> = [];\nSTORE counts: map<string, number> = [:];\n"
        + "history = history + [Entry {user: 'x', kind: 'y', amount: 1}];\ncounts['x'] = 1;\nPRINT 1;"
    )
    assert [str(store.data_type) for store in script.stores] == ["list<Entry>", "map<string, number>"]
    with pytest.raises(EmptyListLiteralWithoutTypeAnnotationError):
        _parse("STORE m = [:];\nPRINT 1;")
    with pytest.raises(InitializationTypeError):
        _parse("STORE m: string = 1;\nPRINT 1;")


def test_the_database_store_reads_back_every_kind_of_value(tmp_path: Path) -> None:
    database: Final = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    record_type: Final = RecordType(
        name="Entry",
        fields=[],
    )
    values: Final = {
        "record": RecordValue(record_type=record_type, fields={}),
        "map": MapValue(
            key_type=NumberType(),
            value_type=StringType(),
            entries=[(NumberValue(value=1), StringValue(value="one"))],
        ),
        "viewer": empty_value(VIEWER_TYPE),
    }
    database.add_script(
        command="test",
        source_code="PRINT 1;",
        script_json="{}",
        stores=[
            ScriptStoreData(store_name=name, store_json="{}", value_json=value.model_dump_json())
            for name, value in values.items()
        ],
    )
    persistent_store: Final = DatabasePersistentStore(database)
    read: Final = persistent_store.read_values({StoreKey("test", name) for name in values})
    assert {key.store_name: value for key, value in read.items()} == values


# --- event() ---


def test_twitch_event_has_the_fields_of_340_with_a_viewer_record() -> None:
    fields: Final = {field.name: field.data_type for field in TWITCH_EVENT_TYPE.fields}
    assert fields["user"] == VIEWER_TYPE
    assert "user_login" not in fields
    assert "user_id" not in fields
    assert str(fields["months"]) == "number"
    assert str(fields["is_gift"]) == "bool"
    assert str(fields["message"]) == "string"
    assert isinstance(MapType(key_type=StringType(), value_type=NumberType()), MapType)


def test_event_is_only_for_event_scripts() -> None:
    script: Final = _parse("LET e = event();\nPRINT e.kind;")
    assert check_script(script, TriggerKind.EVENT) == []
    assert check_script(script, TriggerKind.COMMAND) == ["'event' can only be used in event scripts."]


@pytest.mark.asyncio
async def test_event_returns_the_event_as_a_record(tmp_path: Path) -> None:
    database: Final = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    setup: Final = _EventSetup(database)
    source: Final = """
        LET e = event();
        IF e.kind == 'cheer' {
            chat.send(e.user.name + ' (' + e.user.key + ', ' + e.user.level + ') cheered ' + #e.bits);
        } ELSE IF e.is_anonymous {
            chat.send('anonymous: [' + e.user.name + '] [' + e.user.key + '] ' + #e.gift_count);
        } ELSE {
            chat.send('Welcome, ' + e.user.login + '! ' + #e.bits);
        }
    """
    await setup.add("alert", source, TwitchEventKind.FOLLOW, TwitchEventKind.CHEER, TwitchEventKind.GIFT_SUBS)

    await setup.handler.handle(_follow())
    await setup.handler.handle(_cheer())
    await setup.handler.handle(_anonymous_gift())
    await setup.handler.wait_until_idle()

    assert [run.error for run in setup.runs("cheer-1")] == [None]
    (follow_message,) = setup.chat("follow-1", "alert")
    assert follow_message.startswith("Welcome, ") and follow_message.endswith("! 0")
    (cheer_message,) = setup.chat("cheer-1", "alert")
    assert cheer_message.endswith("cheered 250")
    assert ", viewer) " in cheer_message and "(twitch:" in cheer_message
    assert setup.chat("gift-1", "alert") == ["anonymous: [] [] 5"]


@pytest.mark.asyncio
async def test_the_interim_event_functions_keep_working(tmp_path: Path) -> None:
    database: Final = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    setup: Final = _EventSetup(database)
    source: Final = "chat.send(event_type() + ' ' + event_user() + ' ' + 'event_field'('bits') + ' ' + event().kind);"
    await setup.add("alert", source, TwitchEventKind.CHEER)
    await setup.handler.handle(_cheer())
    await setup.handler.wait_until_idle()
    (message,) = setup.chat("cheer-1", "alert")
    assert message.startswith("cheer ") and message.endswith(" 250 cheer")
