"""Code → blocks (#436): reads a script as a Blockly workspace (its JSON serialization).

The script must compile (the real lexer and parser check it first). Then a small reader walks the tokens: statements
and expressions that have blocks become blocks, everything else becomes a "raw code" block that holds the exact source
text, so nothing is lost. So does a block that wouldn't fit where it is (#454): a function without a result in a value
position, or a value of another type in a typed input (both only compile as calls by a quoted name, whose types the
parser doesn't know); Blockly would refuse the whole workspace. Comments between statements become comment blocks; a
statement with a comment inside it becomes a raw block as a whole.

Expressions are split at the operator with the lowest precedence outside of brackets (the rightmost one, as the
operators are left-associative), the same tree the parser builds. The split only needs to be right for valid code,
which the parser has checked.

A chain of texts joined with `+` becomes one `cb_concat` block (#479), also when parts of it are in brackets
(`a + (b + c)`): for texts, the grouping doesn't change the result. The parser tells which `+` join texts (it knows the
types, also of variables); `+` of numbers and lists stays `cb_arithmetic`.
"""

import re
from collections.abc import Iterator
from collections.abc import Mapping
from typing import Final
from typing import Optional
from typing import cast
from typing import final

from chatbot2k.scripting_engine.event_data import EVENT_FIELDS
from chatbot2k.scripting_engine.lexer import Lexer
from chatbot2k.scripting_engine.libraries import LibraryResolver
from chatbot2k.scripting_engine.parser import Parser
from chatbot2k.scripting_engine.token import Token
from chatbot2k.scripting_engine.token_types import TokenType
from chatbot2k.scripting_engine.types.builtin_signatures import NAMESPACED_BUILTINS
from chatbot2k.scripting_engine.types.data_types import DataType
from chatbot2k.scripting_engine.types.data_types import StringType
from chatbot2k.scripting_engine.types.expressions import StringLiteralExpression
from chatbot2k.visual_scripts.palette import ARITHMETIC_OPERATORS
from chatbot2k.visual_scripts.palette import COMPARISON_OPERATORS
from chatbot2k.visual_scripts.palette import EVENT_FIELD_FUNCTION
from chatbot2k.visual_scripts.palette import FUNCTION_BLOCKS
from chatbot2k.visual_scripts.palette import LOGIC_OPERATORS
from chatbot2k.visual_scripts.palette import STATEMENT_STATE
from chatbot2k.visual_scripts.palette import Json
from chatbot2k.visual_scripts.palette import block_definitions

type Block = dict[str, Json]


@final
class NotConvertibleError(RuntimeError):
    """The code doesn't compile, so it can't be opened as blocks (the message says why)."""


# The precedences of expressions (higher binds tighter), as in `Precedence`. `LOWEST` is for what reaches as far to
# the right as it can (`for … yeet …`, `fold … with …`) and for raw code with an operator outside of brackets: as an
# operand, it always gets brackets.
LOWEST: Final = 0
TERNARY: Final = 1
UNARY: Final = 9
POSTFIX: Final = 10
ATOM: Final = 11
# The binary operators, with their precedence.
BINARY_PRECEDENCE: Final = {
    TokenType.OR: 2,
    TokenType.AND: 3,
    TokenType.DOT_DOT_EQUALS: 4,
    TokenType.DOT_DOT_LESS_THAN: 4,
    TokenType.EQUALS_EQUALS: 5,
    TokenType.EXCLAMATION_MARK_EQUALS: 5,
    TokenType.LESS_THAN: 6,
    TokenType.LESS_THAN_EQUALS: 6,
    TokenType.GREATER_THAN: 6,
    TokenType.GREATER_THAN_EQUALS: 6,
    TokenType.PLUS: 7,
    TokenType.MINUS: 7,
    TokenType.ASTERISK: 8,
    TokenType.SLASH: 8,
    TokenType.PERCENT: 8,
}
RANGE_PRECEDENCE: Final = 4
# Infix tokens that aren't binary operators: the ternary.
TERNARY_TOKENS: Final = frozenset({TokenType.QUESTION_MARK, TokenType.COLON})
# Keywords of expressions that reach as far to the right as they can.
GREEDY_KEYWORDS: Final = frozenset({TokenType.FOR, TokenType.FOLD})
# Prefix operators, by their blocks.
UNARY_BLOCKS: Final = {
    TokenType.NOT: "cb_not",
    TokenType.MINUS: "cb_negate",
    TokenType.DOLLAR: "cb_to_number",
    TokenType.HASH: "cb_to_text",
    TokenType.QUESTION_MARK: "cb_to_bool",
    TokenType.EXCLAMATION_MARK: "cb_evaluate",
}
UNARY_TOKENS: Final = frozenset({*UNARY_BLOCKS, TokenType.PLUS})
# Tokens after which an operator is binary (they end an operand); after anything else, it is unary.
OPERAND_ENDS: Final = frozenset(
    {
        TokenType.IDENTIFIER,
        TokenType.STRING_LITERAL,
        TokenType.NUMBER_LITERAL,
        TokenType.BOOL_LITERAL,
        TokenType.RIGHT_PARENTHESIS,
        TokenType.RIGHT_SQUARE_BRACKET,
        TokenType.RIGHT_CURLY_BRACKET,
    }
)
# Braces are brackets too: of blocks and of record literals (`Entry {user: 'x'}`, #332), whose commas and colons are
# inside them.
OPENING: Final = frozenset({TokenType.LEFT_PARENTHESIS, TokenType.LEFT_SQUARE_BRACKET, TokenType.LEFT_CURLY_BRACKET})
CLOSING: Final = frozenset({TokenType.RIGHT_PARENTHESIS, TokenType.RIGHT_SQUARE_BRACKET, TokenType.RIGHT_CURLY_BRACKET})
# The keyword calls with their blocks and the names of their inputs.
_KEYWORD_CALLS: Final = {
    TokenType.SPLIT: ("cb_split", "TEXT"),
    TokenType.JOIN: ("cb_join", "LIST"),
}
_COMMENT: Final = re.compile(r"//([^\n]*)")
# The key under which a value block keeps its source text while the blocks are made (removed at the end): a block that
# doesn't fit the input it is put into becomes raw code with that text.
_SOURCE: Final = "_source"
_OPERATOR_FIELDS: Final = {**ARITHMETIC_OPERATORS, **COMPARISON_OPERATORS, **LOGIC_OPERATORS}


def _checks(value: Json) -> Optional[frozenset[str]]:
    """The types of a connection check (`None`: any)."""
    if value is None:
        return None
    return frozenset(str(item) for item in value) if isinstance(value, list) else frozenset({str(value)})


def _connection_checks() -> tuple[dict[str, dict[str, Optional[frozenset[str]]]], dict[str, Optional[frozenset[str]]]]:
    """The checks of the value inputs of the blocks (by block type and input name) and of their outputs."""
    inputs: Final[dict[str, dict[str, Optional[frozenset[str]]]]] = {}
    outputs: Final[dict[str, Optional[frozenset[str]]]] = {}
    for definition in block_definitions():
        if not isinstance(definition, dict):
            continue
        block_type = str(definition["type"])
        outputs[block_type] = _checks(definition.get("output"))
        inputs[block_type] = {
            str(argument["name"]): _checks(argument.get("check"))
            for key, arguments in definition.items()
            if re.fullmatch(r"args\d+", key) and isinstance(arguments, list)
            for argument in arguments
            if isinstance(argument, dict) and argument.get("type") == "input_value"
        }
    return inputs, outputs


# Blockly refuses a whole workspace with a connection whose checks don't fit (#454). The parser's types and the
# blocks' checks agree, but for calls by a quoted name: the parser doesn't know their types (e.g. `'upper'(1)`).
_INPUT_CHECKS, _OUTPUT_CHECKS = _connection_checks()
# `cb_if` is defined by the frontend: its conditions are bools.
_IF_CONDITION: Final = re.compile(r"IF\d+")
_BOOLEAN: Final = frozenset({"Boolean"})
# The inputs of `cb_concat` take texts, also those the frontend adds (the definition has the first two).
_CONCAT: Final = "cb_concat"
_CONCAT_ITEM: Final = re.compile(r"ITEM\d+")
_STRING: Final = frozenset({"String"})


def _input_check(block_type: str, input_name: str) -> Optional[frozenset[str]]:
    if block_type == "cb_if":
        return _BOOLEAN if _IF_CONDITION.fullmatch(input_name) else None
    if block_type == _CONCAT and _CONCAT_ITEM.fullmatch(input_name):
        return _STRING
    return _INPUT_CHECKS.get(block_type, {}).get(input_name)


def _fits(block: Block, check: Optional[frozenset[str]]) -> bool:
    output: Final = _OUTPUT_CHECKS.get(str(block.get("type")))
    return check is None or output is None or bool(output & check)


def _without_sources(value: Json) -> None:
    if isinstance(value, dict):
        value.pop(_SOURCE, None)
        for item in value.values():
            _without_sources(item)
    elif isinstance(value, list):
        for item in value:
            _without_sources(item)


def code_to_blocks(
    source: str, *, libraries: Optional[LibraryResolver] = None, is_library: bool = False
) -> dict[str, Json]:
    """The script as a Blockly workspace. Raises `NotConvertibleError` if it doesn't compile. `libraries` finds the
    libraries it imports (#331); `is_library`: the code of a library script."""
    binary_operation_types: Final[dict[int, DataType]] = {}
    try:
        tokens: Final = Lexer(source).tokenize()
        Parser(
            "visual-script",
            tokens,
            binary_operation_types=binary_operation_types,
            libraries=libraries,
            is_library=is_library,
        ).parse()
    except Exception as e:  # noqa: BLE001 (like `compile_script`: type errors come as other exceptions too)
        raise NotConvertibleError(str(e)) from e
    text_joins: Final = frozenset(
        offset for offset, data_type in binary_operation_types.items() if isinstance(data_type, StringType)
    )
    blocks: Final = _Reader(source, tokens, text_joins).script()
    for block in blocks:
        _without_sources(block)
    top: Final = _chain(blocks)
    if top is None:
        return {}
    top["x"] = 24
    top["y"] = 24
    return {"blocks": {"languageVersion": 0, "blocks": [top]}}


def _event_field_name(argument: Optional[Block]) -> Optional[Block]:
    """The argument of `event_field`: a literal field name becomes the block with the list of the fields."""
    if argument is None or argument.get("type") != "cb_text":
        return argument
    name: Final = cast(dict[str, Json], argument.get("fields", {})).get("TEXT")
    if not isinstance(name, str) or name not in EVENT_FIELDS:
        return argument
    return {"type": "cb_event_field_name", "fields": {"FIELD": name}}


def _chain(blocks: list[Block]) -> Optional[Block]:
    """Connects statement blocks one below the other; returns the first one."""
    first: Optional[Block] = None
    previous: Optional[Block] = None
    for block in blocks:
        if previous is None:
            first = block
        else:
            previous["next"] = {"block": block}
        previous = block
    return first


def _fitted(block_type: str, input_name: str, value: Block) -> Block:
    """`value` for the input, or raw code with its source text if it doesn't fit the input's check."""
    source: Final = value.get(_SOURCE)
    if not isinstance(source, str) or _fits(value, _input_check(block_type, input_name)):
        return value
    return {"type": "cb_raw_expression", "fields": {"CODE": source}, _SOURCE: source}


def _with_inputs(block: Block, inputs: Mapping[str, Optional[Block]]) -> Block:
    block_type: Final = str(block["type"])
    present: Final[dict[str, Json]] = {
        name: {"block": _fitted(block_type, name, value)} for name, value in inputs.items() if value is not None
    }
    if present:
        block["inputs"] = present
    return block


@final
class _Reader:
    def __init__(self, source: str, tokens: list[Token], text_operations: frozenset[int]) -> None:
        self._source: Final = source
        self._tokens: Final = tokens
        # The source offsets of the binary operators whose result is a text: the `+` that join texts.
        self._text_operations: Final = text_operations
        # The record types the script declares (`TYPE Entry = ...`, #332).
        self._type_names: Final = frozenset(
            self._lexeme(index + 1)
            for index, token in enumerate(tokens)
            if token.type == TokenType.TYPE and self._type(index + 1) == TokenType.IDENTIFIER
        )
        # Names defined by the script: a call of one of them calls a script, not a built-in function.
        self._defined_names: Final = self._collect_defined_names()
        # The script's own functions and the names it imports libraries as (#331): their calls are `cb_call_function`.
        self._function_names: Final = frozenset(
            self._lexeme(index + 1)
            for index, token in enumerate(tokens)
            if token.type == TokenType.FUNCTION and self._type(index + 1) == TokenType.IDENTIFIER
        )
        self._import_names: Final = self._collect_import_names()

    def script(self) -> list[Block]:
        blocks, _ = self._statements(0, TokenType.END_OF_INPUT)
        return blocks

    # ------------------------------------------------------------------ tokens and source

    def _type(self, index: int) -> TokenType:
        return self._tokens[min(index, len(self._tokens) - 1)].type

    def _lexeme(self, index: int) -> str:
        return self._tokens[index].source_location.lexeme

    def _start(self, index: int) -> int:
        return self._tokens[index].source_location.offset

    def _end(self, index: int) -> int:
        location: Final = self._tokens[index].source_location
        return location.offset + location.length

    def _text(self, first: int, last: int) -> str:
        """The exact source of the tokens `first` to `last` (inclusive), with everything between them."""
        return self._source[self._start(first) : self._end(last)]

    def _comments_before(self, index: int) -> list[str]:
        """The comments between the token before `index` (or the start) and the token `index`."""
        start: Final = self._end(index - 1) if index > 0 else 0
        return [
            match.group(1).removeprefix(" ").rstrip()
            for match in _COMMENT.finditer(self._source, start, self._start(index))
        ]

    def _has_comment(self, first: int, last: int) -> bool:
        """Whether there is a comment between the tokens `first` to `last`."""
        return any(self._comments_before(index) for index in range(first + 1, last + 1))

    def _collect_defined_names(self) -> frozenset[str]:
        names: Final[set[str]] = set()
        in_parameters = False
        for index, token in enumerate(self._tokens):
            if token.type in {TokenType.LET, TokenType.STORE} and self._type(index + 1) == TokenType.IDENTIFIER:
                names.add(self._lexeme(index + 1))
            elif token.type == TokenType.PARAMS:
                in_parameters = True
            elif token.type == TokenType.FUNCTION and self._type(index + 2) == TokenType.LEFT_PARENTHESIS:
                # The parameters of a function (#331): `FUNCTION f(a: string, b: number)`.
                closing = self._matching(index + 2)
                names.update(
                    self._lexeme(parameter)
                    for parameter in range(index + 3, closing)
                    if self._type(parameter) == TokenType.IDENTIFIER and self._type(parameter + 1) == TokenType.COLON
                )
            elif token.type == TokenType.SEMICOLON:
                in_parameters = False
            elif in_parameters and token.type == TokenType.IDENTIFIER:
                names.add(token.source_location.lexeme)
            elif token.type == TokenType.AS:
                # Loop variables of list comprehensions and folds (`as x`, `as start, acc, x`).
                names.update(
                    self._lexeme(following)
                    for following in range(index + 1, min(index + 6, len(self._tokens)))
                    if self._type(following) == TokenType.IDENTIFIER
                )
        return frozenset(names)

    def _collect_import_names(self) -> frozenset[str]:
        """The names the libraries are imported as: `IMPORT alerts;` → alerts, `IMPORT alerts AS a;` → a."""
        names: Final[set[str]] = set()
        for index, token in enumerate(self._tokens):
            if token.type != TokenType.IMPORT or self._type(index + 1) != TokenType.IDENTIFIER:
                continue
            aliased = self._type(index + 2) == TokenType.AS_IMPORT and self._type(index + 3) == TokenType.IDENTIFIER
            names.add(self._lexeme(index + 3 if aliased else index + 1))
        return frozenset(names)

    def _depth_zero(self, first: int, end: int) -> Iterator[int]:
        """The indices from `first` to before `end` that are outside of brackets (opened in that range)."""
        depth = 0
        for index in range(first, end):
            token_type = self._type(index)
            if token_type in CLOSING:
                depth -= 1
            if depth == 0:
                yield index
            if token_type in OPENING:
                depth += 1

    def _matching(self, opening: int) -> int:
        """The index of the bracket that closes the one at `opening`."""
        depth = 0
        for index in range(opening, len(self._tokens)):
            if self._type(index) in OPENING:
                depth += 1
            elif self._type(index) in CLOSING:
                depth -= 1
                if depth == 0:
                    return index
        msg: Final = "unbalanced brackets in compiled code"
        raise AssertionError(msg)

    def _find(self, first: int, token_type: TokenType) -> int:
        """The index of the first `token_type` outside of brackets from `first` on."""
        for index in self._depth_zero(first, len(self._tokens)):
            if self._type(index) == token_type:
                return index
        msg: Final = f"no {token_type} in compiled code"
        raise AssertionError(msg)

    def _is_record_brace(self, index: int) -> bool:
        """Whether the `{` at `index` opens a record literal (after a type name: `Entry {`, `alerts.Entry {`), not a
        block."""
        if index < 1 or self._type(index - 1) != TokenType.IDENTIFIER:
            return False
        name: Final = self._lexeme(index - 1)
        if name in self._type_names:
            return True
        return index >= 3 and self._type(index - 2) == TokenType.DOT and name[:1].isupper()

    def _block_opening(self, first: int) -> int:
        """The index of the `{` of the block after `IF`/`WHILE` and their condition (which may have record literals)."""
        for index in self._depth_zero(first, len(self._tokens)):
            if self._type(index) == TokenType.LEFT_CURLY_BRACKET and not self._is_record_brace(index):
                return index
        msg: Final = "no block in compiled code"
        raise AssertionError(msg)

    def _type_text(self, first: int, end: int) -> str:
        """A type as written by the tokens `first` to before `end`, e.g. `map<string, list<Entry>>`."""
        return "".join(
            ", " if self._type(index) == TokenType.COMMA else self._lexeme(index) for index in range(first, end)
        )

    def _raw_statement(self, first: int, last: int) -> Block:
        return {"type": "cb_raw_statement", "fields": {"CODE": self._text(first, last)}}

    # ------------------------------------------------------------------ statements

    def _statements(self, index: int, closer: TokenType) -> tuple[list[Block], int]:
        """The statements from `index` up to the token `closer`; returns their blocks and the index of `closer`."""
        blocks: Final[list[Block]] = []
        while True:
            blocks.extend({"type": "cb_comment", "fields": {"TEXT": text}} for text in self._comments_before(index))
            if self._type(index) in {closer, TokenType.END_OF_INPUT}:
                return blocks, index
            block, index = self._statement(index)
            blocks.append(block)

    def _statement(self, index: int) -> tuple[Block, int]:
        """The statement starting at `index`; returns its block and the index after it."""
        match self._type(index):
            case TokenType.IF_BLOCK:
                return self._if(index)
            case TokenType.WHILE:
                return self._while(index)
            case TokenType.FUNCTION:
                return self._function(index)
            case _:
                pass
        end: Final = self._find(index, TokenType.SEMICOLON)
        after: Final = end + 1
        if self._has_comment(index, end):
            return self._raw_statement(index, end), after
        block: Optional[Block] = None
        match self._type(index), self._type(index + 1), self._type(index + 2):
            case TokenType.BREAK, _, _:
                block = {"type": "cb_break"}
            case TokenType.CONTINUE, _, _:
                block = {"type": "cb_continue"}
            case TokenType.RETURN, _, _:
                value = self._expression(index + 1, end) if end > index + 1 else None
                block = _with_inputs({"type": "cb_return"}, {"VALUE": value})
            case TokenType.IMPORT, TokenType.IDENTIFIER, _:
                aliased = self._type(index + 2) == TokenType.AS_IMPORT
                block = {
                    "type": "cb_import",
                    "fields": {"NAME": self._lexeme(index + 1), "ALIAS": self._lexeme(index + 3) if aliased else ""},
                }
            case TokenType.PRINT, _, _:
                block = _with_inputs({"type": "cb_print"}, {"VALUE": self._expression(index + 1, end)})
            case TokenType.LET, TokenType.IDENTIFIER, TokenType.EQUALS:
                block = _with_inputs(
                    {"type": "cb_let", "fields": {"NAME": self._lexeme(index + 1)}},
                    {"VALUE": self._expression(index + 3, end)},
                )
            case TokenType.LET, TokenType.IDENTIFIER, TokenType.COLON:
                equals = self._find(index + 3, TokenType.EQUALS)
                block = _with_inputs(
                    {
                        "type": "cb_let_typed",
                        "fields": {
                            "NAME": self._lexeme(index + 1),
                            "TYPE": "".join(self._lexeme(token) for token in range(index + 3, equals)),
                        },
                    },
                    {"VALUE": self._expression(equals + 1, end)},
                )
            case TokenType.STORE, TokenType.IDENTIFIER, TokenType.EQUALS:
                block = _with_inputs(
                    {"type": "cb_store", "fields": {"NAME": self._lexeme(index + 1)}},
                    {"VALUE": self._expression(index + 3, end)},
                )
            case TokenType.STORE, TokenType.IDENTIFIER, TokenType.COLON:
                equals = self._find(index + 3, TokenType.EQUALS)
                block = _with_inputs(
                    {
                        "type": "cb_store_typed",
                        "fields": {"NAME": self._lexeme(index + 1), "TYPE": self._type_text(index + 3, equals)},
                    },
                    {"VALUE": self._expression(equals + 1, end)},
                )
            case TokenType.TYPE, TokenType.IDENTIFIER, _:
                block = self._type_declaration(index, end)
            case TokenType.PARAMS, _, _:
                names = [
                    self._lexeme(token) for token in range(index + 1, end) if self._type(token) == TokenType.IDENTIFIER
                ]
                block = {"type": "cb_params", "fields": {"NAMES": ", ".join(names)}}
            case TokenType.PERMISSION, TokenType.IDENTIFIER, _:
                block = {"type": "cb_permission", "fields": {"LEVEL": self._lexeme(index + 1)}}
            case TokenType.IDENTIFIER, TokenType.EQUALS, _:
                block = _with_inputs(
                    {"type": "cb_assign", "fields": {"NAME": self._lexeme(index)}},
                    {"VALUE": self._expression(index + 2, end)},
                )
            case TokenType.IDENTIFIER, _, _ if (equals := self._next(TokenType.EQUALS, index, end)) is not None:
                # An assignment to a field, an entry or an item (#332): `e.amount = 1;`, `counts['x'] = 2;`.
                block = _with_inputs(
                    {"type": "cb_assign_place"},
                    {"TARGET": self._expression(index, equals), "VALUE": self._expression(equals + 1, end)},
                )
            case _:
                block = self._call(index, end, statement=True)
        return block or self._raw_statement(index, end), after

    def _type_declaration(self, index: int, end: int) -> Optional[Block]:
        """`TYPE Name = {field: type, ...};` (from `index` to the `;` at `end`)."""
        opening: Final = index + 3
        if self._type(index + 2) != TokenType.EQUALS or self._type(opening) != TokenType.LEFT_CURLY_BRACKET:
            return None
        closing: Final = self._matching(opening)
        # The fields end at the commas outside of `<…>` (`map<string, number>` is one type).
        ranges: Final[list[tuple[int, int]]] = []
        start = opening + 1
        depth = 0
        for token in range(opening + 1, closing):
            depth += {TokenType.LESS_THAN: 1, TokenType.GREATER_THAN: -1}.get(self._type(token), 0)
            if depth == 0 and self._type(token) == TokenType.COMMA:
                ranges.append((start, token))
                start = token + 1
        if closing > start:
            ranges.append((start, closing))
        fields: Final[list[str]] = []
        for first, stop in ranges:
            if self._type(first) != TokenType.IDENTIFIER or self._type(first + 1) != TokenType.COLON:
                return None
            fields.append(f"{self._lexeme(first)}: {self._type_text(first + 2, stop)}")
        return {"type": "cb_type", "fields": {"NAME": self._lexeme(index + 1), "FIELDS": ", ".join(fields)}}

    def _block_body(self, opening: int) -> tuple[Optional[Block], int]:
        """The statements of `{ ... }` starting at `opening`; returns their first block and the index of the `}`."""
        blocks, closing = self._statements(opening + 1, TokenType.RIGHT_CURLY_BRACKET)
        return _chain(blocks), closing

    def _if(self, index: int) -> tuple[Block, int]:
        inputs: Final[dict[str, Optional[Block]]] = {}
        has_header_comment = False
        branch = 0
        keyword = index
        has_else = False
        while True:
            opening = self._block_opening(keyword + 1)
            has_header_comment = has_header_comment or self._has_comment(keyword, opening)
            inputs[f"IF{branch}"] = self._expression(keyword + 1, opening)
            inputs[f"DO{branch}"], closing = self._block_body(opening)
            last = closing
            if self._type(closing + 1) != TokenType.ELSE:
                break
            has_header_comment = has_header_comment or self._has_comment(closing, closing + 2)
            if self._type(closing + 2) == TokenType.IF_BLOCK:
                keyword = closing + 2
                branch += 1
                continue
            inputs["ELSE"], last = self._block_body(closing + 2)
            has_else = True
            break
        if has_header_comment:
            return self._raw_statement(index, last), last + 1
        block: Final = _with_inputs(
            {"type": "cb_if", "extraState": {"elseIfCount": branch, "hasElse": has_else}}, inputs
        )
        return block, last + 1

    def _while(self, index: int) -> tuple[Block, int]:
        opening: Final = self._block_opening(index + 1)
        condition: Final = self._expression(index + 1, opening)
        body, closing = self._block_body(opening)
        if self._has_comment(index, opening):
            return self._raw_statement(index, closing), closing + 1
        return _with_inputs({"type": "cb_while"}, {"CONDITION": condition, "DO": body}), closing + 1

    def _function(self, index: int) -> tuple[Block, int]:
        """`FUNCTION name(a: string, b: number) ~> string { ... }` (#331)."""
        opening: Final = index + 2
        closing: Final = self._matching(opening)
        parameters: Final[list[str]] = []
        for start, stop in self._split_at_commas(opening + 1, closing):
            parameters.append(f"{self._lexeme(start)}: {self._type_text(start + 2, stop)}")
        # The body's `{` comes right after the return type (which has no braces; a record type's name before it
        # would look like a record literal to `_block_opening`).
        body_opening: Final = next(
            token
            for token in range(closing + 1, len(self._tokens))
            if self._type(token) == TokenType.LEFT_CURLY_BRACKET
        )
        returns: Final = (
            self._type_text(closing + 2, body_opening)
            if self._type(closing + 1) == TokenType.TILDE_GREATER_THAN
            else ""
        )
        body, body_closing = self._block_body(body_opening)
        if self._has_comment(index, body_opening):
            return self._raw_statement(index, body_closing), body_closing + 1
        block: Final = _with_inputs(
            {
                "type": "cb_function",
                "fields": {"NAME": self._lexeme(index + 1), "PARAMS": ", ".join(parameters), "RETURNS": returns},
            },
            {"BODY": body},
        )
        return block, body_closing + 1

    # ------------------------------------------------------------------ expressions

    def _expression(self, first: int, end: int) -> Block:
        """The expression of the tokens `first` to before `end`: as blocks, or as a raw code block. The block keeps its
        source text (`_SOURCE`) until the blocks are done."""
        source: Final = self._text(first, end - 1)
        block: Final = self._supported_expression(first, end) or {
            "type": "cb_raw_expression",
            "fields": {"CODE": source},
        }
        block[_SOURCE] = source
        return block

    def _supported_expression(self, first: int, end: int) -> Optional[Block]:
        if first >= end:
            return None
        ternary: Optional[int] = None
        operator: Optional[int] = None
        for index in self._depth_zero(first, end):
            token_type = self._type(index)
            if token_type in GREEDY_KEYWORDS:
                return self._greedy(first, end) if index == first else None
            binary_position = index > first and self._type(index - 1) in OPERAND_ENDS
            if not binary_position:
                continue
            if token_type == TokenType.QUESTION_MARK:
                ternary = index
            precedence = BINARY_PRECEDENCE.get(token_type)
            if precedence is not None and (operator is None or precedence <= BINARY_PRECEDENCE[self._type(operator)]):
                operator = index
        if ternary is not None:
            return self._ternary(first, ternary, end)
        if operator is not None:
            return self._binary(first, operator, end)
        first_type: Final = self._type(first)
        if first_type in UNARY_BLOCKS:
            return _with_inputs({"type": UNARY_BLOCKS[first_type]}, {"VALUE": self._expression(first + 1, end)})
        if first_type in UNARY_TOKENS:
            return None
        last: Final = end - 1
        if self._type(last) == TokenType.RIGHT_CURLY_BRACKET:
            return self._record(first, last)
        if self._type(last) == TokenType.IDENTIFIER and last - first >= 2 and self._type(last - 1) == TokenType.DOT:
            # A field (#332): `e.user`, `event().user.name`.
            return _with_inputs(
                {"type": "cb_field", "fields": {"FIELD": self._lexeme(last)}},
                {"VALUE": self._expression(first, last - 1)},
            )
        if self._type(last) in CLOSING:
            opening = self._opening(last)
            if opening == first:
                if first_type == TokenType.LEFT_PARENTHESIS:
                    return self._supported_expression(first + 1, last)
                return self._list(first, last)
            if self._type(opening) == TokenType.LEFT_SQUARE_BRACKET:
                return _with_inputs(
                    {"type": "cb_subscript"},
                    {"VALUE": self._expression(first, opening), "INDEX": self._expression(opening + 1, last)},
                )
        if end - first == 1:
            return self._literal_or_name(first)
        return self._keyword_call(first, end) or self._call(first, end, statement=False)

    def _ternary(self, first: int, question_mark: int, end: int) -> Optional[Block]:
        """The last `?` outside of brackets is the outermost ternary (it is left-associative); its `:` is the next one
        outside of brackets (the true value can't hold another ternary without brackets)."""
        colon: Final = next(
            (index for index in self._depth_zero(question_mark + 1, end) if self._type(index) == TokenType.COLON),
            None,
        )
        if colon is None:
            return None
        return _with_inputs(
            {"type": "cb_ternary"},
            {
                "IF": self._expression(first, question_mark),
                "THEN": self._expression(question_mark + 1, colon),
                "ELSE": self._expression(colon + 1, end),
            },
        )

    def _opening(self, closing: int) -> int:
        """The index of the bracket that `closing` closes."""
        depth = 0
        for index in range(closing, -1, -1):
            if self._type(index) in CLOSING:
                depth += 1
            elif self._type(index) in OPENING:
                depth -= 1
                if depth == 0:
                    return index
        msg: Final = "unbalanced brackets in compiled code"
        raise AssertionError(msg)

    def _split_at_commas(self, first: int, end: int) -> list[tuple[int, int]]:
        """The ranges between the commas outside of brackets (none for an empty range, nothing after a trailing
        comma)."""
        ranges: Final[list[tuple[int, int]]] = []
        start = first
        for index in self._depth_zero(first, end):
            if self._type(index) == TokenType.COMMA:
                ranges.append((start, index))
                start = index + 1
        if end > start:
            ranges.append((start, end))
        return ranges

    def _next(self, token_type: TokenType, first: int, end: int) -> Optional[int]:
        """The first `token_type` outside of brackets from `first` to before `end`."""
        return next((index for index in self._depth_zero(first, end) if self._type(index) == token_type), None)

    def _record(self, first: int, closing: int) -> Optional[Block]:
        """`Entry {user: 'x', amount: 1}` or `alerts.Entry {...}` (from `first` to the `}` at `closing`)."""
        opening: Final = self._opening(closing)
        if not self._is_record_brace(opening) or opening - 1 not in (first, first + 2):
            return None
        names: Final[list[str]] = []
        values: Final[list[Optional[Block]]] = []
        for start, stop in self._split_at_commas(opening + 1, closing):
            if self._type(start) != TokenType.IDENTIFIER or self._type(start + 1) != TokenType.COLON:
                return None
            names.append(self._lexeme(start))
            values.append(self._expression(start + 2, stop))
        block: Final[Block] = {
            "type": "cb_record",
            "fields": {"TYPE": self._text(first, opening - 1), **{f"FIELD{i}": name for i, name in enumerate(names)}},
            "extraState": {"itemCount": len(names)},
        }
        return _with_inputs(block, {f"ITEM{index}": value for index, value in enumerate(values)})

    def _map_colon(self, first: int, end: int) -> Optional[int]:
        """The `:` of a map entry from `first` to before `end`: the first one outside of brackets, unless a `?` comes
        before it (then it belongs to a ternary, and the item is a list's)."""
        for index in self._depth_zero(first, end):
            if self._type(index) == TokenType.QUESTION_MARK:
                return None
            if self._type(index) == TokenType.COLON:
                return index
        return None

    def _map(self, opening: int, closing: int) -> Optional[Block]:
        """`['a': 1, 'b': 2]` or `[:]` (#332), or none if the brackets hold a list."""
        if closing == opening + 2 and self._type(opening + 1) == TokenType.COLON:
            return {"type": "cb_map", "extraState": {"itemCount": 0}}
        ranges: Final = self._split_at_commas(opening + 1, closing)
        if not ranges or self._map_colon(*ranges[0]) is None:
            return None
        inputs: Final[dict[str, Optional[Block]]] = {}
        for index, (start, stop) in enumerate(ranges):
            colon = self._map_colon(start, stop)
            if colon is None:
                return None
            inputs[f"KEY{index}"] = self._expression(start, colon)
            inputs[f"ITEM{index}"] = self._expression(colon + 1, stop)
        return _with_inputs({"type": "cb_map", "extraState": {"itemCount": len(ranges)}}, inputs)

    def _list(self, opening: int, closing: int) -> Block:
        map_block: Final = self._map(opening, closing)
        if map_block is not None:
            return map_block
        items: Final = [self._expression(start, stop) for start, stop in self._split_at_commas(opening + 1, closing)]
        return _with_inputs(
            {"type": "cb_list", "extraState": {"itemCount": len(items)}},
            {f"ITEM{index}": item for index, item in enumerate(items)},
        )

    def _has_greedy(self, first: int, end: int) -> bool:
        return any(self._type(index) in GREEDY_KEYWORDS for index in self._depth_zero(first, end))

    def _greedy(self, first: int, end: int) -> Optional[Block]:
        """`for … as x [if …] yeet …` or `fold … as start, acc, x with …` (from `first` to before `end`)."""
        as_index: Final = self._next(TokenType.AS, first + 1, end)
        if as_index is None or self._has_greedy(first + 1, as_index):
            return None
        if self._type(first) == TokenType.FOR:
            return self._comprehension(first, as_index, end)
        # `fold`: the start value ends at the first comma outside of brackets.
        comma: Final = self._next(TokenType.COMMA, as_index, end)
        if (
            comma is None
            or self._has_greedy(as_index + 1, comma)
            or self._type(comma + 1) != TokenType.IDENTIFIER
            or self._type(comma + 2) != TokenType.COMMA
            or self._type(comma + 3) != TokenType.IDENTIFIER
            or self._type(comma + 4) != TokenType.WITH
        ):
            return None
        return _with_inputs(
            {"type": "cb_fold", "fields": {"ACC": self._lexeme(comma + 1), "NAME": self._lexeme(comma + 3)}},
            {
                "LIST": self._expression(first + 1, as_index),
                "START": self._expression(as_index + 1, comma),
                "VALUE": self._expression(comma + 5, end),
            },
        )

    def _comprehension(self, first: int, as_index: int, end: int) -> Optional[Block]:
        yeet: Final = self._next(TokenType.YEET, as_index, end)
        if yeet is None or self._type(as_index + 1) != TokenType.IDENTIFIER:
            return None
        inputs: Final[dict[str, Optional[Block]]] = {"LIST": self._expression(first + 1, as_index)}
        if self._type(as_index + 2) == TokenType.IF:
            if self._has_greedy(as_index + 3, yeet):
                return None
            inputs["IF"] = self._expression(as_index + 3, yeet)
        elif as_index + 2 != yeet:
            return None
        inputs["VALUE"] = self._expression(yeet + 1, end)
        return _with_inputs({"type": "cb_comprehension", "fields": {"NAME": self._lexeme(as_index + 1)}}, inputs)

    def _keyword_call(self, first: int, end: int) -> Optional[Block]:
        """`split(…)`, `join(…)` and `sort(…)` (from `first` to before `end`)."""
        token_type: Final = self._type(first)
        if (
            token_type not in {*_KEYWORD_CALLS, TokenType.SORT}
            or self._type(first + 1) != TokenType.LEFT_PARENTHESIS
            or self._matching(first + 1) != end - 1
        ):
            return None
        closing: Final = end - 1
        if token_type == TokenType.SORT:
            return self._sort(first, closing)
        block_type, input_name = _KEYWORD_CALLS[token_type]
        arguments: Final = self._split_at_commas(first + 2, closing)
        if not 1 <= len(arguments) <= 2:
            return None
        inputs: Final[dict[str, Optional[Block]]] = {input_name: self._expression(*arguments[0])}
        if len(arguments) == 2:
            inputs["DELIMITER"] = self._expression(*arguments[1])
        return _with_inputs({"type": block_type}, inputs)

    def _sort(self, first: int, closing: int) -> Optional[Block]:
        semicolon: Final = self._next(TokenType.SEMICOLON, first + 2, closing)
        if semicolon is None:
            return _with_inputs({"type": "cb_sort"}, {"LIST": self._expression(first + 2, closing)})
        if (
            self._type(semicolon + 1) != TokenType.IDENTIFIER
            or self._type(semicolon + 2) != TokenType.COMMA
            or self._type(semicolon + 3) != TokenType.IDENTIFIER
            or self._type(semicolon + 4) != TokenType.YEET
        ):
            return None
        return _with_inputs(
            {"type": "cb_sort", "fields": {"A": self._lexeme(semicolon + 1), "B": self._lexeme(semicolon + 3)}},
            {"LIST": self._expression(first + 2, semicolon), "COMPARE": self._expression(semicolon + 5, closing)},
        )

    def _is_text_join(self, index: int) -> bool:
        return self._type(index) == TokenType.PLUS and self._start(index) in self._text_operations

    def _text_chain(self, first: int, end: int) -> Optional[list[tuple[int, int]]]:
        """The parts of the tokens `first` to before `end` if they are a chain of texts joined with `+` (with the parts
        of chains in brackets, which are merged), or none. In a text chain, every operator outside of brackets is such
        a `+`: `+` doesn't mix types, and the other operators don't give texts."""
        parts: Final[list[tuple[int, int]]] = []
        start = first
        for index in self._depth_zero(first, end):
            token_type = self._type(index)
            if token_type in GREEDY_KEYWORDS:
                return None
            if index == first or self._type(index - 1) not in OPERAND_ENDS:
                continue
            if self._is_text_join(index):
                parts.append((start, index))
                start = index + 1
            elif token_type in BINARY_PRECEDENCE or token_type in TERNARY_TOKENS:
                return None
        if not parts:
            return None
        parts.append((start, end))
        merged: Final[list[tuple[int, int]]] = []
        for part_first, part_end in parts:
            bracketed = (
                self._type(part_first) == TokenType.LEFT_PARENTHESIS
                and part_end - part_first > 2
                and self._matching(part_first) == part_end - 1
            )
            inner = self._text_chain(part_first + 1, part_end - 1) if bracketed else None
            merged.extend(inner if inner is not None else [(part_first, part_end)])
        return merged

    def _concatenation(self, parts: list[tuple[int, int]]) -> Block:
        return _with_inputs(
            {"type": _CONCAT, "extraState": {"itemCount": len(parts)}},
            {f"ITEM{index}": self._expression(start, stop) for index, (start, stop) in enumerate(parts)},
        )

    def _binary(self, first: int, operator: int, end: int) -> Block:
        token_type: Final = self._type(operator)
        if self._is_text_join(operator) and (parts := self._text_chain(first, end)) is not None:
            return self._concatenation(parts)
        if token_type in {TokenType.DOT_DOT_EQUALS, TokenType.DOT_DOT_LESS_THAN}:
            inclusive = token_type == TokenType.DOT_DOT_EQUALS
            return _with_inputs(
                {"type": "cb_range", "fields": {"OP": "INCLUSIVE" if inclusive else "EXCLUSIVE"}},
                {"FROM": self._expression(first, operator), "TO": self._expression(operator + 1, end)},
            )
        if token_type in {TokenType.AND, TokenType.OR}:
            block_type = "cb_logic"
        elif BINARY_PRECEDENCE[token_type] >= 7:
            block_type = "cb_arithmetic"
        else:
            block_type = "cb_compare"
        return _with_inputs(
            {"type": block_type, "fields": {"OP": _OPERATOR_FIELDS[self._lexeme(operator)]}},
            {"A": self._expression(first, operator), "B": self._expression(operator + 1, end)},
        )

    def _is_user_function(self, first: int) -> bool:
        """Whether the call at `first` calls a function of the script (`greet(…)`) or of a library (`alerts.greet(…)`):
        the script's own functions come before the built-in ones, and a library's name is never a built-in namespace."""
        if self._type(first + 1) == TokenType.DOT:
            return self._lexeme(first) in self._import_names
        return self._lexeme(first) in self._function_names

    def _literal_or_name(self, index: int) -> Optional[Block]:
        lexeme: Final = self._lexeme(index)
        match self._type(index):
            case TokenType.IDENTIFIER:
                return {"type": "cb_variable", "fields": {"NAME": lexeme}}
            case TokenType.STRING_LITERAL:
                return {"type": "cb_text", "fields": {"TEXT": StringLiteralExpression.from_lexeme(lexeme).value}}
            case TokenType.NUMBER_LITERAL:
                value = float(lexeme)
                return {"type": "cb_number", "fields": {"NUM": int(value) if value.is_integer() else value}}
            case TokenType.BOOL_LITERAL:
                return {"type": "cb_bool", "fields": {"BOOL": lexeme.upper()}}
            case _:
                return None

    def _call(self, first: int, end: int, *, statement: bool) -> Optional[Block]:
        """A call of a built-in function that fits its block, or of a quoted name (another script, or a built-in
        function by its quoted name), from `first` to before `end`; or none."""
        quoted: Final = self._type(first) == TokenType.STRING_LITERAL
        if quoted:
            written_name = self._lexeme(first)
            function_name = StringLiteralExpression.from_lexeme(written_name).value
            opening = first + 1
        elif self._type(first) != TokenType.IDENTIFIER:
            return None
        elif self._type(first + 1) == TokenType.DOT and self._type(first + 2) == TokenType.IDENTIFIER:
            written_name = f"{self._lexeme(first)}.{self._lexeme(first + 2)}"
            function_name = NAMESPACED_BUILTINS.get(written_name)
            opening = first + 3
        else:
            written_name = self._lexeme(first)
            function_name = None if written_name in self._defined_names else written_name
            opening = first + 1
        if self._type(opening) != TokenType.LEFT_PARENTHESIS or self._matching(opening) != end - 1:
            return None
        arguments: Final[list[Optional[Block]]] = [
            self._expression(start, stop) for start, stop in self._split_at_commas(opening + 1, end - 1)
        ]
        if not quoted and self._is_user_function(first):
            # A function of the script or of an imported library (#331): its name as written and the arguments.
            return _with_inputs(
                {
                    "type": "cb_call_function",
                    "fields": {"NAME": written_name},
                    "extraState": {"itemCount": len(arguments), **({STATEMENT_STATE: True} if statement else {})},
                },
                {f"ARG{index}": argument for index, argument in enumerate(arguments)},
            )
        function: Final = FUNCTION_BLOCKS.get(function_name or "")
        if function is not None and not function.adaptive and not statement:
            # A function without a result only has a statement block; called by its quoted name, it compiles as a
            # value too (e.g. `cond ? 'redeem_fulfill'() : 'redeem_refund'('…')`), so it becomes raw code (#454).
            return None
        if function is None or (not function.variadic and len(arguments) > len(function.parameters)):
            if not quoted:
                return None
            # Another script (or a call that doesn't fit the function's block): the quoted name and the arguments.
            return _with_inputs(
                {
                    "type": "cb_call_script",
                    "fields": {"NAME": function_name},
                    "extraState": {"itemCount": len(arguments), **({STATEMENT_STATE: True} if statement else {})},
                },
                {f"ARG{index}": argument for index, argument in enumerate(arguments)},
            )
        if function.function_name == EVENT_FIELD_FUNCTION and len(arguments) == 1:
            arguments[0] = _event_field_name(arguments[0])
        block: Final[Block] = {"type": function.block_type}
        if written_name != function.written_name:
            # Blocks remember how the call was written (e.g. the flat `chat_send`, or quoted), so the code stays.
            block["data"] = written_name
        extra_state: Final[dict[str, Json]] = {}
        if function.variadic:
            extra_state["itemCount"] = max(len(arguments), len(function.parameters))
        if statement and function.adaptive:
            # The adaptive block of a function with a result, as a statement (#474).
            extra_state[STATEMENT_STATE] = True
        if extra_state:
            block["extraState"] = extra_state
        return _with_inputs(block, {f"ARG{index}": argument for index, argument in enumerate(arguments)})
