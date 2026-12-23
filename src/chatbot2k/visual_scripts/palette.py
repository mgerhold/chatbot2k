"""The block palette of the visual script editor (#436): the Blockly block definitions (JSON) and the toolbox.

The statements and operators are fixed blocks. The built-in functions get their blocks from their typed signatures
(`BUILTIN_SIGNATURES`), so a new built-in with a signature appears in the palette without further work. A few of them
have hand-written labels (`_LABELS`); the others get generic ones from their names and parameters.

Every function with a result has two blocks: a value block (`fn_<name>`) and a statement block (`fn_<name>_stmt`, a
call statement whose result is discarded). Functions without a result only have the statement block.
"""

import re
from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting_engine.types.builtin_signatures import BUILTIN_DESCRIPTIONS
from chatbot2k.scripting_engine.types.builtin_signatures import BUILTIN_SIGNATURES
from chatbot2k.scripting_engine.types.builtin_signatures import NAMESPACED_BUILTINS
from chatbot2k.scripting_engine.types.builtin_signatures import BuiltinSignature
from chatbot2k.scripting_engine.types.data_types import BoolType
from chatbot2k.scripting_engine.types.data_types import DataType
from chatbot2k.scripting_engine.types.data_types import NumberType
from chatbot2k.scripting_engine.types.data_types import StringType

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

    @property
    def value_type(self) -> str:
        return f"fn_{self.function_name}"

    @property
    def statement_type(self) -> str:
        return f"fn_{self.function_name}_stmt"

    def accepts_written_name(self, name: str) -> bool:
        return name == self.function_name or NAMESPACED_BUILTINS.get(name) == self.function_name


# The binary operators of the operator blocks, by block type: (operator, Blockly field value).
ARITHMETIC_OPERATORS: Final = {"+": "ADD", "-": "SUBTRACT", "*": "MULTIPLY", "/": "DIVIDE", "%": "MODULO"}
COMPARISON_OPERATORS: Final = {"==": "EQ", "!=": "NEQ", "<": "LT", "<=": "LTE", ">": "GT", ">=": "GTE"}
LOGIC_OPERATORS: Final = {"and": "AND", "or": "OR"}

_FLAT_CATEGORIES: Final = {
    "event_type": "Event",
    "event_user": "Event",
    "event_user_login": "Event",
    "event_field": "Event",
}
_NAMESPACE_CATEGORIES: Final = {
    "chat": "Chat",
    "tts": "TTS",
    "discord": "Discord",
    "overlay": "Overlay",
    "sound": "Sound",
    "text": "Text checks",
    "redeem": "Redeem",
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
    "Functions": "function_blocks",
}
# Hand-written labels of a few functions (`%1`, `%2`, … are the parameters, in order). The others are generic.
_LABELS: Final = {
    "chat_send": "send to chat %1",
    "tts_say": "read out %1 language %2",
    "event_field": "event field %1",
    "event_user": "user of the event",
}


# The README, for the "Help" entry of the blocks' context menus.
README_URL: Final = "https://github.com/mgerhold/chatbot2k/blob/main/README.md"
# The README section of each built-in function (by its v1 name); the others link to "Built-in Functions".
_FUNCTION_SECTIONS: Final = {
    **dict.fromkeys(["type", "length"], "Type & Inspection"),
    **dict.fromkeys(
        ["upper", "lower", "trim", "replace", "substring", "contains", "starts_with", "ends_with"], "String Functions"
    ),
    **dict.fromkeys(["abs", "round", "floor", "ceil", "sqrt", "pow", "min", "max"], "Math Functions"),
    **dict.fromkeys(["random", "timestamp", "date", "trigger"], "Utility Functions"),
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
    **dict.fromkeys(["event_type", "event_user", "event_user_login", "event_field"], "Event Script Functions"),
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
    first alternative counts ("(a: string) or (b: list<T>)"), and a variadic "..." adds no parameter."""
    inner: Final = signature.parameters.split(")", 1)[0].removeprefix("(")
    parameters: Final[list[FunctionParameter]] = []
    for piece in inner.split(","):
        text = piece.strip()
        if not text or text == "...":
            continue
        name_and_type, _, default = text.partition("=")
        name, _, type_name = name_and_type.partition(":")
        type_name = type_name.strip()
        parameters.append(
            FunctionParameter(
                name=name.strip(),
                type_name=type_name if type_name in {"string", "number", "bool"} else None,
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
        category = _FLAT_CATEGORIES.get(name) or _NAMESPACE_CATEGORIES.get(namespace or "") or "Functions"
        blocks[name] = FunctionBlock(
            function_name=name,
            written_name=written_name,
            parameters=_parameters(signature),
            result=signature.result,
            category=category,
        )
    return blocks


FUNCTION_BLOCKS: Final = _function_blocks()
FUNCTION_BLOCKS_BY_TYPE: Final = {
    block_type: function
    for function in FUNCTION_BLOCKS.values()
    for block_type in (function.value_type, function.statement_type)
}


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


def _function_definition(function: FunctionBlock, *, statement: bool) -> dict[str, Json]:
    label: Final = _LABELS.get(function.function_name)
    if label is None:
        parts = [function.written_name]
        for index, parameter in enumerate(function.parameters, start=1):
            parts.append(f"{parameter.name} %{index}")
        message = " ".join(parts)
    else:
        message = label
    arguments: Final[list[Json]] = []
    for index, parameter in enumerate(function.parameters):
        argument: dict[str, Json] = {"type": "input_value", "name": f"ARG{index}"}
        check = _check(parameter.type_name)
        if check is not None:
            argument["check"] = check
        arguments.append(argument)
    signature: Final = BUILTIN_SIGNATURES[function.function_name]
    definition: Final[dict[str, Json]] = {
        "type": function.statement_type if statement else function.value_type,
        "message0": message,
        "args0": arguments,
        "inputsInline": True,
        "style": _CATEGORY_STYLES[function.category],
        "tooltip": _function_tooltip(function, signature, statement=statement),
        "helpUrl": _help_url(function_section(function.function_name)),
    }
    if statement:
        definition["previousStatement"] = None
        definition["nextStatement"] = None
    else:
        definition["output"] = _output_check(function.result)
    return definition


def _function_tooltip(function: FunctionBlock, signature: BuiltinSignature, *, statement: bool) -> str:
    """The signature with the types, e.g. "tts.say(text: string, language: string = detected) → string", and the
    description."""
    lines: Final = [
        f"{function.written_name}{signature.parameters} → {_type_name(function.result)}",
        BUILTIN_DESCRIPTIONS.get(function.function_name, ""),
    ]
    if statement and function.result is not None:
        lines.append("As a statement: the result is discarded.")
    return "\n".join(line for line in lines if line)


def _statement(definition: dict[str, Json]) -> dict[str, Json]:
    return {**definition, "previousStatement": None, "nextStatement": None}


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
                {"type": "field_input", "name": "NAME", "text": "name"},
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
        "args0": [{"type": "field_input", "name": "NAME", "text": "name"}],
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
    "cb_bool": ("Data Types", "→ bool"),
    "cb_variable": ("Identifiers", "→ the type of the variable"),
    "cb_arithmetic": ("Expressions", "number + number → number, string + string → string; - * / % → number"),
    "cb_compare": ("Expressions", "two values of the same type → bool"),
    "cb_logic": ("Expressions", "bool and/or bool → bool"),
    "cb_not": ("Expressions", "not bool → bool"),
    "cb_negate": ("Expressions", "- number → number"),
    "cb_raw_expression": ("Expressions", None),
}


def block_definitions() -> list[Json]:
    """The JSON definitions of all blocks but `cb_if`, which the frontend defines (it changes its shape)."""
    definitions: Final[list[Json]] = []
    for definition in _FIXED_BLOCKS:
        heading, types = _FIXED_HELP[str(definition["type"])]
        tooltip = str(definition["tooltip"]) + (f"\n{types}" if types else "")
        definitions.append({**definition, "tooltip": tooltip, "helpUrl": _help_url(heading)})
    for function in FUNCTION_BLOCKS.values():
        definitions.append(_function_definition(function, statement=True))
        if function.result is not None:
            definitions.append(_function_definition(function, statement=False))
    return definitions


def _shadow(type_name: Optional[str]) -> Optional[dict[str, Json]]:
    match type_name:
        case "string":
            return {"shadow": {"type": "cb_text", "fields": {"TEXT": ""}}}
        case "number":
            return {"shadow": {"type": "cb_number", "fields": {"NUM": 0}}}
        case _:
            return None


def _toolbox_function(function: FunctionBlock, block_type: str) -> dict[str, Json]:
    """A function block in the toolbox, with empty literals in its required inputs."""
    inputs: Final[dict[str, Json]] = {}
    for index, parameter in enumerate(function.parameters):
        shadow = None if parameter.optional else _shadow(parameter.type_name)
        if shadow is not None:
            inputs[f"ARG{index}"] = shadow
    entry: Final[dict[str, Json]] = {"kind": "block", "type": block_type}
    if inputs:
        entry["inputs"] = inputs
    return entry


def _block(block_type: str, **extra: Json) -> dict[str, Json]:
    return {"kind": "block", "type": block_type, **extra}


def toolbox() -> dict[str, Json]:
    """The toolbox: the fixed blocks by topic, then the built-in functions by category."""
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
            "contents": [_block("cb_let"), _block("cb_assign"), _block("cb_variable")],
        },
        {
            "kind": "category",
            "name": "Math",
            "categorystyle": "math_category",
            "contents": [_block("cb_number"), _block("cb_arithmetic"), _block("cb_negate")],
        },
        {
            "kind": "category",
            "name": "Text",
            "categorystyle": "text_category",
            "contents": [
                _block("cb_text"),
                _block(
                    "cb_arithmetic",
                    fields={"OP": "ADD"},
                    inputs={
                        "A": {"shadow": {"type": "cb_text", "fields": {"TEXT": ""}}},
                        "B": {"shadow": {"type": "cb_text", "fields": {"TEXT": ""}}},
                    },
                ),
                _block("cb_print"),
            ],
        },
    ]
    for category, style in _CATEGORY_STYLES.items():
        contents: list[Json] = []
        for function in FUNCTION_BLOCKS.values():
            if function.category != category:
                continue
            if function.result is None or category != "Functions":
                contents.append(_toolbox_function(function, function.statement_type))
            if function.result is not None:
                contents.append(_toolbox_function(function, function.value_type))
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
            "contents": [_block("cb_raw_statement"), _block("cb_raw_expression"), _block("cb_comment")],
        }
    )
    return {"kind": "categoryToolbox", "contents": categories}


def palette() -> dict[str, Json]:
    return {
        "blocks": block_definitions(),
        "toolbox": toolbox(),
        # `cb_if` is defined by the frontend; these are its texts.
        "ifBlock": {
            "tooltip": "IF: runs the blocks inside when the condition is true (a bool). "
            + "More branches: context menu.",
            "helpUrl": _help_url("IF and WHILE"),
        },
    }
