"""The lexer of the scripting language (spec §2, "Lexical structure").

`tokenize()` turns source text into tokens and diagnostics. It never raises for errors in the script: it reports a
diagnostic, recovers and goes on, so the parser can report further errors.

Normal strings are split into several tokens, so interpolations can hold any expression:

    "Hi {user}!"  ->  STRING_START  STRING_TEXT("Hi ")  INTERPOLATION_START  IDENTIFIER(user)  INTERPOLATION_END
                      STRING_TEXT("!")  STRING_END

`STRING_TEXT` tokens carry the text with escapes and `{{`/`}}` resolved; an empty text part produces no token. A debug
interpolation (`{entry:?}`) has a `DEBUG_FORMAT` token right before its `INTERPOLATION_END`. Inside an interpolation
the lexer reads ordinary tokens (with whitespace, line breaks and comments) until the `}` that matches its `{`.

Comments are kept as trivia: each token carries the comments that precede it (`leading_trivia`); comments at the end
of the source belong to the `END_OF_INPUT` token. Whitespace isn't kept, since the printer lays code out itself.

Contextual keywords (`as`, `parse`, `store`, `per`, `signal`) are lexed as identifiers; the parser decides by position.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from enum import auto
from typing import Final
from typing import NamedTuple
from typing import Optional
from typing import final

from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.diagnostics import DiagnosticCode
from chatbot2k.scripting.source import Source
from chatbot2k.scripting.source import Span


@final
class TokenKind(Enum):
    IDENTIFIER = auto()

    # Literals.
    INT = auto()
    FLOAT = auto()
    DURATION = auto()
    RAW_STRING = auto()
    STRING_START = auto()
    STRING_TEXT = auto()
    STRING_END = auto()
    INTERPOLATION_START = auto()
    INTERPOLATION_END = auto()
    DEBUG_FORMAT = auto()  # `:?` right before the `}` that ends an interpolation.

    # Reserved keywords.
    AND = auto()
    BREAK = auto()
    CONST = auto()
    CONTINUE = auto()
    ELSE = auto()
    ENUM = auto()
    EXPORT = auto()
    FALSE = auto()
    FOR = auto()
    FUNCTION = auto()
    IF = auto()
    IMPORT = auto()
    IN = auto()
    LET = auto()
    MATCH = auto()
    MUTABLE = auto()
    NONE = auto()
    NOT = auto()
    OR = auto()
    RECORD = auto()
    RETURN = auto()
    SPAWN = auto()
    TRUE = auto()
    WHILE = auto()

    # Punctuation and operators.
    LEFT_BRACE = auto()  # {
    RIGHT_BRACE = auto()  # }
    LEFT_PARENTHESIS = auto()  # (
    RIGHT_PARENTHESIS = auto()  # )
    LEFT_BRACKET = auto()  # [
    RIGHT_BRACKET = auto()  # ]
    COMMA = auto()  # ,
    SEMICOLON = auto()  # ;
    COLON = auto()  # :
    COLON_COLON = auto()  # ::
    DOT = auto()  # .
    EQUALS = auto()  # =
    TILDE_ARROW = auto()  # ~>
    FAT_ARROW = auto()  # =>
    PIPE = auto()  # |
    DOT_DOT = auto()  # ..
    DOT_DOT_LESS = auto()  # ..<
    DOT_DOT_EQUALS = auto()  # ..=
    PLUS = auto()  # +
    MINUS = auto()  # -
    STAR = auto()  # *
    SLASH = auto()  # /
    PERCENT = auto()  # %
    EQUALS_EQUALS = auto()  # ==
    BANG_EQUALS = auto()  # !=
    LESS = auto()  # <
    LESS_EQUALS = auto()  # <=
    GREATER = auto()  # >
    GREATER_EQUALS = auto()  # >=
    QUESTION_QUESTION = auto()  # ??
    QUESTION_DOT = auto()  # ?.
    QUESTION = auto()  # ?
    PLUS_EQUALS = auto()  # +=
    MINUS_EQUALS = auto()  # -=
    STAR_EQUALS = auto()  # *=
    SLASH_EQUALS = auto()  # /=
    PERCENT_EQUALS = auto()  # %=

    END_OF_INPUT = auto()


RESERVED_KEYWORDS: Final[Mapping[str, TokenKind]] = {
    "and": TokenKind.AND,
    "break": TokenKind.BREAK,
    "const": TokenKind.CONST,
    "continue": TokenKind.CONTINUE,
    "else": TokenKind.ELSE,
    "enum": TokenKind.ENUM,
    "export": TokenKind.EXPORT,
    "false": TokenKind.FALSE,
    "for": TokenKind.FOR,
    "function": TokenKind.FUNCTION,
    "if": TokenKind.IF,
    "import": TokenKind.IMPORT,
    "in": TokenKind.IN,
    "let": TokenKind.LET,
    "match": TokenKind.MATCH,
    "mutable": TokenKind.MUTABLE,
    "none": TokenKind.NONE,
    "not": TokenKind.NOT,
    "or": TokenKind.OR,
    "record": TokenKind.RECORD,
    "return": TokenKind.RETURN,
    "spawn": TokenKind.SPAWN,
    "true": TokenKind.TRUE,
    "while": TokenKind.WHILE,
}

# Keywords only in certain positions (spec §2.4); elsewhere they are ordinary identifiers.
CONTEXTUAL_KEYWORDS: Final = frozenset({"as", "parse", "store", "per", "signal"})

# Milliseconds per duration unit (spec §2.6).
DURATION_UNITS: Final[Mapping[str, int]] = {"ms": 1, "s": 1_000, "m": 60_000, "h": 3_600_000}

# Longest first, so `..<` wins over `..` and `.`.
_PUNCTUATION: Final[tuple[tuple[str, TokenKind], ...]] = (
    ("..<", TokenKind.DOT_DOT_LESS),
    ("..=", TokenKind.DOT_DOT_EQUALS),
    ("::", TokenKind.COLON_COLON),
    ("~>", TokenKind.TILDE_ARROW),
    ("=>", TokenKind.FAT_ARROW),
    ("..", TokenKind.DOT_DOT),
    ("==", TokenKind.EQUALS_EQUALS),
    ("!=", TokenKind.BANG_EQUALS),
    ("<=", TokenKind.LESS_EQUALS),
    (">=", TokenKind.GREATER_EQUALS),
    ("??", TokenKind.QUESTION_QUESTION),
    ("?.", TokenKind.QUESTION_DOT),
    ("+=", TokenKind.PLUS_EQUALS),
    ("-=", TokenKind.MINUS_EQUALS),
    ("*=", TokenKind.STAR_EQUALS),
    ("/=", TokenKind.SLASH_EQUALS),
    ("%=", TokenKind.PERCENT_EQUALS),
    ("{", TokenKind.LEFT_BRACE),
    ("}", TokenKind.RIGHT_BRACE),
    ("(", TokenKind.LEFT_PARENTHESIS),
    (")", TokenKind.RIGHT_PARENTHESIS),
    ("[", TokenKind.LEFT_BRACKET),
    ("]", TokenKind.RIGHT_BRACKET),
    (",", TokenKind.COMMA),
    (";", TokenKind.SEMICOLON),
    (":", TokenKind.COLON),
    (".", TokenKind.DOT),
    ("=", TokenKind.EQUALS),
    ("|", TokenKind.PIPE),
    ("+", TokenKind.PLUS),
    ("-", TokenKind.MINUS),
    ("*", TokenKind.STAR),
    ("/", TokenKind.SLASH),
    ("%", TokenKind.PERCENT),
    ("<", TokenKind.LESS),
    (">", TokenKind.GREATER),
    ("?", TokenKind.QUESTION),
)

_SIMPLE_ESCAPES: Final[Mapping[str, str]] = {
    "n": "\n",
    "t": "\t",
    "r": "\r",
    "0": "\0",
    "\\": "\\",
    '"': '"',
    "'": "'",
}

_ESCAPE_LIST: Final = "`\\n`, `\\t`, `\\r`, `\\0`, `\\\\`, `\\\"`, `\\'` and `\\u{…}`"
_DIGITS: Final = frozenset("0123456789")
_HEX_DIGITS: Final = frozenset("0123456789abcdefABCDEF")
_LETTERS: Final = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")
_IDENTIFIER_START: Final = _LETTERS | {"_"}
_IDENTIFIER_CONTINUE: Final = _IDENTIFIER_START | _DIGITS
_LINE_BREAKS: Final = frozenset({"\n", "\r"})
_BLANKS: Final = frozenset({" ", "\t"})
_MAX_UNICODE_ESCAPE_DIGITS: Final = 6


@final
class TriviaKind(Enum):
    LINE_COMMENT = auto()  # `// …` up to (not including) the line break.
    BLOCK_COMMENT = auto()  # `/* … */`, nesting.


@final
@dataclass(frozen=True, slots=True)
class Trivia:
    kind: TriviaKind
    text: str  # Including the comment delimiters.
    span: Span


@final
class DurationValue(NamedTuple):
    amount: int
    unit: str  # One of `DURATION_UNITS`.

    @property
    def milliseconds(self) -> int:
        return self.amount * DURATION_UNITS[self.unit]


type TokenValue = int | float | str | DurationValue | None


@final
@dataclass(frozen=True, slots=True)
class Token:
    """A token. `value` is the `int`, `float` or `DurationValue` of a number, the `str` of a `RAW_STRING` or
    `STRING_TEXT` (escapes resolved), and `None` for every other kind."""

    kind: TokenKind
    lexeme: str
    span: Span
    value: TokenValue = None
    leading_trivia: tuple[Trivia, ...] = ()

    def is_contextual_keyword(self, word: str) -> bool:
        """Whether this is the identifier `word`, one of `CONTEXTUAL_KEYWORDS`."""
        return self.kind is TokenKind.IDENTIFIER and self.lexeme == word


@final
class LexResult(NamedTuple):
    tokens: tuple[Token, ...]  # Always ends with an `END_OF_INPUT` token.
    diagnostics: tuple[Diagnostic, ...]


def tokenize(source: Source | str) -> LexResult:
    return _Lexer(source if isinstance(source, Source) else Source(source)).run()


@final
class _Lexer:
    def __init__(self, source: Source) -> None:
        self._source: Final = source
        self._text: Final = source.text
        self._offset = 0
        self._tokens: Final[list[Token]] = []
        self._diagnostics: Final[list[Diagnostic]] = []
        self._pending_trivia: Final[list[Trivia]] = []

    def run(self) -> LexResult:
        self._lex_code(in_interpolation=False)
        self._emit(TokenKind.END_OF_INPUT, self._offset)
        return LexResult(tokens=tuple(self._tokens), diagnostics=tuple(self._diagnostics))

    # Code.

    def _lex_code(self, *, in_interpolation: bool) -> None:
        """Lex ordinary tokens until the end of the source or, in an interpolation, until the `}` that ends it
        (which is left for the caller)."""
        depth = 0
        while True:
            self._skip_whitespace_and_comments()
            if self._is_at_end():
                return
            char = self._current()
            if in_interpolation and depth == 0:
                if char == "}":
                    return
                if char == ":" and self._peek(1) == "?" and self._peek(2) == "}":
                    start = self._offset
                    self._offset += 2
                    self._emit(TokenKind.DEBUG_FORMAT, start)
                    continue
            if char == '"':
                self._lex_string()
            elif char == "'":
                self._lex_raw_string()
            elif char in _DIGITS:
                self._lex_number()
            elif char in _IDENTIFIER_START:
                self._lex_word()
            elif char == "." and self._peek(1) in _DIGITS:
                self._lex_float_without_integer_part()
            else:
                kind = self._lex_punctuation()
                if kind is TokenKind.LEFT_BRACE:
                    depth += 1
                elif kind is TokenKind.RIGHT_BRACE and depth > 0:
                    depth -= 1

    def _skip_whitespace_and_comments(self) -> None:
        while not self._is_at_end():
            char = self._current()
            if char in _BLANKS or char in _LINE_BREAKS:
                self._offset += 1
            elif char == "/" and self._peek(1) == "/":
                start = self._offset
                while not self._is_at_end() and self._current() not in _LINE_BREAKS:
                    self._offset += 1
                self._add_trivia(TriviaKind.LINE_COMMENT, start)
            elif char == "/" and self._peek(1) == "*":
                self._skip_block_comment()
            else:
                return

    def _skip_block_comment(self) -> None:
        start: Final = self._offset
        self._offset += 2
        depth = 1
        while depth > 0:
            if self._is_at_end():
                self._error(
                    DiagnosticCode.UNTERMINATED_BLOCK_COMMENT,
                    "unterminated block comment: add a closing `*/` (block comments nest)",
                    start,
                    start + 2,
                )
                break
            if self._current() == "/" and self._peek(1) == "*":
                depth += 1
                self._offset += 2
            elif self._current() == "*" and self._peek(1) == "/":
                depth -= 1
                self._offset += 2
            else:
                self._offset += 1
        self._add_trivia(TriviaKind.BLOCK_COMMENT, start)

    def _lex_word(self) -> None:
        start: Final = self._offset
        while self._current() in _IDENTIFIER_CONTINUE:
            self._offset += 1
        if self._current_is_non_ascii_word_character():
            # Report `café` as one bad identifier instead of `caf` and a stray `é`.
            while self._current() in _IDENTIFIER_CONTINUE or self._current_is_non_ascii_word_character():
                self._offset += 1
            self._error(
                DiagnosticCode.INVALID_CHARACTER,
                f"identifiers are ASCII: `{self._text[start : self._offset]}` contains other letters",
                start,
                self._offset,
            )
        self._emit(RESERVED_KEYWORDS.get(self._text[start : self._offset], TokenKind.IDENTIFIER), start)

    def _lex_punctuation(self) -> Optional[TokenKind]:
        start: Final = self._offset
        for lexeme, kind in _PUNCTUATION:
            if self._text.startswith(lexeme, start):
                self._offset += len(lexeme)
                self._emit(kind, start)
                return kind
        char: Final = self._current()
        if char == "!":
            self._offset += 1
            self._error(
                DiagnosticCode.UNKNOWN_OPERATOR, "there is no `!` operator: write `not`", start, start + 1, "not"
            )
            self._emit(TokenKind.NOT, start)
            return TokenKind.NOT
        if char == "&" and self._peek(1) == "&":
            self._offset += 2
            self._error(
                DiagnosticCode.UNKNOWN_OPERATOR, "there is no `&&` operator: write `and`", start, start + 2, "and"
            )
            self._emit(TokenKind.AND, start)
            return TokenKind.AND
        self._offset += 1
        if char == "~":
            message = "`~` only appears in the return type arrow `~>`"
        elif char.isprintable() and not char.isspace():
            message = f"unexpected character `{char}`"
        else:
            message = f"unexpected character U+{ord(char):04X}"
        if not char.isascii():
            message += " (outside of strings and comments, scripts are ASCII)"
        self._error(DiagnosticCode.INVALID_CHARACTER, message, start, start + 1)
        return None

    # Numbers and durations.

    def _lex_number(self) -> None:
        start: Final = self._offset
        integer_part: Final = self._consume_digits_and_underscores()
        is_float = False
        fraction = ""
        problem: Optional[tuple[str, Optional[str]]] = None

        if self._current() == "." and self._peek(1) in _DIGITS:
            is_float = True
            self._offset += 1
            fraction = self._consume_digits_and_underscores()
        elif self._current() == "." and self._peek(1) != "." and self._peek(1) not in _IDENTIFIER_START:
            # `1.` alone. `1..=3` is a range and `1.max(2)` a method call on the Int.
            is_float = True
            self._offset += 1
            problem = (
                f"`{integer_part}.` needs digits after the `.`: write `{integer_part}.0`",
                f"{integer_part}.0",
            )

        literal_end: Final = self._offset
        if self._current() in {"e", "E"} and self._has_exponent_after_e():
            self._lex_exponent_error(start, literal_end)
            return
        while self._current() in _IDENTIFIER_CONTINUE:
            self._offset += 1
        suffix: Final = self._text[literal_end : self._offset]
        literal: Final = self._text[start:literal_end]
        digits_only: Final = literal.replace("_", "")

        if problem is None:
            problem = self._check_digit_groups(integer_part, fraction)
        if problem is not None:
            # The located range includes the suffix, so a suggestion keeps a duration unit.
            message, suggestion = problem
            if suggestion is not None and suffix and suffix not in DURATION_UNITS:
                suggestion = None
            self._error(
                DiagnosticCode.INVALID_NUMBER,
                message,
                start,
                self._offset,
                None if suggestion is None else suggestion + suffix,
            )
            problem_reported = True
        else:
            problem_reported = False

        if is_float:
            value = float(digits_only if not digits_only.endswith(".") else digits_only + "0")
            if suffix in DURATION_UNITS:
                milliseconds = value * DURATION_UNITS[suffix]
                suggestion = f"{round(milliseconds)}ms" if milliseconds == round(milliseconds) else None
                if not problem_reported:
                    self._error(
                        DiagnosticCode.INVALID_DURATION,
                        "durations are whole numbers"
                        + (f": write `{suggestion}`" if suggestion is not None else " of `ms`, `s`, `m` or `h`"),
                        start,
                        self._offset,
                        suggestion,
                    )
                self._emit(TokenKind.DURATION, start, DurationValue(round(milliseconds), "ms"))
                return
            if suffix and not problem_reported:
                self._error(
                    DiagnosticCode.INVALID_NUMBER,
                    f"unexpected `{suffix}` after the number `{literal}`",
                    start,
                    self._offset,
                )
            self._emit(TokenKind.FLOAT, start, value)
            return

        amount: Final = int(digits_only)
        if suffix in DURATION_UNITS:
            self._emit(TokenKind.DURATION, start, DurationValue(amount, suffix))
            return
        if suffix and not problem_reported:
            if digits_only == "0" and suffix[0] in {"x", "X", "b", "B", "o", "O"}:
                self._error(
                    DiagnosticCode.INVALID_NUMBER,
                    "there are no hexadecimal, binary or octal literals: write a decimal number",
                    start,
                    self._offset,
                )
            else:
                self._error(
                    DiagnosticCode.INVALID_DURATION,
                    f"unknown duration unit `{suffix}`: the units are `ms`, `s`, `m` and `h`",
                    start,
                    self._offset,
                )
        self._emit(TokenKind.INT, start, amount)

    def _has_exponent_after_e(self) -> bool:
        """Whether the `e`/`E` at the current position starts an exponent like `e3`, `e-3` or `E+6`."""
        return self._peek(1) in _DIGITS or (self._peek(1) in {"+", "-"} and self._peek(2) in _DIGITS)

    def _lex_exponent_error(self, start: int, mantissa_end: int) -> None:
        # `1.0e-3`, `2.5E6`, `1e3`: report them as one token, with the plain decimal number as suggestion.
        self._offset += 2 if self._peek(1) in {"+", "-"} else 1
        self._consume_digits_and_underscores()
        exponent_end: Final = self._offset
        while self._current() in _IDENTIFIER_CONTINUE:
            self._offset += 1
        number: Final = Decimal(self._text[start:exponent_end].replace("_", ""))
        is_float: Final = "." in self._text[start:mantissa_end] or number != number.to_integral_value()
        plain = f"{number.normalize():f}"
        if is_float and "." not in plain:
            plain += ".0"
        suggestion: Final = plain if self._offset == exponent_end else None
        self._error(
            DiagnosticCode.INVALID_NUMBER,
            "there is no exponent notation" + (f": write `{plain}`" if suggestion is not None else ""),
            start,
            self._offset,
            suggestion,
        )
        if is_float:
            self._emit(TokenKind.FLOAT, start, float(number))
        else:
            self._emit(TokenKind.INT, start, int(number))

    def _lex_float_without_integer_part(self) -> None:
        # `.5`: report it, and lex it as the float it was meant to be.
        start: Final = self._offset
        self._offset += 1
        self._consume_digits_and_underscores()
        fraction: Final = self._text[start : self._offset]
        self._error(
            DiagnosticCode.INVALID_NUMBER,
            f"`{fraction}` needs digits before the `.`: write `0{fraction}`",
            start,
            self._offset,
            f"0{fraction}",
        )
        self._emit(TokenKind.FLOAT, start, float("0" + fraction.replace("_", "")))

    def _consume_digits_and_underscores(self) -> str:
        start: Final = self._offset
        while self._current() in _DIGITS or self._current() == "_":
            self._offset += 1
        return self._text[start : self._offset]

    @staticmethod
    def _check_digit_groups(integer_part: str, fraction: str) -> Optional[tuple[str, Optional[str]]]:
        """The message and suggestion for a misplaced `_` or a leading zero, if there is one.

        `fraction` is the part after the `.` of a Float (empty for an Int); both parts follow the Int rules."""
        separator: Final = "." if fraction else ""
        for group in (integer_part, fraction):
            if "__" in group or group.startswith("_") or group.endswith("_"):
                return (
                    "`_` may only separate digits: one `_` between two digits",
                    integer_part.replace("_", "") + separator + fraction.replace("_", ""),
                )
        if len(integer_part) > 1 and integer_part.startswith("0"):
            corrected = (integer_part.replace("_", "").lstrip("0") or "0") + separator + fraction
            return (f"numbers can't have leading zeros: write `{corrected}`", corrected)
        return None

    # Strings.

    def _lex_string(self) -> None:
        string_start: Final = self._offset
        self._offset += 1
        self._emit(TokenKind.STRING_START, string_start)
        text_start = self._offset
        parts: list[str] = []

        def flush_text() -> None:
            if self._offset > text_start:
                self._emit(TokenKind.STRING_TEXT, text_start, "".join(parts))
            parts.clear()

        while True:
            if self._is_at_end():
                flush_text()
                self._report_unterminated_string(string_start)
                self._emit(TokenKind.STRING_END, self._offset)
                return
            char = self._current()
            if char in _LINE_BREAKS:
                flush_text()
                break_length = 2 if self._text.startswith("\r\n", self._offset) else 1
                self._error(
                    DiagnosticCode.LINE_BREAK_IN_STRING,
                    "a string can't contain a line break: write `\\n` instead, or close the string with `\"`",
                    self._offset,
                    self._offset + break_length,
                    "\\n",
                )
                self._emit(TokenKind.STRING_END, self._offset)
                return
            if char == '"':
                flush_text()
                self._offset += 1
                self._emit(TokenKind.STRING_END, self._offset - 1)
                return
            if char == "\\":
                parts.append(self._lex_escape())
            elif char == "{" and self._peek(1) == "{":
                parts.append("{")
                self._offset += 2
            elif char == "{":
                flush_text()
                if not self._lex_interpolation():
                    self._report_unterminated_string(string_start)
                    self._emit(TokenKind.STRING_END, self._offset)
                    return
                text_start = self._offset
            elif char == "}" and self._peek(1) == "}":
                parts.append("}")
                self._offset += 2
            elif char == "}":
                self._error(
                    DiagnosticCode.STRAY_CLOSING_BRACE,
                    "a single `}` in a string must close an interpolation: write `}}` for a literal `}`",
                    self._offset,
                    self._offset + 1,
                    "}}",
                )
                parts.append("}")
                self._offset += 1
            else:
                parts.append(char)
                self._offset += 1

    def _lex_interpolation(self) -> bool:
        """Lex `{ … }` inside a normal string; `False` if the source ends before the closing `}`."""
        brace_start: Final = self._offset
        self._offset += 1
        self._emit(TokenKind.INTERPOLATION_START, brace_start)
        first_inner_token: Final = len(self._tokens)
        self._lex_code(in_interpolation=True)
        if self._is_at_end():
            self._emit(TokenKind.INTERPOLATION_END, self._offset)
            return False
        inner_kinds: Final = [token.kind for token in self._tokens[first_inner_token:]]
        if inner_kinds in ([], [TokenKind.DEBUG_FORMAT]):
            self._error(
                DiagnosticCode.EMPTY_INTERPOLATION,
                "empty interpolation: put an expression between `{` and `}`, or write `{{` for a literal `{`",
                brace_start,
                self._offset + 1,
            )
        self._offset += 1
        self._emit(TokenKind.INTERPOLATION_END, self._offset - 1)
        return True

    def _lex_escape(self) -> str:
        """Lex an escape sequence starting at `\\` and return the text it stands for."""
        start: Final = self._offset
        self._offset += 1
        if self._is_at_end() or self._current() in _LINE_BREAKS:
            self._error(DiagnosticCode.INVALID_ESCAPE, "`\\` must be followed by an escape character", start, start + 1)
            return ""
        char: Final = self._current()
        self._offset += 1
        simple: Final = _SIMPLE_ESCAPES.get(char)
        if simple is not None:
            return simple
        if char == "u":
            return self._lex_unicode_escape(start)
        if char in {"{", "}"}:
            message = f"`\\{char}` isn't an escape: write `{char}{char}` for a literal `{char}`"
            suggestion: Optional[str] = char * 2
        else:
            message = f"unknown escape `\\{char}`: the escapes are {_ESCAPE_LIST}"
            suggestion = None
        self._error(DiagnosticCode.INVALID_ESCAPE, message, start, self._offset, suggestion)
        return char

    def _lex_unicode_escape(self, start: int) -> str:
        if self._current() != "{":
            self._error(
                DiagnosticCode.INVALID_ESCAPE,
                "a Unicode escape is written `\\u{…}` with 1 to 6 hex digits, e.g. `\\u{1F600}`",
                start,
                self._offset,
            )
            return ""
        self._offset += 1
        digits_start: Final = self._offset
        while self._current() in _HEX_DIGITS:
            self._offset += 1
        digits: Final = self._text[digits_start : self._offset]
        if self._current() != "}" or not 1 <= len(digits) <= _MAX_UNICODE_ESCAPE_DIGITS:
            # Skip the rest of a malformed escape like `\u{12G}` up to its `}`, so it's reported once.
            while self._current().isascii() and self._current().isalnum():
                self._offset += 1
            if self._current() == "}":
                self._offset += 1
            self._error(
                DiagnosticCode.INVALID_ESCAPE,
                "a Unicode escape is written `\\u{…}` with 1 to 6 hex digits, e.g. `\\u{1F600}`",
                start,
                self._offset,
            )
            return ""
        self._offset += 1
        code_point: Final = int(digits, 16)
        if code_point > 0x10FFFF or 0xD800 <= code_point <= 0xDFFF:
            self._error(
                DiagnosticCode.INVALID_ESCAPE,
                f"`\\u{{{digits}}}` isn't a Unicode scalar value (U+0000 to U+D7FF or U+E000 to U+10FFFF)",
                start,
                self._offset,
            )
            return ""
        return chr(code_point)

    def _lex_raw_string(self) -> None:
        start: Final = self._offset
        self._offset += 1
        while True:
            if self._is_at_end():
                self._error(
                    DiagnosticCode.UNTERMINATED_STRING,
                    "unterminated raw string: add a closing `'`",
                    start,
                    start + 1,
                )
                self._emit(TokenKind.RAW_STRING, start, self._text[start + 1 : self._offset])
                return
            char = self._current()
            if char in _LINE_BREAKS:
                break_length = 2 if self._text.startswith("\r\n", self._offset) else 1
                self._error(
                    DiagnosticCode.LINE_BREAK_IN_STRING,
                    "a raw string can't contain a line break: close it with `'`, or use a normal string with `\\n`",
                    self._offset,
                    self._offset + break_length,
                )
                self._emit(TokenKind.RAW_STRING, start, self._text[start + 1 : self._offset])
                return
            if char == "'":
                self._offset += 1
                self._emit(TokenKind.RAW_STRING, start, self._text[start + 1 : self._offset - 1])
                return
            self._offset += 1

    def _report_unterminated_string(self, string_start: int) -> None:
        self._error(
            DiagnosticCode.UNTERMINATED_STRING,
            'unterminated string: add a closing `"`',
            string_start,
            string_start + 1,
        )

    # Helpers.

    def _is_at_end(self) -> bool:
        return self._offset >= len(self._text)

    def _current(self) -> str:
        """The current code point, or `""` at the end."""
        return self._peek(0)

    def _peek(self, distance: int) -> str:
        offset: Final = self._offset + distance
        return self._text[offset] if offset < len(self._text) else ""

    def _current_is_non_ascii_word_character(self) -> bool:
        char: Final = self._current()
        return char != "" and not char.isascii() and (char.isalnum() or char == "_")

    def _emit(self, kind: TokenKind, start: int, value: TokenValue = None) -> None:
        self._tokens.append(
            Token(
                kind=kind,
                lexeme=self._text[start : self._offset],
                span=self._source.span(start, self._offset),
                value=value,
                leading_trivia=tuple(self._pending_trivia),
            )
        )
        self._pending_trivia.clear()

    def _add_trivia(self, kind: TriviaKind, start: int) -> None:
        self._pending_trivia.append(
            Trivia(kind=kind, text=self._text[start : self._offset], span=self._source.span(start, self._offset))
        )

    def _error(
        self, code: DiagnosticCode, message: str, start: int, end: int, suggestion: Optional[str] = None
    ) -> None:
        self._diagnostics.append(Diagnostic.at(code, message, self._source.span(start, end), suggestion))
