"""The parser of the scripting language (spec §3, "Grammar").

`parse()` turns source text into a `Script` and diagnostics (the lexer's and its own). It never raises for errors in the
script: after an error it skips to the next `;` or `}` (or, at the top level, to the next declaration) and goes on, so
one run reports several errors.

Declarations, statements and primaries are parsed by recursive descent. Binary and prefix operators are parsed by a
Pratt parser (`parse_expression`): each binary operator has a left and a right binding power derived from its level in
the precedence table (§3.8). Non-associative levels (comparisons, ranges) report a chained second operator; `??` is
right-associative; prefix operands bind like level 8, so the postfix operators (level 9) bind inside them.

Comments are attached to the tree after parsing (`comments.attach_comments`).
"""

from collections.abc import Callable
from collections.abc import Mapping
from typing import Final
from typing import NamedTuple
from typing import NoReturn
from typing import Optional
from typing import final

from chatbot2k.scripting import ast
from chatbot2k.scripting.comments import attach_comments
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.diagnostics import DiagnosticCode
from chatbot2k.scripting.lexer import DurationValue
from chatbot2k.scripting.lexer import Token
from chatbot2k.scripting.lexer import TokenKind
from chatbot2k.scripting.lexer import tokenize
from chatbot2k.scripting.source import Source
from chatbot2k.scripting.source import Span

K = TokenKind

_ASSIGN_OPERATORS: Final[Mapping[TokenKind, ast.AssignOperator]] = {
    K.EQUALS: ast.AssignOperator.ASSIGN,
    K.PLUS_EQUALS: ast.AssignOperator.ADD,
    K.MINUS_EQUALS: ast.AssignOperator.SUBTRACT,
    K.STAR_EQUALS: ast.AssignOperator.MULTIPLY,
    K.SLASH_EQUALS: ast.AssignOperator.DIVIDE,
    K.PERCENT_EQUALS: ast.AssignOperator.REMAINDER,
}

# Keywords that start a top-level declaration (besides the contextual `store` and `signal`).
_DECLARATION_KEYWORDS: Final = frozenset({K.FUNCTION, K.RECORD, K.ENUM, K.CONST, K.IMPORT, K.EXPORT})

# Keywords that start a statement and can't continue an expression: error recovery inside a block stops before them.
_STATEMENT_KEYWORDS: Final = frozenset({K.LET, K.FOR, K.WHILE, K.BREAK, K.CONTINUE, K.RETURN, K.SPAWN})

_OPENING: Final = frozenset({K.LEFT_BRACE, K.LEFT_PARENTHESIS, K.LEFT_BRACKET, K.INTERPOLATION_START})
_CLOSING: Final = frozenset({K.RIGHT_BRACE, K.RIGHT_PARENTHESIS, K.RIGHT_BRACKET, K.INTERPOLATION_END})

_BOUNDED_BASES: Final = frozenset({"Int", "Float"})

# The binary operators with their level in the precedence table (§3.8; 1 binds loosest). A level `n` operator has the
# left binding power `2 * n`; its right binding power is `2 * n + 1` (left-associative and non-associative levels) or
# `2 * n` (right-associative levels), so the operand on its right only takes operators that bind tighter (or, for
# right-associative levels, as tight).
_BINARY_OPERATORS: Final[Mapping[TokenKind, tuple[ast.BinaryOperator, int]]] = {
    K.OR: (ast.BinaryOperator.OR, 1),
    K.AND: (ast.BinaryOperator.AND, 2),
    K.EQUALS_EQUALS: (ast.BinaryOperator.EQUAL, 3),
    K.BANG_EQUALS: (ast.BinaryOperator.NOT_EQUAL, 3),
    K.LESS: (ast.BinaryOperator.LESS, 3),
    K.LESS_EQUALS: (ast.BinaryOperator.LESS_EQUAL, 3),
    K.GREATER: (ast.BinaryOperator.GREATER, 3),
    K.GREATER_EQUALS: (ast.BinaryOperator.GREATER_EQUAL, 3),
    K.DOT_DOT_LESS: (ast.BinaryOperator.RANGE_EXCLUSIVE, 4),
    K.DOT_DOT_EQUALS: (ast.BinaryOperator.RANGE_INCLUSIVE, 4),
    K.QUESTION_QUESTION: (ast.BinaryOperator.COALESCE, 5),
    K.PLUS: (ast.BinaryOperator.ADD, 6),
    K.MINUS: (ast.BinaryOperator.SUBTRACT, 6),
    K.STAR: (ast.BinaryOperator.MULTIPLY, 7),
    K.SLASH: (ast.BinaryOperator.DIVIDE, 7),
    K.PERCENT: (ast.BinaryOperator.REMAINDER, 7),
}
_BINARY_LEVELS: Final[Mapping[ast.BinaryOperator, int]] = dict(_BINARY_OPERATORS.values())
_COMPARISON_LEVEL: Final = 3
_NON_ASSOCIATIVE_LEVELS: Final = frozenset({_COMPARISON_LEVEL, 4})
_RIGHT_ASSOCIATIVE_LEVELS: Final = frozenset({5})

_UNARY_OPERATORS: Final[Mapping[TokenKind, ast.UnaryOperator]] = {
    K.MINUS: ast.UnaryOperator.NEGATE,
    K.NOT: ast.UnaryOperator.NOT,
}
# The binding power of a prefix operator's operand (level 8): above every binary operator.
_PREFIX_BP: Final = 2 * 8

_CAST_KINDS: Final[Mapping[str, ast.CastKind]] = {"as": ast.CastKind.AS, "parse": ast.CastKind.PARSE}

_DECLARATION_LIST: Final = "`function`, `record`, `enum`, `const`, `store`, `signal` or `import`"


@final
class ParseResult(NamedTuple):
    script: ast.Script
    diagnostics: tuple[Diagnostic, ...]  # The lexer's and the parser's, ordered by position.


def parse(source: Source | str) -> ParseResult:
    source_: Final = source if isinstance(source, Source) else Source(source)
    lexed: Final = tokenize(source_)
    parser: Final = _Parser(source_, lexed.tokens)
    script: Final = attach_comments(parser.parse_script(), lexed.tokens)
    diagnostics: Final = sorted((*lexed.diagnostics, *parser.diagnostics), key=lambda d: (d.line, d.column))
    return ParseResult(script=script, diagnostics=tuple(diagnostics))


@final
class ExpressionParseResult(NamedTuple):
    expression: Optional[ast.Expression]  # `None` if nothing could be parsed.
    diagnostics: tuple[Diagnostic, ...]  # The lexer's and the parser's, ordered by position.


def parse_expression(source: Source | str) -> ExpressionParseResult:
    """A source that is one expression and nothing else (a role rule, #505)."""
    source_: Final = source if isinstance(source, Source) else Source(source)
    lexed: Final = tokenize(source_)
    parser: Final = _Parser(source_, lexed.tokens)
    expression: Final = parser.parse_whole_expression()
    diagnostics: Final = sorted((*lexed.diagnostics, *parser.diagnostics), key=lambda d: (d.line, d.column))
    return ExpressionParseResult(expression=expression, diagnostics=tuple(diagnostics))


@final
class _Recover(Exception):
    """Unwinds to the enclosing statement or declaration after an error has been reported."""


@final
class _BlockValue(NamedTuple):
    """The trailing expression of a block (no `;` before the `}`)."""

    expression: ast.Expression


@final
class _Parser:
    def __init__(self, source: Source, tokens: tuple[Token, ...]) -> None:
        self._source: Final = source
        self._tokens: Final = list(tokens)
        self._index = 0
        self._previous: Token = tokens[0]
        self.diagnostics: Final[list[Diagnostic]] = []

    # Top level.

    def parse_script(self) -> ast.Script:
        items: Final[list[ast.TopItem]] = []
        while not self._at(K.END_OF_INPUT):
            start = self._index
            try:
                item = self._parse_top_item()
            except _Recover:
                self._synchronize_top_level(start)
                continue
            if item is not None:
                items.append(item)
        return ast.Script(items=tuple(items), span=self._source.span(0, len(self._source)))

    def parse_whole_expression(self) -> Optional[ast.Expression]:
        """One expression up to the end of the input (`parse_expression()`)."""
        try:
            expression: Final = self.parse_expression()
            if not self._at(K.END_OF_INPUT):
                self._fail(
                    DiagnosticCode.UNEXPECTED_TOKEN,
                    f"expected the end of the expression, found {_describe(self._current())}: a rule is one "
                    + "expression (combine conditions with `and` and `or`)",
                    self._current().span,
                )
        except _Recover:
            return None
        return expression

    def _parse_top_item(self) -> Optional[ast.TopItem]:
        token: Final = self._current()
        if token.kind is K.EXPORT:
            self._advance()
            if self._at(K.IMPORT):
                self._error(
                    DiagnosticCode.EXPORTED_IMPORT,
                    "imports can't be exported (they aren't passed on to importers): remove `export`",
                    self._span(token.span, self._current().span),
                    "import",
                )
                return self._parse_import()
            if not self._at_declaration_start():
                self._fail(
                    DiagnosticCode.UNEXPECTED_TOKEN,
                    f"expected a declaration after `export`, found {_describe(self._current())}",
                    self._current().span,
                )
            return self._parse_declaration(exported=True, start=token.span)
        if token.kind is K.IMPORT:
            return self._parse_import()
        if self._at_declaration_start():
            return self._parse_declaration(exported=False, start=token.span)
        if token.kind is K.SEMICOLON:
            self._advance()
            self._report_stray_semicolon(token)
            return None
        if token.kind in _CLOSING:
            self._advance()
            self._error(DiagnosticCode.UNEXPECTED_TOKEN, f"unmatched {_describe(token)}", token.span)
            return None
        if _starts_statement(token):
            self._fail(
                DiagnosticCode.TOP_LEVEL_CODE,
                "code isn't allowed at the top level: a script holds declarations only, put statements into a "
                + "function (e.g. `main`)",
                token.span,
            )
        self._fail(
            DiagnosticCode.UNEXPECTED_TOKEN,
            f"expected a declaration ({_DECLARATION_LIST}), found {_describe(token)}",
            token.span,
        )

    def _at_declaration_start(self) -> bool:
        token: Final = self._current()
        if token.kind in {K.FUNCTION, K.RECORD, K.ENUM, K.CONST}:
            return True
        return (token.is_contextual_keyword("store") or token.is_contextual_keyword("signal")) and self._peek(
            1
        ).kind is K.IDENTIFIER

    def _parse_declaration(self, *, exported: bool, start: Span) -> ast.Declaration:
        token: Final = self._current()
        match token.kind:
            case K.FUNCTION:
                return self._parse_function(exported=exported, start=start)
            case K.RECORD:
                return self._parse_record(exported=exported, start=start)
            case K.ENUM:
                return self._parse_enum(exported=exported, start=start)
            case K.CONST:
                return self._parse_const(exported=exported, start=start)
            case _ if token.is_contextual_keyword("store"):
                return self._parse_store(exported=exported, start=start)
            case _:
                return self._parse_signal(exported=exported, start=start)

    def _parse_import(self) -> ast.ImportDeclaration:
        start: Final = self._expect(K.IMPORT, "`import`").span
        library: Final = self._expect_name("the name of a library")
        alias: Optional[ast.Name] = None
        if self._current().is_contextual_keyword("as"):
            self._advance()
            alias = self._expect_name("an alias after `as`")
        self._expect_semicolon()
        return ast.ImportDeclaration(library=library, alias=alias, span=self._span_from(start))

    def _parse_function(self, *, exported: bool, start: Span) -> ast.FunctionDeclaration:
        self._expect(K.FUNCTION, "`function`")
        name: Final = self._expect_name("a function name")
        parameters: Final = self._parse_list(
            K.LEFT_PARENTHESIS, K.RIGHT_PARENTHESIS, self._parse_parameter, what="the parameter list"
        )
        return_type: Optional[ast.TypeExpression] = None
        if self._at(K.TILDE_ARROW):
            self._advance()
            return_type = self._parse_type()
        elif self._at(K.MINUS) and self._peek(1).kind is K.GREATER:
            arrow = self._span(self._current().span, self._peek(1).span)
            self._fail(DiagnosticCode.UNEXPECTED_TOKEN, "the return type arrow is `~>`", arrow, "~>")
        if not self._at(K.LEFT_BRACE):
            self._fail(
                DiagnosticCode.UNEXPECTED_TOKEN,
                f"expected the function body `{{`, found {_describe(self._current())}",
                self._current().span,
            )
        body: Final = self._parse_block()
        return ast.FunctionDeclaration(
            exported=exported,
            name=name,
            parameters=tuple(parameters),
            return_type=return_type,
            body=body,
            span=self._span_from(start),
        )

    def _parse_parameter(self) -> ast.Parameter:
        start: Final = self._current().span
        mutable: Final = self._match(K.MUTABLE)
        name: Final = self._expect_name("a parameter name")
        if not self._at(K.COLON):
            self._fail(
                DiagnosticCode.UNEXPECTED_TOKEN,
                f"parameters need a type: write `{name.text}: Type`",
                self._current().span if self._at(K.IDENTIFIER) else name.span,
            )
        self._advance()
        type_: Final = self._parse_parameter_type()
        return ast.Parameter(mutable=mutable, name=name, type=type_, span=self._span_from(start))

    def _parse_parameter_type(self) -> ast.ParameterType:
        if not (self._at(K.IDENTIFIER) and self._peek(1).kind is K.LEFT_PARENTHESIS):
            return self._parse_type()
        base: Final = self._name(self._advance())
        if base.text not in _BOUNDED_BASES:
            self._error(
                DiagnosticCode.INVALID_BOUNDED_TYPE,
                f"only `Int` and `Float` can have bounds, not `{base.text}`",
                base.span,
            )
        self._advance()  # `(`
        low: Final = self._parse_bound("a lower bound")
        inclusive: bool
        if self._at(K.DOT_DOT_EQUALS):
            inclusive = True
        elif self._at(K.DOT_DOT_LESS):
            inclusive = False
        else:
            self._fail(
                DiagnosticCode.UNEXPECTED_TOKEN,
                f"expected `..=` or `..<` in the bounds, found {_describe(self._current())}",
                self._current().span,
            )
        self._advance()
        high: Final = self._parse_bound("an upper bound (both bounds are required)")
        self._expect(K.RIGHT_PARENTHESIS, "`)` after the bounds")
        return ast.BoundedType(base=base, low=low, high=high, inclusive=inclusive, span=self._span_from(base.span))

    def _parse_bound(self, what: str) -> ast.BoundValue:
        start: Final = self._current().span
        negative: Final = self._match(K.MINUS)
        token: Final = self._current()
        if token.kind in {K.INT, K.FLOAT}:
            self._advance()
            value = _token_value(token, float) if token.kind is K.FLOAT else _token_value(token, int)
            return ast.NumberBound(value=-value if negative else value, text=token.lexeme, span=self._span_from(start))
        if token.kind is K.IDENTIFIER and not negative:
            name = self._name(self._advance())
            return ast.ConstantBound(name=name, span=name.span)
        self._fail(
            DiagnosticCode.UNEXPECTED_TOKEN,
            f"expected {what}: a number or a constant, found {_describe(token)}",
            token.span,
        )

    def _parse_record(self, *, exported: bool, start: Span) -> ast.RecordDeclaration:
        self._expect(K.RECORD, "`record`")
        name: Final = self._expect_name("a record name")
        opening: Final = self._current().span
        fields: Final = self._parse_list(K.LEFT_BRACE, K.RIGHT_BRACE, self._parse_field, what="the record's fields")
        return ast.RecordDeclaration(
            exported=exported,
            name=name,
            fields=tuple(fields),
            multiline=self._spans_lines(opening),
            span=self._span_from(start),
        )

    def _parse_field(self) -> ast.FieldDeclaration:
        name: Final = self._expect_name("a field name")
        if not self._at(K.COLON):
            self._fail(
                DiagnosticCode.UNEXPECTED_TOKEN,
                f"fields need a type: write `{name.text}: Type`",
                self._current().span if self._at(K.IDENTIFIER) else name.span,
            )
        self._advance()
        type_: Final = self._parse_type()
        return ast.FieldDeclaration(name=name, type=type_, span=self._span_from(name.span))

    def _parse_enum(self, *, exported: bool, start: Span) -> ast.EnumDeclaration:
        self._expect(K.ENUM, "`enum`")
        name: Final = self._expect_name("an enum name")
        opening: Final = self._current().span
        variants: Final = self._parse_list(K.LEFT_BRACE, K.RIGHT_BRACE, self._parse_variant, what="the enum's variants")
        if not variants:
            self._error(
                DiagnosticCode.EMPTY_ENUM,
                "an enum needs at least one variant",
                self._span(opening, self._previous.span),
            )
        return ast.EnumDeclaration(
            exported=exported,
            name=name,
            variants=tuple(variants),
            multiline=self._spans_lines(opening),
            span=self._span_from(start),
        )

    def _parse_variant(self) -> ast.VariantDeclaration:
        name: Final = self._expect_name("a variant name")
        fields: Optional[list[ast.FieldDeclaration]] = None
        if self._at(K.LEFT_PARENTHESIS):
            opening = self._current().span
            fields = self._parse_list(
                K.LEFT_PARENTHESIS, K.RIGHT_PARENTHESIS, self._parse_field, what="the variant's fields"
            )
            if not fields:
                self._error(
                    DiagnosticCode.UNEXPECTED_TOKEN,
                    f"a variant without fields has no parentheses: write `{name.text}`",
                    self._span(opening, self._previous.span),
                    "",
                )
                fields = None
        return ast.VariantDeclaration(
            name=name, fields=None if fields is None else tuple(fields), span=self._span_from(name.span)
        )

    def _parse_const(self, *, exported: bool, start: Span) -> ast.ConstDeclaration:
        self._expect(K.CONST, "`const`")
        name: Final = self._expect_name("a constant name")
        type_: Final = self._parse_declared_type(f"constants need a type: write `const {name.text}: Type = …;`")
        self._expect(K.EQUALS, "`=` and the constant's value")
        value: Final = self.parse_expression()
        self._expect_semicolon()
        return ast.ConstDeclaration(exported=exported, name=name, type=type_, value=value, span=self._span_from(start))

    def _parse_store(self, *, exported: bool, start: Span) -> ast.StoreDeclaration:
        self._advance()  # `store`
        name: Final = self._expect_name("a store name")
        per_user = False
        if self._at(K.COLON) and self._peek(1).is_contextual_keyword("per") and self._peek(2).kind is K.IDENTIFIER:
            self._advance()
            per = self._advance()
            if self._current().lexeme != "User":
                self._fail(
                    DiagnosticCode.UNEXPECTED_TOKEN,
                    f"per-user stores are written `per User Type`, e.g. `store {name.text}: per User Int = 0;`",
                    self._span(per.span, self._current().span),
                )
            self._advance()
            per_user = True
            type_ = self._parse_type()
        else:
            type_ = self._parse_declared_type(f"stores need a type: write `store {name.text}: Type = …;`")
        self._expect(K.EQUALS, "`=` and the store's initial value")
        value: Final = self.parse_expression()
        self._expect_semicolon()
        return ast.StoreDeclaration(
            exported=exported,
            name=name,
            per_user=per_user,
            type=type_,
            initial_value=value,
            span=self._span_from(start),
        )

    def _parse_declared_type(self, missing_message: str) -> ast.TypeExpression:
        if not self._at(K.COLON):
            self._fail(DiagnosticCode.UNEXPECTED_TOKEN, missing_message, self._current().span)
        self._advance()
        return self._parse_type()

    def _parse_signal(self, *, exported: bool, start: Span) -> ast.SignalDeclaration:
        self._advance()  # `signal`
        name: Final = self._expect_name("a signal name")
        self._expect_semicolon()
        return ast.SignalDeclaration(exported=exported, name=name, span=self._span_from(start))

    # Types.

    def _parse_type(self) -> ast.TypeExpression:
        start: Final = self._current().span
        type_: ast.TypeExpression = self._parse_base_type()
        while self._at(K.QUESTION) or self._at(K.QUESTION_QUESTION):
            layers = 2 if self._advance().kind is K.QUESTION_QUESTION else 1
            for _ in range(layers):
                type_ = ast.OptionalType(inner=type_, span=self._span_from(start))
        return type_

    def _parse_base_type(self) -> ast.TypeExpression:
        token: Final = self._current()
        if token.kind is K.LEFT_PARENTHESIS:
            self._advance()
            inner = self._parse_type()
            self._expect(K.RIGHT_PARENTHESIS, "`)`")
            return inner
        if token.kind is not K.IDENTIFIER:
            self._fail(DiagnosticCode.UNEXPECTED_TOKEN, f"expected a type, found {_describe(token)}", token.span)
        first: Final = self._name(self._advance())
        library: Optional[ast.Name] = None
        name = first
        if self._at(K.DOT):
            self._advance()
            library = first
            name = self._expect_name("a type name after `.`")
        arguments: list[ast.TypeExpression] = []
        if self._at(K.LESS):
            self._advance()
            arguments.append(self._parse_type())
            while self._match(K.COMMA):
                arguments.append(self._parse_type())
            self._expect_closing_angle()
        return ast.NamedType(library=library, name=name, arguments=tuple(arguments), span=self._span_from(first.span))

    def _expect_closing_angle(self) -> None:
        token: Final = self._current()
        if token.kind is K.GREATER:
            self._advance()
            return
        if token.kind is K.GREATER_EQUALS:
            # `List<Int>= []`: split `>=` into `>` and `=`.
            self._split_current(K.GREATER, K.EQUALS)
            self._advance()
            return
        self._fail(
            DiagnosticCode.UNEXPECTED_TOKEN,
            f"expected `>` or `,` in the type arguments, found {_describe(token)}",
            token.span,
        )

    # Statements and blocks.

    def _parse_block(self) -> ast.Block:
        opening: Final = self._expect(K.LEFT_BRACE, "`{`")
        statements: Final[list[ast.Statement]] = []
        value: Optional[ast.Expression] = None
        while True:
            token = self._current()
            if token.kind is K.RIGHT_BRACE:
                self._advance()
                break
            if token.kind is K.END_OF_INPUT or token.kind in _DECLARATION_KEYWORDS:
                self._error(
                    DiagnosticCode.UNCLOSED_DELIMITER,
                    "unclosed `{`: add a matching `}`",
                    opening.span,
                    None,
                )
                break
            start = self._index
            try:
                result = self._parse_statement()
            except _Recover:
                self._synchronize_statement(start)
                continue
            if isinstance(result, _BlockValue):
                value = result.expression
            elif result is not None:
                statements.append(result)
        return ast.Block(statements=tuple(statements), value=value, span=self._span_from(opening.span))

    def _parse_statement(self) -> ast.Statement | _BlockValue | None:
        token: Final = self._current()
        match token.kind:
            case K.LET:
                return self._parse_let()
            case K.FOR:
                return self._parse_for()
            case K.WHILE:
                return self._parse_while()
            case K.BREAK:
                self._advance()
                self._expect_semicolon()
                return ast.BreakStatement(span=self._span_from(token.span))
            case K.CONTINUE:
                self._advance()
                self._expect_semicolon()
                return ast.ContinueStatement(span=self._span_from(token.span))
            case K.RETURN:
                return self._parse_return()
            case K.SPAWN:
                return self._parse_spawn()
            case K.SEMICOLON:
                self._advance()
                self._report_stray_semicolon(token)
                return None
            case K.IF | K.MATCH | K.LEFT_BRACE:
                return self._parse_block_like_statement()
            case _:
                return self._parse_expression_or_assignment()

    def _parse_let(self) -> ast.LetStatement:
        start: Final = self._expect(K.LET, "`let`").span
        mutable: Final = self._match(K.MUTABLE)
        target: Final = self._parse_pattern()
        if not isinstance(target, ast.BindingPattern | ast.WildcardPattern | ast.VariantPattern):
            self._error(
                DiagnosticCode.INVALID_LET_TARGET,
                "`let` takes a name, `_` or a variant pattern (`let Enum::Variant(x) = …;`); match other patterns "
                + "with `match` or `if let`",
                target.span,
            )
        elif mutable and not isinstance(target, ast.BindingPattern):
            self._error(
                DiagnosticCode.MUTABLE_PATTERN,
                "`let mutable` needs a plain name: `let mutable name = …;`",
                target.span,
            )
        type_: Optional[ast.TypeExpression] = None
        if self._match(K.COLON):
            type_ = self._parse_type()
        if not self._at(K.EQUALS):
            self._fail(
                DiagnosticCode.UNEXPECTED_TOKEN,
                f"expected `=` and a value (`let` always needs a value), found {_describe(self._current())}",
                self._current().span,
            )
        self._advance()
        value: Final = self.parse_expression()
        self._expect_semicolon()
        return ast.LetStatement(mutable=mutable, target=target, type=type_, value=value, span=self._span_from(start))

    def _parse_for(self) -> ast.ForStatement:
        start: Final = self._expect(K.FOR, "`for`").span
        first: Final = self._expect_name("a loop variable")
        second: Optional[ast.Name] = None
        if self._match(K.COMMA):
            second = self._expect_name("a second loop variable (`for key, value in map`)")
        self._expect(K.IN, "`in`")
        iterable: Final = self.parse_expression(allow_record_literal=False)
        body: Final = self._parse_block()
        return ast.ForStatement(first=first, second=second, iterable=iterable, body=body, span=self._span_from(start))

    def _parse_while(self) -> ast.WhileStatement:
        start: Final = self._expect(K.WHILE, "`while`").span
        condition: Final = self.parse_expression(allow_record_literal=False)
        body: Final = self._parse_block()
        return ast.WhileStatement(condition=condition, body=body, span=self._span_from(start))

    def _parse_return(self) -> ast.ReturnStatement:
        start: Final = self._expect(K.RETURN, "`return`").span
        value: Optional[ast.Expression] = None
        if not self._at(K.SEMICOLON) and not self._at(K.RIGHT_BRACE):
            value = self.parse_expression()
        self._expect_semicolon()
        return ast.ReturnStatement(value=value, span=self._span_from(start))

    def _parse_spawn(self) -> Optional[ast.SpawnStatement]:
        start: Final = self._expect(K.SPAWN, "`spawn`").span
        expression: Final = self.parse_expression()
        self._expect_semicolon()
        if not isinstance(expression, ast.Call):
            self._error(
                DiagnosticCode.SPAWN_WITHOUT_CALL,
                "`spawn` needs a call: `spawn function_name(…);`",
                expression.span,
            )
            return None
        return ast.SpawnStatement(call=expression, span=self._span_from(start))

    def _parse_block_like_statement(self) -> ast.ExpressionStatement | _BlockValue:
        start: Final = self._current().span
        expression: Final = self._parse_block_like()
        if self._match(K.SEMICOLON):
            return ast.ExpressionStatement(expression=expression, semicolon=True, span=self._span_from(start))
        is_statement_if: Final = isinstance(expression, ast.IfExpression) and expression.else_branch is None
        if self._at(K.RIGHT_BRACE) and not is_statement_if:
            return _BlockValue(expression)
        return ast.ExpressionStatement(expression=expression, semicolon=False, span=self._span_from(start))

    def _parse_expression_or_assignment(self) -> ast.Statement | _BlockValue | None:
        start: Final = self._current().span
        expression: Final = self.parse_expression()
        operator: Final = _ASSIGN_OPERATORS.get(self._current().kind)
        if operator is not None:
            operator_token = self._advance()
            place = _to_place(expression)
            if place is None:
                self._error(
                    DiagnosticCode.INVALID_ASSIGNMENT_TARGET,
                    f"can't assign to this with `{operator_token.lexeme}`: only variables, stores and list or map "
                    + "elements (`xs[i]`, `lib.store[key]`) can be assigned; records are immutable",
                    expression.span,
                )
            value = self.parse_expression()
            self._expect_semicolon()
            if place is None:
                return None
            return ast.AssignStatement(place=place, operator=operator, value=value, span=self._span_from(start))
        if self._at(K.RIGHT_BRACE):
            return _BlockValue(expression)
        semicolon: Final = self._expect_semicolon()
        if not isinstance(expression, ast.Call):
            self._error(
                DiagnosticCode.NOT_A_STATEMENT,
                "only calls can be statements: this value would be unused",
                expression.span,
            )
        return ast.ExpressionStatement(expression=expression, semicolon=semicolon, span=self._span_from(start))

    # Patterns (§3.6).

    def _parse_pattern(self) -> ast.Pattern:
        """`single_pattern { "|" single_pattern }`."""
        start: Final = self._current().span
        first: Final = self._parse_single_pattern()
        if not self._at(K.PIPE):
            return first
        alternatives: Final = [first]
        while self._match(K.PIPE):
            alternatives.append(self._parse_single_pattern())
        for alternative in alternatives:
            for binding in _bindings(alternative):
                self._error(
                    DiagnosticCode.BINDING_IN_ALTERNATIVE,
                    f"alternatives (`A | B`) can't bind names, but `{binding.name.text}` would: use separate arms",
                    binding.span,
                )
        return ast.AlternativePattern(alternatives=tuple(alternatives), span=self._span_from(start))

    def _parse_single_pattern(self) -> ast.Pattern:
        token: Final = self._current()
        match token.kind:
            case K.IDENTIFIER if self._at_variant_reference():
                return self._parse_variant_pattern()
            case K.IDENTIFIER:
                self._advance()
                if token.lexeme == "_":
                    return ast.WildcardPattern(span=token.span)
                if token.lexeme[0].isupper():
                    self._error(
                        DiagnosticCode.UNQUALIFIED_VARIANT,
                        f"a bare `{token.lexeme}` isn't a pattern: write a variant qualified with its enum "
                        + f"(`Enum::{token.lexeme}`), or a binding in snake_case",
                        token.span,
                    )
                return ast.BindingPattern(name=self._name(token), span=token.span)
            case K.INT | K.MINUS | K.FLOAT:
                return self._parse_number_pattern()
            case K.STRING_START:
                string = self._parse_string()
                if any(isinstance(part, ast.Interpolation) for part in string.parts):
                    self._error(
                        DiagnosticCode.INVALID_PATTERN,
                        "interpolated strings aren't patterns: match a plain string literal",
                        string.span,
                    )
                text = "".join(part for part in string.parts if isinstance(part, str))
                return ast.StringPattern(value=text, raw=False, span=string.span)
            case K.RAW_STRING:
                self._advance()
                return ast.StringPattern(value=_token_value(token, str), raw=True, span=token.span)
            case K.TRUE | K.FALSE:
                self._advance()
                return ast.BoolPattern(value=token.kind is K.TRUE, span=token.span)
            case K.NONE:
                self._advance()
                self._error(
                    DiagnosticCode.INVALID_PATTERN,
                    "`none` isn't a pattern: write `Option::None`",
                    token.span,
                    "Option::None",
                )
                option: Final = ast.Name(text="Option", span=token.span)
                variant: Final = ast.Name(text="None", span=token.span)
                return ast.VariantPattern(library=None, enum=option, variant=variant, arguments=None, span=token.span)
            case _:
                self._fail(DiagnosticCode.UNEXPECTED_TOKEN, f"expected a pattern, found {_describe(token)}", token.span)

    def _parse_number_pattern(self) -> ast.IntPattern | ast.RangePattern:
        """`[-] int` or `[-] int ( "..<" | "..=" ) [-] int`."""
        start: Final = self._current().span
        low, low_text = self._parse_int_in_pattern()
        if not (self._at(K.DOT_DOT_LESS) or self._at(K.DOT_DOT_EQUALS)):
            return ast.IntPattern(value=low, text=low_text, span=self._span_from(start))
        inclusive: Final = self._advance().kind is K.DOT_DOT_EQUALS
        high, high_text = self._parse_int_in_pattern()
        return ast.RangePattern(
            low=low,
            high=high,
            inclusive=inclusive,
            low_text=low_text,
            high_text=high_text,
            span=self._span_from(start),
        )

    def _parse_int_in_pattern(self) -> tuple[int, str]:
        """The value (with its sign) and the digits as written (without the sign)."""
        start: Final = self._current().span
        negative: Final = self._match(K.MINUS)
        token: Final = self._current()
        if token.kind is K.FLOAT:
            self._advance()
            self._fail(
                DiagnosticCode.INVALID_PATTERN,
                "Float literals aren't patterns: only Int, String and Bool literals and Int ranges are",
                self._span_from(start),
            )
        if token.kind is not K.INT:
            self._fail(
                DiagnosticCode.UNEXPECTED_TOKEN,
                f"expected an Int in the pattern, found {_describe(token)}",
                token.span,
            )
        self._advance()
        value: Final = _token_value(token, int)
        return (-value if negative else value), token.lexeme

    def _parse_variant_pattern(self) -> ast.VariantPattern:
        library, enum, variant = self._parse_variant_path()
        start: Final = (library or enum).span
        arguments: Optional[list[ast.Pattern]] = None
        if self._at(K.LEFT_PARENTHESIS):
            opening = self._current().span
            arguments = self._parse_list(
                K.LEFT_PARENTHESIS, K.RIGHT_PARENTHESIS, self._parse_pattern, what="the variant's patterns"
            )
            if not arguments:
                self._fail(
                    DiagnosticCode.UNEXPECTED_TOKEN,
                    f"a variant pattern without fields has no parentheses: write `{enum.text}::{variant.text}`",
                    self._span(opening, self._previous.span),
                    "",
                )
        return ast.VariantPattern(
            library=library,
            enum=enum,
            variant=variant,
            arguments=None if arguments is None else tuple(arguments),
            span=self._span_from(start),
        )

    def _at_variant_reference(self) -> bool:
        """At `Enum::` or `lib.Enum::` (§3.5 `variant_ref`)."""
        return self._at(K.IDENTIFIER) and (
            self._peek(1).kind is K.COLON_COLON
            or (
                self._peek(1).kind is K.DOT
                and self._peek(2).kind is K.IDENTIFIER
                and self._peek(3).kind is K.COLON_COLON
            )
        )

    def _parse_variant_path(self) -> tuple[Optional[ast.Name], ast.Name, ast.Name]:
        """`Enum::Variant` or `lib.Enum::Variant` (the caller checked `_at_variant_reference`)."""
        first: Final = self._name(self._advance())
        library: Optional[ast.Name] = None
        enum = first
        if self._match(K.DOT):
            library = first
            enum = self._name(self._advance())
        self._advance()  # `::`
        variant: Final = self._expect_name("a variant name after `::`")
        return library, enum, variant

    # Expressions (§3.5, precedence §3.8).

    def parse_expression(self, min_bp: int = 0, *, allow_record_literal: bool = True) -> ast.Expression:
        """The one entry point for expressions: a Pratt parser over the binary operators of §3.8.

        Only operators that bind at least `min_bp` are taken. `allow_record_literal` is `False` for
        `expression_no_record` (§3.5: `if`/`while` conditions, `for` iterables, the scrutinee of `match` and `if let`);
        it reaches the operands, but not into parentheses, brackets, braces or arguments.
        """
        start: Final = self._current().span
        left: Final = self._parse_unary(allow_record_literal=allow_record_literal)
        return self._continue_binary(left, start, min_bp, allow_record_literal=allow_record_literal)

    def _continue_binary(
        self, left: ast.Expression, start: Span, min_bp: int, *, allow_record_literal: bool
    ) -> ast.Expression:
        """The Pratt loop: take binary operators (binding at least `min_bp`) after the operand `left`."""
        previous: Optional[tuple[ast.BinaryOperator, int]] = None
        while True:
            operator_token = self._current()
            entry = _BINARY_OPERATORS.get(operator_token.kind)
            if entry is None:
                return left
            operator, level = entry
            left_bp = 2 * level
            if left_bp < min_bp:
                return left
            self._advance()
            right_bp = left_bp if level in _RIGHT_ASSOCIATIVE_LEVELS else left_bp + 1
            right = self.parse_expression(right_bp, allow_record_literal=allow_record_literal)
            span = self._span_from(start)
            if previous is not None and previous[1] == level and level in _NON_ASSOCIATIVE_LEVELS:
                self._report_chain(previous[0], operator, span)
            left = ast.BinaryExpression(left=left, operator=operator, right=right, span=span)
            previous = (operator, level)

    def _report_chain(self, first: ast.BinaryOperator, second: ast.BinaryOperator, span: Span) -> None:
        if _BINARY_LEVELS[first] == _COMPARISON_LEVEL:
            message = (
                f"comparisons can't be chained: `a {first} b {second} c` is an error; "
                + f"write `a {first} b and b {second} c`"
            )
        else:
            message = f"ranges can't be chained: `a {first} b {second} c` is an error; add parentheses"
        self._error(DiagnosticCode.CHAINED_OPERATOR, message, span)

    def _parse_unary(self, *, allow_record_literal: bool) -> ast.Expression:
        token: Final = self._current()
        operator: Final = _UNARY_OPERATORS.get(token.kind)
        if operator is None:
            return self._parse_postfix(allow_record_literal=allow_record_literal)
        self._advance()
        # The operand binds like level 8, so the postfix operators of level 9 bind inside: `-x.abs()` is
        # `-(x.abs())`, and `not a == b` is `(not a) == b`.
        operand: Final = self.parse_expression(_PREFIX_BP, allow_record_literal=allow_record_literal)
        return ast.UnaryExpression(operator=operator, operand=operand, span=self._span_from(token.span))

    def _parse_postfix(self, *, allow_record_literal: bool = True) -> ast.Expression:
        start: Final = self._current().span
        primary: Final = self._parse_primary(allow_record_literal=allow_record_literal)
        return self._continue_postfix(primary, start)

    def _continue_postfix(self, expression: ast.Expression, start: Span) -> ast.Expression:
        """Take the postfix operators (calls, `.`, `?.`, indexing) after `expression`."""
        while True:
            token = self._current()
            if token.kind is K.LEFT_PARENTHESIS:
                arguments = self._parse_list(
                    K.LEFT_PARENTHESIS, K.RIGHT_PARENTHESIS, self.parse_expression, what="the arguments"
                )
                expression = ast.Call(callee=expression, arguments=tuple(arguments), span=self._span_from(start))
            elif token.kind in {K.DOT, K.QUESTION_DOT}:
                self._advance()
                field = self._expect_name(f"a field or method name after `{token.lexeme}`")
                expression = ast.FieldAccess(
                    target=expression,
                    field=field,
                    optional=token.kind is K.QUESTION_DOT,
                    span=self._span_from(start),
                )
            elif token.kind is K.LEFT_BRACKET:
                self._advance()
                index = self.parse_expression()
                self._expect(K.RIGHT_BRACKET, "`]`")
                expression = ast.Index(target=expression, index=index, span=self._span_from(start))
            elif token.kind is K.COLON_COLON:
                self._fail(
                    DiagnosticCode.UNEXPECTED_TOKEN,
                    "`::` only follows an enum name: `Enum::Variant` or `library.Enum::Variant`",
                    token.span,
                )
            else:
                return expression

    def _parse_primary(self, *, allow_record_literal: bool) -> ast.Expression:
        token: Final = self._current()
        match token.kind:
            case K.INT:
                self._advance()
                return ast.IntLiteral(value=_token_value(token, int), text=token.lexeme, span=token.span)
            case K.FLOAT:
                self._advance()
                return ast.FloatLiteral(value=_token_value(token, float), text=token.lexeme, span=token.span)
            case K.DURATION:
                self._advance()
                return ast.DurationLiteral(value=_token_value(token, DurationValue), text=token.lexeme, span=token.span)
            case K.TRUE | K.FALSE:
                self._advance()
                return ast.BoolLiteral(value=token.kind is K.TRUE, span=token.span)
            case K.NONE:
                self._advance()
                return ast.NoneLiteral(span=token.span)
            case K.RAW_STRING:
                self._advance()
                text = _token_value(token, str)
                return ast.StringLiteral(parts=(text,) if text else (), raw=True, span=token.span)
            case K.STRING_START:
                return self._parse_string()
            case K.IDENTIFIER:
                return self._parse_name_primary(allow_record_literal=allow_record_literal)
            case K.LEFT_PARENTHESIS:
                self._advance()
                inner = self.parse_expression()
                self._expect(K.RIGHT_PARENTHESIS, "`)`")
                return inner
            case K.LEFT_BRACKET:
                return self._parse_list_or_map()
            case K.PIPE:
                return self._parse_lambda(allow_record_literal=allow_record_literal)
            case K.IF | K.MATCH | K.LEFT_BRACE:
                return self._parse_block_like()
            case _:
                self._fail(
                    DiagnosticCode.UNEXPECTED_TOKEN, f"expected an expression, found {_describe(token)}", token.span
                )

    def _parse_name_primary(self, *, allow_record_literal: bool) -> ast.Expression:
        """A primary that starts with an identifier: a cast, a variant, a record literal or a plain name."""
        token: Final = self._current()
        if token.lexeme in _CAST_KINDS and self._peek(1).kind is K.LESS:
            return self._parse_cast()
        if self._at_variant_reference():
            library, enum, variant = self._parse_variant_path()
            return ast.VariantReference(
                library=library, enum=enum, variant=variant, span=self._span_from((library or enum).span)
            )
        brace_distance: Final = self._record_brace_distance()
        if brace_distance is not None and allow_record_literal:
            return self._parse_record_literal()
        if brace_distance is not None and self._looks_like_record_body(brace_distance + 1):
            # `if x == Point { x: 1 } { … }`: a block can't start with `name:` or `..`, so this is a record literal.
            start = self._current().span
            record = self._parse_record_literal()
            self._error(
                DiagnosticCode.RECORD_LITERAL_IN_CONDITION,
                "a record literal here needs parentheses, or its `{` would start the block: write `(Name { … })`",
                self._span_from(start),
            )
            return record
        self._advance()
        return ast.NameReference(name=self._name(token), span=token.span)

    def _record_brace_distance(self) -> Optional[int]:
        """At `Name {` or `lib.Name {`: how far ahead the `{` is (1 or 3); otherwise `None`."""
        if self._peek(1).kind is K.LEFT_BRACE:
            return 1
        if self._peek(1).kind is K.DOT and self._peek(2).kind is K.IDENTIFIER and self._peek(3).kind is K.LEFT_BRACE:
            return 3
        return None

    def _looks_like_record_body(self, distance: int) -> bool:
        """Whether the tokens after a `{` (at `distance`) start a record literal's body, not a block."""
        token: Final = self._peek(distance)
        return token.kind is K.DOT_DOT or (token.kind is K.IDENTIFIER and self._peek(distance + 1).kind is K.COLON)

    def _parse_record_literal(self) -> ast.RecordLiteral:
        """`type_ref "{" [field_init {"," field_init} [","]] [".." expression] "}"`."""
        first: Final = self._name(self._advance())
        library: Optional[ast.Name] = None
        name = first
        if self._match(K.DOT):
            library = first
            name = self._name(self._advance())
        opening: Final = self._expect(K.LEFT_BRACE, "`{`")
        fields: Final[list[ast.FieldInitializer]] = []
        base: Optional[ast.Expression] = None
        while not self._at(K.RIGHT_BRACE):
            if self._at(K.END_OF_INPUT):
                self._fail(DiagnosticCode.UNCLOSED_DELIMITER, "unclosed `{`: add a matching `}`", opening.span)
            if self._match(K.DOT_DOT):
                base = self.parse_expression()
                if not self._at(K.RIGHT_BRACE):
                    self._fail(
                        DiagnosticCode.UNEXPECTED_TOKEN,
                        "expected `}` after `..` and the base record (it comes last), found "
                        + _describe(self._current()),
                        self._current().span,
                    )
                break
            field = self._expect_name("a field name or `..` and a base record")
            if self._match(K.COLON):
                value = self.parse_expression()
                shorthand = False
            else:
                value = ast.NameReference(name=field, span=field.span)
                shorthand = True
            fields.append(
                ast.FieldInitializer(name=field, value=value, shorthand=shorthand, span=self._span_from(field.span))
            )
            if self._at(K.DOT_DOT):
                # `Entry { a: 1 ..e }`: report the missing `,` and go on as if it were there.
                self._error(
                    DiagnosticCode.UNEXPECTED_TOKEN,
                    "a `,` is needed before `..` and the base record: write `field: value, ..base`",
                    self._current().span,
                    ", ..",
                )
            elif not self._match(K.COMMA) and not self._at(K.RIGHT_BRACE):
                self._fail(
                    DiagnosticCode.UNEXPECTED_TOKEN,
                    f"expected `,` or `}}` in the record literal, found {_describe(self._current())}",
                    self._current().span,
                )
        self._advance()
        return ast.RecordLiteral(
            library=library,
            name=name,
            fields=tuple(fields),
            base=base,
            multiline=self._spans_lines(opening.span),
            span=self._span_from(first.span),
        )

    def _parse_list_or_map(self) -> ast.ListLiteral | ast.MapLiteral:
        """`[]`, `[a, b]`, `[:]`, `[k: v, …]`: a map is recognized by the `:` after its first expression."""
        opening: Final = self._expect(K.LEFT_BRACKET, "`[`")
        if self._match(K.RIGHT_BRACKET):
            return ast.ListLiteral(elements=(), span=self._span_from(opening.span))
        if self._at(K.COLON) and self._peek(1).kind is K.RIGHT_BRACKET:
            self._advance()
            self._advance()
            return ast.MapLiteral(entries=(), span=self._span_from(opening.span))
        first: Final = self.parse_expression()
        if not self._at(K.COLON):
            elements: Final = [first]
            while self._continue_bracket_list(opening, "the list"):
                elements.append(self.parse_expression())
                if self._at(K.COLON):
                    self._fail(
                        DiagnosticCode.UNEXPECTED_TOKEN,
                        "a list's elements have no `:`; in a map literal, every entry is `key: value`",
                        self._current().span,
                    )
            return ast.ListLiteral(elements=tuple(elements), span=self._span_from(opening.span))
        entries: Final = [self._finish_map_entry(first)]
        while self._continue_bracket_list(opening, "the map"):
            entries.append(self._finish_map_entry(self.parse_expression()))
        return ast.MapLiteral(entries=tuple(entries), span=self._span_from(opening.span))

    def _finish_map_entry(self, key: ast.Expression) -> ast.MapEntry:
        if not self._at(K.COLON):
            self._fail(
                DiagnosticCode.UNEXPECTED_TOKEN,
                "expected `:` and a value (in a map literal, every entry is `key: value`), found "
                + _describe(self._current()),
                self._current().span,
            )
        self._advance()
        value: Final = self.parse_expression()
        return ast.MapEntry(key=key, value=value, span=self._span_from(key.span))

    def _continue_bracket_list(self, opening: Token, what: str) -> bool:
        """After an element: `True` if another one follows, `False` after the closing `]` (consumed)."""
        if self._match(K.COMMA) and not self._at(K.RIGHT_BRACKET):
            return True
        if self._match(K.RIGHT_BRACKET):
            return False
        if self._at(K.END_OF_INPUT):
            self._fail(DiagnosticCode.UNCLOSED_DELIMITER, "unclosed `[`: add a matching `]`", opening.span)
        self._fail(
            DiagnosticCode.UNEXPECTED_TOKEN,
            f"expected `,` or `]` in {what}, found {_describe(self._current())}",
            self._current().span,
        )

    def _parse_lambda(self, *, allow_record_literal: bool) -> ast.Lambda:
        """`|a, b| body`; the body extends as far as possible (`|x| x + 1`)."""
        start: Final = self._expect(K.PIPE, "`|`").span
        parameters: Final[list[ast.Name]] = []
        if not self._at(K.PIPE):
            parameters.append(self._expect_name("a lambda parameter"))
            while self._match(K.COMMA):
                parameters.append(self._expect_name("a lambda parameter"))
        self._expect(K.PIPE, "`,` or `|` after the lambda's parameters")
        body: Final = self.parse_expression(allow_record_literal=allow_record_literal)
        return ast.Lambda(parameters=tuple(parameters), body=body, span=self._span_from(start))

    def _parse_cast(self) -> ast.Cast:
        """`as<T>(x)` or `parse<T>(x)`."""
        keyword: Final = self._advance()
        self._advance()  # `<`
        type_: Final = self._parse_type()
        self._expect_closing_angle()
        self._expect(K.LEFT_PARENTHESIS, f"`(` and the value to {'parse' if keyword.lexeme == 'parse' else 'convert'}")
        argument: Final = self.parse_expression()
        self._expect(K.RIGHT_PARENTHESIS, f"`)`: `{keyword.lexeme}<…>(…)` takes one value")
        return ast.Cast(
            kind=_CAST_KINDS[keyword.lexeme], type=type_, argument=argument, span=self._span_from(keyword.span)
        )

    def _parse_block_like(self) -> ast.BlockLikeExpression:
        if self._at(K.IF):
            return self._parse_if()
        if self._at(K.MATCH):
            return self._parse_match()
        return self._parse_block()

    def _parse_if(self) -> ast.IfExpression:
        start: Final = self._expect(K.IF, "`if`").span
        condition: ast.Expression | ast.LetCondition
        if self._at(K.LET):
            let = self._advance()
            pattern = self._parse_pattern()
            self._expect(K.EQUALS, "`=` and the value to match (`if let pattern = value { … }`)")
            value = self.parse_expression(allow_record_literal=False)
            condition = ast.LetCondition(pattern=pattern, value=value, span=self._span_from(let.span))
        else:
            condition = self.parse_expression(allow_record_literal=False)
        then_block: Final = self._parse_block()
        else_branch: Optional[ast.Block | ast.IfExpression] = None
        if self._match(K.ELSE):
            else_branch = self._parse_if() if self._at(K.IF) else self._parse_block()
        return ast.IfExpression(
            condition=condition, then_block=then_block, else_branch=else_branch, span=self._span_from(start)
        )

    def _parse_match(self) -> ast.MatchExpression:
        start: Final = self._expect(K.MATCH, "`match`").span
        scrutinee: Final = self.parse_expression(allow_record_literal=False)
        opening: Final = self._expect(K.LEFT_BRACE, "`{` and the match arms")
        arms: Final[list[ast.MatchArm]] = []
        broken_arm = False
        while not self._at(K.RIGHT_BRACE):
            if self._at(K.END_OF_INPUT) or self._current().kind in _DECLARATION_KEYWORDS:
                self._error(DiagnosticCode.UNCLOSED_DELIMITER, "unclosed `{`: add a matching `}`", opening.span)
                return ast.MatchExpression(scrutinee=scrutinee, arms=tuple(arms), span=self._span_from(start))
            arm_start = self._index
            try:
                arms.append(self._parse_arm())
            except _Recover:
                self._synchronize_arm(arm_start)
                broken_arm = True
        closing: Final = self._advance()
        if not arms and not broken_arm:
            self._error(
                DiagnosticCode.EMPTY_MATCH,
                "a `match` needs at least one arm: `pattern => value,`",
                self._span(opening.span, closing.span),
            )
        return ast.MatchExpression(scrutinee=scrutinee, arms=tuple(arms), span=self._span_from(start))

    def _parse_arm(self) -> ast.MatchArm:
        """`pattern => ( block_like [","] | expression "," )`; the last arm's `,` is optional."""
        start: Final = self._current().span
        pattern: Final = self._parse_pattern()
        if self._at(K.IF):
            self._fail(
                DiagnosticCode.MATCH_GUARD,
                "match arms have no guards (`pattern if condition`): test the condition inside the arm",
                self._current().span,
            )
        self._expect(K.FAT_ARROW, "`=>` after the pattern")
        body, comma_optional = self._parse_arm_body()
        if not self._match(K.COMMA) and not self._at(K.RIGHT_BRACE) and not comma_optional:
            # Go on as if the `,` were there: the next arm reports anything else.
            self._error(
                DiagnosticCode.UNEXPECTED_TOKEN,
                f"expected `,` after the match arm, found {_describe(self._current())}",
                self._current().span,
            )
        return ast.MatchArm(pattern=pattern, body=body, span=self._span_from(start))

    def _parse_arm_body(self) -> tuple[ast.Expression, bool]:
        """An arm's body, and whether the `,` after it may be left out.

        Like in Rust, a block-like body (a block, `if … else …`, `match`) ends the arm, so its `,` is optional. If a
        postfix or binary operator follows it (`if c { a } else { b }.length(),`), it's the start of a longer
        expression, which needs the `,`. A `-` there starts the next arm's pattern (`-1 => …`), not a subtraction.
        """
        if not (self._at(K.LEFT_BRACE) or self._at(K.IF) or self._at(K.MATCH)):
            return self.parse_expression(), False
        start: Final = self._current().span
        body: Final = self._parse_block_like()
        token: Final = self._current()
        continues: Final = token.kind in _POSTFIX_STARTS or (
            token.kind in _BINARY_OPERATORS and token.kind is not K.MINUS
        )
        if continues:
            expression = self._continue_binary(self._continue_postfix(body, start), start, 0, allow_record_literal=True)
            return expression, False
        # An `if` without a final `else` isn't a value, so it isn't a block-like arm body.
        return body, not (isinstance(body, ast.IfExpression) and not _has_final_else(body))

    def _parse_string(self) -> ast.StringLiteral:
        start: Final = self._expect(K.STRING_START, "a string").span
        parts: Final[list[str | ast.Interpolation]] = []
        while True:
            token = self._advance()
            match token.kind:
                case K.STRING_END:
                    break
                case K.STRING_TEXT:
                    text = _token_value(token, str)
                    if parts and isinstance(parts[-1], str):
                        parts[-1] += text
                    else:
                        parts.append(text)
                case K.INTERPOLATION_START:
                    expression = self.parse_expression()
                    debug = self._match(K.DEBUG_FORMAT)
                    if not self._at(K.INTERPOLATION_END):
                        self._fail(
                            DiagnosticCode.UNEXPECTED_TOKEN,
                            f"expected `}}` to end the interpolation, found {_describe(self._current())}",
                            self._current().span,
                        )
                    self._advance()
                    parts.append(
                        ast.Interpolation(expression=expression, debug=debug, span=self._span_from(token.span))
                    )
                case _:  # pragma: no cover - the lexer always closes a string.
                    msg = f"unexpected {token.kind} in a string"
                    raise AssertionError(msg)
        return ast.StringLiteral(parts=tuple(parts), raw=False, span=self._span_from(start))

    # Lists.

    def _parse_list[T](
        self, opening: TokenKind, closing: TokenKind, parse_item: Callable[[], T], *, what: str
    ) -> list[T]:
        """`opening [item {"," item} [","]] closing`."""
        opening_token: Final = self._expect(opening, f"`{_LEXEMES[opening]}`")
        items: Final[list[T]] = []
        while not self._at(closing):
            if self._at(K.END_OF_INPUT):
                self._fail(
                    DiagnosticCode.UNCLOSED_DELIMITER,
                    f"unclosed `{opening_token.lexeme}`: add a matching `{_LEXEMES[closing]}`",
                    opening_token.span,
                )
            items.append(parse_item())
            if not self._match(K.COMMA) and not self._at(closing):
                self._fail(
                    DiagnosticCode.UNEXPECTED_TOKEN,
                    f"expected `,` or `{_LEXEMES[closing]}` in {what}, found {_describe(self._current())}",
                    self._current().span,
                )
        self._advance()
        return items

    # Error recovery.

    def _synchronize_statement(self, start: int) -> None:
        """Skip the rest of a broken statement: up to and including the next `;`, or up to the `}` that closes the
        enclosing block, a keyword that starts a statement, or a top-level declaration keyword."""
        self._skip_to(
            start,
            consume=K.SEMICOLON,
            stop=lambda token: (
                token.kind is K.RIGHT_BRACE or token.kind in _STATEMENT_KEYWORDS or token.kind in _DECLARATION_KEYWORDS
            ),
        )

    def _synchronize_arm(self, start: int) -> None:
        """Skip the rest of a broken match arm: up to and including the next `,`, or up to the `}` that closes the
        `match`."""
        self._skip_to(
            start,
            consume=K.COMMA,
            stop=lambda token: token.kind is K.RIGHT_BRACE or token.kind in _DECLARATION_KEYWORDS,
        )

    def _synchronize_top_level(self, start: int) -> None:
        """Skip the rest of a broken top-level item: up to the next declaration at the outermost level, or up to and
        including a `;` there."""
        self._skip_to(
            start,
            consume=K.SEMICOLON,
            stop=lambda token: token.kind in _DECLARATION_KEYWORDS or self._at_declaration_start(),
        )

    def _skip_to(self, start: int, *, consume: TokenKind, stop: Callable[[Token], bool]) -> None:
        """Skip tokens up to and including `consume`, or up to a token for which `stop` holds, outside of brackets.

        Brackets and braces that the broken construct (from token `start` on) opened are skipped up to their closing
        ones first. A closing token that doesn't match the innermost open one (e.g. the `}` in `go(1, 2 }`) ends all
        of them: it belongs to something outside.
        """
        if self._index == start:
            self._advance()
        open_: Final[list[TokenKind]] = []
        for token in self._tokens[start : self._index]:
            _track_delimiter(open_, token.kind)
        while True:
            token = self._current()
            if token.kind is K.END_OF_INPUT:
                return
            if token.kind in _CLOSING and open_ and _CLOSING_OF[open_[-1]] is not token.kind:
                open_.clear()
            if not open_:
                if token.kind is consume:
                    self._advance()
                    return
                if stop(token):
                    return
            _track_delimiter(open_, token.kind)
            self._advance()

    def _report_stray_semicolon(self, token: Token) -> None:
        self._error(DiagnosticCode.STRAY_SEMICOLON, "stray `;`: remove it", token.span, "")

    # Token helpers.

    def _current(self) -> Token:
        return self._tokens[self._index]

    def _peek(self, distance: int) -> Token:
        return self._tokens[min(self._index + distance, len(self._tokens) - 1)]

    def _at(self, kind: TokenKind) -> bool:
        return self._current().kind is kind

    def _advance(self) -> Token:
        token: Final = self._current()
        if token.kind is not K.END_OF_INPUT:
            self._index += 1
        self._previous = token
        return token

    def _match(self, kind: TokenKind) -> bool:
        if self._at(kind):
            self._advance()
            return True
        return False

    def _expect(self, kind: TokenKind, what: str) -> Token:
        if not self._at(kind):
            self._fail(
                DiagnosticCode.UNEXPECTED_TOKEN,
                f"expected {what}, found {_describe(self._current())}",
                self._current().span,
            )
        return self._advance()

    def _expect_name(self, what: str) -> ast.Name:
        return self._name(self._expect(K.IDENTIFIER, what))

    def _expect_semicolon(self) -> bool:
        """Consume a `;`. If it's missing before a line break, `}` or the end, report it and go on as if it were
        there; otherwise (something else follows on the same line) report it and recover."""
        if self._match(K.SEMICOLON):
            return True
        token: Final = self._current()
        end: Final = self._previous.span
        missing_at: Final = self._source.span(end.end_offset, end.end_offset)
        if token.kind in {K.RIGHT_BRACE, K.END_OF_INPUT} or token.span.start.line > end.end.line:
            self._error(DiagnosticCode.MISSING_SEMICOLON, "missing `;`", missing_at, ";")
            return False
        self._fail(DiagnosticCode.UNEXPECTED_TOKEN, f"expected `;`, found {_describe(token)}", token.span)

    def _split_current(self, first: TokenKind, second: TokenKind) -> None:
        """Split the current token into two: its first character as `first`, the rest as `second`."""
        token: Final = self._current()
        span: Final = token.span
        middle: Final = span.start_offset + 1
        self._tokens[self._index : self._index + 1] = [
            Token(
                kind=first,
                lexeme=token.lexeme[:1],
                span=self._source.span(span.start_offset, middle),
                leading_trivia=token.leading_trivia,
            ),
            Token(kind=second, lexeme=token.lexeme[1:], span=self._source.span(middle, span.end_offset)),
        ]

    def _name(self, token: Token) -> ast.Name:
        return ast.Name(text=token.lexeme, span=token.span)

    def _span(self, start: Span, end: Span) -> Span:
        return self._source.span(start.start_offset, end.end_offset)

    def _spans_lines(self, opening: Span) -> bool:
        """Whether the last consumed token (a closing brace) is on another line than `opening`."""
        return self._previous.span.start.line != opening.start.line

    def _span_from(self, start: Span) -> Span:
        """From the start of `start` to the end of the last consumed token."""
        return self._source.span(start.start_offset, max(start.end_offset, self._previous.span.end_offset))

    def _error(self, code: DiagnosticCode, message: str, span: Span, suggestion: Optional[str] = None) -> None:
        self.diagnostics.append(Diagnostic.at(code, message, span, suggestion))

    def _fail(self, code: DiagnosticCode, message: str, span: Span, suggestion: Optional[str] = None) -> NoReturn:
        self._error(code, message, span, suggestion)
        raise _Recover


_LEXEMES: Final[Mapping[TokenKind, str]] = {
    K.LEFT_BRACE: "{",
    K.RIGHT_BRACE: "}",
    K.LEFT_PARENTHESIS: "(",
    K.RIGHT_PARENTHESIS: ")",
    K.LEFT_BRACKET: "[",
    K.RIGHT_BRACKET: "]",
}


def _describe(token: Token) -> str:
    match token.kind:
        case K.END_OF_INPUT:
            return "the end of the script"
        case K.STRING_START | K.RAW_STRING:
            return "a string"
        case K.STRING_END | K.STRING_TEXT:
            return "the end of the string"
        case K.INTERPOLATION_END:
            return "the `}` that ends the interpolation"
        case _:
            return f"`{token.lexeme}`"


def _token_value[T](token: Token, value_type: type[T]) -> T:
    value: Final = token.value
    if not isinstance(value, value_type):  # pragma: no cover - the lexer always sets the value.
        msg = f"a {token.kind.name} token without a {value_type.__name__} value"
        raise TypeError(msg)
    return value


def _starts_statement(token: Token) -> bool:
    return token.kind in _STATEMENT_KEYWORDS or token.kind in {
        K.IF,
        K.MATCH,
        K.IDENTIFIER,
        K.LEFT_BRACE,
        K.INT,
        K.FLOAT,
        K.DURATION,
        K.STRING_START,
        K.RAW_STRING,
        K.TRUE,
        K.FALSE,
        K.NONE,
        K.NOT,
        K.MINUS,
        K.LEFT_PARENTHESIS,
        K.LEFT_BRACKET,
        K.PIPE,
    }


_CLOSING_OF: Final[Mapping[TokenKind, TokenKind]] = {
    K.LEFT_BRACE: K.RIGHT_BRACE,
    K.LEFT_PARENTHESIS: K.RIGHT_PARENTHESIS,
    K.LEFT_BRACKET: K.RIGHT_BRACKET,
    K.INTERPOLATION_START: K.INTERPOLATION_END,
}


def _track_delimiter(open_: list[TokenKind], kind: TokenKind) -> None:
    """Update the stack of open brackets and braces for a token of `kind`."""
    if kind in _OPENING:
        open_.append(kind)
    elif kind in _CLOSING and open_:
        if _CLOSING_OF[open_[-1]] is kind:
            open_.pop()
        else:
            open_.clear()


_POSTFIX_STARTS: Final = frozenset({K.LEFT_PARENTHESIS, K.DOT, K.QUESTION_DOT, K.LEFT_BRACKET, K.COLON_COLON})


def _has_final_else(expression: ast.IfExpression) -> bool:
    """Whether an `if`/`else if` chain ends with a plain `else` block."""
    branch: Final = expression.else_branch
    if branch is None:
        return False
    return isinstance(branch, ast.Block) or _has_final_else(branch)


def _bindings(pattern: ast.Pattern) -> list[ast.BindingPattern]:
    """The bindings in `pattern`, except inside nested alternatives (which report their own) and bare UpperCamelCase
    names (reported as unqualified variants)."""
    match pattern:
        case ast.BindingPattern(name=name):
            return [] if name.text[0].isupper() else [pattern]
        case ast.VariantPattern(arguments=arguments) if arguments is not None:
            return [binding for argument in arguments for binding in _bindings(argument)]
        case _:
            return []


def _to_place(expression: ast.Expression) -> Optional[ast.Place]:
    """The assignment target `expression` stands for (§3.4 `place`), or `None` if it isn't one."""
    indices: Final[list[ast.Expression]] = []
    base = expression
    while isinstance(base, ast.Index):
        indices.append(base.index)
        base = base.target
    indices.reverse()
    if isinstance(base, ast.NameReference):
        return ast.Place(library=None, name=base.name, indices=tuple(indices), span=expression.span)
    if isinstance(base, ast.FieldAccess) and not base.optional and isinstance(base.target, ast.NameReference):
        return ast.Place(library=base.target.name, name=base.field, indices=tuple(indices), span=expression.span)
    return None
