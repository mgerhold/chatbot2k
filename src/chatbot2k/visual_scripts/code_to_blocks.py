"""Code → blocks (#436): reads a script as a Blockly workspace (its JSON serialization).

The script must compile (the real lexer and parser check it first). Then a small reader walks the tokens: statements
and expressions that have blocks become blocks, everything else becomes a "raw code" block that holds the exact source
text, so nothing is lost. Comments between statements become comment blocks; a statement with a comment inside it
becomes a raw block as a whole.

Expressions are split at the operator with the lowest precedence outside of brackets (the rightmost one, as the
operators are left-associative), the same tree the parser builds. The split only needs to be right for valid code,
which the parser has checked.
"""

import re
from collections.abc import Iterator
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting_engine.lexer import Lexer
from chatbot2k.scripting_engine.lexer import LexerError
from chatbot2k.scripting_engine.parser import Parser
from chatbot2k.scripting_engine.parser import ParserError
from chatbot2k.scripting_engine.token import Token
from chatbot2k.scripting_engine.token_types import TokenType
from chatbot2k.scripting_engine.types.builtin_signatures import NAMESPACED_BUILTINS
from chatbot2k.scripting_engine.types.expressions import StringLiteralExpression
from chatbot2k.visual_scripts.palette import ARITHMETIC_OPERATORS
from chatbot2k.visual_scripts.palette import COMPARISON_OPERATORS
from chatbot2k.visual_scripts.palette import FUNCTION_BLOCKS
from chatbot2k.visual_scripts.palette import LOGIC_OPERATORS
from chatbot2k.visual_scripts.palette import Json

type Block = dict[str, Json]


@final
class NotConvertibleError(RuntimeError):
    """The code doesn't compile, so it can't be opened as blocks (the message says why)."""


# The binary operators that have blocks, with their precedence (higher binds tighter, as in `Precedence`).
BINARY_PRECEDENCE: Final = {
    TokenType.OR: 1,
    TokenType.AND: 2,
    TokenType.EQUALS_EQUALS: 3,
    TokenType.EXCLAMATION_MARK_EQUALS: 3,
    TokenType.LESS_THAN: 4,
    TokenType.LESS_THAN_EQUALS: 4,
    TokenType.GREATER_THAN: 4,
    TokenType.GREATER_THAN_EQUALS: 4,
    TokenType.PLUS: 5,
    TokenType.MINUS: 5,
    TokenType.ASTERISK: 6,
    TokenType.SLASH: 6,
    TokenType.PERCENT: 6,
}
# Infix operators without blocks: an expression with one of them outside of brackets is raw code as a whole.
UNSUPPORTED_INFIX: Final = frozenset(
    {
        TokenType.QUESTION_MARK,
        TokenType.COLON,
        TokenType.DOT_DOT_EQUALS,
        TokenType.DOT_DOT_LESS_THAN,
    }
)
# Keywords of expressions that reach as far to the right as they can.
GREEDY_KEYWORDS: Final = frozenset({TokenType.FOR, TokenType.FOLD})
# Tokens after which an operator is binary (they end an operand); after anything else, it is unary.
OPERAND_ENDS: Final = frozenset(
    {
        TokenType.IDENTIFIER,
        TokenType.STRING_LITERAL,
        TokenType.NUMBER_LITERAL,
        TokenType.BOOL_LITERAL,
        TokenType.RIGHT_PARENTHESIS,
        TokenType.RIGHT_SQUARE_BRACKET,
    }
)
OPENING: Final = frozenset({TokenType.LEFT_PARENTHESIS, TokenType.LEFT_SQUARE_BRACKET})
CLOSING: Final = frozenset({TokenType.RIGHT_PARENTHESIS, TokenType.RIGHT_SQUARE_BRACKET})
_COMMENT: Final = re.compile(r"//([^\n]*)")
_OPERATOR_FIELDS: Final = {**ARITHMETIC_OPERATORS, **COMPARISON_OPERATORS, **LOGIC_OPERATORS}


def code_to_blocks(source: str) -> dict[str, Json]:
    """The script as a Blockly workspace. Raises `NotConvertibleError` if it doesn't compile."""
    try:
        tokens: Final = Lexer(source).tokenize()
        Parser("visual-script", tokens).parse()
    except (LexerError, ParserError) as e:
        raise NotConvertibleError(str(e)) from e
    blocks: Final = _Reader(source, tokens).script()
    top: Final = _chain(blocks)
    if top is None:
        return {}
    top["x"] = 24
    top["y"] = 24
    return {"blocks": {"languageVersion": 0, "blocks": [top]}}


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


def _with_inputs(block: Block, inputs: dict[str, Optional[Block]]) -> Block:
    present: Final[dict[str, Json]] = {name: {"block": value} for name, value in inputs.items() if value is not None}
    if present:
        block["inputs"] = present
    return block


@final
class _Reader:
    def __init__(self, source: str, tokens: list[Token]) -> None:
        self._source: Final = source
        self._tokens: Final = tokens
        # Names defined by the script: a call of one of them calls a script, not a built-in function.
        self._defined_names: Final = self._collect_defined_names()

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
            case TokenType.PRINT, _, _:
                block = _with_inputs({"type": "cb_print"}, {"VALUE": self._expression(index + 1, end)})
            case TokenType.LET, TokenType.IDENTIFIER, TokenType.EQUALS:
                block = _with_inputs(
                    {"type": "cb_let", "fields": {"NAME": self._lexeme(index + 1)}},
                    {"VALUE": self._expression(index + 3, end)},
                )
            case TokenType.IDENTIFIER, TokenType.EQUALS, _:
                block = _with_inputs(
                    {"type": "cb_assign", "fields": {"NAME": self._lexeme(index)}},
                    {"VALUE": self._expression(index + 2, end)},
                )
            case _:
                block = self._call(index, end, statement=True)
        return block or self._raw_statement(index, end), after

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
            opening = self._find(keyword + 1, TokenType.LEFT_CURLY_BRACKET)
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
        opening: Final = self._find(index + 1, TokenType.LEFT_CURLY_BRACKET)
        condition: Final = self._expression(index + 1, opening)
        body, closing = self._block_body(opening)
        if self._has_comment(index, opening):
            return self._raw_statement(index, closing), closing + 1
        return _with_inputs({"type": "cb_while"}, {"CONDITION": condition, "DO": body}), closing + 1

    # ------------------------------------------------------------------ expressions

    def _expression(self, first: int, end: int) -> Block:
        """The expression of the tokens `first` to before `end`: as blocks, or as a raw code block."""
        return self._supported_expression(first, end) or {
            "type": "cb_raw_expression",
            "fields": {"CODE": self._text(first, end - 1)},
        }

    def _supported_expression(self, first: int, end: int) -> Optional[Block]:
        operator: Optional[int] = None
        for index in self._depth_zero(first, end):
            token_type = self._type(index)
            if token_type in GREEDY_KEYWORDS:
                return None
            binary_position = index > first and self._type(index - 1) in OPERAND_ENDS
            if not binary_position:
                continue
            if token_type in UNSUPPORTED_INFIX:
                return None
            precedence = BINARY_PRECEDENCE.get(token_type)
            if precedence is not None and (operator is None or precedence <= BINARY_PRECEDENCE[self._type(operator)]):
                operator = index
        if operator is not None:
            return self._binary(first, operator, end)
        match self._type(first):
            case TokenType.NOT:
                return _with_inputs({"type": "cb_not"}, {"VALUE": self._expression(first + 1, end)})
            case TokenType.MINUS:
                return _with_inputs({"type": "cb_negate"}, {"VALUE": self._expression(first + 1, end)})
            case TokenType.LEFT_PARENTHESIS if self._matching(first) == end - 1:
                return self._supported_expression(first + 1, end - 1)
            case _:
                pass
        if end - first == 1:
            return self._literal_or_name(first)
        return self._call(first, end, statement=False)

    def _binary(self, first: int, operator: int, end: int) -> Block:
        token_type: Final = self._type(operator)
        if token_type in {TokenType.AND, TokenType.OR}:
            block_type = "cb_logic"
        elif BINARY_PRECEDENCE[token_type] >= 5:
            block_type = "cb_arithmetic"
        else:
            block_type = "cb_compare"
        return _with_inputs(
            {"type": block_type, "fields": {"OP": _OPERATOR_FIELDS[self._lexeme(operator)]}},
            {"A": self._expression(first, operator), "B": self._expression(operator + 1, end)},
        )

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
        """A typed call of a built-in function that fits its block (`first` to before `end`), or none."""
        if self._type(first) != TokenType.IDENTIFIER:
            return None
        if self._type(first + 1) == TokenType.DOT and self._type(first + 2) == TokenType.IDENTIFIER:
            written_name = f"{self._lexeme(first)}.{self._lexeme(first + 2)}"
            function_name = NAMESPACED_BUILTINS.get(written_name)
            opening = first + 3
        else:
            written_name = self._lexeme(first)
            function_name = None if written_name in self._defined_names else written_name
            opening = first + 1
        function: Final = FUNCTION_BLOCKS.get(function_name or "")
        if function is None or self._type(opening) != TokenType.LEFT_PARENTHESIS or self._matching(opening) != end - 1:
            return None
        arguments: Final[list[Block]] = []
        closing: Final = end - 1
        start = opening + 1
        for index in self._depth_zero(opening + 1, closing):
            if self._type(index) == TokenType.COMMA:
                arguments.append(self._expression(start, index))
                start = index + 1
        if closing > start:  # Not after a trailing comma.
            arguments.append(self._expression(start, closing))
        if len(arguments) > len(function.parameters):
            return None
        block: Final[Block] = {"type": function.statement_type if statement else function.value_type}
        if written_name != function.written_name:
            # Blocks remember how the call was written (e.g. the flat `chat_send`), so the code stays the same.
            block["data"] = written_name
        return _with_inputs(block, {f"ARG{index}": argument for index, argument in enumerate(arguments)})
