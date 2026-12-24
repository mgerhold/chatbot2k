from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting_engine.escape_characters import ESCAPE_CHARACTERS
from chatbot2k.scripting_engine.source_location import SourceLocation
from chatbot2k.scripting_engine.token import Token
from chatbot2k.scripting_engine.token_types import TokenType

_BUILTIN_KEYWORDS = {
    "PERMISSION": TokenType.PERMISSION,
    "STORE": TokenType.STORE,
    "PARAMS": TokenType.PARAMS,
    "PRINT": TokenType.PRINT,
    "LET": TokenType.LET,
    "IF": TokenType.IF_BLOCK,
    "ELSE": TokenType.ELSE,
    "WHILE": TokenType.WHILE,
    "BREAK": TokenType.BREAK,
    "CONTINUE": TokenType.CONTINUE,
    "TYPE": TokenType.TYPE,
    "FUNCTION": TokenType.FUNCTION,
    "RETURN": TokenType.RETURN,
    "IMPORT": TokenType.IMPORT,
    "AS": TokenType.AS_IMPORT,
    "true": TokenType.BOOL_LITERAL,
    "false": TokenType.BOOL_LITERAL,
    "and": TokenType.AND,
    "or": TokenType.OR,
    "not": TokenType.NOT,
    "string": TokenType.STRING,
    "number": TokenType.NUMBER,
    "bool": TokenType.BOOL,
    "list": TokenType.LIST,
    "for": TokenType.FOR,
    "as": TokenType.AS,
    "if": TokenType.IF,
    "yeet": TokenType.YEET,
    "fold": TokenType.FOLD,
    "with": TokenType.WITH,
    "split": TokenType.SPLIT,
    "join": TokenType.JOIN,
    "sort": TokenType.SORT,
}

_SINGLE_CHAR_TOKENS = {
    ":": TokenType.COLON,
    ",": TokenType.COMMA,
    "$": TokenType.DOLLAR,
    "?": TokenType.QUESTION_MARK,
    ";": TokenType.SEMICOLON,
    "+": TokenType.PLUS,
    "-": TokenType.MINUS,
    "*": TokenType.ASTERISK,
    "%": TokenType.PERCENT,
    "/": TokenType.SLASH,
    "(": TokenType.LEFT_PARENTHESIS,
    ")": TokenType.RIGHT_PARENTHESIS,
    "[": TokenType.LEFT_SQUARE_BRACKET,
    "]": TokenType.RIGHT_SQUARE_BRACKET,
    "{": TokenType.LEFT_CURLY_BRACKET,
    "}": TokenType.RIGHT_CURLY_BRACKET,
    "#": TokenType.HASH,
}


@final
class LexerError(RuntimeError):
    def __init__(self, message: str, source_location: SourceLocation) -> None:
        super().__init__(message)
        self.source_location: Final = source_location


@final
class Lexer:
    def __init__(self, source: str) -> None:
        self._source: Final = source
        self._current_offset = 0

    def tokenize(self) -> list[Token]:
        tokens: Final[list[Token]] = []
        while not self._is_at_end():
            self._discard_whitespace_and_comments()
            match self._current():
                case c if c in _SINGLE_CHAR_TOKENS:
                    self._advance()
                    tokens.append(self._create_token(_SINGLE_CHAR_TOKENS[c]))
                case _ as char if char.isdigit():
                    # Number literal (we don't differentiate between integers and floats).
                    start_offset = self._current_offset
                    self._advance()
                    while self._current().isdigit():
                        self._advance()
                    # Check for decimal point, but make sure it's not part of a range operator (..)
                    if self._current() == "." and self._peek() != ".":
                        self._advance()
                        if not self._current().isdigit():
                            raise LexerError(
                                "Invalid number format at offset.",
                                self._current_source_location,
                            )
                        while self._current().isdigit():
                            self._advance()
                    tokens.append(self._create_token(TokenType.NUMBER_LITERAL, start_offset))
                case "=":
                    start_offset = self._current_offset
                    self._advance()
                    if self._current() == "=":
                        self._advance()
                        tokens.append(self._create_token(TokenType.EQUALS_EQUALS, start_offset))
                    else:
                        tokens.append(self._create_token(TokenType.EQUALS, start_offset))
                case "<":
                    start_offset = self._current_offset
                    self._advance()
                    if self._current() == "=":
                        self._advance()
                        tokens.append(self._create_token(TokenType.LESS_THAN_EQUALS, start_offset))
                    else:
                        tokens.append(self._create_token(TokenType.LESS_THAN, start_offset))
                case ">":
                    start_offset = self._current_offset
                    self._advance()
                    if self._current() == "=":
                        self._advance()
                        tokens.append(self._create_token(TokenType.GREATER_THAN_EQUALS, start_offset))
                    else:
                        tokens.append(self._create_token(TokenType.GREATER_THAN, start_offset))
                case ".":
                    start_offset = self._current_offset
                    self._advance()
                    if self._current() != ".":
                        # A single '.' separates a namespace from a name, e.g. `chat.send`.
                        tokens.append(self._create_token(TokenType.DOT, start_offset))
                        continue
                    self._advance()
                    # Range operators: ..= or ..<
                    if self._current() == "=":
                        self._advance()
                        tokens.append(self._create_token(TokenType.DOT_DOT_EQUALS, start_offset))
                        continue
                    if self._current() == "<":
                        self._advance()
                        tokens.append(self._create_token(TokenType.DOT_DOT_LESS_THAN, start_offset))
                        continue
                    msg = f"Unexpected character '{self._current()}' after '..'."
                    raise LexerError(msg, self._current_source_location)
                case "~":
                    start_offset = self._current_offset
                    self._advance()
                    if self._current() != ">":
                        raise LexerError(
                            "Expected '>' after '~' (the return type of a function: '~>').",
                            self._current_source_location,
                        )
                    self._advance()
                    tokens.append(self._create_token(TokenType.TILDE_GREATER_THAN, start_offset))
                case "!":
                    start_offset = self._current_offset
                    self._advance()
                    if self._current() == "=":
                        self._advance()
                        tokens.append(self._create_token(TokenType.EXCLAMATION_MARK_EQUALS, start_offset))
                    else:
                        tokens.append(self._create_token(TokenType.EXCLAMATION_MARK, start_offset))
                case "'":
                    # String literal.
                    start_offset = self._current_offset
                    self._advance()
                    while True:
                        if self._current() == "\\":
                            self._advance()
                            escaped_char = ESCAPE_CHARACTERS.get(self._current())
                            if escaped_char is None:
                                msg = f"Invalid escape sequence '\\{self._current()}'."
                                raise LexerError(msg, self._current_source_location)
                            self._advance()
                            continue
                        if self._current() == "'":
                            break
                        if self._is_at_end():
                            raise LexerError(
                                "Unterminated string literal.",
                                self._current_source_location,
                            )
                        self._advance()
                    self._advance()  # Consume closing quote.
                    tokens.append(self._create_token(TokenType.STRING_LITERAL, start_offset))
                case _ as char if Lexer._is_valid_identifier_start(char):
                    # Builtin keyword or identifier.
                    start_offset = self._current_offset
                    self._advance()
                    while Lexer._is_valid_identifier_continuation(self._current()):
                        self._advance()
                    lexeme = self._source[start_offset : self._current_offset]
                    builtin_keyword = _BUILTIN_KEYWORDS.get(lexeme)
                    if builtin_keyword is not None:
                        tokens.append(self._create_token(builtin_keyword, start_offset))
                    else:
                        tokens.append(self._create_token(TokenType.IDENTIFIER, start_offset))
                case _ as char if not char.isascii():
                    msg = f"Invalid character '{char}'."
                    raise LexerError(msg, self._current_source_location)
                case "\0":
                    break
                case _:
                    msg = f"Unexpected character '{self._current()}' ({ord(self._current())})."
                    raise LexerError(msg, self._current_source_location)
        tokens.append(
            Token(
                type=TokenType.END_OF_INPUT,
                source_location=self._current_source_location,
            )
        )
        return tokens

    @staticmethod
    def _is_valid_identifier_start(char: str) -> bool:
        return char.isascii() and char.isalpha()

    @staticmethod
    def _is_valid_identifier_continuation(char: str) -> bool:
        return Lexer._is_valid_identifier_start(char) or char.isdigit() or char == "_"

    @property
    def _current_source_location(self) -> SourceLocation:
        return SourceLocation(
            source=self._source,
            offset=self._current_offset,
            length=1,
        )

    def _create_token(self, type_: TokenType, start_offset: Optional[int] = None) -> Token:
        if start_offset is None:
            start_offset = self._current_offset - 1
        return Token(
            type=type_,
            source_location=SourceLocation(
                source=self._source,
                offset=start_offset,
                length=self._current_offset - start_offset,
            ),
        )

    def _discard_whitespace_and_comments(self) -> None:
        while True:
            if self._current().isspace():
                self._advance()
            elif self._current() == "/" and self._peek() == "/":
                # A `//` comment runs until the end of the line (the newline itself is whitespace).
                while not self._is_at_end() and self._current() != "\n":
                    self._advance()
            else:
                return

    def _is_at_end(self) -> bool:
        return self._current_offset >= len(self._source)

    def _current(self) -> str:
        return "\0" if self._is_at_end() else self._source[self._current_offset]

    def _advance(self) -> str:
        result: Final = self._current()
        if self._is_at_end():
            return result
        self._current_offset += 1
        return result

    def _peek(self, offset: int = 1) -> str:
        """Look ahead at the character at current position + offset without advancing."""
        peek_offset: Final = self._current_offset + offset
        return "\0" if peek_offset >= len(self._source) else self._source[peek_offset]
