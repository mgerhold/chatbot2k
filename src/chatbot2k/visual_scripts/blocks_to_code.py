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
from chatbot2k.visual_scripts.code_to_blocks import BINARY_PRECEDENCE
from chatbot2k.visual_scripts.code_to_blocks import CLOSING
from chatbot2k.visual_scripts.code_to_blocks import GREEDY_KEYWORDS
from chatbot2k.visual_scripts.code_to_blocks import OPENING
from chatbot2k.visual_scripts.code_to_blocks import OPERAND_ENDS
from chatbot2k.visual_scripts.code_to_blocks import UNSUPPORTED_INFIX
from chatbot2k.visual_scripts.palette import ARITHMETIC_OPERATORS
from chatbot2k.visual_scripts.palette import COMPARISON_OPERATORS
from chatbot2k.visual_scripts.palette import FUNCTION_BLOCKS_BY_TYPE
from chatbot2k.visual_scripts.palette import LOGIC_OPERATORS

type _Object = Mapping[str, object]

_INDENT: Final = "    "
# Precedences of the written expressions (as in `BINARY_PRECEDENCE`); raw code with an operator outside of brackets is
# `_LOWEST`, so it gets brackets as an operand.
_LOWEST: Final = 0
_UNARY: Final = 7
_ATOM: Final = 8
_OPERATORS: Final = {
    name: operator
    for operators in (ARITHMETIC_OPERATORS, COMPARISON_OPERATORS, LOGIC_OPERATORS)
    for operator, name in operators.items()
}
_PRECEDENCE_BY_OPERATOR: Final = {
    "or": 1,
    "and": 2,
    "==": 3,
    "!=": 3,
    "<": 4,
    "<=": 4,
    ">": 4,
    ">=": 4,
    "+": 5,
    "-": 5,
    "*": 6,
    "/": 6,
    "%": 6,
}
_NAME: Final = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
_STATEMENT_TYPES: Final = frozenset(
    {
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
        "cb_bool",
        "cb_variable",
        "cb_arithmetic",
        "cb_compare",
        "cb_logic",
        "cb_not",
        "cb_negate",
        "cb_raw_expression",
    }
)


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


def _is_statement(block: _Object) -> bool:
    block_type: Final = block.get("type")
    function: Final = FUNCTION_BLOCKS_BY_TYPE.get(block_type) if isinstance(block_type, str) else None
    return block_type in _STATEMENT_TYPES or (function is not None and block_type == function.statement_type)


def _is_value(block: _Object) -> bool:
    block_type: Final = block.get("type")
    function: Final = FUNCTION_BLOCKS_BY_TYPE.get(block_type) if isinstance(block_type, str) else None
    return block_type in _VALUE_TYPES or (function is not None and block_type == function.value_type)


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
        return "0", _ATOM
    text: Final = str(int(number)) if number.is_integer() else repr(number)
    # A negative number is written as a negation.
    return text, _UNARY if number < 0 else _ATOM


def raw_expression_precedence(code: str) -> int:
    """How tightly raw code binds as an operand: `_LOWEST` if it has an operator outside of brackets (or doesn't
    lex), so it gets brackets; otherwise it is a unary operation, a call, a literal or a name."""
    try:
        tokens: Final = Lexer(code).tokenize()
    except LexerError:
        return _LOWEST
    depth = 0
    for index, token in enumerate(tokens):
        if token.type in CLOSING:
            depth -= 1
        if depth == 0:
            if token.type in GREEDY_KEYWORDS:
                return _LOWEST
            binary_position = index > 0 and tokens[index - 1].type in OPERAND_ENDS
            if binary_position and (token.type in BINARY_PRECEDENCE or token.type in UNSUPPORTED_INFIX):
                return _LOWEST
        if token.type in OPENING:
            depth += 1
    return _UNARY if tokens and tokens[0].type != TokenType.END_OF_INPUT else _ATOM


@final
class _Writer:
    def __init__(self) -> None:
        self.lines: Final[list[str]] = []
        self.problems: Final[list[str]] = []

    def _problem(self, message: str) -> None:
        if message not in self.problems:
            self.problems.append(message)

    def _name(self, block: _Object) -> str:
        name: Final = _text_field(block, "NAME").strip()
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
            case str() if _is_statement(block):
                self._line(indent, f"{self._call(block)};")
            case _:
                self._problem(f"Unknown block '{block_type}' was left out.")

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
        child: Final = _input(block, input_name)
        if child is None:
            self._problem("A block has an empty slot: drop a value into it.")
            return ""
        return self._expression(child)[0]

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
                return _string_literal(_text_field(block, "TEXT")), _ATOM
            case "cb_bool":
                return ("false" if _text_field(block, "BOOL") == "FALSE" else "true"), _ATOM
            case "cb_variable":
                return self._name(block), _ATOM
            case "cb_arithmetic" | "cb_compare" | "cb_logic":
                operator = _OPERATORS.get(_text_field(block, "OP"), "+")
                precedence = _PRECEDENCE_BY_OPERATOR[operator]
                # Left-associative: `a - (b - c)` needs the brackets, `(a - b) - c` doesn't.
                left = self._operand(block, "A", lambda left_precedence: left_precedence < precedence)
                right = self._operand(block, "B", lambda right_precedence: right_precedence <= precedence)
                return f"{left} {operator} {right}", precedence
            case "cb_not":
                return f"not {self._operand(block, 'VALUE', lambda inner: inner < _UNARY)}", _UNARY
            case "cb_negate":
                return f"-{self._operand(block, 'VALUE', lambda inner: inner < _UNARY)}", _UNARY
            case "cb_raw_expression":
                code = _text_field(block, "CODE").strip()
                if not code:
                    self._problem("A code block is empty.")
                return code, raw_expression_precedence(code)
            case str() as block_type if block_type in FUNCTION_BLOCKS_BY_TYPE and not _is_statement(block):
                return self._call(block), _ATOM
            case block_type:
                self._problem(f"Unknown block '{block_type}' was left out.")
                return "", _ATOM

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
        return f"{name}({', '.join(arguments)})"
