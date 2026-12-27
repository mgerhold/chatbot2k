"""Blocks → code (spec §8): a Blockly workspace (shapes in `model`) back into a syntax tree, printed canonically.

The tree has no source positions (every span is `NO_SPAN`); the printer doesn't need them. What can't be turned into
code is a `BlockProblem` with the block's id: an empty slot, a name or number that isn't one, an unknown block. The
code is still produced, with `_` in empty value slots, so the editor can show it; the problems keep it from being
saved, as the parser refuses the `_`.

Raw blocks (§8.2 "fallback") hold code the user typed: it's parsed and becomes part of the tree, so it's printed
canonically too.
"""

from collections.abc import Callable
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import cast
from typing import final

from chatbot2k.scripting import ast
from chatbot2k.scripting.blocks.model import OPERATOR_BLOCK_TYPES
from chatbot2k.scripting.blocks.model import UNARY_BLOCKS
from chatbot2k.scripting.lexer import DURATION_UNITS
from chatbot2k.scripting.lexer import DurationValue
from chatbot2k.scripting.lexer import Token
from chatbot2k.scripting.lexer import TokenKind
from chatbot2k.scripting.lexer import tokenize
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.printer import print_script
from chatbot2k.scripting.source import Position
from chatbot2k.scripting.source import Span

NO_SPAN: Final = Span(0, 0, Position(1, 1), Position(1, 1))
_MISSING: Final = "_"  # Written for an empty slot.

type _Block = Mapping[str, object]


@final
@dataclass(frozen=True, slots=True)
class BlockProblem:
    """Why a block can't become code; `block_id` is Blockly's id of the block (`None` if it has none)."""

    block_id: Optional[str]
    message: str


@final
@dataclass(frozen=True, slots=True)
class GeneratedCode:
    code: str  # Canonical (printer) text.
    problems: tuple[BlockProblem, ...]


@final
@dataclass(frozen=True, slots=True)
class ReadBlocks:
    script: ast.Script
    problems: tuple[BlockProblem, ...]
    matches: Mapping[str, ast.MatchExpression]  # The `match` nodes of blocks with an id, by the id.


def blocks_to_code(workspace: object) -> GeneratedCode:
    read: Final = read_blocks(workspace)
    return GeneratedCode(print_script(read.script), read.problems)


def read_blocks(workspace: object) -> ReadBlocks:
    reader: Final = _Reader()
    root: Final = _mapping(workspace)
    top: Final = _list(_mapping(root.get("blocks")).get("blocks"))
    items: Final = [reader.top_item(_mapping(item)) for item in top]
    script: Final = ast.Script(
        items=tuple(item for item in items if item is not None),
        end_comments=_comments(root.get("endComments")),
        span=NO_SPAN,
    )
    return ReadBlocks(script, tuple(reader.problems), reader.matches)


def _mapping(value: object) -> _Block:
    return cast(_Block, value) if isinstance(value, dict) else {}


def _optional_mapping(value: object) -> Optional[_Block]:
    return cast(_Block, value) if isinstance(value, dict) else None


def _list(value: object) -> list[object]:
    return cast(list[object], value) if isinstance(value, list) else []


def _name(text: str) -> ast.Name:
    return ast.Name(text=text, span=NO_SPAN)


def _comments(value: object) -> tuple[ast.Comment, ...]:
    return tuple(
        ast.Comment(text=str(item.get("text", "")), blank_line_before=item.get("blank") is True, span=NO_SPAN)
        for item in map(_mapping, _list(value))
    )


def _layout(block: _Block) -> ast.Layout:
    layout: Final = _mapping(_mapping(block.get("extraState")).get("layout"))
    return ast.Layout(
        comments_before=_comments(layout.get("before")),
        blank_line_before=layout.get("blank") is True,
        comments_after=tuple(
            ast.Comment(text=str(text), blank_line_before=False, span=NO_SPAN) for text in _list(layout.get("after"))
        ),
    )


def _token(text: str, kinds: frozenset[TokenKind]) -> Optional[Token]:
    """The token `text` consists of, if it's exactly one token of one of `kinds`."""
    lexed: Final = tokenize(text)
    if lexed.diagnostics or len(lexed.tokens) != 2 or lexed.tokens[0].kind not in kinds:  # noqa: PLR2004 (+ end)
        return None
    return lexed.tokens[0]


_IDENTIFIER: Final = frozenset({TokenKind.IDENTIFIER})
_INT: Final = frozenset({TokenKind.INT})
_NUMBER: Final = frozenset({TokenKind.INT, TokenKind.FLOAT})


@final
class _Reader:
    def __init__(self) -> None:
        self.problems: Final[list[BlockProblem]] = []
        self.matches: Final[dict[str, ast.MatchExpression]] = {}

    def _problem(self, block: _Block, message: str) -> None:
        block_id: Final = block.get("id")
        self.problems.append(BlockProblem(block_id if isinstance(block_id, str) else None, message))

    # Access to fields, inputs and the extra state.

    @staticmethod
    def _extra(block: _Block) -> _Block:
        return _mapping(block.get("extraState"))

    @staticmethod
    def _flag(block: _Block, name: str) -> bool:
        value: Final = _mapping(block.get("fields")).get(name)
        return value is True or value == "TRUE"

    @staticmethod
    def _input(block: _Block, name: str) -> Optional[_Block]:
        found: Final = _mapping(_mapping(block.get("inputs")).get(name)).get("block")
        return _optional_mapping(found)

    def _text(self, block: _Block, name: str) -> str:
        value: Final = _mapping(block.get("fields")).get(name, "")
        return value if isinstance(value, str) else str(value)

    def _identifier(self, block: _Block, name: str) -> ast.Name:
        text: Final = self._text(block, name)
        if _token(text, _IDENTIFIER) is None:
            self._problem(block, f"`{text}` isn't a valid name" if text else "a name is missing")
        return _name(text or _MISSING)

    def _optional_name(self, block: _Block, name: str) -> Optional[ast.Name]:
        return self._identifier(block, name) if self._text(block, name) else None

    def _count(self, block: _Block, key: str) -> int:
        value: Final = self._extra(block).get(key)
        return value if isinstance(value, int) and value > 0 else 0

    def _required[T](self, block: _Block, name: str, read: Callable[[_Block], T], missing: T, what: str) -> T:
        found: Final = self._input(block, name)
        if found is None:
            self._problem(block, f"{what} is missing")
            return missing
        return read(found)

    def _value(self, block: _Block, name: str) -> ast.Expression:
        return self._required(
            block, name, self.expression, ast.NameReference(name=_name(_MISSING), span=NO_SPAN), "a value"
        )

    def _optional_value(self, block: _Block, name: str) -> Optional[ast.Expression]:
        found: Final = self._input(block, name)
        return None if found is None else self.expression(found)

    def _type(self, block: _Block, name: str) -> ast.TypeExpression:
        missing: Final = ast.NamedType(library=None, name=_name(_MISSING), arguments=(), span=NO_SPAN)
        found: Final = self._required(block, name, self.type, missing, "a type")
        if isinstance(found, ast.BoundedType):
            self._problem(block, "a type with a range only works for `main`'s parameters")
            return missing
        return found

    def _pattern(self, block: _Block, name: str) -> ast.Pattern:
        return self._required(block, name, self.pattern, ast.WildcardPattern(span=NO_SPAN), "a pattern")

    def _numbered[T](self, block: _Block, prefix: str, key: str, read: Callable[[_Block, str], T]) -> tuple[T, ...]:
        return tuple(read(block, f"{prefix}{index}") for index in range(self._count(block, key)))

    def _call_arguments(self, block: _Block) -> tuple[ast.Expression, ...]:
        """The arguments of a call block; trailing empty slots are left out (optional parameters, §8.2)."""
        count: Final = self._count(block, "argCount")
        used: Final = max((i + 1 for i in range(count) if self._input(block, f"ARG{i}") is not None), default=0)
        return tuple(self._value(block, f"ARG{index}") for index in range(used))

    def _stack(self, block: _Block, name: str) -> list[_Block]:
        result: Final[list[_Block]] = []
        current = self._input(block, name)
        while current is not None:
            result.append(current)
            next_ = _mapping(current.get("next")).get("block")
            current = _optional_mapping(next_)
        return result

    def _body(self, block: _Block, name: str) -> ast.Block:
        state: Final = _mapping(_mapping(self._extra(block).get("bodies")).get(name))
        value_block: Final = self._input(block, f"{name}_VALUE")
        statements: Final[list[ast.Statement]] = []
        for item in self._stack(block, name):
            statements.extend(self.statement(item))
        value_layout = ast.NO_LAYOUT
        if value_block is not None:
            layout = _mapping(state.get("valueLayout"))
            value_layout = _layout({"extraState": {"layout": layout}})
        return ast.Block(
            statements=tuple(statements),
            value=None if value_block is None else self.expression(value_block),
            value_layout=value_layout,
            end_comments=_comments(state.get("end")),
            span=NO_SPAN,
        )

    # Declarations.

    def top_item(self, block: _Block) -> Optional[ast.TopItem]:  # noqa: PLR0911 (one case per declaration)
        layout: Final = _layout(block)
        exported: Final = self._flag(block, "EXPORTED")
        extra: Final = self._extra(block)
        match block.get("type"):
            case "v3_import":
                return ast.ImportDeclaration(
                    library=self._identifier(block, "LIBRARY"),
                    alias=self._optional_name(block, "ALIAS"),
                    layout=layout,
                    span=NO_SPAN,
                )
            case "v3_function" | "v3_main" as type_:
                return ast.FunctionDeclaration(
                    exported=exported,
                    name=_name("main") if type_ == "v3_main" else self._identifier(block, "NAME"),
                    parameters=tuple(self._parameter(item) for item in self._stack(block, "PARAMS")),
                    return_type=None if self._input(block, "RESULT") is None else self._type(block, "RESULT"),
                    body=self._body(block, "BODY"),
                    layout=layout,
                    span=NO_SPAN,
                )
            case "v3_record":
                return ast.RecordDeclaration(
                    exported=exported,
                    name=self._identifier(block, "NAME"),
                    fields=tuple(self._field(item) for item in self._stack(block, "FIELDS")),
                    end_comments=_comments(extra.get("endComments")),
                    layout=layout,
                    multiline=extra.get("multiline") is True,
                    span=NO_SPAN,
                )
            case "v3_enum":
                variants = tuple(self._variant(item) for item in self._stack(block, "VARIANTS"))
                if not variants:
                    self._problem(block, "an enum needs at least one variant")
                return ast.EnumDeclaration(
                    exported=exported,
                    name=self._identifier(block, "NAME"),
                    variants=variants,
                    end_comments=_comments(extra.get("endComments")),
                    layout=layout,
                    multiline=extra.get("multiline") is True,
                    span=NO_SPAN,
                )
            case "v3_const":
                return ast.ConstDeclaration(
                    exported=exported,
                    name=self._identifier(block, "NAME"),
                    type=self._type(block, "TYPE"),
                    value=self._value(block, "VALUE"),
                    layout=layout,
                    span=NO_SPAN,
                )
            case "v3_store":
                return ast.StoreDeclaration(
                    exported=exported,
                    name=self._identifier(block, "NAME"),
                    per_user=self._flag(block, "PER_USER"),
                    type=self._type(block, "TYPE"),
                    initial_value=self._value(block, "VALUE"),
                    layout=layout,
                    span=NO_SPAN,
                )
            case "v3_signal":
                return ast.SignalDeclaration(
                    exported=exported, name=self._identifier(block, "NAME"), layout=layout, span=NO_SPAN
                )
            case "v3_raw_statement":
                return self._raw_items(block)
            case _:
                # Loose statement or value blocks beside the declarations aren't code (Blockly allows them).
                self._problem(block, "only declarations can stand on their own: put this block into a function")
                return None

    def _raw_items(self, block: _Block) -> Optional[ast.TopItem]:
        parsed: Final = parse(self._text(block, "CODE"))
        if parsed.diagnostics or len(parsed.script.items) != 1:
            self._problem(
                block, "this code isn't one declaration" if not parsed.diagnostics else parsed.diagnostics[0].message
            )
            return None
        return parsed.script.items[0]

    def _parameter(self, block: _Block) -> ast.Parameter:
        return ast.Parameter(
            mutable=self._flag(block, "MUTABLE"),
            name=self._identifier(block, "NAME"),
            type=self._required(
                block,
                "TYPE",
                self.type,
                ast.NamedType(library=None, name=_name(_MISSING), arguments=(), span=NO_SPAN),
                "a type",
            ),
            span=NO_SPAN,
        )

    def _field(self, block: _Block) -> ast.FieldDeclaration:
        return ast.FieldDeclaration(
            name=self._identifier(block, "NAME"), type=self._type(block, "TYPE"), layout=_layout(block), span=NO_SPAN
        )

    def _variant(self, block: _Block) -> ast.VariantDeclaration:
        fields: Final = tuple(self._field(item) for item in self._stack(block, "FIELDS"))
        return ast.VariantDeclaration(
            name=self._identifier(block, "NAME"), fields=fields or None, layout=_layout(block), span=NO_SPAN
        )

    # Types.

    def type(self, block: _Block) -> ast.ParameterType:
        match block.get("type"):
            case "v3_type":
                return ast.NamedType(
                    library=self._optional_name(block, "LIBRARY"),
                    name=self._identifier(block, "NAME"),
                    arguments=self._numbered(block, "ARG", "argCount", self._type),
                    span=NO_SPAN,
                )
            case "v3_type_optional":
                return ast.OptionalType(inner=self._type(block, "INNER"), span=NO_SPAN)
            case "v3_type_bounded":
                return ast.BoundedType(
                    base=self._identifier(block, "BASE"),
                    low=self._bound(block, "LOW"),
                    high=self._bound(block, "HIGH"),
                    inclusive=self._flag(block, "INCLUSIVE"),
                    span=NO_SPAN,
                )
            case _:
                self._problem(block, "this block isn't a type")
                return ast.NamedType(library=None, name=_name(_MISSING), arguments=(), span=NO_SPAN)

    def _bound(self, block: _Block, name: str) -> ast.BoundValue:
        text: Final = self._text(block, name)
        if text[:1].isalpha() or text[:1] == "_":
            return ast.ConstantBound(name=self._identifier(block, name), span=NO_SPAN)
        negative, value, digits = self._number(block, name, _NUMBER)
        return ast.NumberBound(value=-value if negative else value, text=digits, span=NO_SPAN)

    def _number(self, block: _Block, name: str, kinds: frozenset[TokenKind]) -> tuple[bool, int | float, str]:
        """A number field: whether it has a leading `-`, its value and its digits as written."""
        text: Final = self._text(block, name).strip()
        digits: Final = text.removeprefix("-")
        token: Final = _token(digits, kinds)
        value: Final = None if token is None else token.value
        if not isinstance(value, int | float):
            self._problem(block, f"`{text}` isn't a number" if text else "a number is missing")
            return False, 0, "0"
        return text.startswith("-"), value, digits

    # Statements.

    def statement(self, block: _Block) -> list[ast.Statement]:  # noqa: PLR0911 (one case per statement)
        layout: Final = _layout(block)
        match block.get("type"):
            case "v3_let":
                target = self._pattern(block, "TARGET")
                mutable = self._flag(block, "MUTABLE")
                if mutable and not isinstance(target, ast.BindingPattern):
                    self._problem(block, "only a name can be `mutable`")
                type_block = self._input(block, "TYPE")
                return [
                    ast.LetStatement(
                        mutable=mutable,
                        target=target,
                        type=None if type_block is None else self._type(block, "TYPE"),
                        value=self._value(block, "VALUE"),
                        layout=layout,
                        span=NO_SPAN,
                    )
                ]
            case "v3_set":
                operator = self._text(block, "OP")
                if operator not in {o.value for o in ast.AssignOperator}:
                    self._problem(block, f"`{operator}` isn't an assignment")
                    operator = "="
                return [
                    ast.AssignStatement(
                        place=self._place(block),
                        operator=ast.AssignOperator(operator),
                        value=self._value(block, "VALUE"),
                        layout=layout,
                        span=NO_SPAN,
                    )
                ]
            case "v3_for":
                return [
                    ast.ForStatement(
                        first=self._identifier(block, "FIRST"),
                        second=self._optional_name(block, "SECOND"),
                        iterable=self._value(block, "ITERABLE"),
                        body=self._body(block, "BODY"),
                        layout=layout,
                        span=NO_SPAN,
                    )
                ]
            case "v3_while":
                return [
                    ast.WhileStatement(
                        condition=self._value(block, "CONDITION"),
                        body=self._body(block, "BODY"),
                        layout=layout,
                        span=NO_SPAN,
                    )
                ]
            case "v3_break":
                return [ast.BreakStatement(layout=layout, span=NO_SPAN)]
            case "v3_continue":
                return [ast.ContinueStatement(layout=layout, span=NO_SPAN)]
            case "v3_return":
                return [ast.ReturnStatement(value=self._optional_value(block, "VALUE"), layout=layout, span=NO_SPAN)]
            case "v3_spawn":
                call = self._value(block, "CALL")
                if not isinstance(call, ast.Call):
                    self._problem(block, "`spawn` needs a call")
                    call = ast.Call(callee=call, arguments=(), span=NO_SPAN)
                return [ast.SpawnStatement(call=call, layout=layout, span=NO_SPAN)]
            case "v3_raw_statement":
                return self._raw_statements(block)
            case _:
                expression = self.expression(block)
                if not isinstance(expression, ast.Call | ast.Block | ast.IfExpression | ast.MatchExpression):
                    self._problem(block, "this value can't stand on its own: use it in a statement")
                block_like = isinstance(expression, ast.Block | ast.IfExpression | ast.MatchExpression)
                return [
                    ast.ExpressionStatement(
                        expression=expression, semicolon=not block_like, layout=layout, span=NO_SPAN
                    )
                ]

    def _raw_statements(self, block: _Block) -> list[ast.Statement]:
        parsed: Final = parse(f"function f() {{\n{self._text(block, 'CODE')}\n}}\n")
        if parsed.diagnostics:
            self._problem(block, parsed.diagnostics[0].message)
            return []
        function: Final = cast(ast.FunctionDeclaration, parsed.script.items[0])
        statements: Final = list(function.body.statements)
        if function.body.value is not None:
            self._problem(block, "the last statement needs a `;`")
        return statements

    def _place(self, block: _Block) -> ast.Place:
        missing: Final = ast.Place(library=None, name=_name(_MISSING), indices=(), span=NO_SPAN)
        found: Final = self._input(block, "PLACE")
        if found is None:
            self._problem(block, "the variable or store to change is missing")
            return missing
        indices: Final[list[ast.Expression]] = []
        base = found
        while base.get("type") == "v3_item_at":
            indices.append(self._value(base, "INDEX"))
            inner = self._input(base, "TARGET")
            if inner is None:
                self._problem(base, "a value is missing")
                return missing
            base = inner
        indices.reverse()
        target: Final = self._input(base, "TARGET")
        if base.get("type") == "v3_get":
            return ast.Place(library=None, name=self._identifier(base, "NAME"), indices=tuple(indices), span=NO_SPAN)
        if (
            base.get("type") == "v3_field"
            and not self._flag(base, "OPTIONAL")
            and target is not None
            and target.get("type") == "v3_get"
        ):
            return ast.Place(
                library=self._identifier(target, "NAME"),
                name=self._identifier(base, "FIELD"),
                indices=tuple(indices),
                span=NO_SPAN,
            )
        self._problem(found, "only a variable, a store or an item of one can be changed")
        return missing

    # Expressions.

    def expression(self, block: _Block) -> ast.Expression:  # noqa: C901, PLR0911, PLR0912 (one case per block)
        type_: Final = block.get("type")
        extra: Final = self._extra(block)
        match type_:
            case "v3_number":
                negative, value, digits = self._number(block, "NUM", _NUMBER)
                if self._text(block, "KIND") == "Float" and isinstance(value, int):
                    value, digits = float(value), f"{digits}.0"
                result: ast.Expression = (
                    ast.FloatLiteral(value=value, text=digits, span=NO_SPAN)
                    if isinstance(value, float)
                    else ast.IntLiteral(value=value, text=digits, span=NO_SPAN)
                )
                if negative:
                    result = ast.UnaryExpression(operator=ast.UnaryOperator.NEGATE, operand=result, span=NO_SPAN)
                return result
            case "v3_duration":
                unit = self._text(block, "UNIT")
                _, amount, digits = self._number(block, "AMOUNT", _INT)
                if unit not in DURATION_UNITS:
                    self._problem(block, f"`{unit}` isn't a unit of time")
                    unit = "s"
                return ast.DurationLiteral(value=DurationValue(int(amount), unit), text=f"{digits}{unit}", span=NO_SPAN)
            case "v3_bool":
                return ast.BoolLiteral(value=self._flag(block, "BOOL"), span=NO_SPAN)
            case "v3_none":
                return ast.NoneLiteral(span=NO_SPAN)
            case "v3_text":
                text = self._text(block, "TEXT")
                return ast.StringLiteral(parts=(text,) if text else (), raw=self._flag(block, "RAW"), span=NO_SPAN)
            case "v3_text_values":
                return self._text_values(block)
            case "v3_get":
                return ast.NameReference(name=self._identifier(block, "NAME"), span=NO_SPAN)
            case "v3_field":
                return ast.FieldAccess(
                    target=self._value(block, "TARGET"),
                    field=self._identifier(block, "FIELD"),
                    optional=self._flag(block, "OPTIONAL"),
                    span=NO_SPAN,
                )
            case "v3_item_at":
                return ast.Index(target=self._value(block, "TARGET"), index=self._value(block, "INDEX"), span=NO_SPAN)
            case "v3_call":
                name = ast.NameReference(name=self._identifier(block, "NAME"), span=NO_SPAN)
                owner = self._optional_name(block, "NAMESPACE")
                callee: ast.Expression = (
                    name
                    if owner is None
                    else ast.FieldAccess(
                        target=ast.NameReference(name=owner, span=NO_SPAN),
                        field=name.name,
                        optional=False,
                        span=NO_SPAN,
                    )
                )
                return ast.Call(callee=callee, arguments=self._call_arguments(block), span=NO_SPAN)
            case "v3_method":
                method = ast.FieldAccess(
                    target=self._value(block, "TARGET"),
                    field=self._identifier(block, "NAME"),
                    optional=self._flag(block, "OPTIONAL"),
                    span=NO_SPAN,
                )
                return ast.Call(callee=method, arguments=self._call_arguments(block), span=NO_SPAN)
            case "v3_block":
                return self._body(block, "BODY")
            case "v3_if":
                return self._if(block)
            case "v3_match" | "v3_when_triggered":
                scrutinee = (
                    self._value(block, "SCRUTINEE")
                    if type_ == "v3_match"
                    else ast.NameReference(name=self._identifier(block, "NAME"), span=NO_SPAN)
                )
                arms = tuple(self._arm(item) for item in self._stack(block, "ARMS"))
                if not arms:
                    self._problem(block, "a `match` needs at least one arm")
                match = ast.MatchExpression(
                    scrutinee=scrutinee, arms=arms, end_comments=_comments(extra.get("endComments")), span=NO_SPAN
                )
                if isinstance(block_id := block.get("id"), str):
                    self.matches[block_id] = match
                return match
            case "v3_not" | "v3_negate":
                operator = next(o for o, name in UNARY_BLOCKS.items() if name == type_)
                return ast.UnaryExpression(operator=operator, operand=self._value(block, "VALUE"), span=NO_SPAN)
            case str() if type_ in OPERATOR_BLOCK_TYPES:
                return self._binary(block)
            case "v3_variant":
                variant = ast.VariantReference(
                    library=self._optional_name(block, "LIBRARY"),
                    enum=self._identifier(block, "ENUM"),
                    variant=self._identifier(block, "VARIANT"),
                    span=NO_SPAN,
                )
                arguments = self._numbered(block, "ARG", "argCount", self._value)
                if not arguments and extra.get("call") is not True:
                    return variant
                return ast.Call(callee=variant, arguments=arguments, span=NO_SPAN)
            case "v3_fulfill" | "v3_refund":
                decision = ast.VariantReference(
                    library=None,
                    enum=_name("Decision"),
                    variant=_name("Fulfill" if type_ == "v3_fulfill" else "Refund"),
                    span=NO_SPAN,
                )
                if type_ == "v3_fulfill":
                    return decision
                return ast.Call(callee=decision, arguments=(self._value(block, "REASON"),), span=NO_SPAN)
            case "v3_list":
                return ast.ListLiteral(elements=self._numbered(block, "ITEM", "itemCount", self._value), span=NO_SPAN)
            case "v3_map":
                entries = tuple(
                    ast.MapEntry(
                        key=self._value(block, f"KEY{index}"), value=self._value(block, f"VALUE{index}"), span=NO_SPAN
                    )
                    for index in range(self._count(block, "itemCount"))
                )
                return ast.MapLiteral(entries=entries, span=NO_SPAN)
            case "v3_record_value":
                return self._record_literal(block)
            case "v3_lambda":
                parameters = tuple(_name(str(name)) for name in _list(extra.get("parameters")))
                body = self._body(block, "BODY") if extra.get("block") is True else self._value(block, "VALUE")
                return ast.Lambda(parameters=parameters, body=body, span=NO_SPAN)
            case "v3_as" | "v3_parse":
                return ast.Cast(
                    kind=ast.CastKind.AS if type_ == "v3_as" else ast.CastKind.PARSE,
                    type=self._type(block, "TYPE"),
                    argument=self._value(block, "VALUE"),
                    span=NO_SPAN,
                )
            case "v3_raw_expression":
                return self._raw_expression(block)
            case _:
                self._problem(block, "this block isn't a value")
                return ast.NameReference(name=_name(_MISSING), span=NO_SPAN)

    def _text_values(self, block: _Block) -> ast.StringLiteral:
        parts: Final[list[str | ast.Interpolation]] = []
        for index, kind in enumerate(_list(self._extra(block).get("parts"))):
            if kind == "value":
                parts.append(
                    ast.Interpolation(
                        expression=self._value(block, f"PART{index}"),
                        debug=self._flag(block, f"DEBUG{index}"),
                        span=NO_SPAN,
                    )
                )
            elif text := self._text(block, f"PART{index}"):
                if parts and isinstance(parts[-1], str):
                    parts[-1] += text
                else:
                    parts.append(text)
        return ast.StringLiteral(parts=tuple(parts), raw=False, span=NO_SPAN)

    def _binary(self, block: _Block) -> ast.BinaryExpression:
        operator = self._text(block, "OP")
        values: Final = {o.value: o for o in ast.BinaryOperator}
        if operator not in values:
            self._problem(block, f"`{operator}` isn't an operator")
            operator = "+"
        return ast.BinaryExpression(
            left=self._value(block, "LEFT"),
            operator=values[operator],
            right=self._value(block, "RIGHT"),
            span=NO_SPAN,
        )

    def _record_literal(self, block: _Block) -> ast.RecordLiteral:
        extra: Final = self._extra(block)
        fields: Final[list[ast.FieldInitializer]] = []
        for index, field in enumerate(map(_mapping, _list(extra.get("fields")))):
            name = _name(str(field.get("name", "")))
            shorthand = field.get("shorthand") is True
            value = ast.NameReference(name=name, span=NO_SPAN) if shorthand else self._value(block, f"FIELD{index}")
            fields.append(ast.FieldInitializer(name=name, value=value, shorthand=shorthand, span=NO_SPAN))
        return ast.RecordLiteral(
            library=self._optional_name(block, "LIBRARY"),
            name=self._identifier(block, "NAME"),
            fields=tuple(fields),
            base=self._value(block, "BASE") if extra.get("base") is True else None,
            multiline=extra.get("multiline") is True,
            span=NO_SPAN,
        )

    def _if(self, block: _Block) -> ast.IfExpression:
        extra: Final = self._extra(block)
        count: Final = 1 + self._count(block, "elseIfCount")
        branch: Optional[ast.Block | ast.IfExpression] = (
            self._body(block, "ELSE") if extra.get("hasElse") is True else None
        )
        for index in reversed(range(count)):
            condition_block = self._input(block, f"IF{index}")
            condition: ast.Expression | ast.LetCondition = (
                ast.LetCondition(
                    pattern=self._pattern(condition_block, "PATTERN"),
                    value=self._value(condition_block, "VALUE"),
                    span=NO_SPAN,
                )
                if condition_block is not None and condition_block.get("type") == "v3_let_condition"
                else self._value(block, f"IF{index}")
            )
            branch = ast.IfExpression(
                condition=condition, then_block=self._body(block, f"DO{index}"), else_branch=branch, span=NO_SPAN
            )
        return cast(ast.IfExpression, branch)

    def _arm(self, block: _Block) -> ast.MatchArm:
        body: Final = (
            self._body(block, "BODY") if self._extra(block).get("block") is True else self._value(block, "VALUE")
        )
        return ast.MatchArm(pattern=self._pattern(block, "PATTERN"), body=body, layout=_layout(block), span=NO_SPAN)

    def _raw_expression(self, block: _Block) -> ast.Expression:
        parsed: Final = parse(f"const X: Int = (\n{self._text(block, 'CODE')}\n);\n")
        if parsed.diagnostics:
            self._problem(block, parsed.diagnostics[0].message)
            return ast.NameReference(name=_name(_MISSING), span=NO_SPAN)
        return cast(ast.ConstDeclaration, parsed.script.items[0]).value

    # Patterns.

    def pattern(self, block: _Block) -> ast.Pattern:  # noqa: PLR0911 (one case per pattern)
        match block.get("type"):
            case "v3_pattern_wildcard":
                return ast.WildcardPattern(span=NO_SPAN)
            case "v3_pattern_binding":
                return ast.BindingPattern(name=self._identifier(block, "NAME"), span=NO_SPAN)
            case "v3_pattern_variant":
                arguments = self._numbered(block, "ARG", "argCount", self._pattern)
                return ast.VariantPattern(
                    library=self._optional_name(block, "LIBRARY"),
                    enum=self._identifier(block, "ENUM"),
                    variant=self._identifier(block, "VARIANT"),
                    arguments=arguments or None,
                    span=NO_SPAN,
                )
            case "v3_pattern_int":
                negative, value, digits = self._number(block, "VALUE", _INT)
                return ast.IntPattern(value=-int(value) if negative else int(value), text=digits, span=NO_SPAN)
            case "v3_pattern_text":
                return ast.StringPattern(value=self._text(block, "TEXT"), raw=self._flag(block, "RAW"), span=NO_SPAN)
            case "v3_pattern_bool":
                return ast.BoolPattern(value=self._flag(block, "BOOL"), span=NO_SPAN)
            case "v3_pattern_range":
                low_negative, low, low_text = self._number(block, "LOW", _INT)
                high_negative, high, high_text = self._number(block, "HIGH", _INT)
                return ast.RangePattern(
                    low=-int(low) if low_negative else int(low),
                    high=-int(high) if high_negative else int(high),
                    inclusive=self._flag(block, "INCLUSIVE"),
                    low_text=low_text,
                    high_text=high_text,
                    span=NO_SPAN,
                )
            case "v3_pattern_alternative":
                alternatives = self._numbered(block, "ITEM", "itemCount", self._pattern)
                if len(alternatives) < 2:  # noqa: PLR2004
                    self._problem(block, "alternatives need at least two patterns")
                return ast.AlternativePattern(alternatives=alternatives, span=NO_SPAN)
            case _:
                self._problem(block, "this block isn't a pattern")
                return ast.WildcardPattern(span=NO_SPAN)
