"""Blocks → code (#436): writes a Blockly workspace (its JSON serialization) as a script.

The formatting is normalised: one statement per line, four spaces per block level, `} ELSE IF … {` on the line of the
closing brace, spaces around binary operators, and brackets only where the precedence needs them. Raw code blocks are
written exactly as they are (only their first line is indented). Comment blocks become `// …` lines.

The workspace comes from the browser, so nothing in it is trusted: unknown blocks and empty slots are reported as
problems (and leave a gap in the code, so it doesn't compile until they are fixed).
"""

import re
from collections.abc import Callable
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from typing import Final
from typing import Optional
from typing import cast
from typing import final

from chatbot2k.scripting_engine.lexer import Lexer
from chatbot2k.scripting_engine.lexer import LexerError
from chatbot2k.scripting_engine.token_types import TokenType
from chatbot2k.visual_scripts.code_to_blocks import ATOM
from chatbot2k.visual_scripts.code_to_blocks import BINARY_PRECEDENCE
from chatbot2k.visual_scripts.code_to_blocks import CLOSING
from chatbot2k.visual_scripts.code_to_blocks import GREEDY_KEYWORDS
from chatbot2k.visual_scripts.code_to_blocks import LOWEST
from chatbot2k.visual_scripts.code_to_blocks import OPENING
from chatbot2k.visual_scripts.code_to_blocks import OPERAND_ENDS
from chatbot2k.visual_scripts.code_to_blocks import POSTFIX
from chatbot2k.visual_scripts.code_to_blocks import RANGE_PRECEDENCE
from chatbot2k.visual_scripts.code_to_blocks import TERNARY
from chatbot2k.visual_scripts.code_to_blocks import TERNARY_TOKENS
from chatbot2k.visual_scripts.code_to_blocks import UNARY
from chatbot2k.visual_scripts.code_to_blocks import UNARY_TOKENS
from chatbot2k.visual_scripts.palette import ARITHMETIC_OPERATORS
from chatbot2k.visual_scripts.palette import COMPARISON_OPERATORS
from chatbot2k.visual_scripts.palette import FUNCTION_BLOCKS_BY_TYPE
from chatbot2k.visual_scripts.palette import LOGIC_OPERATORS
from chatbot2k.visual_scripts.palette import STATEMENT_STATE
from chatbot2k.visual_scripts.palette import FunctionBlock

type _Object = Mapping[str, object]

_INDENT: Final = "    "
_OPERATORS: Final = {
    name: operator
    for operators in (ARITHMETIC_OPERATORS, COMPARISON_OPERATORS, LOGIC_OPERATORS)
    for operator, name in operators.items()
}
# The precedences of the written binary operators (as in `BINARY_PRECEDENCE`).
_PRECEDENCE_BY_OPERATOR: Final = {
    "or": 2,
    "and": 3,
    "==": 5,
    "!=": 5,
    "<": 6,
    "<=": 6,
    ">": 6,
    ">=": 6,
    "+": 7,
    "-": 7,
    "*": 8,
    "/": 8,
    "%": 8,
}
_CONCAT_PRECEDENCE: Final = _PRECEDENCE_BY_OPERATOR["+"]
_CONCAT_MIN_ITEMS: Final = 2
_UNARY_OPERATORS: Final = {
    "cb_not": "not ",
    "cb_negate": "-",
    "cb_to_number": "$",
    "cb_to_text": "#",
    "cb_to_bool": "?",
    "cb_evaluate": "!",
}
_PERMISSIONS: Final = frozenset({"viewer", "moderator", "broadcaster"})
_NAME: Final = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
# A type name, also of a library (`Entry`, `alerts.Entry`).
_TYPE_NAME: Final = re.compile(r"([A-Za-z][A-Za-z0-9_]*\.)?[A-Z][A-Za-z0-9_]*")
# The tokens of a type: `string`, `list<…>`, `map<…, …>`, `Entry`, `alerts.Entry`.
_TYPE_TOKENS: Final = frozenset(
    {
        TokenType.STRING,
        TokenType.NUMBER,
        TokenType.BOOL,
        TokenType.LIST,
        TokenType.IDENTIFIER,
        TokenType.LESS_THAN,
        TokenType.GREATER_THAN,
        TokenType.COMMA,
        TokenType.DOT,
        TokenType.END_OF_INPUT,
    }
)
_STATEMENT_TYPES: Final = frozenset(
    {
        "cb_permission",
        "cb_import",
        "cb_function",
        "cb_return",
        "cb_store",
        "cb_params",
        "cb_let_typed",
        "cb_type",
        "cb_store_typed",
        "cb_assign_place",
        "cb_let",
        "cb_assign",
        "cb_print",
        "cb_if",
        "cb_while",
        "cb_break",
        "cb_continue",
        "cb_comment",
        "cb_raw_statement",
    }
)

_VALUE_TYPES: Final = frozenset(
    {
        "cb_number",
        "cb_text",
        "cb_event_field_name",
        "cb_bool",
        "cb_variable",
        "cb_arithmetic",
        "cb_concat",
        "cb_compare",
        "cb_logic",
        "cb_not",
        "cb_negate",
        "cb_raw_expression",
        "cb_ternary",
        "cb_to_number",
        "cb_to_text",
        "cb_to_bool",
        "cb_evaluate",
        "cb_list",
        "cb_subscript",
        "cb_range",
        "cb_comprehension",
        "cb_fold",
        "cb_split",
        "cb_join",
        "cb_sort",
        "cb_record",
        "cb_field",
        "cb_map",
    }
)
# The calls of other scripts and of the script's (or a library's) functions are adaptive like the built-in functions
# with a result (#474): a value, or a statement when their extra state says so.
_SCRIPT_CALL: Final = "cb_call_script"
_FUNCTION_CALL: Final = "cb_call_function"
_ADAPTIVE_CALLS: Final = frozenset({_SCRIPT_CALL, _FUNCTION_CALL})
# The name of a function, also of a library's (`greet`, `alerts.greet`, #331).
_FUNCTION_NAME: Final = re.compile(r"([A-Za-z][A-Za-z0-9_]*\.)?[A-Za-z][A-Za-z0-9_]*")


@final
@dataclass
class GeneratedCode:
    code: str
    # What keeps the code from compiling, e.g. empty slots, in words for the broadcaster.
    problems: list[str] = field(default_factory=list[str])


def blocks_to_code(workspace: object) -> GeneratedCode:
    writer: Final = _Writer()
    blocks: Final = _mapping(_mapping(workspace).get("blocks")).get("blocks")
    top_blocks: Final = [_mapping(block) for block in cast(list[object], blocks)] if isinstance(blocks, list) else []
    # Stacks from top to bottom, as they are seen.
    top_blocks.sort(key=lambda block: (_number(block.get("y")), _number(block.get("x"))))
    for block in top_blocks:
        if _is_value(block):
            writer.problems.append("A value block that isn't connected to anything was left out.")
        else:
            writer.statements(block, 0)
    return GeneratedCode(code="\n".join(writer.lines), problems=writer.problems)


def _mapping(value: object) -> _Object:
    return cast(_Object, value) if isinstance(value, dict) else {}


def _number(value: object) -> float:
    return float(value) if isinstance(value, int | float) else 0.0


def is_statement_block(block: object) -> bool:
    """Whether `block` (as Blockly saves it) is a statement block, which stacks are made of."""
    return _is_statement(_mapping(block))


def _function(block: _Object) -> Optional[FunctionBlock]:
    block_type: Final = block.get("type")
    return FUNCTION_BLOCKS_BY_TYPE.get(block_type) if isinstance(block_type, str) else None


def _is_adaptive(block: _Object) -> bool:
    function: Final = _function(block)
    return block.get("type") in _ADAPTIVE_CALLS or (function is not None and function.adaptive)


def _says_statement(block: _Object) -> bool:
    return _mapping(block.get("extraState")).get(STATEMENT_STATE) is True


def _is_statement(block: _Object) -> bool:
    if _is_adaptive(block):
        return _says_statement(block)
    function: Final = _function(block)
    return block.get("type") in _STATEMENT_TYPES or function is not None


def _is_value(block: _Object) -> bool:
    if _is_adaptive(block):
        return not _says_statement(block)
    return block.get("type") in _VALUE_TYPES


def _field(block: _Object, name: str) -> object:
    return _mapping(block.get("fields")).get(name)


def _text_field(block: _Object, name: str) -> str:
    value: Final = _field(block, name)
    return value if isinstance(value, str) else ""


def _input(block: _Object, name: str) -> Optional[_Object]:
    """The block in an input: a real block, or else the input's shadow block (e.g. the empty text of the toolbox)."""
    connection: Final = _mapping(_mapping(block.get("inputs")).get(name))
    child: Final = connection.get("block") or connection.get("shadow")
    return _mapping(child) if child else None


def _string_literal(text: str) -> str:
    escaped: Final = text.replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n")
    return f"'{escaped}'"


def _number_literal(value: object) -> tuple[str, int]:
    try:
        number: Final = float(value) if isinstance(value, int | float | str) else 0.0
    except ValueError:
        return "0", ATOM
    text: Final = str(int(number)) if number.is_integer() else repr(number)
    # A negative number is written as a negation.
    return text, UNARY if number < 0 else ATOM


def _item_count(block: _Object) -> int:
    count: Final = _mapping(block.get("extraState")).get("itemCount")
    return count if isinstance(count, int) and 0 <= count <= 1000 else 0


def _type_text(text: str) -> Optional[str]:
    """The type written in a field, normalised (`map<string, number>`); `None` if it isn't a type."""
    compact: Final = re.sub(r"\s+", "", text)
    try:
        tokens: Final = Lexer(compact).tokenize()
    except LexerError:
        return None
    if not compact or any(token.type not in _TYPE_TOKENS for token in tokens):
        return None
    depth = 0
    for token in tokens:
        depth += {TokenType.LESS_THAN: 1, TokenType.GREATER_THAN: -1}.get(token.type, 0)
        if depth < 0:
            return None
    return compact.replace(",", ", ") if depth == 0 else None


def raw_expression_precedence(code: str) -> int:
    """How tightly raw code binds as an operand: `LOWEST` if it has an operator outside of brackets (or doesn't lex),
    so it gets brackets; `UNARY` for a unary operation; otherwise it is a call, a subscript, a literal or a name."""
    try:
        tokens: Final = Lexer(code).tokenize()
    except LexerError:
        return LOWEST
    depth = 0
    for index, token in enumerate(tokens):
        if token.type in CLOSING:
            depth -= 1
        if depth == 0:
            if token.type in GREEDY_KEYWORDS:
                return LOWEST
            binary_position = index > 0 and tokens[index - 1].type in OPERAND_ENDS
            if binary_position and (token.type in BINARY_PRECEDENCE or token.type in TERNARY_TOKENS):
                return LOWEST
        if token.type in OPENING:
            depth += 1
    if not tokens or tokens[0].type == TokenType.END_OF_INPUT:
        return ATOM
    return UNARY if tokens[0].type in UNARY_TOKENS else POSTFIX


@final
class _Writer:
    def __init__(self) -> None:
        self.lines: Final[list[str]] = []
        self.problems: Final[list[str]] = []

    def _problem(self, message: str) -> None:
        if message not in self.problems:
            self.problems.append(message)

    def _name(self, block: _Object, field_name: str = "NAME") -> str:
        return self._checked_name(_text_field(block, field_name).strip())

    def _checked_name(self, name: str) -> str:
        if not _NAME.fullmatch(name):
            self._problem(f"'{name}' isn't a valid name: use letters, digits and _, starting with a letter.")
        return name

    # ------------------------------------------------------------------ statements

    def statements(self, block: Optional[_Object], indent: int) -> None:
        """A block and the ones connected below it."""
        while block is not None:
            self._statement(block, indent)
            following = _mapping(block.get("next")).get("block")
            block = _mapping(following) if following else None

    def _line(self, indent: int, text: str) -> None:
        self.lines.append(_INDENT * indent + text)

    def _statement(self, block: _Object, indent: int) -> None:
        block_type: Final = block.get("type")
        match block_type:
            case "cb_permission":
                level = _text_field(block, "LEVEL")
                self._line(indent, f"PERMISSION {level if level in _PERMISSIONS else 'viewer'};")
            case "cb_import":
                alias = _text_field(block, "ALIAS").strip()
                as_alias = f" AS {self._checked_name(alias)}" if alias else ""
                self._line(indent, f"IMPORT {self._name(block)}{as_alias};")
            case "cb_function":
                self._function(block, indent)
            case "cb_return":
                value = self._optional(block, "VALUE")
                self._line(indent, "RETURN;" if value is None else f"RETURN {value};")
            case "cb_call_function":
                self._line(indent, f"{self._function_call(block)};")
            case "cb_store":
                self._line(indent, f"STORE {self._name(block)} = {self._value(block, 'VALUE')};")
            case "cb_params":
                names = [self._checked_name(name.strip()) for name in _text_field(block, "NAMES").split(",")]
                self._line(indent, f"PARAMS {', '.join(names)};")
            case "cb_let_typed":
                type_text = self._type(block)
                self._line(indent, f"LET {self._name(block)}: {type_text} = {self._value(block, 'VALUE')};")
            case "cb_store_typed":
                type_text = self._type(block)
                self._line(indent, f"STORE {self._name(block)}: {type_text} = {self._value(block, 'VALUE')};")
            case "cb_type":
                self._line(indent, f"TYPE {self._type_name(block, 'NAME')} = {{{self._type_fields(block)}}};")
            case "cb_assign_place":
                self._line(indent, f"{self._value(block, 'TARGET')} = {self._value(block, 'VALUE')};")
            case "cb_call_script":
                # In a stack, an adaptive block is a statement (the editor says so in its extra state too).
                self._line(indent, f"{self._script_call(block)};")
            case "cb_let":
                self._line(indent, f"LET {self._name(block)} = {self._value(block, 'VALUE')};")
            case "cb_assign":
                self._line(indent, f"{self._name(block)} = {self._value(block, 'VALUE')};")
            case "cb_print":
                self._line(indent, f"PRINT {self._value(block, 'VALUE')};")
            case "cb_break":
                self._line(indent, "BREAK;")
            case "cb_continue":
                self._line(indent, "CONTINUE;")
            case "cb_comment":
                text = _text_field(block, "TEXT").replace("\n", " ")
                self._line(indent, f"// {text}" if text else "//")
            case "cb_raw_statement":
                self._raw_statement(_text_field(block, "CODE"), indent)
            case "cb_if":
                self._if(block, indent)
            case "cb_while":
                self._line(indent, f"WHILE {self._value(block, 'CONDITION')} {{")
                self.statements(_input(block, "DO"), indent + 1)
                self._line(indent, "}")
            case str() if _function(block) is not None:
                self._line(indent, f"{self._call(block)};")
            case _:
                self._problem(f"Unknown block '{block_type}' was left out.")

    def _type(self, block: _Object) -> str:
        written: Final = _text_field(block, "TYPE")
        type_text: Final = _type_text(written)
        if type_text is None:
            self._problem(f"'{written}' isn't a type: use string, number, bool, list<…>, map<…, …> or a type's name.")
            return written
        return type_text

    def _type_name(self, block: _Object, field_name: str) -> str:
        name: Final = _text_field(block, field_name).strip()
        if not _TYPE_NAME.fullmatch(name):
            self._problem(f"'{name}' isn't a type's name: it starts with an uppercase letter.")
        return name

    def _type_fields(self, block: _Object) -> str:
        """The fields of a `type` block (`user: string, amount: number`), normalised."""
        written: Final = _text_field(block, "FIELDS")
        fields: Final[list[str]] = []
        for piece in re.split(r",(?![^<]*>)", written):
            name, colon, type_text = piece.partition(":")
            normalised = _type_text(type_text)
            if not colon or not _NAME.fullmatch(name.strip()) or normalised is None:
                self._problem(f"'{written}' aren't fields: write them like 'user: string, amount: number'.")
                return written
            fields.append(f"{name.strip()}: {normalised}")
        return ", ".join(fields)

    def _function(self, block: _Object, indent: int) -> None:
        """`FUNCTION name(a: string, b: number) ~> string { ... }` (#331)."""
        written: Final = _text_field(block, "PARAMS")
        parameters: Final[list[str]] = []
        for piece in re.split(r",(?![^<]*>)", written) if written.strip() else []:
            name, colon, type_text = piece.partition(":")
            normalised = _type_text(type_text)
            if not colon or not _NAME.fullmatch(name.strip()) or normalised is None:
                self._problem(f"'{written}' aren't parameters: write them like 'user: string, amount: number'.")
                parameters[:] = [written]
                break
            parameters.append(f"{name.strip()}: {normalised}")
        returns_written: Final = _text_field(block, "RETURNS").strip()
        returns: str = ""
        if returns_written:
            type_text = _type_text(returns_written)
            if type_text is None:
                self._problem(
                    f"'{returns_written}' isn't a type: use string, number, bool, list<…>, map<…, …> or a type's name."
                )
                type_text = returns_written
            returns = f" ~> {type_text}"
        self._line(indent, f"FUNCTION {self._name(block)}({', '.join(parameters)}){returns} {{")
        self.statements(_input(block, "BODY"), indent + 1)
        self._line(indent, "}")

    def _raw_statement(self, code: str, indent: int) -> None:
        """Raw code exactly as written; only the first line gets the indentation of the place it is in."""
        if not code.strip():
            return
        first, *rest = code.split("\n")
        self._line(indent, first)
        self.lines.extend(rest)

    def _if(self, block: _Object, indent: int) -> None:
        extra_state: Final = _mapping(block.get("extraState"))
        else_if_count: Final = extra_state.get("elseIfCount")
        branches: Final = 1 + (else_if_count if isinstance(else_if_count, int) and else_if_count > 0 else 0)
        for branch in range(branches):
            keyword = "IF" if branch == 0 else "} ELSE IF"
            self._line(indent, f"{keyword} {self._value(block, f'IF{branch}')} {{")
            self.statements(_input(block, f"DO{branch}"), indent + 1)
        if extra_state.get("hasElse") is True:
            self._line(indent, "} ELSE {")
            self.statements(_input(block, "ELSE"), indent + 1)
        self._line(indent, "}")

    # ------------------------------------------------------------------ expressions

    def _value(self, block: _Object, input_name: str) -> str:
        """The expression in an input, where any expression fits (no brackets needed)."""
        child: Final = _input(block, input_name)
        if child is None:
            self._problem("A block has an empty slot: drop a value into it.")
            return ""
        return self._expression(child)[0]

    def _optional(self, block: _Object, input_name: str) -> Optional[str]:
        child: Final = _input(block, input_name)
        return None if child is None else self._expression(child)[0]

    def _operand(self, block: _Object, input_name: str, needs_brackets: Callable[[int], bool]) -> str:
        child: Final = _input(block, input_name)
        if child is None:
            self._problem("A block has an empty slot: drop a value into it.")
            return ""
        code, precedence = self._expression(child)
        return f"({code})" if needs_brackets(precedence) else code

    def _expression(self, block: _Object) -> tuple[str, int]:
        """The code of an expression block, and its precedence."""
        match block.get("type"):
            case "cb_number":
                return _number_literal(_field(block, "NUM"))
            case "cb_text":
                return _string_literal(_text_field(block, "TEXT")), ATOM
            case "cb_event_field_name":
                return _string_literal(_text_field(block, "FIELD")), ATOM
            case "cb_bool":
                return ("false" if _text_field(block, "BOOL") == "FALSE" else "true"), ATOM
            case "cb_variable":
                return self._name(block), ATOM
            case "cb_arithmetic" | "cb_compare" | "cb_logic":
                operator = _OPERATORS.get(_text_field(block, "OP"), "+")
                return self._binary(block, "A", operator, "B", _PRECEDENCE_BY_OPERATOR[operator])
            case "cb_concat":
                # Texts: the grouping doesn't change the result, so a part needs brackets only if it binds less
                # tightly than `+` (#479).
                count = max(_CONCAT_MIN_ITEMS, _item_count(block))
                parts = [
                    self._operand(block, f"ITEM{index}", lambda inner: inner < _CONCAT_PRECEDENCE)
                    for index in range(count)
                ]
                return " + ".join(parts), _CONCAT_PRECEDENCE
            case "cb_range":
                operator = "..<" if _text_field(block, "OP") == "EXCLUSIVE" else "..="
                return self._binary(block, "FROM", operator, "TO", RANGE_PRECEDENCE)
            case str() as block_type if block_type in _UNARY_OPERATORS:
                operand = self._operand(block, "VALUE", lambda inner: inner < UNARY)
                return f"{_UNARY_OPERATORS[block_type]}{operand}", UNARY
            case "cb_ternary":
                # Left-associative: a ternary as the condition needs no brackets, in the values it does.
                condition = self._operand(block, "IF", lambda inner: inner < TERNARY)
                then = self._operand(block, "THEN", lambda inner: inner <= TERNARY)
                otherwise = self._operand(block, "ELSE", lambda inner: inner <= TERNARY)
                return f"{condition} ? {then} : {otherwise}", TERNARY
            case "cb_list":
                items = [self._value(block, f"ITEM{index}") for index in range(_item_count(block))]
                return f"[{', '.join(items)}]", ATOM
            case "cb_subscript":
                value = self._operand(block, "VALUE", lambda inner: inner < POSTFIX)
                return f"{value}[{self._value(block, 'INDEX')}]", POSTFIX
            case "cb_comprehension":
                return self._comprehension(block), LOWEST
            case "cb_fold":
                fold = f"fold {self._value(block, 'LIST')} as {self._value(block, 'START')}, "
                return (
                    f"{fold}{self._name(block, 'ACC')}, {self._name(block, 'NAME')} with {self._value(block, 'VALUE')}",
                    LOWEST,
                )
            case "cb_split" | "cb_join" as block_type:
                keyword = "split" if block_type == "cb_split" else "join"
                arguments = [self._value(block, "TEXT" if keyword == "split" else "LIST")]
                delimiter = self._optional(block, "DELIMITER")
                if delimiter is not None:
                    arguments.append(delimiter)
                return f"{keyword}({', '.join(arguments)})", ATOM
            case "cb_sort":
                compare = self._optional(block, "COMPARE")
                if compare is None:
                    return f"sort({self._value(block, 'LIST')})", ATOM
                names = f"{self._name(block, 'A')}, {self._name(block, 'B')}"
                return f"sort({self._value(block, 'LIST')}; {names} yeet {compare})", ATOM
            case "cb_call_script":
                return self._script_call(block), ATOM
            case "cb_call_function":
                return self._function_call(block), ATOM
            case "cb_field":
                value = self._operand(block, "VALUE", lambda inner: inner < POSTFIX)
                return f"{value}.{self._name(block, 'FIELD')}", POSTFIX
            case "cb_record":
                fields = [
                    f"{self._name(block, f'FIELD{index}')}: {self._value(block, f'ITEM{index}')}"
                    for index in range(_item_count(block))
                ]
                return f"{self._type_name(block, 'TYPE')} {{{', '.join(fields)}}}", ATOM
            case "cb_map":
                count = _item_count(block)
                if count == 0:
                    return "[:]", ATOM
                # A key with a ternary needs brackets (its `:` would end the key).
                entries = [
                    f"{self._operand(block, f'KEY{index}', lambda inner: inner <= TERNARY)}: "
                    + self._value(block, f"ITEM{index}")
                    for index in range(count)
                ]
                return f"[{', '.join(entries)}]", ATOM
            case "cb_raw_expression":
                code = _text_field(block, "CODE").strip()
                if not code:
                    self._problem("A code block is empty.")
                return code, raw_expression_precedence(code)
            case str() if (function := _function(block)) is not None and function.adaptive:
                # In an input, an adaptive block is a value.
                return self._call(block), ATOM
            case block_type:
                self._problem(f"Unknown block '{block_type}' was left out.")
                return "", ATOM

    def _binary(self, block: _Object, left: str, operator: str, right: str, precedence: int) -> tuple[str, int]:
        # Left-associative: `a - (b - c)` needs the brackets, `(a - b) - c` doesn't.
        left_code: Final = self._operand(block, left, lambda left_precedence: left_precedence < precedence)
        right_code: Final = self._operand(block, right, lambda right_precedence: right_precedence <= precedence)
        return f"{left_code} {operator} {right_code}", precedence

    def _comprehension(self, block: _Object) -> str:
        parts: Final = [f"for {self._value(block, 'LIST')} as {self._name(block)}"]
        condition: Final = self._optional(block, "IF")
        if condition is not None:
            parts.append(f"if {condition}")
        value: Final = self._value(block, "VALUE")
        # Another comprehension right after `yeet` needs brackets.
        parts.append(f"yeet ({value})" if re.match(r"for\b", value) else f"yeet {value}")
        return " ".join(parts)

    def _script_call(self, block: _Object) -> str:
        name: Final = _text_field(block, "NAME")
        if not name:
            self._problem("A 'call' block has no name.")
        arguments: Final = [self._value(block, f"ARG{index}") for index in range(_item_count(block))]
        return f"{_string_literal(name)}({', '.join(arguments)})"

    def _function_call(self, block: _Object) -> str:
        name: Final = _text_field(block, "NAME").strip()
        if not _FUNCTION_NAME.fullmatch(name):
            self._problem(f"'{name}' isn't a function's name: write it like greet, or alerts.greet for a library's.")
        arguments: Final = [self._value(block, f"ARG{index}") for index in range(_item_count(block))]
        return f"{name}({', '.join(arguments)})"

    def _call(self, block: _Object) -> str:
        block_type: Final = block.get("type")
        function: Final = FUNCTION_BLOCKS_BY_TYPE[block_type] if isinstance(block_type, str) else None
        if function is None:
            return ""
        data: Final = block.get("data")
        name: Final = data if isinstance(data, str) and function.accepts_written_name(data) else function.written_name
        arguments: Final[list[str]] = []
        missing: Optional[str] = None
        for index, parameter in enumerate(function.parameters):
            child = _input(block, f"ARG{index}")
            if child is None:
                if not parameter.optional:
                    self._problem(f"'{name}' needs a value for '{parameter.name}'.")
                missing = missing or parameter.name
                continue
            if missing is not None:
                self._problem(f"'{name}' needs a value for '{missing}' before '{parameter.name}'.")
            arguments.append(self._expression(child)[0])
        if function.variadic:
            # The further arguments of the last parameter (`min(1, 2, 3)`).
            for index in range(len(function.parameters), _item_count(block)):
                arguments.append(self._value(block, f"ARG{index}"))
        return f"{name}({', '.join(arguments)})"
