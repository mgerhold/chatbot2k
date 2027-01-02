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

    # Parser.
    UNEXPECTED_TOKEN = "parse.unexpected-token"  # noqa: S105 (not a password)
    MISSING_SEMICOLON = "parse.missing-semicolon"
    STRAY_SEMICOLON = "parse.stray-semicolon"
    UNCLOSED_DELIMITER = "parse.unclosed-delimiter"
    TOP_LEVEL_CODE = "parse.top-level-code"
    EXPORTED_IMPORT = "parse.exported-import"
    EMPTY_ENUM = "parse.empty-enum"
    INVALID_BOUNDED_TYPE = "parse.invalid-bounded-type"
    MUTABLE_PATTERN = "parse.mutable-pattern"
    NOT_A_STATEMENT = "parse.not-a-statement"
    INVALID_ASSIGNMENT_TARGET = "parse.invalid-assignment-target"
    SPAWN_WITHOUT_CALL = "parse.spawn-without-call"
    CHAINED_OPERATOR = "parse.chained-operator"
    RECORD_LITERAL_IN_CONDITION = "parse.record-literal-in-condition"
    EMPTY_MATCH = "parse.empty-match"
    MATCH_GUARD = "parse.match-guard"
    INVALID_PATTERN = "parse.invalid-pattern"
    UNQUALIFIED_VARIANT = "parse.unqualified-variant"
    BINDING_IN_ALTERNATIVE = "parse.binding-in-alternative"
    INVALID_LET_TARGET = "parse.invalid-let-target"

    # Checker: names, scopes and declarations.
    INVALID_NAME = "check.invalid-name"
    RESERVED_NAME = "check.reserved-name"
    DUPLICATE_DECLARATION = "check.duplicate-declaration"
    DUPLICATE_BINDING = "check.duplicate-binding"
    UNKNOWN_NAME = "check.unknown-name"
    UNKNOWN_TYPE = "check.unknown-type"
    UNKNOWN_LIBRARY = "check.unknown-library"
    WILDCARD_READ = "check.wildcard-read"
    WRONG_TYPE_ARGUMENTS = "check.wrong-type-arguments"
    NESTED_OPTION = "check.nested-option"
    INVALID_MAP_KEY = "check.invalid-map-key"
    UNBUILDABLE_TYPE = "check.unbuildable-type"
    INITIALIZER_CYCLE = "check.initializer-cycle"
    DUPLICATE_IMPORT = "check.duplicate-import"
    IMPORT_FAILED = "check.import-failed"
    EXPORT_IN_SCRIPT = "check.export-in-script"
    PRIVATE_TYPE_IN_EXPORT = "check.private-type-in-export"

    # Checker: expressions.
    TYPE_MISMATCH = "check.type-mismatch"
    NEEDS_EXPECTED_TYPE = "check.needs-expected-type"
    NEEDLESS_SOME = "check.needless-some"
    NEEDLESS_CAST = "check.needless-cast"
    INVALID_CAST = "check.invalid-cast"
    INVALID_PARSE_TARGET = "check.invalid-parse-target"
    INVALID_OPERANDS = "check.invalid-operands"
    ARM_TYPES = "check.arm-types"
    NOT_TEXT_LIKE = "check.not-text-like"
    NO_VALUE = "check.no-value"
    NOT_A_VALUE = "check.not-a-value"
    NOT_CALLABLE = "check.not-callable"
    NOT_OPTIONAL = "check.not-optional"
    OPTIONAL_ACCESS = "check.optional-access"
    UNKNOWN_FIELD = "check.unknown-field"
    MISSING_FIELD = "check.missing-field"
    DUPLICATE_FIELD = "check.duplicate-field"
    UNKNOWN_VARIANT = "check.unknown-variant"
    UNKNOWN_METHOD = "check.unknown-method"
    NOT_CONSTRUCTIBLE = "check.not-constructible"
    VARIANT_DATA = "check.variant-data"
    WRONG_ARGUMENT_COUNT = "check.wrong-argument-count"
    TYPE_BOUND = "check.type-bound"
    MISPLACED_LAMBDA = "check.misplaced-lambda"
    LAMBDA_PARAMETERS = "check.lambda-parameters"
    NOT_INDEXABLE = "check.not-indexable"
    NOT_ITERABLE = "check.not-iterable"
    PATTERN_TYPE = "check.pattern-type"
    UNKNOWN_MANAGED_NAME = "check.unknown-managed-name"
    ASSET_NAME_NOT_ID = "check.asset-name-not-id"

    # Checker: statements, calls and `main`.
    NOT_ASSIGNABLE = "check.not-assignable"
    MISPLACED_JUMP = "check.misplaced-jump"
    RETURN_VALUE = "check.return-value"
    UNREACHABLE_CODE = "check.unreachable-code"
    MISSING_RETURN = "check.missing-return"
    NOT_A_STORE_PLACE = "check.not-a-store-place"
    INVALID_SPAWN = "check.invalid-spawn"
    UNKNOWN_SCRIPT = "check.unknown-script"
    ARGUMENT_OUT_OF_BOUNDS = "check.argument-out-of-bounds"
    MAIN_CALLED = "check.main-called"
    MISSING_MAIN = "check.missing-main"
    MAIN_IN_LIBRARY = "check.main-in-library"
    MAIN_SIGNATURE = "check.main-signature"
    INVALID_ARGUMENT_TYPE = "check.invalid-argument-type"
    MISPLACED_BOUNDED_TYPE = "check.misplaced-bounded-type"
    INVALID_BOUND = "check.invalid-bound"
    CONFLICTING_TRIGGERS = "check.conflicting-triggers"

    # Checker: patterns, unused names and results, purity and trigger rules.
    NON_EXHAUSTIVE_MATCH = "check.non-exhaustive-match"
    UNREACHABLE_PATTERN = "check.unreachable-pattern"
    REFUTABLE_LET = "check.refutable-let"
    UNUSED_NAME = "check.unused-name"
    NEVER_CHANGED = "check.never-changed"
    UNUSED_RESULT = "check.unused-result"
    IMPURE_LAMBDA = "check.impure-lambda"
    CONSTANT_INITIALIZER = "check.constant-initializer"
    NON_ATOMIC_STORE_ASSIGNMENT = "check.non-atomic-store-assignment"
    TRIGGER_NOT_ALLOWED = "check.trigger-not-allowed"
    OBS_NOT_ALLOWED = "check.obs-not-allowed"
    INVALID_REGEX = "check.invalid-regex"
    CHAT_PATTERN_TOO_LONG = "check.chat-pattern-too-long"
    # Role rules (#505).
    ONLY_IN_RULES = "check.only-in-rules"
    NOT_IN_RULES = "check.not-in-rules"
    ROLE_CYCLE = "check.role-cycle"

    # Compiler (when saving).
    INITIALIZER_FAILED = "compile.initializer-failed"
    NOT_SUPPORTED_YET = "compile.not-supported-yet"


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
