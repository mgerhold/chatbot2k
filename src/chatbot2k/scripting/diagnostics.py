"""Diagnostics: the one error type shared by the lexer, parser, checker, editor, block editor and converter."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Optional
from typing import final

from chatbot2k.scripting.source import Position
from chatbot2k.scripting.source import Span


@final
class DiagnosticCode(StrEnum):
    """Stable identifiers of diagnostics (for tests, documentation and the editor), grouped by phase."""

    # Lexer.
    INVALID_CHARACTER = "lex.invalid-character"
    UNKNOWN_OPERATOR = "lex.unknown-operator"
    UNTERMINATED_BLOCK_COMMENT = "lex.unterminated-block-comment"
    UNTERMINATED_STRING = "lex.unterminated-string"
    LINE_BREAK_IN_STRING = "lex.line-break-in-string"
    INVALID_ESCAPE = "lex.invalid-escape"
    STRAY_CLOSING_BRACE = "lex.stray-closing-brace"
    EMPTY_INTERPOLATION = "lex.empty-interpolation"
    INVALID_NUMBER = "lex.invalid-number"
    INVALID_DURATION = "lex.invalid-duration"


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Diagnostic:
    """An error in a script, located by its start (`line`, `column`) and its exclusive `end`.

    Lines and columns start at 1 and count code points. `suggestion`, if present, is replacement text for the whole
    located range (e.g. `}}` for a stray `}`), so an editor can offer it as a fix.
    """

    code: DiagnosticCode
    message: str
    line: int
    column: int
    end: Position
    suggestion: Optional[str] = None

    @staticmethod
    def at(code: DiagnosticCode, message: str, span: Span, suggestion: Optional[str] = None) -> "Diagnostic":
        return Diagnostic(
            code=code,
            message=message,
            line=span.start.line,
            column=span.start.column,
            end=span.end,
            suggestion=suggestion,
        )

    @property
    def start(self) -> Position:
        return Position(line=self.line, column=self.column)
