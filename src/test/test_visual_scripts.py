"""Tests for the editor for visual scripting (#436): code → blocks → code gives equivalent code (the same AST, apart
from line numbers) for everything that has blocks, raw code blocks keep everything else exactly as written, and the
palette is generated from the typed signatures of the built-in functions."""

import json
import re
import time
from collections.abc import Iterable
from collections.abc import Iterator
from pathlib import Path
from typing import Final
from typing import Optional
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.event_script_templates import EVENT_SCRIPT_TEMPLATES
from chatbot2k.event_script_templates import EventScriptTemplate
from chatbot2k.routes import admin
from chatbot2k.scripting_engine.lexer import Lexer
from chatbot2k.scripting_engine.parser import Parser
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.scripting_engine.types.ast import Script
from chatbot2k.scripting_engine.types.builtin_signatures import BUILTIN_DESCRIPTIONS
from chatbot2k.scripting_engine.types.builtin_signatures import BUILTIN_SIGNATURES
from chatbot2k.types.user_info import UserInfo
from chatbot2k.visual_scripts.blocks_to_code import blocks_to_code
from chatbot2k.visual_scripts.code_to_blocks import NotConvertibleError
from chatbot2k.visual_scripts.code_to_blocks import code_to_blocks
from chatbot2k.visual_scripts.palette import ADAPTIVE_MUTATORS
from chatbot2k.visual_scripts.palette import FUNCTION_BLOCKS
from chatbot2k.visual_scripts.palette import README_URL
from chatbot2k.visual_scripts.palette import Json
from chatbot2k.visual_scripts.palette import block_definitions
from chatbot2k.visual_scripts.palette import palette
from chatbot2k.visual_scripts.palette import readme_anchor
from chatbot2k.visual_scripts.palette import toolbox
from test.test_execution import _app_state  # type: ignore[reportPrivateUsage]
from test.test_script_examples import _EXAMPLES  # type: ignore[reportPrivateUsage]
from test.test_script_examples import EXAMPLE_LIBRARIES
from test.test_script_examples import library_name

_RAW_TYPES: Final = {"cb_raw_statement", "cb_raw_expression"}


def _ast(source: str) -> object:
    """The script's AST without line numbers (formatting may change them)."""

    def strip_lines(value: object) -> object:
        if isinstance(value, dict):
            return {key: strip_lines(item) for key, item in value.items() if key != "line"}  # type: ignore[reportUnknownVariableType]
        if isinstance(value, list):
            return [strip_lines(item) for item in value]  # type: ignore[reportUnknownVariableType]
        return value

    name: Final = library_name(source)
    script: Final = Parser(
        name or "test", Lexer(source).tokenize(), libraries=EXAMPLE_LIBRARIES.get, is_library=name is not None
    ).parse()
    return strip_lines(script.model_dump())


def _to_blocks(source: str) -> dict[str, Json]:
    """The blocks of `source`, which may import the libraries of the README's examples, or be one of them (#331)."""
    return code_to_blocks(source, libraries=EXAMPLE_LIBRARIES.get, is_library=library_name(source) is not None)


def _round_trip(source: str) -> str:
    generated: Final = blocks_to_code(_to_blocks(source))
    assert generated.problems == []
    return generated.code


def _blocks(value: Json) -> Iterator[dict[str, Json]]:
    """Every block in a workspace (or part of it)."""
    if isinstance(value, dict):
        if isinstance(value.get("type"), str) and "kind" not in value:
            yield value
        for item in value.values():
            yield from _blocks(item)
    elif isinstance(value, list):
        for item in value:
            yield from _blocks(item)


def _fields(block: dict[str, Json]) -> dict[str, Json]:
    fields: Final = block.get("fields")
    return fields if isinstance(fields, dict) else {}


def _block_types(source: str) -> set[str]:
    return {str(block["type"]) for block in _blocks(_to_blocks(source))}


# `cb_if` is defined by the frontend: its inputs are `IF<n>` (bools), `DO<n>` and `ELSE` (statements).
_IF_BLOCK: Final[dict[str, Json]] = {"type": "cb_if", "previousStatement": None, "nextStatement": None}


def _arguments_of(definition: dict[str, Json]) -> dict[str, dict[str, Json]]:
    """The inputs and fields of a block definition, by name."""
    arguments: Final[dict[str, dict[str, Json]]] = {}
    for key, value in definition.items():
        if re.fullmatch(r"args\d+", key) and isinstance(value, list):
            for argument in value:
                if isinstance(argument, dict):
                    arguments[str(argument["name"])] = argument
    return arguments


def _checks(value: Json) -> Optional[set[str]]:
    return None if value is None else {str(check) for check in value} if isinstance(value, list) else {str(value)}


def _mismatches(trigger: TriggerKind, workspace: dict[str, Json]) -> list[str]:
    """What keeps Blockly from loading `workspace` in the editor of a script with `trigger` (#454): unknown blocks,
    inputs and fields, dropdown values that aren't options, and connections that don't fit (Blockly refuses the whole
    workspace then)."""
    the_palette: Final = palette(trigger)
    definitions: Final = {
        str(definition["type"]): definition for definition in cast(list[dict[str, Json]], the_palette["blocks"])
    }
    definitions["cb_if"] = _IF_BLOCK
    items: Final = cast(dict[str, dict[str, Json]], the_palette["items"])
    found: Final[list[str]] = []

    def visit(block: dict[str, Json], position: str, check: Optional[set[str]]) -> None:
        block_type: Final = str(block["type"])
        definition = definitions.get(block_type)
        if definition is None:
            found.append(f"unknown block {block_type}")
            return
        # An adaptive block (#474) is defined as a value block; its extra state makes it a statement.
        is_statement = (
            cast(dict[str, Json], block.get("extraState") or {}).get("statement") is True
            if definition.get("mutator") in ADAPTIVE_MUTATORS
            else "previousStatement" in definition
        )
        if position == "value":
            if is_statement or "output" not in definition:
                found.append(f"{block_type} isn't a value block")
            output = _checks(definition.get("output"))
            if check is not None and output is not None and not output & check:
                found.append(f"{block_type} ({output}) doesn't fit an input for {check}")
        elif not is_statement:
            found.append(f"{block_type} isn't a statement block")
        arguments = _arguments_of(definition)
        item_count = cast(dict[str, int], block.get("extraState") or {}).get("itemCount", 0)
        spec = items.get(block_type)
        for name, value in _fields(block).items():
            argument = arguments.get(name)
            key_field = spec is not None and spec.get("keyField")
            if key_field and re.fullmatch(rf"{key_field}\d+", name) and int(name[len(str(key_field)) :]) < item_count:
                continue
            if argument is None or not str(argument["type"]).startswith("field_"):
                found.append(f"{block_type} has no field {name}")
            elif argument["type"] == "field_dropdown":
                options = [option[1] for option in cast(list[list[str]], argument["options"])]
                if value not in options:
                    found.append(f"{block_type}: {value!r} isn't an option of {name}")
        for name, connection in cast(dict[str, dict[str, Json]], block.get("inputs") or {}).items():
            child = cast(dict[str, Json], connection["block"])
            if block_type == "cb_if":
                argument = {"type": "input_value", "check": "Boolean"} if name.startswith("IF") else {}
                argument = argument or {"type": "input_statement"}
            elif spec is not None and re.fullmatch(rf"{spec['prefix']}\d+", name) and name not in arguments:
                in_range = int(name[len(str(spec["prefix"])) :]) < item_count
                argument = {"type": "input_value", "check": spec.get("check")} if in_range else {}
            elif spec is not None and spec.get("keyInput") and re.fullmatch(rf"{spec['keyInput']}\d+", name):
                argument = {"type": "input_value"} if int(name[len(str(spec["keyInput"])) :]) < item_count else {}
            else:
                argument = arguments.get(name, {})
            if argument.get("type") == "input_value":
                visit(child, "value", _checks(argument.get("check")))
            elif argument.get("type") == "input_statement":
                visit_chain(child)
            else:
                found.append(f"{block_type} has no input {name}")
        if "next" in block:
            if position == "value" or not is_statement:
                found.append(f"{block_type} can't have a block below it")
            visit_chain(cast(dict[str, Json], cast(dict[str, Json], block["next"])["block"]))

    def visit_chain(block: dict[str, Json]) -> None:
        visit(block, "statement", None)

    for top in cast(list[dict[str, Json]], cast(dict[str, Json], workspace.get("blocks", {})).get("blocks", [])):
        visit_chain(top)
    return found


def _assert_the_blocks_exist(source: str, triggers: Iterable[TriggerKind] = TriggerKind) -> None:
    """The blocks that code → blocks makes of `source` load in the editor of each of the trigger kinds (#454): they
    exist in its palette, with their inputs and fields, and fit together."""
    workspace: Final = _to_blocks(source)
    for trigger in triggers:
        assert _mismatches(trigger, workspace) == [], trigger


_SUPPORTED: Final = [
    pytest.param("LET who = event_user();\nchat.send('Thank you, ' + who + '!');", id="the-new-event-script"),
    pytest.param("LET x = 1;\nx = x + 2 * 3 - 4 / 5 % 6;\nPRINT x;", id="let-assignment-arithmetic"),
    pytest.param("LET x = (1 + 2) * (3 - (4 - 5));\nPRINT x;", id="brackets-that-are-needed"),
    pytest.param("LET x = ((1 + 2)) + (3);\nPRINT x;", id="brackets-that-are-not-needed"),
    pytest.param("LET x = -1 - -2;\nLET b = not (x < 2) or x >= 3 and x != 4;\nPRINT b;", id="unary-and-logic"),
    pytest.param(
        "\n".join(
            [
                "LET months = event_field('months');",
                "IF months == '1' {",
                "    chat.send('New sub!');",
                "} ELSE IF months == '12' {",
                "    tts.say('A whole year, ' + event_user() + '!');",
                "    tts.say('Danke', 'de');",
                "} ELSE {",
                "    chat.send(months + ' months');",
                "}",
            ]
        ),
        id="if-else-if-else",
    ),
    pytest.param("IF true {\n} ELSE {\n}\nPRINT 'x';", id="empty-blocks"),
    pytest.param("LET s = 'it\\'s a \\\\ and a \\n';\nPRINT s;", id="escapes"),
    pytest.param("chat_send('flat name');\ntts_say(upper('x'));", id="flat-names-are-kept"),
    pytest.param(
        "\n".join(
            [
                "LET i = 0;",
                "WHILE i < 10 {",
                "    i = i + 1;",
                "    IF i == 2 {",
                "        CONTINUE;",
                "    }",
                "    IF i > 5 {",
                "        BREAK;",
                "    }",
                "}",
            ]
        ),
        id="while-break-continue",
    ),
    pytest.param(
        "\n".join(
            [
                "LET handle = overlay.show('alert', 'Hi');",
                "LET shown = overlay.wait(handle, 3000);",
                "overlay.hide(handle);",
                "sound.play('bell');",
                "LET n = round(sqrt(pow(2, 3)) + length('abc'));",
                "PRINT n;",
            ]
        ),
        id="generated-function-blocks",
    ),
    pytest.param("IF true { // why\n    PRINT 1; // and\n}", id="comments-after-braces-and-statements"),
    # The rest of the language (#436, language coverage).
    pytest.param(
        "PERMISSION moderator;\nSTORE count = 0;\nSTORE total = count + 10;\nPARAMS name, message;\nPRINT name;",
        id="declarations",
    ),
    pytest.param("'!greet'('Alice');\nLET out = '!greet'('Bob', 'x') + '!other'();\nPRINT out;", id="script-calls"),
    pytest.param("LET x = 'upper'('a') + 'b';\nPRINT x;", id="quoted-built-in-call"),
    pytest.param("LET n = 3;\nPRINT n > 2 ? 'many' : 'few';", id="ternary"),
    pytest.param(
        "LET a = true;\nPRINT a ? 1 > 0 : false ? 'x' : 'y';\nPRINT a ? (a ? 1 : 2) : (a ? 3 : 4);",
        id="nested-ternaries",
    ),
    pytest.param("LET l: list<string> = [];\nLET m: list<list<number>> = [[], []];\nPRINT l;", id="typed-let"),
    pytest.param("LET l = [1, 2, 3];\nPRINT l[0] + [[1], [2]][1][0];\nPRINT 'Hello'[1];", id="lists-and-subscripts"),
    pytest.param("LET n = $'4' * 2;\nPRINT #n + #-n;\nPRINT ?1 and ?'true';\nPRINT !'PRINT 1;';", id="conversions"),
    pytest.param("PRINT 1 ..= 5;\nPRINT 0 ..< 3;\nPRINT (1 ..= 3) + [4];", id="ranges"),
    pytest.param(
        "LET l = [1, 2];\nLET doubled = for l as x yeet x * 2;\nLET big = for l as x if x > 1 yeet #x;\nPRINT doubled;",
        id="list-comprehensions",
    ),
    pytest.param(
        "LET nested = [[1, 2], [3, 4]];\nPRINT for nested as sub yeet (for sub as n yeet n * 2);",
        id="nested-comprehension",
    ),
    pytest.param(
        "LET nums = [1, 2, 3];\nPRINT fold nums as 0, acc, n with acc + n;\n"
        + "PRINT (fold nums as 1, p, n with p * n) + 1;",
        id="folds",
    ),
    pytest.param(
        "\n".join(
            [
                "LET parts = split('a,b', ',');",
                "LET words = split('hello world');",
                "PRINT join(parts) + join(words, '-');",
                "PRINT sort([3, 1, 2]);",
                "PRINT sort(words; a, b yeet a < b);",
            ]
        ),
        id="split-join-sort",
    ),
    pytest.param("LET x = min(1, 2, 3) + max(4) + min([5, 6]);\nPRINT x;", id="variadic-min-and-max"),
    pytest.param("// first\nPRINT 1;\n// between\nPRINT 2;\n// last", id="comments-between-statements"),
    # Records and maps (#332).
    pytest.param(
        "\n".join(
            [
                "TYPE Entry = {user: string, kind: string, amount: number};",
                "TYPE Board = {entries: list<Entry>, by_kind: map<string, number>};",
                "STORE history: list<Entry> = [];",
                "STORE counts: map<string, number> = [:];",
                "LET e = Entry {user: 'x', kind: 'gift', amount: 1};",
                "e.amount = e.amount + 1;",
                "history = history + [e];",
                "history[0].user = upper(e.user);",
                "counts[e.kind] = get(counts, e.kind, 0) + 1;",
                "LET b = Board {entries: history, by_kind: counts};",
                "PRINT b.entries[0].user + #b.by_kind['gift'];",
            ]
        ),
        id="records",
    ),
    pytest.param(
        "\n".join(
            [
                "LET texts = ['1000': 'Thanks!', '3000': 'WOW!'];",
                "LET empty: map<number, bool> = [:];",
                "LET c = true;",
                "LET m = [(c ? 'x' : 'y'): c ? 1 : 2];",
                "PRINT [c ? 1 : 2];",
                "PRINT texts['1000'] + #has(texts, 'x') + #keys(m) + #values(without(m, 'x')) + #length(empty);",
            ]
        ),
        id="maps",
    ),
    pytest.param(
        "LET e = event();\n"
        + "IF e.kind == 'cheer' and e.user.name != '' {\n"
        + "    chat.send(e.user.name + ' ' + #e.bits);\n"
        + "}",
        id="event-record",
    ),
    pytest.param(
        "\n".join(
            [
                "TYPE Entry = {name: string, amount: number};",
                "FUNCTION greet(name: string, times: number) ~> string {",
                "    IF times <= 0 {",
                "        RETURN '';",
                "    }",
                "    RETURN 'Hi ' + name + greet(name, times - 1);",
                "}",
                "FUNCTION shout(text: string) {",
                "    PRINT upper(text);",
                "    RETURN;",
                "}",
                "FUNCTION make(n: string) ~> Entry {",
                "    RETURN Entry {name: n, amount: 1};",
                "}",
                "FUNCTION nothing() {",
                "}",
                "shout(greet('x', 2));",
                "nothing();",
                "PRINT make('a').name + greet(make('b').name, 1);",
            ]
        ),
        id="functions",
    ),
]


@pytest.mark.parametrize("source", _SUPPORTED)
def test_supported_code_survives_the_round_trip(source: str) -> None:
    _assert_the_blocks_exist(source)
    code: Final = _round_trip(source)
    assert _ast(code) == _ast(source)
    # The written code is a fixed point: a second round trip doesn't change it.
    assert _round_trip(code) == code


@pytest.mark.parametrize("source", _SUPPORTED)
def test_supported_code_has_no_raw_code_blocks(source: str) -> None:
    assert not _block_types(source) & _RAW_TYPES


@pytest.mark.parametrize("source", _EXAMPLES)
def test_every_example_of_the_project_survives_the_round_trip(source: str) -> None:
    # The README examples, the starting points of new scripts and the benchmark scenarios (with raw code blocks for
    # what has no blocks).
    _assert_the_blocks_exist(source)
    code: Final = _round_trip(source)
    assert _ast(code) == _ast(source)
    assert _round_trip(code) == code


def test_the_formatting_is_normalised() -> None:
    source: Final = "LET x=((1+2))*3;IF x>2{PRINT  'big' ;}ELSE IF x<0 {PRINT 'neg';}  // done"
    assert _round_trip(source) == (
        "LET x = (1 + 2) * 3;\nIF x > 2 {\n    PRINT 'big';\n} ELSE IF x < 0 {\n    PRINT 'neg';\n}\n// done"
    )


_UNSUPPORTED: Final = [
    pytest.param(
        "LET x = 1 + // one\n    2;\nPRINT x;", ["LET x = 1 + // one\n    2;"], id="comment-inside-a-statement"
    ),
    pytest.param(
        "IF // why\n  true {\n    PRINT 1;\n}", ["IF // why\n  true {\n    PRINT 1;\n}"], id="comment-in-an-if-header"
    ),
    pytest.param("LET f = 'upper';\nPRINT f('a');", ["f('a')"], id="a-variable-called-like-a-function-calls-a-script"),
    pytest.param("LET x = +1;\nPRINT x;", ["+1"], id="unary-plus"),
    pytest.param(
        "LET l = [1];\nLET x = [0] + for l as e yeet e;\nPRINT x;", ["[0] + for l as e yeet e"], id="for-as-an-operand"
    ),
]


@pytest.mark.parametrize(("source", "verbatim"), _UNSUPPORTED)
def test_raw_code_blocks_keep_unsupported_code_exactly(source: str, verbatim: list[str]) -> None:
    _assert_the_blocks_exist(source)
    raw_code: Final = [
        str(_fields(block).get("CODE")) for block in _blocks(code_to_blocks(source)) if block["type"] in _RAW_TYPES
    ]
    assert raw_code == verbatim
    code: Final = _round_trip(source)
    for text in verbatim:
        assert text in code
    assert _ast(code) == _ast(source)
    assert _round_trip(code) == code


# Scripts with the trigger kind they are written for, and the code that has no block (#454). Functions without a
# result only have a statement block; called by their quoted name, they compile as values too.
_TRIGGERED: Final = [
    pytest.param(
        "\n".join(
            [
                "LET text = 'redeem_user'() + ' sagt: ' + 'redeem_input'();",
                "LET result = 'tts_say'(text);",
                "PRINT result == 'played'",
                "    ? 'redeem_fulfill'()",
                "    : 'redeem_refund'('Sorry, that did not work (' + result + ').');",
            ]
        ),
        TriggerKind.REWARD,
        ["'redeem_fulfill'()", "'redeem_refund'('Sorry, that did not work (' + result + ').')"],
        id="the-reward-script-of-454",
    ),
    pytest.param(
        "LET x: string = 'redeem_refund'('no');\nPRINT x;",
        TriggerKind.REWARD,
        ["'redeem_refund'('no')"],
        id="result-less-function-as-a-typed-value",
    ),
    pytest.param(
        "LET r = 'chat_send'('hi');\nPRINT r + 'sound_play'('bell') + 'redeem_fulfill'()[0];",
        TriggerKind.COMMAND,
        ["'chat_send'('hi')", "'sound_play'('bell')", "'redeem_fulfill'()"],
        id="result-less-functions-as-operands",
    ),
    pytest.param(
        "PRINT ['chat_send'('h')];\nPRINT 'upper'('redeem_fulfill'());",
        TriggerKind.EVENT,
        ["'chat_send'('h')", "'redeem_fulfill'()"],
        id="result-less-functions-as-arguments-and-items",
    ),
    pytest.param(
        "PRINT 'upper'(1) + 'event_field'(3);\n'chat_send'(1);\nPRINT split('sqrt'(4));",
        TriggerKind.EVENT,
        ["1", "3", "1", "'sqrt'(4)"],
        id="quoted-calls-with-arguments-of-other-types",
    ),
    pytest.param(
        "'redeem_fulfill'();\nredeem.refund('no');\nPRINT event_user() + tts.say('x');",
        TriggerKind.COMMAND,
        [],
        id="functions-the-trigger-does-not-allow",
    ),
    pytest.param(
        "LET who = event_user();\nredeem.fulfill();",
        TriggerKind.REWARD,
        [],
        id="event-function-in-a-reward-script",
    ),
]


@pytest.mark.parametrize(("source", "trigger", "verbatim"), _TRIGGERED)
def test_every_script_opens_with_the_blocks_of_its_trigger(
    source: str, trigger: TriggerKind, verbatim: list[str]
) -> None:
    _assert_the_blocks_exist(source, [trigger])
    raw_code: Final = [
        str(_fields(block).get("CODE")) for block in _blocks(code_to_blocks(source)) if block["type"] in _RAW_TYPES
    ]
    assert raw_code == verbatim
    code: Final = _round_trip(source)
    assert _ast(code) == _ast(source)
    assert _round_trip(code) == code


@pytest.mark.parametrize("function_name", sorted(BUILTIN_SIGNATURES))
def test_every_built_in_called_by_its_quoted_name_opens_as_blocks(function_name: str) -> None:
    # A quoted call compiles in statement and value positions, with or without a result (#454).
    call: Final = f"'{function_name}'({_arguments(function_name)})"
    # The parser doesn't know the types of quoted calls: arguments of other types, and the result in typed inputs.
    other_types: Final = {"string": "1", "number": "'a'", "bool": "'a'", None: "1"}
    wrong: Final = ", ".join(
        other_types[parameter.type_name] for parameter in FUNCTION_BLOCKS[function_name].parameters
    )
    source: Final = (
        f"{call};\nLET result = {call};\nPRINT result;\n"
        + f"PRINT '{function_name}'({wrong});\nPRINT 'upper'({call}) + join(split({call}));"
    )
    _assert_the_blocks_exist(source)
    code: Final = _round_trip(source)
    assert _ast(code) == _ast(source)
    assert _round_trip(code) == code


def test_the_check_of_the_blocks_finds_what_blockly_refuses() -> None:
    workspace: Final = _workspace(
        {"type": "cb_print", "inputs": {"VALUE": {"block": {"type": "fn_redeem_fulfill"}}}},
        {
            "type": "fn_chat_send_stmt",
            "inputs": {
                "ARG0": {"block": {"type": "cb_number", "fields": {"NUM": 1}}},
                "ARG1": {"block": {"type": "cb_text", "fields": {"TEXT": ""}}},
            },
            "next": {"block": {"type": "cb_bool", "fields": {"BOOL": "MAYBE"}}},
        },
        # Adaptive blocks (#474): a statement in an input, and a value in a stack.
        {
            "type": "cb_print",
            "inputs": {"VALUE": {"block": {"type": "fn_tts_say", "extraState": {"statement": True}}}},
            "next": {"block": {"type": "fn_upper"}},
        },
    )
    assert _mismatches(TriggerKind.REWARD, workspace) == [
        "unknown block fn_redeem_fulfill",
        "cb_number ({'Number'}) doesn't fit an input for {'String'}",
        "fn_chat_send_stmt has no input ARG1",
        "cb_bool isn't a statement block",
        "cb_bool: 'MAYBE' isn't an option of BOOL",
        "fn_tts_say isn't a value block",
        "fn_upper isn't a statement block",
    ]


def test_a_value_block_of_a_function_without_a_result_is_unknown() -> None:
    # Blocks → code only accepts the blocks of the palette.
    generated: Final = blocks_to_code(
        _workspace({"type": "cb_print", "inputs": {"VALUE": {"block": {"type": "fn_redeem_fulfill"}}}})
    )
    assert "Unknown block 'fn_redeem_fulfill' was left out." in generated.problems


def test_raw_code_inside_supported_blocks_stays_inside() -> None:
    source: Final = "IF true {\n    '!a'();\n    LET x = [1][0] + 1;\n}"
    code: Final = _round_trip(source)
    assert code == "IF true {\n    '!a'();\n    LET x = [1][0] + 1;\n}"


def test_code_that_does_not_compile_cannot_be_opened_as_blocks() -> None:
    with pytest.raises(NotConvertibleError, match="line 1"):
        code_to_blocks("LET x = ;")
    with pytest.raises(NotConvertibleError, match="not defined"):
        code_to_blocks("PRINT y;")


def _arguments(function_name: str) -> str:
    """Arguments of the right types for the required parameters of a function."""
    literals: Final = {"string": "'a'", "number": "1", "bool": "true", None: "'a'"}
    if function_name in {"min", "max"}:
        # Untyped inputs (the function also takes a list), but numbers.
        return "1, 2"
    # The map functions (#332) take a map and its keys and values.
    maps: Final = {"has": "['a': 1], 'a'", "without": "['a': 1], 'a'", "get": "['a': 1], 'a', 0"}
    if function_name in {*maps, "keys", "values"}:
        return maps.get(function_name, "['a': 1]")
    return ", ".join(
        literals[parameter.type_name]
        for parameter in FUNCTION_BLOCKS[function_name].parameters
        if not parameter.optional
    )


@pytest.mark.parametrize("function_name", sorted(BUILTIN_SIGNATURES))
def test_every_typed_built_in_has_generated_blocks_that_survive_the_round_trip(function_name: str) -> None:
    function: Final = FUNCTION_BLOCKS[function_name]
    call: Final = f"{function.written_name}({_arguments(function_name)})"
    source: Final = f"{call};" if not function.adaptive else f"{call};\nLET result = {call};\nPRINT result;"
    types: Final = _block_types(source)
    assert types >= {function.block_type}
    assert not types & _RAW_TYPES
    # One block per function (#474): the statement of a function with a result is its adaptive block as a statement.
    calls: Final = [block for block in _blocks(code_to_blocks(source)) if block["type"] == function.block_type]
    statement_states: Final = [cast(dict[str, Json], block.get("extraState") or {}).get("statement") for block in calls]
    assert statement_states == ([True, None] if function.adaptive else [None])
    code: Final = _round_trip(source)
    assert _ast(code) == _ast(source)


def test_the_palette_has_blocks_for_every_typed_built_in() -> None:
    definitions: Final = [definition for definition in block_definitions() if isinstance(definition, dict)]
    types: Final = [str(definition["type"]) for definition in definitions]
    assert len(types) == len(set(types))
    # One block per function (#474).
    assert {function.block_type for function in FUNCTION_BLOCKS.values()} <= set(types)
    assert not [block_type for block_type in types if block_type.endswith("_stmt") and block_type[:-5] in types]
    by_type: Final = {str(definition["type"]): definition for definition in definitions}
    for function in FUNCTION_BLOCKS.values():
        definition = by_type[function.block_type]
        assert ("output" in definition) == function.adaptive
        assert ("previousStatement" in definition) == (not function.adaptive)
        assert (definition.get("mutator") in ADAPTIVE_MUTATORS) == function.adaptive
    # The blocks read like their code (#466): the name as written, the parameters, and `;` on statements.
    assert _label(by_type["fn_overlay_show"]) == "overlay.show( template □ , text □ , animation □ , layer □ )"
    assert by_type["fn_overlay_show"]["output"] == "String"
    assert _label(by_type["fn_chat_send_stmt"]) == "chat.send( text □ );"
    assert _label(by_type["fn_tts_say"]) == "tts.say( text □ , language □ )"
    assert _label(by_type["fn_redeem_user"]) == "redeem.user()"
    assert _label(by_type["fn_redeem_fulfill_stmt"]) == "redeem.fulfill();"
    assert _label(by_type["fn_event_field"]) == "event_field( name □ )"
    assert _label(by_type["fn_min"]) == "min( numbers □ )"
    # Every block type in the toolbox has a definition (`cb_if` is defined by the frontend).
    toolbox_types: Final = {str(entry["type"]) for entry in _toolbox_entries(toolbox())}
    assert toolbox_types - {"cb_if"} <= set(types)
    # Including the shadow blocks in their inputs.
    assert {str(block["type"]) for block in _blocks(toolbox())} - {"cb_if"} <= set(types)


def _label(definition: dict[str, Json]) -> str:
    """The text of a block as it is shown, with "□" for its value inputs."""
    arguments: Final = definition.get("args0")
    assert isinstance(arguments, list)

    def argument(match: re.Match[str]) -> str:
        value = arguments[int(match.group(1)) - 1]
        assert isinstance(value, dict)
        match value["type"]:
            case "field_label":
                return str(value["text"])
            case "input_value":
                return "□"
            case _:
                return ""

    return re.sub(r"%(\d+)", argument, str(definition["message0"])).strip()


def test_every_block_has_help_and_shows_its_types() -> None:
    assert set(BUILTIN_DESCRIPTIONS) == set(BUILTIN_SIGNATURES)
    readme: Final = Path(__file__).resolve().parents[2].joinpath("README.md").read_text(encoding="utf-8")
    anchors: Final = {readme_anchor(heading) for heading in re.findall(r"^#+ (.+)$", readme, flags=re.MULTILINE)}
    definitions: Final = [definition for definition in block_definitions() if isinstance(definition, dict)]
    if_block: Final = palette()["ifBlock"]
    assert isinstance(if_block, dict)
    for definition in [*definitions, if_block]:
        help_url = str(definition["helpUrl"])
        assert help_url.startswith(f"{README_URL}#")
        assert help_url.removeprefix(f"{README_URL}#") in anchors, help_url
    tooltips: Final = {str(definition["type"]): str(definition["tooltip"]) for definition in definitions}
    assert tooltips["fn_tts_say"].splitlines() == [
        "tts.say(text: string, language: string = detected) → string",
        BUILTIN_DESCRIPTIONS["tts_say"],
        "In a stack it is a statement (with ;): the result is discarded.",
    ]
    assert tooltips["fn_chat_send_stmt"].startswith("chat.send(text: string) → nothing\n")
    assert "statement" not in tooltips["fn_chat_send_stmt"]
    assert tooltips["cb_compare"].endswith("two values of the same type → bool")


def _toolbox_entries(value: Json) -> Iterator[dict[str, Json]]:
    if isinstance(value, dict):
        if value.get("kind") == "block":
            yield value
        for item in value.values():
            yield from _toolbox_entries(item)
    elif isinstance(value, list):
        for item in value:
            yield from _toolbox_entries(item)


def _workspace(*blocks: dict[str, Json]) -> dict[str, Json]:
    return {"blocks": {"languageVersion": 0, "blocks": list(blocks)}}


def _function_names(trigger: Optional[TriggerKind]) -> set[str]:
    types: Final = {str(entry["type"]) for entry in _toolbox_entries(toolbox(trigger))}
    return {function.function_name for function in FUNCTION_BLOCKS.values() if function.block_type in types}


@pytest.mark.parametrize(
    ("trigger", "offered", "hidden"),
    [
        (TriggerKind.COMMAND, {"chat_send", "random", "get"}, {"event", "redeem_fulfill", "tts_say", "discord_send"}),
        (TriggerKind.REWARD, {"redeem_fulfill", "tts_say", "discord_send"}, {"event"}),
        (TriggerKind.EVENT, {"event", "tts_say", "discord_send"}, {"redeem_fulfill", "moderator_review"}),
    ],
)
def test_the_toolbox_only_offers_the_functions_the_trigger_allows(
    trigger: TriggerKind, offered: set[str], hidden: set[str]
) -> None:
    names: Final = _function_names(trigger)
    assert offered <= names
    assert not hidden & names
    # Without a trigger, everything.
    assert offered | hidden <= _function_names(None)


@pytest.mark.parametrize("trigger", [None, *TriggerKind])
def test_every_category_has_its_name_on_top(trigger: Optional[TriggerKind]) -> None:
    contents: Final = toolbox(trigger)["contents"]
    assert isinstance(contents, list)
    names: Final[list[str]] = []
    for category in contents:
        assert isinstance(category, dict) and isinstance(category["contents"], list)
        names.append(str(category["name"]))
        heading = category["contents"][0]
        assert heading == {"kind": "label", "text": category["name"], "web-class": "blocks-flyout-heading"}
        assert all(isinstance(entry, dict) and entry["kind"] == "block" for entry in category["contents"][1:])
    # #466: the functions without a namespace (and the calls of other scripts) are the "Utilities".
    assert "Utilities" in names
    # "Functions" are the script's own functions (#331), not the built-in ones.
    functions: Final = next(
        category for category in contents if isinstance(category, dict) and category["name"] == "Functions"
    )
    assert isinstance(functions, dict) and isinstance(functions["contents"], list)
    assert {str(entry["type"]) for entry in functions["contents"][1:] if isinstance(entry, dict)} == {
        "cb_function",
        "cb_return",
        "cb_call_function",
        "cb_import",
    }


def test_the_palette_route_filters_by_trigger(client: TestClient) -> None:
    response: Final = client.get("/admin/scripts/blocks/palette", params={"trigger": "command"})
    assert response.status_code == 200
    assert "fn_redeem_fulfill" not in json.dumps(response.json()["toolbox"])
    assert client.get("/admin/scripts/blocks/palette", params={"trigger": "nope"}).status_code == 422


def test_blocks_from_the_toolbox_write_code() -> None:
    # Shadow blocks (the empty texts of the toolbox) count as values; stacks are written from top to bottom.
    workspace: Final = _workspace(
        {"type": "cb_print", "y": 200, "inputs": {"VALUE": {"shadow": {"type": "cb_text", "fields": {"TEXT": "b"}}}}},
        {
            "type": "fn_chat_send_stmt",
            "y": 10,
            "inputs": {"ARG0": {"shadow": {"type": "cb_text", "fields": {"TEXT": "a"}}}},
        },
    )
    assert blocks_to_code(workspace).code == "chat.send('a');\nPRINT 'b';"


def test_the_toolbox_has_one_block_per_function() -> None:
    # #474: one block per function. The actions are offered as statements, the other functions as values.
    entries: Final = [entry for entry in _toolbox_entries(toolbox()) if str(entry["type"]).startswith("fn_")]
    # The interim event functions of #340 are replaced by `event()` (#332): their blocks exist, but aren't offered.
    interim: Final = {"event_type", "event_user", "event_user_login", "event_field"}
    assert sorted(str(entry["type"]) for entry in entries) == sorted(
        function.block_type for function in FUNCTION_BLOCKS.values() if function.function_name not in interim
    )
    statements: Final = {
        str(entry["type"]) for entry in entries if cast(dict[str, Json], entry.get("extraState") or {}).get("statement")
    }
    assert {"fn_tts_say", "fn_overlay_show", "fn_discord_send"} <= statements
    values: Final = {"fn_overlay_connected", "fn_text_language", "fn_upper", "fn_event", "fn_get", "fn_chat_send_stmt"}
    assert not values & statements
    assert [entry for entry in _toolbox_entries(toolbox()) if entry["type"] == "cb_call_script"] == [
        {"kind": "block", "type": "cb_call_script", "extraState": {"statement": True, "itemCount": 0}}
    ]


def _upper(**extra: Json) -> dict[str, Json]:
    return {"type": "fn_upper", "inputs": {"ARG0": {"block": {"type": "cb_text", "fields": {"TEXT": "a"}}}}, **extra}


def _script_call(name: str, **extra: Json) -> dict[str, Json]:
    return {"type": "cb_call_script", "fields": {"NAME": name}, "extraState": {"itemCount": 0, **extra}}


def test_an_adaptive_block_is_a_statement_in_a_stack_and_a_value_in_an_input() -> None:
    # #474: the extra state says which it is; a value at the top of a stack is left out.
    generated: Final = blocks_to_code(
        _workspace(
            {
                "type": "cb_print",
                "inputs": {"VALUE": {"block": _upper()}},
                "next": {"block": _upper(extraState={"statement": True})},
            },
            {**_upper(), "y": 100},
            {
                **_script_call("!a", statement=True),
                "y": 200,
                "next": {"block": {"type": "cb_print", "inputs": {"VALUE": {"block": _script_call("!b")}}}},
            },
        )
    )
    assert generated.code == "PRINT upper('a');\nupper('a');\n'!a'();\nPRINT '!b'();"
    assert generated.problems == ["A value block that isn't connected to anything was left out."]
    # Code → blocks: the same block, with the extra state of a statement where the call is one.
    blocks: Final = list(_blocks(code_to_blocks("upper('a');\nPRINT upper('b');\n'!a'();\nPRINT '!b'();")))
    states: Final = [
        (block["type"], cast(dict[str, Json], block.get("extraState") or {}).get("statement"))
        for block in blocks
        if block["type"] in {"fn_upper", "cb_call_script"}
    ]
    assert sorted(states, key=str) == sorted(
        [("fn_upper", True), ("fn_upper", None), ("cb_call_script", True), ("cb_call_script", None)], key=str
    )


def test_problems_are_reported() -> None:
    generated: Final = blocks_to_code(
        _workspace(
            {"type": "cb_let", "fields": {"NAME": "1x"}},
            {"type": "fn_tts_say", "y": 50, "extraState": {"statement": True}},
            {"type": "cb_number", "y": 100, "fields": {"NUM": 1}},
            {"type": "no_such_block", "y": 150},
        )
    )
    assert generated.code == "LET 1x = ;\ntts.say();"
    assert generated.problems == [
        "'1x' isn't a valid name: use letters, digits and _, starting with a letter.",
        "A block has an empty slot: drop a value into it.",
        "'tts.say' needs a value for 'text'.",
        "A value block that isn't connected to anything was left out.",
        "Unknown block 'no_such_block' was left out.",
    ]


@pytest.mark.parametrize("workspace", [None, [], {"blocks": 3}, {"blocks": {"blocks": [1, "x", None]}}])
def test_malformed_workspaces_do_not_crash(workspace: object) -> None:
    assert blocks_to_code(workspace).code == ""


# ------------------------------------------------------------------ routes


@pytest.fixture
def client() -> TestClient:
    app: Final = FastAPI()
    app.include_router(admin.router)
    app.dependency_overrides[get_broadcaster_user] = lambda: UserInfo(id="1", login="streamer", display_name="Streamer")
    # The conversion finds the libraries a script imports (#331) in the database.
    app_state: Final = _app_state()
    app.dependency_overrides[get_app_state] = lambda: app_state
    return TestClient(app)


def test_the_palette_route(client: TestClient) -> None:
    response: Final = client.get("/admin/scripts/blocks/palette")
    assert response.status_code == 200
    assert response.json()["toolbox"]["kind"] == "categoryToolbox"


def test_the_conversion_routes(client: TestClient) -> None:
    source: Final = "LET who = event_user();\r\nchat.send('Hi ' + who);"
    blocks: Final = client.post("/admin/scripts/blocks/from-code", data={"source_code": source})
    assert blocks.status_code == 200
    code: Final = client.post(
        "/admin/scripts/blocks/to-code",
        content=json.dumps(blocks.json()["workspace"]),
        headers={"Content-Type": "application/json"},
    )
    assert code.json() == {"code": "LET who = event_user();\nchat.send('Hi ' + who);", "problems": []}


def test_code_with_errors_comes_back_with_the_message(client: TestClient) -> None:
    response: Final = client.post("/admin/scripts/blocks/from-code", data={"source_code": "PRINT ;"})
    assert response.status_code == 422
    error: Final[Optional[str]] = response.json()["error"]
    assert error is not None and "Expected" in error


def test_unreadable_blocks_are_a_bad_request(client: TestClient) -> None:
    response: Final = client.post(
        "/admin/scripts/blocks/to-code", content="{", headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 400


@pytest.mark.parametrize("template", EVENT_SCRIPT_TEMPLATES, ids=lambda template: template.id)
def test_the_templates_open_as_blocks(template: EventScriptTemplate) -> None:
    assert not _block_types(template.source_code) & _RAW_TYPES
    assert _round_trip(template.source_code) == template.source_code


def test_large_scripts_convert_quickly() -> None:
    source: Final = "\n".join(
        f"LET v{index} = event_field('bits') + '{index}';\n"
        + f"IF v{index} == 'x' {{\n    chat.send('Hi ' + v{index});\n}} ELSE {{\n    PRINT [1, 2, 3][0] * {index};\n}}"
        for index in range(300)
    )
    started: Final = time.perf_counter()
    workspace: Final = code_to_blocks(source)
    generated: Final = blocks_to_code(workspace)
    elapsed: Final = time.perf_counter() - started
    assert generated.code == source
    # About 0.3 s locally for 1800 lines.
    assert elapsed < 3, f"{elapsed:.2f} s"


def test_literal_event_field_names_get_the_list_of_fields() -> None:
    types: Final = _block_types("PRINT event_field('bits') + event_field('message');")
    assert "cb_event_field_name" in types
    # Other texts, and names that aren't fields (they don't compile), stay texts.
    assert "cb_event_field_name" not in _block_types("LET name = 'bits';\nPRINT event_field(name);")
    assert _round_trip("PRINT 'event_field'('bits');") == "PRINT 'event_field'('bits');"
    # The toolbox offers `event()` with a field instead (#332).
    entries: Final = list(_toolbox_entries(toolbox(TriggerKind.EVENT)))
    assert not [entry for entry in entries if entry["type"] == "fn_event_field"]
    assert {
        "kind": "block",
        "type": "cb_field",
        "fields": {"FIELD": "kind"},
        "inputs": {"VALUE": {"block": {"type": "fn_event"}}},
    } in entries


def test_the_palette_has_the_event_fields_for_event_scripts() -> None:
    fields: Final = {
        str(field["name"]): field for field in cast(list[dict[str, Json]], palette(TriggerKind.EVENT)["eventFields"])
    }
    assert fields["bits"]["kinds"] == ["cheer"]
    assert "follow" in cast(list[str], fields["user"]["kinds"])
    assert palette(TriggerKind.COMMAND)["eventFields"] == []


# ------------------------------------------------------------------ text concatenation (#479)


def _concatenations(source: str) -> list[dict[str, Json]]:
    return [block for block in _blocks(code_to_blocks(source)) if block["type"] == "cb_concat"]


def _item_types(block: dict[str, Json]) -> list[str]:
    inputs: Final = cast(dict[str, dict[str, dict[str, Json]]], block.get("inputs") or {})
    count: Final = cast(dict[str, int], block["extraState"])["itemCount"]
    return [str(inputs[f"ITEM{index}"]["block"]["type"]) for index in range(count)]


def test_a_text_chain_becomes_one_concatenation_block() -> None:
    source: Final = "PARAMS name;\nPRINT name + ' says: ' + upper(name);"
    (block,) = _concatenations(source)
    assert _item_types(block) == ["cb_variable", "cb_text", "fn_upper"]
    assert "cb_arithmetic" not in _block_types(source)
    assert _round_trip(source) == source
    assert _mismatches(TriggerKind.COMMAND, code_to_blocks(source)) == []


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            "PARAMS result;\nchat.send('Sorry, that did not work (' + (result + ').'));",
            "PARAMS result;\nchat.send('Sorry, that did not work (' + result + ').');",
        ),
        ("PRINT ('a' + 'b') + ('c' + ('d' + 'e'));", "PRINT 'a' + 'b' + 'c' + 'd' + 'e';"),
    ],
)
def test_bracketed_text_chains_are_merged(source: str, expected: str) -> None:
    (block,) = _concatenations(source)
    assert len(_item_types(block)) == expected.count(" + ") + 1
    assert _round_trip(source) == expected


def test_a_chain_of_text_variables_is_a_concatenation_too() -> None:
    # Only the parser's types tell that these are texts.
    source: Final = "LET greeting = 'Hi';\nLET name = 'you';\nPRINT greeting + name;"
    (block,) = _concatenations(source)
    assert _item_types(block) == ["cb_variable", "cb_variable"]
    assert _round_trip(source) == source


@pytest.mark.parametrize(
    "source",
    [
        "LET a = 1;\nLET b = 2;\nPRINT a + b + 3;",
        "LET a = 1;\nPRINT a + (2 + 3);",
        "LET a = [1];\nPRINT a + [2] + [3];",
        "LET a = ['x'];\nPRINT a + (['y'] + ['z']);",
    ],
)
def test_number_and_list_chains_stay_arithmetic(source: str) -> None:
    assert _concatenations(source) == []
    assert "cb_arithmetic" in _block_types(source)
    assert _round_trip(source) == source


def test_parts_of_a_text_chain_keep_their_own_blocks() -> None:
    # A number sum inside a text chain stays a `+` block (in brackets); conditions and text operators around it work.
    source: Final = (
        "LET n = 1;\nPRINT 'n: ' + #(n + 2) + (n > 1 ? 's' : '') + '!';\n"
        + "IF 'a' + 'b' == 'ab' {\n    PRINT ('a' + 'b')[0] + 'c';\n}"
    )
    concatenations: Final = _concatenations(source)
    assert [_item_types(block) for block in concatenations] == [
        ["cb_text", "cb_to_text", "cb_ternary", "cb_text"],
        ["cb_text", "cb_text"],
        ["cb_subscript", "cb_text"],
        ["cb_text", "cb_text"],
    ]
    assert "cb_arithmetic" in _block_types(source)
    assert _round_trip(source) == source


def test_concatenation_blocks_write_code() -> None:
    def text(value: str) -> dict[str, Json]:
        return {"block": {"type": "cb_text", "fields": {"TEXT": value}}}

    nested: Final[dict[str, Json]] = {
        "type": "cb_concat",
        "extraState": {"itemCount": 2},
        "inputs": {"ITEM0": text("b"), "ITEM1": text("c")},
    }
    ternary: Final[dict[str, Json]] = {
        "type": "cb_ternary",
        "inputs": {
            "IF": {"block": {"type": "cb_bool", "fields": {"BOOL": "TRUE"}}},
            "THEN": text("x"),
            "ELSE": text("y"),
        },
    }
    generated: Final = blocks_to_code(
        _workspace(
            {
                "type": "cb_print",
                "inputs": {
                    "VALUE": {
                        "block": {
                            "type": "cb_concat",
                            "extraState": {"itemCount": 4},
                            "inputs": {
                                "ITEM0": {"block": ternary},
                                "ITEM1": {"block": nested},
                                "ITEM2": {"shadow": {"type": "cb_text", "fields": {"TEXT": ""}}},
                            },
                        }
                    }
                },
            }
        )
    )
    # No brackets around a nested concatenation; a ternary needs them. The empty fourth input is a problem.
    assert generated.code == "PRINT (true ? 'x' : 'y') + 'b' + 'c' + '' + ;"
    assert generated.problems == ["A block has an empty slot: drop a value into it."]


def test_the_toolbox_offers_the_concatenation_block_for_texts() -> None:
    (text,) = [
        category for category in cast(list[dict[str, Json]], toolbox()["contents"]) if category.get("name") == "Text"
    ]
    types: Final = [entry["type"] for entry in _toolbox_entries(text["contents"])]
    assert "cb_concat" in types
    assert "cb_arithmetic" not in types
    spec: Final = cast(dict[str, dict[str, Json]], palette()["items"])["cb_concat"]
    assert spec["min"] == 2
    assert spec["check"] == "String"


def _library(name: str, source: str) -> Script:
    return Parser(name, Lexer(source).tokenize(), libraries=lambda _: None, is_library=True).parse()


_LIBRARIES: Final = {
    "alerts": _library(
        "alerts",
        "TYPE Entry = {user: string, amount: number};\n"
        + "STORE count = 0;\n"
        + "FUNCTION thank(user: string) ~> string {\n    RETURN 'Thanks, ' + user;\n}\n"
        + "FUNCTION log(user: string) {\n    count = count + 1;\n}",
    )
}


def test_imports_and_library_functions_open_as_blocks() -> None:
    """IMPORT, calls of a library's functions and its record types (#331)."""
    source: Final = "\n".join(
        [
            "IMPORT alerts AS a;",
            "LET e = a.Entry {user: 'x', amount: 1};",
            "LET f: a.Entry = e;",
            "a.log(f.user);",
            "PRINT a.thank(e.user);",
        ]
    )
    workspace: Final = code_to_blocks(source, libraries=_LIBRARIES.get)
    types: Final = {str(block["type"]) for block in _blocks(workspace)}
    assert not types & _RAW_TYPES
    assert {"cb_import", "cb_call_function", "cb_record", "cb_let_typed"} <= types
    imports: Final = [_fields(block) for block in _blocks(workspace) if block["type"] == "cb_import"]
    assert imports == [{"NAME": "alerts", "ALIAS": "a"}]
    generated: Final = blocks_to_code(workspace)
    assert generated.problems == []
    assert generated.code == source


def test_a_library_opens_as_blocks() -> None:
    source: Final = "IMPORT alerts;\nFUNCTION twice(user: string) ~> string {\n    RETURN alerts.thank(user) + '!';\n}"
    workspace: Final = code_to_blocks(source, libraries=_LIBRARIES.get, is_library=True)
    assert {"cb_import", "cb_function", "cb_return", "cb_call_function"} <= {
        str(block["type"]) for block in _blocks(workspace)
    }
    assert blocks_to_code(workspace).code == source


def test_function_blocks_write_code() -> None:
    function: Final[dict[str, Json]] = {
        "type": "cb_function",
        "fields": {"NAME": "add", "PARAMS": " a:number,b :  list< string > ", "RETURNS": " number "},
        "inputs": {
            "BODY": {
                "block": {
                    "type": "cb_return",
                    "inputs": {"VALUE": {"block": {"type": "cb_variable", "fields": {"NAME": "a"}}}},
                }
            }
        },
    }
    assert blocks_to_code(_workspace(function)).code == (
        "FUNCTION add(a: number, b: list<string>) ~> number {\n    RETURN a;\n}"
    )
    empty: Final[dict[str, Json]] = {"type": "cb_function", "fields": {"NAME": "f", "PARAMS": "", "RETURNS": ""}}
    assert blocks_to_code(_workspace(empty)).code == "FUNCTION f() {\n}"
    call: Final[dict[str, Json]] = {
        "type": "cb_call_function",
        "fields": {"NAME": "alerts.thank"},
        "extraState": {"itemCount": 1, "statement": True},
        "inputs": {"ARG0": {"block": {"type": "cb_text", "fields": {"TEXT": "x"}}}},
    }
    assert blocks_to_code(_workspace(call)).code == "alerts.thank('x');"


@pytest.mark.parametrize(
    "block",
    [
        {"type": "cb_function", "fields": {"NAME": "f", "PARAMS": "a", "RETURNS": ""}},
        {"type": "cb_function", "fields": {"NAME": "f", "PARAMS": "", "RETURNS": "list<"}},
        {"type": "cb_call_function", "fields": {"NAME": "a.b.c"}, "extraState": {"statement": True}},
        {"type": "cb_import", "fields": {"NAME": "alerts", "ALIAS": "1x"}},
    ],
)
def test_invalid_function_blocks_are_problems(block: dict[str, Json]) -> None:
    assert blocks_to_code(_workspace(block)).problems


def test_the_toolbox_offers_the_function_blocks() -> None:
    types: Final = {str(entry["type"]) for entry in _toolbox_entries(toolbox()) if entry.get("kind") == "block"}
    assert {"cb_function", "cb_return", "cb_call_function", "cb_import"} <= types
