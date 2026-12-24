"""The block palette of the visual script editor (#436): the Blockly block definitions (JSON) and the toolbox.

The statements and operators are fixed blocks. The built-in functions get their blocks from their typed signatures
(`BUILTIN_SIGNATURES`), so a new built-in with a signature appears in the palette without further work. Their labels
read like their code (#466), e.g. `tts.say( text ‘…’ , language … );`: the name as written, the parameters' names, and a
`;` on the statement blocks.

Every function has one block (#474). A function with a result has an adaptive block (`fn_<name>`): it is a value block
in an input and a statement block (a call whose result is discarded) in a stack, and switches when it is moved
(frontend/blocks_editor.js); its extra state `{"statement": true}` says that it is a statement. A function without a
result only has a statement block (`fn_<name>_stmt`). The calls of other scripts (`cb_call_script`) are adaptive too.
"""

import re
from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting_engine.event_data import EVENT_FIELDS
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.scripting_engine.types.builtin_signatures import BUILTIN_DESCRIPTIONS
from chatbot2k.scripting_engine.types.builtin_signatures import BUILTIN_SIGNATURES
from chatbot2k.scripting_engine.types.builtin_signatures import NAMESPACED_BUILTINS
from chatbot2k.scripting_engine.types.builtin_signatures import BuiltinSignature
from chatbot2k.scripting_engine.types.builtins import FUNCTION_TRIGGER_KINDS
from chatbot2k.scripting_engine.types.data_types import BoolType
from chatbot2k.scripting_engine.types.data_types import DataType
from chatbot2k.scripting_engine.types.data_types import NumberType
from chatbot2k.scripting_engine.types.data_types import StringType
from chatbot2k.twitch_events.models import TwitchEventKind

type Json = dict[str, Json] | list[Json] | str | int | float | bool | None


@final
@dataclass(frozen=True)
class FunctionParameter:
    name: str
    # "string", "number", "bool", or none for anything else (lists, unions, untyped).
    type_name: Optional[str]
    optional: bool


@final
@dataclass(frozen=True)
class FunctionBlock:
    """The blocks of a built-in function with a typed signature."""

    # The v1 name, e.g. "chat_send".
    function_name: str
    # The name written by blocks that don't remember another one: the namespaced name if there is one.
    written_name: str
    parameters: tuple[FunctionParameter, ...]
    result: Optional[DataType]
    category: str
    # Takes any number of arguments of the last parameter's type (`min(1, 2, 3)`): the block's inputs grow (`ITEMS`).
    variadic: bool = False
    # The result's type depends on the arguments (`get(map, key, default)`, #332): `result` is `None` then.
    generic_result: bool = False

    @property
    def adaptive(self) -> bool:
        """Whether the block is a value or a statement, depending on where it is (only with a result)."""
        return self.result is not None or self.generic_result

    @property
    def block_type(self) -> str:
        return f"fn_{self.function_name}" if self.adaptive else f"fn_{self.function_name}_stmt"

    def accepts_written_name(self, name: str) -> bool:
        """Whether a call of the function can be written this way: flat, namespaced, or quoted (`'upper'`)."""
        if name == f"'{self.function_name}'":
            return True
        return name == self.function_name or NAMESPACED_BUILTINS.get(name) == self.function_name


# The binary operators of the operator blocks, by block type: (operator, Blockly field value).
ARITHMETIC_OPERATORS: Final = {"+": "ADD", "-": "SUBTRACT", "*": "MULTIPLY", "/": "DIVIDE", "%": "MODULO"}
COMPARISON_OPERATORS: Final = {"==": "EQ", "!=": "NEQ", "<": "LT", "<=": "LTE", ">": "GT", ">=": "GTE"}
LOGIC_OPERATORS: Final = {"and": "AND", "or": "OR"}

_FLAT_CATEGORIES: Final = {
    "event": "Event",
    **dict.fromkeys(["has", "get", "keys", "values", "without"], "Maps"),
    "event_type": "Event",
    "event_user": "Event",
    "event_user_login": "Event",
    "event_field": "Event",
}
# The category of the functions without a namespace of their own (`upper`, `min`, `random`, …) and of script calls.
UTILITIES: Final = "Utilities"
_NAMESPACE_CATEGORIES: Final = {
    "chat": "Chat",
    "tts": "TTS",
    "discord": "Discord",
    "overlay": "Overlay",
    "sound": "Sound",
    "text": "Text checks",
    "redeem": "Redeem",
    "lane": "Lanes",
}
# The order of the function categories in the toolbox, with their block styles (the colours of the theme).
_CATEGORY_STYLES: Final = {
    "Event": "event_blocks",
    "Chat": "action_blocks",
    "TTS": "action_blocks",
    "Overlay": "action_blocks",
    "Sound": "action_blocks",
    "Discord": "action_blocks",
    "Text checks": "function_blocks",
    "Redeem": "event_blocks",
    "Lanes": "function_blocks",
    "Maps": "list_blocks",
    UTILITIES: "function_blocks",
}
# The interim event functions of #340, replaced by `event()` (#332): code that calls them still opens as blocks, but the
# toolbox doesn't offer them anymore.
_NOT_IN_TOOLBOX: Final = frozenset({"event_type", "event_user", "event_user_login", "event_field"})


# The README, for the "Help" entry of the blocks' context menus.
README_URL: Final = "https://github.com/mgerhold/chatbot2k/blob/main/README.md"
# The README section of each built-in function (by its v1 name); the others link to "Built-in Functions".
_FUNCTION_SECTIONS: Final = {
    **dict.fromkeys(["type", "length"], "Type & Inspection"),
    **dict.fromkeys(
        ["upper", "lower", "trim", "replace", "substring", "contains", "starts_with", "ends_with"], "String Functions"
    ),
    **dict.fromkeys(["abs", "round", "floor", "ceil", "sqrt", "pow", "min", "max"], "Math Functions"),
    **dict.fromkeys(["random", "random_int", "timestamp", "date", "trigger"], "Utility Functions"),
    **dict.fromkeys(["has", "get", "keys", "values", "without"], "Maps"),
    "lane_busy": "Lane Functions",
    **dict.fromkeys(["chat_send", "discord_send"], "Chat Functions"),
    **dict.fromkeys(
        ["overlay_show", "overlay_hide", "overlay_wait", "overlay_persist", "overlay_connected", "sound_play"],
        "Overlay Functions",
    ),
    **dict.fromkeys(["text_check", "text_clean", "text_language"], "Text Functions"),
    **dict.fromkeys(
        [
            "tts_say",
            "moderator_review",
            "redeem_user",
            "redeem_user_login",
            "redeem_input",
            "redeem_input_raw",
            "redeem_reward",
            "redeem_cost",
            "redeem_fulfill",
            "redeem_refund",
        ],
        "Reward Script Functions",
    ),
    **dict.fromkeys(["event", "event_type", "event_user", "event_user_login", "event_field"], "Event Script Functions"),
}


def readme_anchor(heading: str) -> str:
    """The anchor GitHub gives a README heading, e.g. "type--inspection" for "Type & Inspection"."""
    return re.sub(r"[^a-z0-9 _-]", "", heading.lower()).replace(" ", "-")


def _help_url(heading: str) -> str:
    return f"{README_URL}#{readme_anchor(heading)}"


def function_section(function_name: str) -> str:
    return _FUNCTION_SECTIONS.get(function_name, "Built-in Functions")


def _type_name(data_type: Optional[DataType]) -> str:
    return "nothing" if data_type is None else str(data_type)


def _parameters(signature: BuiltinSignature) -> tuple[FunctionParameter, ...]:
    """The parameters from the signature's description, e.g. "(text: string, language: string = detected)". Only the
    first alternative counts ("(a: string) or (b: list<T>)"), and a variadic "..." adds no parameter. A signature with
    alternatives has no type checks on the inputs: the other alternative takes other types."""
    inner: Final = signature.parameters.split(")", 1)[0].removeprefix("(")
    has_alternatives: Final = ") or (" in signature.parameters
    parameters: Final[list[FunctionParameter]] = []
    # The commas between the parameters, not those inside of types (`map<K, V>`).
    for piece in re.split(r",(?![^<]*>)", inner):
        text = piece.strip()
        if not text or text == "...":
            continue
        name_and_type, _, default = text.partition("=")
        name, _, type_name = name_and_type.partition(":")
        type_name = type_name.strip()
        parameters.append(
            FunctionParameter(
                name=name.strip(),
                type_name=type_name if type_name in {"string", "number", "bool"} and not has_alternatives else None,
                optional=bool(default.strip()),
            )
        )
    return tuple(parameters)


def _function_blocks() -> dict[str, FunctionBlock]:
    namespaced_names: Final = {flat: namespaced for namespaced, flat in NAMESPACED_BUILTINS.items()}
    blocks: Final[dict[str, FunctionBlock]] = {}
    for name, signature in BUILTIN_SIGNATURES.items():
        written_name = namespaced_names.get(name, name)
        namespace = written_name.split(".", 1)[0] if "." in written_name else None
        category = _FLAT_CATEGORIES.get(name) or _NAMESPACE_CATEGORIES.get(namespace or "") or UTILITIES
        blocks[name] = FunctionBlock(
            function_name=name,
            written_name=written_name,
            parameters=_parameters(signature),
            result=signature.result,
            category=category,
            variadic="..." in signature.parameters.split(")", 1)[0],
            generic_result=signature.result_of is not None,
        )
    return blocks


FUNCTION_BLOCKS: Final = _function_blocks()
FUNCTION_BLOCKS_BY_TYPE: Final = {function.block_type: function for function in FUNCTION_BLOCKS.values()}

# The mutators of the adaptive blocks (frontend/blocks_editor.js): `cb_adaptive`, and `cb_items_adaptive` for those
# whose inputs grow too (`cb_items`).
ADAPTIVE_MUTATORS: Final = frozenset({"cb_adaptive", "cb_items_adaptive"})
# The extra state of an adaptive block that is a statement.
STATEMENT_STATE: Final = "statement"


def _check(type_name: Optional[str]) -> Optional[str]:
    return {"string": "String", "number": "Number", "bool": "Boolean"}.get(type_name or "")


def _output_check(data_type: Optional[DataType]) -> Optional[str]:
    match data_type:
        case StringType():
            return "String"
        case NumberType():
            return "Number"
        case BoolType():
            return "Boolean"
        case _:
            return None


# The label with the function's name (`FUNCTION_NAME_FIELD`), which the frontend sets to the name as written in the code
# (the block's `data`, e.g. the flat `chat_send`); the dummy input with the closing parenthesis, before which the
# frontend adds the inputs of variadic functions (`FUNCTION_END_INPUT`); and the label with the closing parenthesis
# (`FUNCTION_CLOSE_FIELD`). The last label of the block ends with `;` when it is a statement: the frontend switches it
# on the adaptive blocks.
FUNCTION_NAME_FIELD: Final = "FUNCTION"
FUNCTION_END_INPUT: Final = "END"
FUNCTION_CLOSE_FIELD: Final = "CLOSE"


def function_label(function: FunctionBlock, *, statement: bool) -> tuple[str, list[Json]]:
    """The message and the arguments of a function's block, which read like the call in code: e.g.
    `tts.say( text %2 , language %3 );` (`%1` is the name). The inputs are `ARG0`, `ARG1`, …; the parameters without a
    type (`None`) take any value. `statement`: with the `;`."""
    end: Final = ";" if statement else ""
    arguments: Final[list[Json]] = []
    if not function.parameters and not function.variadic:
        arguments.append(
            {"type": "field_label", "name": FUNCTION_NAME_FIELD, "text": f"{function.written_name}(){end}"}
        )
        return "%1", arguments
    arguments.append({"type": "field_label", "name": FUNCTION_NAME_FIELD, "text": f"{function.written_name}("})
    parts: Final = ["%1"]
    for index, parameter in enumerate(function.parameters):
        argument: dict[str, Json] = {"type": "input_value", "name": f"ARG{index}"}
        check = _check(parameter.type_name)
        if check is not None:
            argument["check"] = check
        arguments.append(argument)
        parts.append(f"{', ' if index else ''}{parameter.name} %{len(arguments)}")
    arguments.append({"type": "field_label", "name": FUNCTION_CLOSE_FIELD, "text": f"){end}"})
    arguments.append({"type": "input_dummy", "name": FUNCTION_END_INPUT})
    parts.append(f"%{len(arguments) - 1} %{len(arguments)}")
    return " ".join(parts), arguments


def _function_definition(function: FunctionBlock) -> dict[str, Json]:
    """The block of a function: an adaptive one, defined as a value block (the frontend makes it a statement when its
    extra state says so), or a statement block for a function without a result."""
    message, arguments = function_label(function, statement=not function.adaptive)
    signature: Final = BUILTIN_SIGNATURES[function.function_name]
    definition: Final[dict[str, Json]] = {
        "type": function.block_type,
        "message0": message,
        "args0": arguments,
        "inputsInline": True,
        "style": _CATEGORY_STYLES[function.category],
        "tooltip": _function_tooltip(function, signature),
        "helpUrl": _help_url(function_section(function.function_name)),
    }
    if function.adaptive:
        definition["output"] = _output_check(function.result)
        definition["mutator"] = "cb_items_adaptive" if function.variadic else "cb_adaptive"
    else:
        definition["previousStatement"] = None
        definition["nextStatement"] = None
        if function.variadic:
            definition["mutator"] = "cb_items"
    return definition


def item_blocks() -> dict[str, Json]:
    """The blocks whose inputs grow (`cb_items` and `cb_items_adaptive` in the frontend, extra state
    `{"itemCount": n}`): the input names' prefix, the inputs from the definition (`min`, never removed), and the labels
    of the first and the other inputs."""
    blocks: Final[dict[str, Json]] = {
        "cb_list": {"prefix": "ITEM", "min": 0, "labels": ["", ","], "noun": "item"},
        # Texts joined with `+` (#479): at least two, ⊕/⊖ buttons on the block, new inputs take texts and start
        # with an empty one.
        "cb_concat": {
            "prefix": "ITEM",
            "min": 2,
            "labels": ["", "+"],
            "noun": "input",
            "check": "String",
            "buttons": True,
            "shadow": {"type": "cb_text", "fields": {"TEXT": ""}},
        },
        "cb_call_script": {"prefix": "ARG", "min": 0, "labels": ["with", ","], "noun": "argument"},
        # Calls of the script's functions and of a library's (#331).
        "cb_call_function": {"prefix": "ARG", "min": 0, "labels": ["", ","], "noun": "argument"},
        # Record literals: a field name before each value (#332).
        "cb_record": {"prefix": "ITEM", "min": 0, "labels": ["", ","], "noun": "field", "keyField": "FIELD"},
        # Map literals: a key before each value (#332).
        "cb_map": {"prefix": "ITEM", "min": 0, "labels": ["", ","], "noun": "entry", "keyInput": "KEY"},
    }
    for function in FUNCTION_BLOCKS.values():
        if function.variadic:
            blocks[function.block_type] = {
                "prefix": "ARG",
                "min": len(function.parameters),
                "labels": [",", ","],
                "noun": "argument",
            }
    return blocks


# The note on the adaptive blocks.
_ADAPTIVE_NOTE: Final = "In a stack it is a statement (with ;): the result is discarded."


def _function_tooltip(function: FunctionBlock, signature: BuiltinSignature) -> str:
    """The signature with the types, e.g. "tts.say(text: string, language: string = detected) → string", and the
    description."""
    result: Final = "the type of its values" if function.generic_result else _type_name(function.result)
    lines: Final = [
        f"{function.written_name}{signature.parameters} → {result}",
        BUILTIN_DESCRIPTIONS.get(function.function_name, ""),
    ]
    if function.adaptive:
        lines.append(_ADAPTIVE_NOTE)
    return "\n".join(line for line in lines if line)


def _statement(definition: dict[str, Json]) -> dict[str, Json]:
    return {**definition, "previousStatement": None, "nextStatement": None}


# The name of a variable that a block uses: a dropdown of the names the script defines (frontend/blocks_editor.js).
_VARIABLE_FIELD: Final[dict[str, Json]] = {"type": "field_cb_variable", "name": "NAME", "text": "name"}

_FIXED_BLOCKS: Final[list[dict[str, Json]]] = [
    _statement(
        {
            "type": "cb_let",
            "message0": "let %1 = %2",
            "args0": [
                {"type": "field_input", "name": "NAME", "text": "name"},
                {"type": "input_value", "name": "VALUE"},
            ],
            "inputsInline": True,
            "style": "variable_blocks",
            "tooltip": "LET: defines a new variable.",
        }
    ),
    _statement(
        {
            "type": "cb_assign",
            "message0": "set %1 = %2",
            "args0": [
                _VARIABLE_FIELD,
                {"type": "input_value", "name": "VALUE"},
            ],
            "inputsInline": True,
            "style": "variable_blocks",
            "tooltip": "Assigns a new value to a variable, parameter or store.",
        }
    ),
    _statement(
        {
            "type": "cb_print",
            "message0": "print %1",
            "args0": [{"type": "input_value", "name": "VALUE"}],
            "style": "action_blocks",
            "tooltip": "PRINT: adds the value to the script's output.",
        }
    ),
    _statement(
        {
            "type": "cb_while",
            "message0": "while %1",
            "args0": [{"type": "input_value", "name": "CONDITION", "check": "Boolean"}],
            "message1": "do %1",
            "args1": [{"type": "input_statement", "name": "DO"}],
            "style": "control_blocks",
            "tooltip": "WHILE: repeats the blocks inside as long as the condition is true.",
        }
    ),
    _statement(
        {"type": "cb_break", "message0": "break", "style": "control_blocks", "tooltip": "BREAK: leaves the loop."}
    ),
    _statement(
        {
            "type": "cb_continue",
            "message0": "continue",
            "style": "control_blocks",
            "tooltip": "CONTINUE: goes on with the next check of the loop's condition.",
        }
    ),
    _statement(
        {
            "type": "cb_comment",
            "message0": "// %1",
            "args0": [{"type": "field_input", "name": "TEXT", "text": ""}],
            "style": "comment_blocks",
            "tooltip": "A comment: does nothing.",
        }
    ),
    _statement(
        {
            "type": "cb_raw_statement",
            "message0": "code %1",
            "args0": [{"type": "field_multilinetext", "name": "CODE", "text": ""}],
            "style": "raw_blocks",
            "tooltip": "Code that has no block (yet). It is kept exactly as written.",
        }
    ),
    {
        "type": "cb_number",
        "message0": "%1",
        "args0": [{"type": "field_number", "name": "NUM", "value": 0}],
        "output": "Number",
        "style": "math_blocks",
        "tooltip": "A number.",
    },
    {
        "type": "cb_text",
        "message0": "‘%1’",
        "args0": [{"type": "field_input", "name": "TEXT", "text": ""}],
        "output": "String",
        "style": "text_blocks",
        "tooltip": "A text (string).",
    },
    {
        "type": "cb_event_field_name",
        "message0": "‘%1’",
        "args0": [{"type": "field_cb_event_field", "name": "FIELD", "text": "user"}],
        "output": "String",
        "style": "event_blocks",
        "tooltip": "The name of a field of the event, for 'event_field'(name). The list offers the fields of the "
        + "script's events.",
    },
    {
        "type": "cb_bool",
        "message0": "%1",
        "args0": [{"type": "field_dropdown", "name": "BOOL", "options": [["true", "TRUE"], ["false", "FALSE"]]}],
        "output": "Boolean",
        "style": "logic_blocks",
        "tooltip": "true or false.",
    },
    {
        "type": "cb_variable",
        "message0": "%1",
        "args0": [_VARIABLE_FIELD],
        "output": None,
        "style": "variable_blocks",
        "tooltip": "The value of a variable, parameter or store.",
    },
    {
        "type": "cb_arithmetic",
        "message0": "%1 %2 %3",
        "args0": [
            {"type": "input_value", "name": "A"},
            {
                "type": "field_dropdown",
                "name": "OP",
                "options": [[op, name] for op, name in ARITHMETIC_OPERATORS.items()],
            },
            {"type": "input_value", "name": "B"},
        ],
        "inputsInline": True,
        "output": None,
        "style": "math_blocks",
        "tooltip": "Arithmetic. + also joins texts.",
    },
    {
        "type": "cb_concat",
        "message0": "%1 + %2",
        "args0": [
            {"type": "input_value", "name": "ITEM0", "check": "String"},
            {"type": "input_value", "name": "ITEM1", "check": "String"},
        ],
        "inputsInline": True,
        "output": "String",
        "mutator": "cb_items",
        "style": "text_blocks",
        "tooltip": "Joins texts: a + b + c. More or fewer inputs: ⊕ and ⊖ (or the context menu).",
    },
    {
        "type": "cb_compare",
        "message0": "%1 %2 %3",
        "args0": [
            {"type": "input_value", "name": "A"},
            {
                "type": "field_dropdown",
                "name": "OP",
                "options": [[op, name] for op, name in COMPARISON_OPERATORS.items()],
            },
            {"type": "input_value", "name": "B"},
        ],
        "inputsInline": True,
        "output": "Boolean",
        "style": "logic_blocks",
        "tooltip": "Compares two values.",
    },
    {
        "type": "cb_logic",
        "message0": "%1 %2 %3",
        "args0": [
            {"type": "input_value", "name": "A", "check": "Boolean"},
            {"type": "field_dropdown", "name": "OP", "options": [[op, name] for op, name in LOGIC_OPERATORS.items()]},
            {"type": "input_value", "name": "B", "check": "Boolean"},
        ],
        "inputsInline": True,
        "output": "Boolean",
        "style": "logic_blocks",
        "tooltip": "and: both are true. or: at least one is true.",
    },
    {
        "type": "cb_not",
        "message0": "not %1",
        "args0": [{"type": "input_value", "name": "VALUE", "check": "Boolean"}],
        "output": "Boolean",
        "style": "logic_blocks",
        "tooltip": "true if the value is false.",
    },
    {
        "type": "cb_negate",
        "message0": "- %1",
        "args0": [{"type": "input_value", "name": "VALUE", "check": "Number"}],
        "output": "Number",
        "style": "math_blocks",
        "tooltip": "The negative of a number.",
    },
    {
        "type": "cb_raw_expression",
        "message0": "code %1",
        "args0": [{"type": "field_input", "name": "CODE", "text": ""}],
        "output": None,
        "style": "raw_blocks",
        "tooltip": "An expression that has no block (yet). It is kept exactly as written.",
    },
]


_NAME_FIELD: Final[dict[str, Json]] = {"type": "field_input", "name": "NAME", "text": "name"}


def _value(definition: dict[str, Json], output: Optional[str] = None) -> dict[str, Json]:
    return {**definition, "output": output, "inputsInline": True}


# The blocks for the rest of the language: declarations, typed variables, lists, conversions, the ternary, ranges,
# comprehensions, folds, split/join/sort and calls of other scripts.
_LANGUAGE_BLOCKS: Final[list[dict[str, Json]]] = [
    {
        "type": "cb_permission",
        "message0": "only %1 may run this from chat",
        "args0": [
            {
                "type": "field_dropdown",
                "name": "LEVEL",
                "options": [["viewers", "viewer"], ["moderators", "moderator"], ["the broadcaster", "broadcaster"]],
            }
        ],
        "previousStatement": None,
        "nextStatement": None,
        "style": "variable_blocks",
        "tooltip": "PERMISSION: who may run the script from chat (only at the very top).",
    },
    _statement(
        {
            "type": "cb_store",
            "message0": "store %1 = %2",
            "args0": [_NAME_FIELD, {"type": "input_value", "name": "VALUE"}],
            "inputsInline": True,
            "style": "variable_blocks",
            "tooltip": "STORE: a value that is kept between runs; the value is the start value (at the top).",
        }
    ),
    _statement(
        {
            "type": "cb_params",
            "message0": "parameters %1",
            "args0": [{"type": "field_input", "name": "NAMES", "text": "name"}],
            "style": "variable_blocks",
            "tooltip": "PARAMS: the arguments of a chat command, separated by commas (after the stores).",
        }
    ),
    _statement(
        {
            "type": "cb_let_typed",
            "message0": "let %1 : %2 = %3",
            "args0": [
                _NAME_FIELD,
                {"type": "field_input", "name": "TYPE", "text": "list<string>"},
                {"type": "input_value", "name": "VALUE"},
            ],
            "inputsInline": True,
            "style": "variable_blocks",
            "tooltip": "LET with a type, e.g. for an empty list: list<string>, list<number>, list<list<bool>>, …",
        }
    ),
    _value(
        {
            "type": "cb_ternary",
            "message0": "%1 ? %2 : %3",
            "args0": [
                {"type": "input_value", "name": "IF", "check": "Boolean"},
                {"type": "input_value", "name": "THEN"},
                {"type": "input_value", "name": "ELSE"},
            ],
            "style": "logic_blocks",
            "tooltip": "The first value if the condition is true, else the second one.",
        }
    ),
    _value(
        {
            "type": "cb_to_number",
            "message0": "number of %1",
            "args0": [{"type": "input_value", "name": "VALUE"}],
            "style": "math_blocks",
            "tooltip": "$: converts a text or bool to a number.",
        },
        "Number",
    ),
    _value(
        {
            "type": "cb_to_text",
            "message0": "text of %1",
            "args0": [{"type": "input_value", "name": "VALUE"}],
            "style": "text_blocks",
            "tooltip": "#: converts a value to a text.",
        },
        "String",
    ),
    _value(
        {
            "type": "cb_to_bool",
            "message0": "bool of %1",
            "args0": [{"type": "input_value", "name": "VALUE"}],
            "style": "logic_blocks",
            "tooltip": "?: converts a number or text to a bool.",
        },
        "Boolean",
    ),
    _value(
        {
            "type": "cb_evaluate",
            "message0": "run code %1",
            "args0": [{"type": "input_value", "name": "VALUE", "check": "String"}],
            "style": "raw_blocks",
            "tooltip": "!: runs the text as code; the value is its output.",
        }
    ),
    _value(
        {
            "type": "cb_list",
            "message0": "list",
            "mutator": "cb_items",
            "style": "list_blocks",
            "tooltip": "A list. More or fewer items: context menu.",
        }
    ),
    _value(
        {
            "type": "cb_subscript",
            "message0": "%1 [ %2 ]",
            "args0": [
                {"type": "input_value", "name": "VALUE"},
                {"type": "input_value", "name": "INDEX", "check": ["Number", "String"]},
            ],
            "style": "list_blocks",
            "tooltip": "The item at the index (from 0) of a list, the character of a text, or the value of a "
            + "map's key.",
        }
    ),
    _value(
        {
            "type": "cb_range",
            "message0": "%1 %2 %3",
            "args0": [
                {"type": "input_value", "name": "FROM", "check": "Number"},
                {
                    "type": "field_dropdown",
                    "name": "OP",
                    "options": [["..= (up to and with)", "INCLUSIVE"], ["..< (up to, without)", "EXCLUSIVE"]],
                },
                {"type": "input_value", "name": "TO", "check": "Number"},
            ],
            "style": "list_blocks",
            "tooltip": "The list of numbers from the first to the second one.",
        }
    ),
    {
        "type": "cb_comprehension",
        "message0": "for each %1 in %2",
        "args0": [_NAME_FIELD, {"type": "input_value", "name": "LIST"}],
        "message1": "only if %1",
        "args1": [{"type": "input_value", "name": "IF", "check": "Boolean"}],
        "message2": "yeet %1",
        "args2": [{"type": "input_value", "name": "VALUE"}],
        "output": None,
        "style": "list_blocks",
        "tooltip": "A new list: the value for each item of the list (or each character of a text). "
        + "'only if' is optional: items for which it is false are left out.",
    },
    {
        "type": "cb_fold",
        "message0": "fold %1 starting with %2",
        "args0": [{"type": "input_value", "name": "LIST"}, {"type": "input_value", "name": "START"}],
        "message1": "as %1 , %2 with %3",
        "args1": [
            {"type": "field_input", "name": "ACC", "text": "acc"},
            _NAME_FIELD,
            {"type": "input_value", "name": "VALUE"},
        ],
        "output": None,
        "style": "list_blocks",
        "tooltip": "Combines the items one by one: the value is the next result, from the result so far (first: the "
        + "start value) and the item.",
    },
    _value(
        {
            "type": "cb_split",
            "message0": "split %1 at %2",
            "args0": [
                {"type": "input_value", "name": "TEXT", "check": "String"},
                {"type": "input_value", "name": "DELIMITER", "check": "String"},
            ],
            "style": "list_blocks",
            "tooltip": "The parts of the text, split at the delimiter (empty: at spaces).",
        }
    ),
    _value(
        {
            "type": "cb_join",
            "message0": "join %1 with %2",
            "args0": [
                {"type": "input_value", "name": "LIST"},
                {"type": "input_value", "name": "DELIMITER", "check": "String"},
            ],
            "style": "list_blocks",
            "tooltip": "The texts of the list as one text, with the delimiter between them (empty: nothing).",
        },
        "String",
    ),
    {
        "type": "cb_sort",
        "message0": "sort %1",
        "args0": [{"type": "input_value", "name": "LIST"}],
        "message1": "by %1 , %2 yeet %3",
        "args1": [
            {"type": "field_input", "name": "A", "text": "a"},
            {"type": "field_input", "name": "B", "text": "b"},
            {"type": "input_value", "name": "COMPARE", "check": "Boolean"},
        ],
        "output": None,
        "style": "list_blocks",
        "tooltip": "The list, sorted. Without a comparison, numbers go from small to large; with one, a comes "
        + "before b when it is true.",
    },
    _statement(
        {
            "type": "cb_type",
            "message0": "type %1 = { %2 }",
            "args0": [
                {"type": "field_input", "name": "NAME", "text": "Entry"},
                {"type": "field_input", "name": "FIELDS", "text": "name: string, amount: number"},
            ],
            "style": "variable_blocks",
            "tooltip": "TYPE: a record type with named fields, e.g. user: string, amount: number (at the top, before "
            + "the stores). Its name starts with an uppercase letter.",
        }
    ),
    _statement(
        {
            "type": "cb_store_typed",
            "message0": "store %1 : %2 = %3",
            "args0": [
                _NAME_FIELD,
                {"type": "field_input", "name": "TYPE", "text": "map<string, number>"},
                {"type": "input_value", "name": "VALUE"},
            ],
            "inputsInline": True,
            "style": "variable_blocks",
            "tooltip": "STORE with a type, e.g. for an empty list or map: list<Entry>, map<string, number>, …",
        }
    ),
    _statement(
        {
            "type": "cb_assign_place",
            "message0": "set %1 = %2",
            "args0": [{"type": "input_value", "name": "TARGET"}, {"type": "input_value", "name": "VALUE"}],
            "inputsInline": True,
            "style": "variable_blocks",
            "tooltip": "Assigns a new value to a field of a record (e.field), an entry of a map (m[key], added if "
            + "it's missing) or an item of a list (l[index]).",
        }
    ),
    {
        "type": "cb_record",
        "message0": "%1 {",
        "args0": [{"type": "field_input", "name": "TYPE", "text": "Entry"}],
        "message1": "} %1",
        "args1": [{"type": "input_dummy", "name": FUNCTION_END_INPUT}],
        "inputsInline": True,
        "output": None,
        "mutator": "cb_items",
        "style": "variable_blocks",
        "tooltip": "A record of a type declared with 'type': a value for every field. More or fewer fields: context "
        + "menu.",
    },
    _value(
        {
            "type": "cb_field",
            "message0": "%1 . %2",
            "args0": [
                {"type": "input_value", "name": "VALUE"},
                {"type": "field_input", "name": "FIELD", "text": "name"},
            ],
            "style": "variable_blocks",
            "tooltip": "A field of a record, e.g. event() . user, then . name.",
        }
    ),
    {
        "type": "cb_map",
        "message0": "[",
        "message1": "] %1",
        "args1": [{"type": "input_dummy", "name": FUNCTION_END_INPUT}],
        "inputsInline": True,
        "output": None,
        "mutator": "cb_items",
        "style": "list_blocks",
        "tooltip": "A map: values by their keys (texts or numbers). Without entries it is the empty map [:], which "
        + "needs a type (let or store with a type). More or fewer entries: context menu.",
    },
    _value(
        {
            "type": "cb_call_script",
            "message0": "call %1",
            "args0": [{"type": "field_input", "name": "NAME", "text": "!command"}],
            "mutator": "cb_items_adaptive",
            "style": "function_blocks",
            "tooltip": "Calls another script (e.g. '!greet') or a function by its quoted name, and gives its "
            + f"output. {_ADAPTIVE_NOTE} More or fewer arguments: context menu.",
        }
    ),
    _statement(
        {
            "type": "cb_import",
            "message0": "import %1 as %2",
            "args0": [
                {"type": "field_input", "name": "NAME", "text": "library"},
                {"type": "field_input", "name": "ALIAS", "text": ""},
            ],
            "style": "function_blocks",
            "tooltip": "IMPORT: makes the functions, types and stores of a library script usable, as library.name "
            + "(at the very top, after the permission). With a name after 'as', they are used by that name instead.",
        }
    ),
    _statement(
        {
            "type": "cb_function",
            "message0": "function %1 ( %2 ) ~> %3",
            "args0": [
                {"type": "field_input", "name": "NAME", "text": "greet"},
                {"type": "field_input", "name": "PARAMS", "text": "name: string"},
                {"type": "field_input", "name": "RETURNS", "text": "string"},
            ],
            "message1": "%1",
            "args1": [{"type": "input_statement", "name": "BODY"}],
            "style": "function_blocks",
            "tooltip": "FUNCTION: a function with typed parameters (e.g. name: string, amount: number) and the type "
            + "of its result after ~> (empty: no result). Every way through it ends with 'return'. It sees its "
            + "parameters, the stores, the imports and the other functions (after the parameters of the script).",
        }
    ),
    _statement(
        {
            "type": "cb_return",
            "message0": "return %1",
            "args0": [{"type": "input_value", "name": "VALUE"}],
            "style": "function_blocks",
            "tooltip": "RETURN: ends the function, with its result (empty for a function without a result).",
        }
    ),
    _value(
        {
            "type": "cb_call_function",
            "message0": "%1 ( %2",
            "args0": [
                {"type": "field_input", "name": "NAME", "text": "greet"},
                {"type": "input_dummy", "name": "HEAD"},
            ],
            # The arguments come between the name and the `)` (frontend/blocks_editor.js).
            "message1": "%1 %2",
            "args1": [
                {"type": "field_label", "name": FUNCTION_CLOSE_FIELD, "text": ")"},
                {"type": "input_dummy", "name": FUNCTION_END_INPUT},
            ],
            "mutator": "cb_items_adaptive",
            "style": "function_blocks",
            "tooltip": "Calls a function of the script (e.g. greet), or of an imported library (e.g. alerts.greet), "
            + f"and gives its result. {_ADAPTIVE_NOTE} More or fewer arguments: context menu.",
        }
    ),
]
_FIXED_BLOCKS.extend(_LANGUAGE_BLOCKS)


# The README section and the type (of the value, or of what the inputs take) of the fixed blocks.
_FIXED_HELP: Final = {
    "cb_let": ("Variable Definitions", "The variable gets the type of the value."),
    "cb_assign": ("Assignments", "The value must have the type of the variable."),
    "cb_print": ("PRINT Statement", "Takes a string, number, bool or list."),
    "cb_while": ("IF and WHILE", "The condition is a bool."),
    "cb_break": ("IF and WHILE", None),
    "cb_continue": ("IF and WHILE", None),
    "cb_comment": ("Comments", None),
    "cb_raw_statement": ("Statements", None),
    "cb_number": ("Data Types", "→ number"),
    "cb_text": ("Data Types", "→ string"),
    "cb_event_field_name": ("Event Script Functions", "→ string"),
    "cb_bool": ("Data Types", "→ bool"),
    "cb_variable": ("Identifiers", "→ the type of the variable"),
    "cb_arithmetic": ("Expressions", "number + number → number, string + string → string; - * / % → number"),
    "cb_concat": ("Expressions", "string + string + … → string"),
    "cb_compare": ("Expressions", "two values of the same type → bool"),
    "cb_logic": ("Expressions", "bool and/or bool → bool"),
    "cb_not": ("Expressions", "not bool → bool"),
    "cb_negate": ("Expressions", "- number → number"),
    "cb_raw_expression": ("Expressions", None),
    "cb_permission": ("Statements", None),
    "cb_store": ("STORE Declarations", "The store gets the type of its start value."),
    "cb_params": ("PARAMS Declarations", "Every parameter is a string."),
    "cb_let_typed": ("Variable Definitions", "The value must have the written type."),
    "cb_ternary": ("Operators", "bool ? value : value of the same type → that type"),
    "cb_to_number": ("Conversion Operators", "→ number"),
    "cb_to_text": ("Conversion Operators", "→ string"),
    "cb_to_bool": ("Conversion Operators", "→ bool"),
    "cb_evaluate": ("Conversion Operators", "string → string"),
    "cb_list": ("Literals", "→ list<the type of the items>"),
    "cb_subscript": ("Operators", "list<T>[number] → T, string[number] → string, map<K, V>[K] → V"),
    "cb_range": ("Ranges", "number ..= number → list<number>"),
    "cb_comprehension": ("List Comprehensions", "→ list<the type of the value>"),
    "cb_fold": ("Fold Expressions", "→ the type of the start value"),
    "cb_split": ("Collection Operations", "string, string → list<string>"),
    "cb_join": ("Collection Operations", "list<string>, string → string"),
    "cb_sort": ("Collection Operations", "list<T> → list<T>; the comparison is a bool"),
    "cb_call_script": ("Call Statements", "→ string (the output of the script)"),
    "cb_type": ("Records", None),
    "cb_store_typed": ("STORE Declarations", "The start value must have the written type."),
    "cb_assign_place": ("Assignments", "The value must have the type of the field, entry or item."),
    "cb_record": ("Records", "→ the record type"),
    "cb_field": ("Records", "→ the type of the field"),
    "cb_map": ("Maps", "→ map<the type of the keys, the type of the values>"),
    "cb_import": ("Library Scripts", None),
    "cb_function": ("Functions", None),
    "cb_return": ("Functions", "The value must have the function's result type."),
    "cb_call_function": ("Functions", "→ the function's result type"),
}


def block_definitions() -> list[Json]:
    """The JSON definitions of all blocks but `cb_if`, which the frontend defines (it changes its shape)."""
    definitions: Final[list[Json]] = []
    for definition in _FIXED_BLOCKS:
        heading, types = _FIXED_HELP[str(definition["type"])]
        tooltip = str(definition["tooltip"]) + (f"\n{types}" if types else "")
        definitions.append({**definition, "tooltip": tooltip, "helpUrl": _help_url(heading)})
    definitions.extend(_function_definition(function) for function in FUNCTION_BLOCKS.values())
    return definitions


def _shadow(type_name: Optional[str]) -> Optional[dict[str, Json]]:
    match type_name:
        case "string":
            return {"shadow": {"type": "cb_text", "fields": {"TEXT": ""}}}
        case "number":
            return {"shadow": {"type": "cb_number", "fields": {"NUM": 0}}}
        case _:
            return None


# The functions of the action categories that only tell something: in the toolbox as values, like the other queries.
_QUERIES: Final = frozenset({"overlay_connected"})


def _offered_as_statement(function: FunctionBlock) -> bool:
    """Whether the toolbox shows an adaptive block as a statement: the actions (chat, TTS, overlay, sound, Discord),
    which are mostly called for what they do. The others (e.g. `text.language`, `upper`) are values there."""
    return _CATEGORY_STYLES[function.category] == "action_blocks" and function.function_name not in _QUERIES


def _toolbox_function(function: FunctionBlock) -> dict[str, Json]:
    """A function block in the toolbox, with empty literals in its required inputs."""
    inputs: Final[dict[str, Json]] = {}
    if function.function_name == EVENT_FIELD_FUNCTION:
        inputs["ARG0"] = {"shadow": {"type": "cb_event_field_name", "fields": {"FIELD": "user"}}}
    for index, parameter in enumerate(function.parameters):
        if f"ARG{index}" in inputs:
            continue
        shadow = None if parameter.optional else _shadow(parameter.type_name)
        if shadow is not None:
            inputs[f"ARG{index}"] = shadow
    entry: Final[dict[str, Json]] = {"kind": "block", "type": function.block_type}
    if function.adaptive and _offered_as_statement(function):
        entry["extraState"] = {STATEMENT_STATE: True}
    if inputs:
        entry["inputs"] = inputs
    return entry


def _block(block_type: str, **extra: Json) -> dict[str, Json]:
    return {"kind": "block", "type": block_type, **extra}


def _is_allowed(function: FunctionBlock, trigger: Optional[TriggerKind]) -> bool:
    allowed: Final = FUNCTION_TRIGGER_KINDS.get(function.function_name)
    return trigger is None or allowed is None or trigger in allowed


def toolbox(trigger: Optional[TriggerKind] = None) -> dict[str, Json]:
    """The toolbox: the fixed blocks by topic, then the built-in functions by category. With a `trigger`, only the
    functions that scripts with that kind of trigger may call (e.g. the "Event" functions only for event scripts);
    categories that are left empty are left out."""
    categories: Final[list[Json]] = [
        {
            "kind": "category",
            "name": "Logic",
            "categorystyle": "control_category",
            "contents": [
                _block("cb_if"),
                _block("cb_if", extraState={"elseIfCount": 0, "hasElse": True}),
                _block("cb_compare"),
                _block("cb_logic"),
                _block("cb_not"),
                _block("cb_bool"),
                _block("cb_ternary"),
                _block("cb_to_bool"),
            ],
        },
        {
            "kind": "category",
            "name": "Loops",
            "categorystyle": "control_category",
            "contents": [_block("cb_while"), _block("cb_break"), _block("cb_continue")],
        },
        {
            "kind": "category",
            "name": "Variables",
            "categorystyle": "variable_category",
            "contents": [
                _block("cb_let"),
                _block("cb_assign"),
                _block("cb_variable"),
                _block(
                    "cb_let_typed", inputs={"VALUE": {"block": {"type": "cb_list", "extraState": {"itemCount": 0}}}}
                ),
                _block("cb_assign_place"),
                _block("cb_store"),
                _block(
                    "cb_store_typed", inputs={"VALUE": {"block": {"type": "cb_map", "extraState": {"itemCount": 0}}}}
                ),
                _block("cb_params"),
                _block("cb_permission"),
            ],
        },
        {
            "kind": "category",
            "name": "Records",
            "categorystyle": "variable_category",
            "contents": [
                _block("cb_type"),
                _block("cb_record", extraState={"itemCount": 2}, fields={"FIELD0": "name", "FIELD1": "amount"}),
                _block("cb_field"),
            ],
        },
        {
            "kind": "category",
            "name": "Functions",
            "categorystyle": "function_category",
            "contents": [
                _block("cb_function"),
                _block("cb_return"),
                _block("cb_call_function", extraState={"itemCount": 1}),
                _block("cb_import"),
            ],
        },
        {
            "kind": "category",
            "name": "Math",
            "categorystyle": "math_category",
            "contents": [_block("cb_number"), _block("cb_arithmetic"), _block("cb_negate"), _block("cb_to_number")],
        },
        {
            "kind": "category",
            "name": "Text",
            "categorystyle": "text_category",
            "contents": [
                _block("cb_text"),
                _block(
                    "cb_concat",
                    extraState={"itemCount": 2},
                    inputs={
                        "ITEM0": {"shadow": {"type": "cb_text", "fields": {"TEXT": ""}}},
                        "ITEM1": {"shadow": {"type": "cb_text", "fields": {"TEXT": ""}}},
                    },
                ),
                _block("cb_print"),
                _block("cb_to_text"),
            ],
        },
        {
            "kind": "category",
            "name": "Lists",
            "categorystyle": "list_category",
            "contents": [
                _block("cb_list", extraState={"itemCount": 2}),
                _block("cb_subscript", inputs={"INDEX": {"shadow": {"type": "cb_number", "fields": {"NUM": 0}}}}),
                _block(
                    "cb_range",
                    inputs={
                        "FROM": {"shadow": {"type": "cb_number", "fields": {"NUM": 1}}},
                        "TO": {"shadow": {"type": "cb_number", "fields": {"NUM": 10}}},
                    },
                ),
                _block("cb_comprehension", fields={"NAME": "item"}),
                _block("cb_fold", fields={"ACC": "total", "NAME": "item"}),
                # The delimiters are optional: no shadow, so the slot can stay empty.
                _block("cb_split"),
                _block("cb_join"),
                _block("cb_sort"),
            ],
        },
        {
            "kind": "category",
            "name": "Maps",
            "categorystyle": "list_category",
            "contents": [
                _block(
                    "cb_map",
                    extraState={"itemCount": 1},
                    inputs={
                        "KEY0": {"shadow": {"type": "cb_text", "fields": {"TEXT": "key"}}},
                        "ITEM0": {"shadow": {"type": "cb_number", "fields": {"NUM": 0}}},
                    },
                ),
                _block("cb_map", extraState={"itemCount": 0}),
            ],
        },
    ]
    for category, style in _CATEGORY_STYLES.items():
        contents: list[Json] = []
        for function in FUNCTION_BLOCKS.values():
            if function.category != category or not _is_allowed(function, trigger):
                continue
            if function.function_name in _NOT_IN_TOOLBOX:
                continue
            contents.append(_toolbox_function(function))
            if function.function_name == "event":
                # A field of the event, e.g. `event().user` (#332).
                contents.append(
                    _block(
                        "cb_field", fields={"FIELD": "kind"}, inputs={"VALUE": {"block": {"type": function.block_type}}}
                    )
                )
        if category == UTILITIES:
            contents.append(_block("cb_call_script", extraState={STATEMENT_STATE: True, "itemCount": 0}))
        if not contents:
            continue
        fixed = next(
            (item for item in categories if isinstance(item, dict) and item.get("name") == category),
            None,
        )
        if fixed is not None and isinstance(fixed_contents := fixed.get("contents"), list):
            # The functions of a topic that has fixed blocks too (e.g. "Maps") join them.
            fixed_contents.extend(contents)
            continue
        categories.append(
            {
                "kind": "category",
                "name": category,
                "categorystyle": style.replace("_blocks", "_category"),
                "contents": contents,
            }
        )
    categories.append(
        {
            "kind": "category",
            "name": "Code",
            "categorystyle": "raw_category",
            "contents": [
                _block("cb_raw_statement"),
                _block("cb_raw_expression"),
                _block("cb_comment"),
                _block("cb_evaluate"),
            ],
        }
    )
    # The flyout of an open category has its name as heading (beside it, the close button: frontend/blocks_editor.js).
    for category in categories:
        if isinstance(category, dict) and isinstance(items := category.get("contents"), list):
            heading: dict[str, Json] = {"kind": "label", "text": category["name"], "web-class": "blocks-flyout-heading"}
            category["contents"] = [heading, *items]
    return {"kind": "categoryToolbox", "contents": categories}


# The function whose argument is the name of an event field (`cb_event_field_name`).
EVENT_FIELD_FUNCTION: Final = "event_field"


def event_fields() -> list[Json]:
    """The fields of events for the dropdown of `cb_event_field_name`: the name, the kinds of events that fill it
    (`TwitchEventKind` values) and what it means."""
    return [
        {
            "name": name,
            "kinds": [kind.value for kind in TwitchEventKind if kind in field.kinds],
            "description": field.description,
        }
        for name, field in EVENT_FIELDS.items()
    ]


def palette(trigger: Optional[TriggerKind] = None) -> dict[str, Json]:
    """Everything the block editor needs. All blocks are defined (code that calls a function its trigger doesn't
    allow still opens, and the check says why it doesn't compile), but the toolbox only offers what `trigger` allows."""
    return {
        "blocks": block_definitions(),
        "toolbox": toolbox(trigger),
        "items": item_blocks(),
        "eventFields": event_fields() if trigger in (None, TriggerKind.EVENT) else [],
        # `cb_if` is defined by the frontend; these are its texts.
        "ifBlock": {
            "tooltip": "IF: runs the blocks inside when the condition is true (a bool). "
            + "More branches: context menu.",
            "helpUrl": _help_url("IF and WHILE"),
        },
    }
