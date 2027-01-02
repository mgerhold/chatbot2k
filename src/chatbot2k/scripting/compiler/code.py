"""Compiles checked function bodies and initializers into Python closures (spec §7.2).

Every expression becomes a closure `f(frame) -> value` and every statement a closure `f(frame) -> signal`, built
once. A frame is a flat list of slots (see `analysis`). Code that may suspend compiles to `async def` closures; the
rest is plain synchronous Python (`Code.suspends` tells which). Statements signal `break`, `continue` and `return`
by returning `BREAK`, `CONTINUE` or `RETURN` (the returned value is in the frame's return slot); a block in value
position (`let x = if c { 1 } else { return 0; };`) raises `Jump` instead, which the enclosing statement or function
turns back into a signal.

Steps (§7.3) are counted inline: one per statement, loop iteration and function or lambda call. In async code, loop
back-edges, calls of suspending functions and higher-order methods (`map`, `filter`, …) are yield points.
"""

import inspect
import operator
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.script_runs.errors import ExecutionError
from chatbot2k.scripting import ast
from chatbot2k.scripting.builtins.host import host_of
from chatbot2k.scripting.builtins.scripts import call_script
from chatbot2k.scripting.catalogue.functions import BuiltinFunction
from chatbot2k.scripting.catalogue.functions import namespace_function
from chatbot2k.scripting.catalogue.methods import method as find_method
from chatbot2k.scripting.catalogue.methods import receiver_name
from chatbot2k.scripting.catalogue.signatures import ParameterMode
from chatbot2k.scripting.catalogue.signatures import Signature
from chatbot2k.scripting.checker.scopes import SymbolKind
from chatbot2k.scripting.checker.types import ASSET
from chatbot2k.scripting.checker.types import STRING
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.checker.types import ListType
from chatbot2k.scripting.checker.types import MapType
from chatbot2k.scripting.checker.types import OptionType
from chatbot2k.scripting.checker.types import PrimitiveType
from chatbot2k.scripting.checker.types import RecordType
from chatbot2k.scripting.checker.types import StoreEntryType
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.checker.walk import SCRIPTS_CALL
from chatbot2k.scripting.checker.walk import SCRIPTS_NAMESPACE
from chatbot2k.scripting.checker.walk import CallKind
from chatbot2k.scripting.checker.walk import CallTarget
from chatbot2k.scripting.checker.walk import descendants
from chatbot2k.scripting.checker.walk import is_lambda
from chatbot2k.scripting.compiler import operators
from chatbot2k.scripting.compiler.analysis import RETURN_SLOT
from chatbot2k.scripting.compiler.analysis import method_waits
from chatbot2k.scripting.compiler.analysis import waits
from chatbot2k.scripting.compiler.patterns import Matcher
from chatbot2k.scripting.compiler.patterns import matcher
from chatbot2k.scripting.compiler.shared import CompileError
from chatbot2k.scripting.compiler.shared import FunctionCell
from chatbot2k.scripting.compiler.shared import Layout
from chatbot2k.scripting.compiler.shared import Shared
from chatbot2k.scripting.printer import print_expression
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.runtime.run import PerType
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.run import pauses
from chatbot2k.scripting.runtime.run import run_to_end
from chatbot2k.scripting.runtime.run import run_with_pauses
from chatbot2k.scripting.runtime.spawn import count_spawn
from chatbot2k.scripting.runtime.text import formatter
from chatbot2k.scripting.runtime.values import INT_LIMIT
from chatbot2k.scripting.runtime.values import NONE
from chatbot2k.scripting.runtime.values import Duration
from chatbot2k.scripting.runtime.values import field_index
from chatbot2k.scripting.runtime.values import record_class
from chatbot2k.scripting.runtime.values import unwrap
from chatbot2k.scripting.runtime.values import variant_class
from chatbot2k.scripting.runtime.values import variant_value
from chatbot2k.scripting.runtime.values import wrap
from chatbot2k.scripting.source import Span

type Value = Any  # A value of the language (see `runtime.values`).
type Frame = list[Value]
type Fn = Callable[[Frame], Value]
type Step = Callable[[Frame, Value], Value]  # The rest of a chain link, given the receiver's value.


@final
@dataclass(frozen=True, slots=True)
class Code:
    fn: Fn  # Returns the value (or signal); an awaitable of it if `suspends`.
    suspends: bool


@final
class Signal:
    __slots__ = ("name",)

    def __init__(self, name: str) -> None:
        self.name: Final = name

    def __repr__(self) -> str:
        return self.name


BREAK: Final = Signal("BREAK")
CONTINUE: Final = Signal("CONTINUE")
RETURN: Final = Signal("RETURN")
_SHORT: Final = Signal("SHORT")  # A `?.` chain met `none`: the rest of the chain is skipped.


@final
class Jump(Exception):  # noqa: N818 (control flow, not an error)
    """A `break`, `continue` or `return` leaving a block in value position."""

    def __init__(self, signal: Signal) -> None:
        super().__init__(signal.name)
        self.signal: Final = signal


def asynchronous(code: Code) -> Callable[[Frame], Awaitable[Value]]:
    """`code` as an async closure (a sync one is adapted)."""
    if code.suspends:
        return code.fn
    fn: Final = code.fn

    async def adapted(frame: Frame) -> Value:
        return fn(frame)

    return adapted


def discard(_value: Value) -> None:  # noqa: ANN401
    return None


def as_tuple(*values: Value) -> tuple[Value, ...]:
    return values


def as_dict(*items: Value) -> dict[Value, Value]:
    return dict(zip(items[::2], items[1::2], strict=True))


def join_texts(*texts: str) -> str:
    return "".join(texts)


def asset_text(run: Run, asset_id: Value) -> str:  # noqa: ANN401
    """An asset value as text (#704): the value is the asset's ID, its text the asset's current name (the ID if it
    doesn't exist, or without a host)."""
    find: Final = getattr(run.context, "find_asset", None)
    found: Final = None if find is None else find(asset_id)
    name: Final = getattr(found, "name", None)
    return name if isinstance(name, str) else str(asset_id)


def constructor(class_: Callable[[tuple[Value, ...]], Value]) -> Callable[..., Value]:
    """Builds a record or variant value from its fields."""

    def construct(*values: Value) -> Value:
        return class_(values)

    return construct


def constant(value: Value) -> Code:  # noqa: ANN401
    return Code(lambda _frame: value, suspends=False)


def apply(function: Callable[..., Value], codes: Sequence[Code]) -> Code:
    """Evaluates `codes` left to right and applies `function` to their values."""
    fns: Final = [code.fn for code in codes]
    if not any(code.suspends for code in codes):
        match fns:
            case []:
                return Code(lambda _frame: function(), suspends=False)
            case [a]:
                return Code(lambda frame: function(a(frame)), suspends=False)
            case [a, b]:
                return Code(lambda frame: function(a(frame), b(frame)), suspends=False)
            case [a, b, c]:
                return Code(lambda frame: function(a(frame), b(frame), c(frame)), suspends=False)
            case _:
                return Code(lambda frame: function(*[fn(frame) for fn in fns]), suspends=False)
    adapted: Final = [asynchronous(code) for code in codes]

    async def apply_async(frame: Frame) -> Value:
        return function(*[await fn(frame) for fn in adapted])

    return Code(apply_async, suspends=True)


def then(code: Code, step: Step, *, step_suspends: bool = False) -> Code:
    """`step(frame, value)` after `code`."""
    fn: Final = code.fn
    if not (code.suspends or step_suspends):
        return Code(lambda frame: step(frame, fn(frame)), suspends=False)

    async def after(frame: Frame) -> Value:
        value = (await fn(frame)) if code.suspends else fn(frame)
        result = step(frame, value)
        return (await result) if step_suspends else result

    return Code(after, suspends=True)


def has_jump(node: object) -> bool:
    if isinstance(node, ast.BreakStatement | ast.ContinueStatement | ast.ReturnStatement):
        return True
    return any(
        isinstance(child, ast.BreakStatement | ast.ContinueStatement | ast.ReturnStatement)
        for child in descendants(node, skip=is_lambda)
    )


def outside(index: int, length: int, span: Span) -> ScriptFailure:
    return ScriptFailure(f"the index {index} is outside the list (length {length})", span)


def indexer(type_: Type, span: Span) -> Callable[[Value, Value], Value]:
    """Reads `items[index]` of a list or map; an index outside the list or a missing key fails the run (§7.5)."""
    if isinstance(type_, ListType):

        def get_element(items: Value, index: Value) -> Value:  # noqa: ANN401
            if 0 <= index < len(items):
                return items[index]
            raise outside(index, len(items), span)

        return get_element
    if not (isinstance(type_, MapType)):
        raise AssertionError
    key_text: Final = formatter(type_.key, debug=True)

    def get_value(items: Value, key: Value) -> Value:  # noqa: ANN401
        try:
            return items[key]
        except KeyError:
            raise ScriptFailure(
                f"the map has no key {key_text(key)} (`m.get(key)` gives `none` for a missing key)", span
            ) from None

    return get_value


@final
class FunctionCompiler:
    """Compiles the code of one function (or initializer) into its frame layout; `sync` forces synchronous code
    (lambdas, the functions they call, and functions that don't suspend)."""

    def __init__(self, shared: Shared, name: str, layout: Layout, *, sync: bool) -> None:
        self.shared: Final = shared
        self.name: Final = name
        self.layout: Final = layout
        self.sync: Final = sync

    def type(self, expression: ast.Expression) -> Type:
        return self.shared.types[id(expression)]

    def slot(self, name: ast.Name) -> Optional[int]:
        symbol: Final = self.shared.bindings.get(name)
        return None if symbol is None else self.layout.names.get(symbol)

    def matcher(self, pattern: ast.Pattern, type_: Type) -> Optional[Matcher]:
        return matcher(pattern, type_, self.slot)

    # Expressions.

    def expression(self, expression: ast.Expression) -> Code:
        code: Final = self._expression(expression)
        if id(expression) in self.shared.wrapped and isinstance(self.shared.types.get(id(expression)), OptionType):
            return apply(wrap, [code])  # Only a value of an optional type needs boxing (see `runtime.values`).
        return code

    def _expression(self, expression: ast.Expression) -> Code:  # noqa: C901, PLR0911, PLR0912
        match expression:
            case ast.IntLiteral(value=value):
                if abs(value) > INT_LIMIT:
                    return self._failing(operators.int_too_large(expression.span))
                return constant(value)
            case ast.FloatLiteral(value=value) | ast.BoolLiteral(value=value):
                return constant(value)
            case ast.DurationLiteral(value=value):
                return constant(Duration(value.milliseconds))
            case ast.NoneLiteral():
                return constant(NONE)
            case ast.StringLiteral():
                return self._string(expression)
            case ast.NameReference(name=name):
                return self._name(name)
            case ast.FieldAccess() | ast.Index():
                return self._chain_end(expression)
            case ast.Call():
                return self._call(expression)
            case ast.Block():
                return self.value_block(expression)
            case ast.IfExpression():
                return self.if_(expression, statement=False)
            case ast.MatchExpression():
                return self.match(expression, statement=False)
            case ast.UnaryExpression(operator=ast.UnaryOperator.NOT, operand=operand):
                return apply(operator.not_, [self.expression(operand)])
            case ast.UnaryExpression(operand=operand):
                return apply(operators.negate(self.type(operand)), [self.expression(operand)])
            case ast.BinaryExpression():
                return self._binary(expression)
            case ast.VariantReference():
                type_ = self.type(expression)
                if isinstance(type_, OptionType):
                    return constant(NONE)
                if not (isinstance(type_, EnumType)):
                    raise AssertionError
                return constant(variant_value(type_, expression.variant.text))
            case ast.ListLiteral(elements=elements):
                return apply(as_tuple, [self.expression(element) for element in elements])
            case ast.MapLiteral(entries=entries):
                codes = [
                    code for entry in entries for code in (self.expression(entry.key), self.expression(entry.value))
                ]
                return apply(as_dict, codes)
            case ast.RecordLiteral():
                return self._record(expression)
            case ast.Lambda():
                return self._lambda(expression)
            case ast.Cast():
                return self._cast(expression)

    def _failing(self, failure: ScriptFailure) -> Code:
        def fail(_frame: Frame) -> Value:
            raise failure

        return Code(fail, suspends=False)

    def _string(self, literal: ast.StringLiteral) -> Code:
        if all(isinstance(part, str) for part in literal.parts):
            text = "".join(part for part in literal.parts if isinstance(part, str))
            type_ = self.shared.types.get(id(literal))
            name_type = isinstance(type_, PrimitiveType) and type_.name_type
            return constant(text.lower() if name_type else text)  # Names are kept lowercase (§4.8.1).
        codes: Final[list[Code]] = []
        for part in literal.parts:
            if isinstance(part, str):
                codes.append(constant(part))
                continue
            type_ = self.type(part.expression)
            code = self.expression(part.expression)
            plain_string = type_ == STRING and not part.debug
            if type_ == ASSET and not part.debug:
                codes.append(then(code, lambda frame, value: asset_text(frame[0], value)))
                continue
            codes.append(code if plain_string else apply(formatter(type_, debug=part.debug), [code]))
        return apply(join_texts, codes)

    def _name(self, name: ast.Name) -> Code:
        symbol: Final = self.shared.references.get(name)
        if symbol is None:
            raise AssertionError(f"`{name.text}` isn't resolved")
        slot: Final = self.layout.names.get(symbol)
        if slot is not None:
            return Code(operator.itemgetter(slot), suspends=False)
        match symbol.kind:
            case SymbolKind.CONSTANT:
                return constant(self.shared.constant(symbol))
            case SymbolKind.SIGNAL:
                return constant(self.shared.signal(symbol))
            case SymbolKind.STORE:
                return self.store_read(None, symbol.name, None)
            case _:
                raise CompileError(f"`{name.text}` can't be used here yet", name.span)

    def _binary(self, expression: ast.BinaryExpression) -> Code:
        left: Final = self.expression(expression.left)
        right: Final = self.expression(expression.right)
        Op = ast.BinaryOperator  # noqa: N806
        if expression.operator in (Op.AND, Op.OR):
            return self._logic(left, right, is_and=expression.operator is Op.AND)
        if expression.operator is Op.COALESCE:
            return self._coalesce(expression, left, right)
        left_type: Final = self.type(expression.left)
        function: Final = operators.binary(expression.operator, left_type, self.type(expression.right), expression.span)
        if isinstance(left_type, ListType) and expression.operator is Op.ADD:

            def concatenate(frame: Frame, pair: tuple[Value, Value]) -> Value:
                frame[0].count(len(pair[0]) + len(pair[1]))  # Elements created (§7.3).
                return pair[0] + pair[1]

            return then(apply(as_tuple, [left, right]), concatenate)
        return apply(function, [left, right])

    def _logic(self, left: Code, right: Code, *, is_and: bool) -> Code:
        """`and`/`or`, short-circuit."""
        if not (left.suspends or right.suspends):
            left_fn, right_fn = left.fn, right.fn
            if is_and:
                return Code(lambda frame: left_fn(frame) and right_fn(frame), suspends=False)
            return Code(lambda frame: left_fn(frame) or right_fn(frame), suspends=False)
        al, ar = asynchronous(left), asynchronous(right)

        async def logic(frame: Frame) -> Value:
            value = await al(frame)
            return await ar(frame) if bool(value) is is_and else value

        return Code(logic, suspends=True)

    def _coalesce(self, expression: ast.BinaryExpression, left: Code, right: Code) -> Code:
        """`a ?? b`: `b` only when `a` is `none`; `a`'s value is unwrapped unless the result stays optional."""
        left_type: Final = self.type(expression.left)
        keeps_option: Final = self.type(expression) == left_type
        nested: Final = (
            not keeps_option and isinstance(left_type, OptionType) and isinstance(left_type.inner, OptionType)
        )
        if not (left.suspends or right.suspends):
            left_fn, right_fn = left.fn, right.fn

            def coalesce(frame: Frame) -> Value:
                value = left_fn(frame)
                if value is NONE:
                    return right_fn(frame)
                return unwrap(value) if nested else value

            return Code(coalesce, suspends=False)
        al, ar = asynchronous(left), asynchronous(right)

        async def coalesce_async(frame: Frame) -> Value:
            value = await al(frame)
            if value is NONE:
                return await ar(frame)
            return unwrap(value) if nested else value

        return Code(coalesce_async, suspends=True)

    def _record(self, literal: ast.RecordLiteral) -> Code:
        type_: Final = self.type(literal)
        if not (isinstance(type_, RecordType)):
            raise AssertionError
        class_: Final = record_class(type_)
        order: Final = [field_index(type_, field.name.text) for field in literal.fields]
        codes: Final = [self.expression(field.value) for field in literal.fields]  # In source order (§4.11).
        count: Final = len(type_.fields)
        if literal.base is None and order == list(range(count)):
            return apply(constructor(class_), codes)
        has_base: Final = literal.base is not None
        if literal.base is not None:
            codes.append(self.expression(literal.base))

        def build(*values: Value) -> Value:
            fields = list(values[-1]) if has_base else [None] * count
            for index, value in zip(order, values, strict=False):
                fields[index] = value
            return class_(fields)

        return apply(build, codes)

    def _cast(self, cast: ast.Cast) -> Code:
        argument: Final = self.expression(cast.argument)
        target: Final = self.type(cast)
        if cast.kind is ast.CastKind.AS:
            if self.type(cast.argument) == ASSET and target == STRING:
                return then(argument, lambda frame, value: asset_text(frame[0], value))
            return apply(operators.cast(self.type(cast.argument), target, cast.span), [argument])
        parse: Final = self.shared.natives.functions.get("parse")
        if parse is None:
            raise CompileError("`parse` isn't available yet", cast.span)
        inner: Final = target.inner if isinstance(target, OptionType) else target
        return self._native(parse, [constant(inner), argument], cast.span, suspends=False)

    # Postfix chains: `a.b`, `a[i]`, `a.m()`, with `?.` skipping the rest of the chain on `none`.

    def _is_link(self, expression: ast.Expression) -> bool:
        match expression:
            case ast.Index(target=target):
                return self._per_user_store(target) is None
            case ast.FieldAccess(target=target) | ast.Call(callee=ast.FieldAccess(target=target)):
                if isinstance(target, ast.NameReference):
                    symbol = self.shared.references.get(target.name)
                    return symbol is None or symbol.kind not in (SymbolKind.NAMESPACE, SymbolKind.IMPORT)
                return True
            case _:
                return False

    def _per_user_store(self, target: ast.Expression) -> Optional[tuple[Optional[str], str]]:
        """The per-user store that `target` names: (its library or `None`, its name)."""
        if isinstance(target, ast.NameReference):
            symbol = self.shared.references.get(target.name)
            if symbol is not None and symbol.kind is SymbolKind.STORE and symbol.per_user:
                return None, symbol.name
        found: Final = self.library_item(target)
        if found is not None and found[1] in self.shared.libraries[found[0]].per_user_stores:
            return found
        return None

    def library_item(self, expression: ast.Expression) -> Optional[tuple[str, str]]:
        """(library, item) if `expression` is `lib.item` (an import alias, not a value)."""
        if not isinstance(expression, ast.FieldAccess) or not isinstance(expression.target, ast.NameReference):
            return None
        symbol: Final = self.shared.references.get(expression.target.name)
        if symbol is None or symbol.kind is not SymbolKind.IMPORT or symbol.library is None:
            return None
        return symbol.library, expression.field.text

    def store_read(self, library: Optional[str], store: str, user: Optional[Code]) -> Code:
        """Reads a store (of `library`, or the script's own); `user` for an entry of a per-user store."""
        stores: Final = self.shared.stores(library)
        if user is None:
            if library is None and self.shared.own is None:  # The common case, without a call.
                return Code(lambda frame: frame[0].stores.get(store, None), suspends=False)
            return Code(lambda frame: stores(frame[0]).get(store, None), suspends=False)
        return then(user, lambda frame, value: stores(frame[0]).get(store, value))

    def _library_value(self, library: str, name: str) -> Code:
        """`lib.CONST`, `lib.signal` or `lib.store` (§5.5)."""
        compiled: Final = self.shared.libraries[library]
        if name in compiled.constants:
            return constant(compiled.constants[name])
        if name in compiled.signals:
            return constant(compiled.signals[name])
        return self.store_read(library, name, None)

    def _chain_end(self, expression: ast.FieldAccess | ast.Index | ast.Call) -> Code:
        if isinstance(expression, ast.Index) and (store := self._per_user_store(expression.target)) is not None:
            return self.store_read(store[0], store[1], self.expression(expression.index))
        if isinstance(expression, ast.FieldAccess) and not self._is_link(expression):
            item = self.library_item(expression)
            if item is None:
                raise AssertionError("a namespace function isn't a value")
            return self._library_value(*item)
        code, chained = self._link(expression)
        if not chained:
            return code
        return then(code, lambda _frame, value: NONE if value is _SHORT else value)

    def _link(self, expression: ast.Expression) -> tuple[Code, bool]:
        """The code of a chain link and whether a `?.` comes before it (its value may then be `_SHORT`)."""
        if not self._is_link(expression):
            return self.expression(expression), False
        match expression:
            case ast.FieldAccess(target=target, field=field, optional=optional):
                receiver, chained = self._link(target)
                type_ = self._receiver_type(target, optional=optional)
                if not (isinstance(type_, RecordType | StoreEntryType)):
                    raise AssertionError
                getter = operator.itemgetter(field_index(type_, field.text))
                if not (optional or chained):
                    return apply(getter, [receiver]), False
                return self._step(receiver, lambda _frame, value: getter(value), target, optional, chained), True
            case ast.Index(target=target, index=index):
                receiver, chained = self._link(target)
                index_code = self.expression(index)
                get = indexer(self.type(target), expression.span)
                if not chained:
                    return apply(get, [receiver, index_code]), False
                if index_code.suspends:
                    aindex = index_code.fn

                    async def step_async(frame: Frame, value: Value) -> Value:
                        return get(value, await aindex(frame))

                    return self._step(receiver, step_async, target, False, chained, step_suspends=True), True
                i = index_code.fn
                return self._step(receiver, lambda frame, value: get(value, i(frame)), target, False, chained), True
            case ast.Call(callee=ast.FieldAccess(target=target, optional=optional) as callee):
                receiver, chained = self._link(target)
                receiver_slot = self.layout.extra()
                call = self._method_or_ufcs(
                    expression,
                    callee,
                    self._receiver_type(target, optional=optional),
                    Code(operator.itemgetter(receiver_slot), suspends=False),
                )
                call_fn = call.fn

                def step(frame: Frame, value: Value) -> Value:
                    frame[receiver_slot] = value
                    return call_fn(frame)

                if not (optional or chained):
                    return then(receiver, step, step_suspends=call.suspends), False
                return self._step(receiver, step, target, optional, chained, step_suspends=call.suspends), True
            case _:
                raise AssertionError(expression)

    def _receiver_type(self, target: ast.Expression, *, optional: bool) -> Type:
        type_: Final = self.type(target)
        if optional:
            if not (isinstance(type_, OptionType)):
                raise AssertionError
            return type_.inner
        return type_

    def _step(  # noqa: PLR0913
        self,
        receiver: Code,
        step: Step,
        target: ast.Expression,
        optional: bool,  # noqa: FBT001
        chained: bool,  # noqa: FBT001
        *,
        step_suspends: bool = False,
    ) -> Code:
        """`step(frame, value)` on the receiver's value, unless the chain was cut short before or (with `optional`)
        the value is `none`."""
        nested: Final = optional and isinstance(self._receiver_type(target, optional=True), OptionType)

        def short_or_step(frame: Frame, value: Value) -> Value:
            if (chained and value is _SHORT) or (optional and value is NONE):
                return _SHORT
            return step(frame, unwrap(value) if nested else value)

        if not step_suspends:
            return then(receiver, short_or_step)

        async def short_or_step_async(frame: Frame, value: Value) -> Value:
            if (chained and value is _SHORT) or (optional and value is NONE):
                return _SHORT
            return await step(frame, unwrap(value) if nested else value)

        return then(receiver, short_or_step_async, step_suspends=True)

    # Calls.

    def _call(self, call: ast.Call) -> Code:
        if isinstance(call.callee, ast.FieldAccess) and self._is_link(call):
            return self._chain_end(call)
        target: Final = self.shared.calls.target(call)
        match target.kind:
            case CallKind.VARIANT:
                return self._variant_call(call)
            case CallKind.FUNCTION:
                if not (target.function is not None):
                    raise AssertionError
                return self._function_call(target.function, self._arguments(call), call.span)
            case CallKind.BUILTIN:
                if not (target.builtin is not None):
                    raise AssertionError
                return self._builtin_call(target.builtin, call)
            case CallKind.LIBRARY:
                return self._library_call(target, self._arguments(call), call.span)
            case CallKind.SCRIPT:
                return self._script_call(call)
            case _:
                raise CompileError(f"calls of {target.kind.value}s aren't supported yet", call.span)

    @staticmethod
    def _script_name(call: ast.Call) -> Optional[str]:
        """`x` of `scripts.x(…)`; `None` for `scripts.call(…)` (the built-in with a computed name)."""
        if not isinstance(call.callee, ast.FieldAccess):
            raise AssertionError("a script call is `scripts.<name>(…)`")
        name: Final = call.callee.field.text
        return None if name == SCRIPTS_CALL else name

    def _script_call(self, call: ast.Call) -> Code:
        """`scripts.<name>(…)` (§5.8): the host runs the script and returns its `RunResult`; `scripts.call(name)` is a
        built-in."""
        name: Final = self._script_name(call)
        if name is None:
            builtin = namespace_function(SCRIPTS_NAMESPACE, SCRIPTS_CALL)
            if builtin is None:
                raise AssertionError("`scripts.call` is a built-in")
            return self._builtin_call(builtin, call)

        async def call_named(run: Run, *values: Value) -> Value:
            return await call_script(run, name, values)

        return self._native(call_named, self._arguments(call), call.span, suspends=True)

    def spawn(self, statement: ast.SpawnStatement) -> Code:
        """`spawn call;` (§5.7): the arguments are evaluated here, then the call starts as a new run (a script: in its
        own lane, see `_script_call`)."""
        call: Final = statement.call
        span: Final = call.span
        target: Final = self.shared.calls.target(call)
        arguments: list[Code]
        work: Callable[[Run, list[Value]], Awaitable[object]]
        what: Final = print_expression(call.callee)
        match target.kind:
            case CallKind.SCRIPT:
                name = self._script_name(call)
                return self._spawn_script(name, self._arguments(call), span)
            case CallKind.FUNCTION | CallKind.LIBRARY:
                if target.kind is CallKind.FUNCTION:
                    if target.function is None:
                        raise AssertionError
                    cell = self.shared.function(target.function, sync=False)
                elif target.library is None or target.library_function is None:
                    raise AssertionError("an unknown library function")
                else:
                    cell = self.shared.library_cell(target.library, target.library_function.name, sync=False)
                arguments = self._arguments(call)
                if isinstance(call.callee, ast.FieldAccess) and self._is_link(call):  # UFCS: the receiver first.
                    arguments.insert(0, self.expression(call.callee.target))
                work = _cell_work(cell, len(arguments), self.shared.name, what, span)
            case CallKind.BUILTIN:
                if target.builtin is None:
                    raise AssertionError
                arguments, work = self._builtin_work(target.builtin, call)
            case _:
                raise AssertionError(f"`spawn` of a {target.kind.value}")
        fns: Final = [code.fn for code in arguments]

        def start(frame: Frame, values: list[Value]) -> None:
            run: Final[Run] = frame[0]
            try:
                count_spawn(run)
            except ScriptFailure as failure:
                failure.span = span
                raise

            async def run_work(new_run: Run) -> object:
                return await work(new_run, values)

            host_of(run).spawn(run, run_work, what)

        if not any(code.suspends for code in arguments):

            def spawn_now(frame: Frame) -> Value:
                start(frame, [fn(frame) for fn in fns])

            return Code(spawn_now, suspends=False)
        adapted: Final = [asynchronous(code) for code in arguments]

        async def spawn_later(frame: Frame) -> Value:
            start(frame, [await fn(frame) for fn in adapted])

        return Code(spawn_later, suspends=True)

    def _spawn_script(self, name: Optional[str], arguments: list[Code], span: Span) -> Code:
        """`spawn scripts.<name>(…)` and `spawn scripts.call(name)`: the host starts the script's run."""

        def start(frame: Frame, values: list[Value]) -> None:
            run: Final[Run] = frame[0]
            try:
                count_spawn(run)
            except ScriptFailure as failure:
                failure.span = span
                raise
            if name is None:  # `scripts.call(name)`.
                host_of(run).spawn_script(run, values[0], ())
            else:
                host_of(run).spawn_script(run, name, tuple(values))

        fns: Final = [code.fn for code in arguments]
        if not any(code.suspends for code in arguments):

            def spawn_now(frame: Frame) -> Value:
                start(frame, [fn(frame) for fn in fns])

            return Code(spawn_now, suspends=False)
        adapted: Final = [asynchronous(code) for code in arguments]

        async def spawn_later(frame: Frame) -> Value:
            start(frame, [await fn(frame) for fn in adapted])

        return Code(spawn_later, suspends=True)

    def _builtin_work(
        self, builtin: BuiltinFunction, call: ast.Call
    ) -> tuple[list[Code], Callable[[Run, list[Value]], Awaitable[object]]]:
        """The arguments and the work of `spawn tts.say(…)` and other built-ins (a `store.*` helper's store place is
        resolved here)."""
        native: Final = self.shared.natives.functions.get(builtin.qualified_name)
        if native is None:
            raise CompileError(f"`{builtin.qualified_name}` isn't available yet", call.span)
        parameters: Final = builtin.signature.parameters
        arguments: Final = (
            self._store_helper_arguments(call)
            if parameters and parameters[0].mode is not ParameterMode.VALUE
            else self._defaults(builtin.signature, self._arguments(call))
        )
        span: Final = call.span

        async def work(run: Run, values: list[Value]) -> object:
            try:
                result = native(run, *values)
                return (await result) if inspect.isawaitable(result) else result
            except ScriptFailure as failure:
                if failure.span is None:
                    failure.span = span
                raise
            except ExecutionError as error:
                raise ScriptFailure(str(error), span) from None

        return arguments, work

    def _arguments(self, call: ast.Call) -> list[Code]:
        return [self.expression(argument) for argument in call.arguments]

    def _variant_call(self, call: ast.Call) -> Code:
        type_: Final = self.type(call)
        arguments: Final = self._arguments(call)
        if isinstance(type_, OptionType):  # `Option::Some(x)`.
            return apply(wrap, arguments) if isinstance(type_.inner, OptionType) else arguments[0]
        if not (isinstance(type_, EnumType) and isinstance(call.callee, ast.VariantReference)):
            raise AssertionError
        class_: Final = variant_class(type_, call.callee.variant.text)
        return apply(constructor(class_), arguments)

    def _method_or_ufcs(self, call: ast.Call, callee: ast.FieldAccess, receiver_type: Type, receiver: Code) -> Code:
        arguments: Final = [receiver, *self._arguments(call)]
        method: Final = find_method(receiver_type, callee.field.text)
        if method is not None:
            name = (receiver_name(receiver_type) or "", method.name)
            found = self.shared.natives.methods.get(name)
            if found is None:
                raise CompileError(f"the method `{name[0]}.{name[1]}` isn't available yet", callee.field.span)
            native = found.select(receiver_type) if isinstance(found, PerType) else found
            suspends = method_waits(method, self.shared.natives)
            if suspends and self.sync:
                raise AssertionError(f"`{name[0]}.{name[1]}` waits, but the code is synchronous")
            if pauses(native):  # A higher-order method: it pauses every so many elements in async code.
                if self.sync:
                    native = run_to_end(native)
                else:
                    native, suspends = run_with_pauses(native), True
            return self._native(native, self._defaults(method.signature, arguments, 1), call.span, suspends=suspends)
        target: Final = self.shared.calls.target(call)
        if target.kind is CallKind.FUNCTION and target.function is not None:
            return self._function_call(target.function, arguments, call.span)
        if target.kind is CallKind.LIBRARY:
            return self._library_call(target, arguments, call.span)
        raise CompileError(f"calls of {target.kind.value}s aren't supported yet", call.span)

    def _defaults(self, signature: Signature, arguments: list[Code], offset: int = 0) -> list[Code]:
        """Fills in the defaults of omitted trailing parameters of a built-in."""
        for parameter in signature.parameters[len(arguments) - offset :]:
            default = parameter.default
            arguments.append(constant(NONE if default is None or default.value is None else default.value))
        return arguments

    def _builtin_call(self, builtin: BuiltinFunction, call: ast.Call) -> Code:
        native: Final = self.shared.natives.functions.get(builtin.qualified_name)
        if native is None:
            raise CompileError(f"`{builtin.qualified_name}` isn't available yet", call.span)
        parameters: Final = builtin.signature.parameters
        if parameters and parameters[0].mode is not ParameterMode.VALUE:
            return self._store_helper_call(native, call)
        suspends: Final = waits(builtin, self.shared.natives)
        if suspends and self.sync:
            raise AssertionError(f"`{builtin.qualified_name}` waits, but the code is synchronous")
        arguments: Final = self._defaults(builtin.signature, self._arguments(call))
        return self._native(native, arguments, call.span, suspends=suspends)

    def _store_helper_call(self, native: Callable[..., Value], call: ast.Call) -> Code:
        """A `store.*` helper (§6.3.6): its first argument is a store place, resolved here, so the implementation is
        called as `native(run, store_name, user, *rest)` (`user`: `None` unless the place is a per-user entry), or
        `native(run, store_name, *rest)` for a whole per-user store (`store.top`)."""
        return self._native(native, self._store_helper_arguments(call), call.span, suspends=False)

    def _store_helper_arguments(self, call: ast.Call) -> list[Code]:
        """The arguments of a `store.*` helper's implementation after the run: the stores, the store's name, the user
        (unless it's a whole per-user store) and the rest."""
        place: Final = call.arguments[0]
        rest: Final = [self.expression(argument) for argument in call.arguments[1:]]
        library: Optional[str] = None
        match place:
            case ast.NameReference(name=name):
                symbol = self.shared.references.get(name)
                if not (symbol is not None and symbol.kind is SymbolKind.STORE):
                    raise AssertionError
                store, per_user, user = symbol.name, symbol.per_user, None
            case ast.Index(target=target, index=index) if (found := self._per_user_store(target)) is not None:
                (library, store), per_user, user = found, False, self.expression(index)
            case ast.FieldAccess() if (item := self.library_item(place)) is not None:
                (library, store), user = item, None
                per_user = store in self.shared.libraries[library].per_user_stores
            case _:
                raise AssertionError(place)
        stores: Final = self.shared.stores(library)
        where: Final = Code(lambda frame: stores(frame[0]), suspends=False)
        arguments: Final = [where, constant(store)] + ([] if per_user else [user or constant(None)])
        return [*arguments, *rest]

    def _native(self, native: Callable[..., Value], arguments: list[Code], span: Span, *, suspends: bool) -> Code:
        """A call of a built-in's implementation: `native(run, *arguments)` (see `runtime.run`)."""
        fns: Final = [code.fn for code in arguments]
        if not suspends and not any(code.suspends for code in arguments):

            def call(frame: Frame) -> Value:
                values = [fn(frame) for fn in fns]
                try:
                    return native(frame[0], *values)
                except ScriptFailure as failure:
                    if failure.span is None:
                        failure.span = span
                    raise
                except ExecutionError as error:
                    raise ScriptFailure(str(error), span) from None

            return Code(call, suspends=False)
        adapted: Final = [asynchronous(code) for code in arguments]

        async def call_async(frame: Frame) -> Value:
            values = [await fn(frame) for fn in adapted]
            try:
                result = native(frame[0], *values)
                return (await result) if suspends else result
            except ScriptFailure as failure:
                if failure.span is None:
                    failure.span = span
                raise
            except ExecutionError as error:
                raise ScriptFailure(str(error), span) from None

        return Code(call_async, suspends=True)

    def _function_call(self, function: ast.FunctionDeclaration, arguments: list[Code], span: Span) -> Code:
        cell: Final = self.shared.function(function, sync=self.sync)
        omitted: Final = [NONE] * (len(function.parameters) - len(arguments))  # Trailing `T?` parameters (§4.11).
        return call_cell(cell, arguments, omitted, caller=self.name, span=span)

    def _library_call(self, target: CallTarget, arguments: list[Code], span: Span) -> Code:
        """A call of a library function (`lib.f(…)` or UFCS on a library's type): its compiled form, run in the
        calling run (§5.5)."""
        if target.library is None or target.library_function is None:
            raise AssertionError("an unknown library function")
        cell: Final = self.shared.library_cell(target.library, target.library_function.name, sync=self.sync)
        omitted: Final = [NONE] * (cell.parameter_count - len(arguments))  # Trailing `T?` parameters (§4.11).
        return call_cell(cell, arguments, omitted, caller=self.name, span=span)

    def _lambda(self, lambda_: ast.Lambda) -> Code:
        slots: Final = [self.slot(parameter) for parameter in lambda_.parameters]
        compiler: Final = FunctionCompiler(self.shared, self.name, self.layout, sync=True)
        body: Final = compiler.function_body(lambda_.body)
        span: Final = lambda_.span

        def make(frame: Frame) -> Value:
            run = frame[0]

            def call(*values: Value) -> Value:
                run.left -= 1
                if run.left < 0:
                    run.out_of_steps(span)
                run.depth += 1
                try:
                    if run.depth > run.max_depth:
                        run.too_deep(span)
                    for slot, value in zip(slots, values, strict=True):
                        if slot is not None:
                            frame[slot] = value
                    return body(frame)
                finally:
                    run.depth -= 1

            return call

        return Code(make, suspends=False)

    # Bodies, blocks, `if` and `match`.

    def function_body(self, body: ast.Expression) -> Fn:
        """A function's (or lambda's, or initializer's) body: its value, or the value of a `return`."""
        if isinstance(body, ast.Block):
            statements = self.statements(body.statements)
            value = None if body.value is None else self.expression(body.value)
        else:
            statements, value = None, self.expression(body)
        catches: Final = value is not None and has_jump(body.value if isinstance(body, ast.Block) else body)
        if not ((statements is not None and statements.suspends) or (value is not None and value.suspends)):
            run_statements = None if statements is None else statements.fn
            evaluate = None if value is None else value.fn

            def run_body(frame: Frame) -> Value:
                if run_statements is not None and run_statements(frame) is not None:
                    return frame[RETURN_SLOT]
                if evaluate is None:
                    return None
                if not catches:
                    return evaluate(frame)
                try:
                    return evaluate(frame)
                except Jump:
                    return frame[RETURN_SLOT]

            return run_body
        astatements: Final = None if statements is None else asynchronous(statements)
        avalue: Final = None if value is None else asynchronous(value)

        async def run_body_async(frame: Frame) -> Value:
            if astatements is not None and await astatements(frame) is not None:
                return frame[RETURN_SLOT]
            if avalue is None:
                return None
            try:
                return await avalue(frame)
            except Jump:
                return frame[RETURN_SLOT]

        return run_body_async

    def value_block(self, block: ast.Block) -> Code:
        value: Final = constant(None) if block.value is None else self.expression(block.value)
        if not block.statements:
            return value
        statements: Final = self.statements(block.statements)
        if not (statements.suspends or value.suspends):
            s, v = statements.fn, value.fn

            def run_block(frame: Frame) -> Value:
                signal = s(frame)
                if signal is not None:
                    raise Jump(signal)
                return v(frame)

            return Code(run_block, suspends=False)
        aws, awv = asynchronous(statements), asynchronous(value)

        async def run_block_async(frame: Frame) -> Value:
            signal = await aws(frame)
            if signal is not None:
                raise Jump(signal)
            return await awv(frame)

        return Code(run_block_async, suspends=True)

    def statement_block(self, block: ast.Block) -> Code:
        """A block in statement position: returns a signal; a trailing value is evaluated and discarded."""
        if block.value is None:
            return self.statements(block.statements)
        last: Final = ast.ExpressionStatement(expression=block.value, semicolon=False, span=block.value.span)
        return self.statements((*block.statements, last))

    def arm(self, body: ast.Expression, *, statement: bool) -> Code:
        """An arm of `if`/`match` (or a block-like statement): a value, or with `statement` a signal."""
        if not statement:
            return self.expression(body)
        match body:
            case ast.Block():
                return self.statement_block(body)
            case ast.IfExpression():
                return self.if_(body, statement=True)
            case ast.MatchExpression():
                return self.match(body, statement=True)
            case _:
                return apply(discard, [self.expression(body)])

    def if_(self, expression: ast.IfExpression, *, statement: bool) -> Code:
        then_: Final = self.arm(expression.then_block, statement=statement)
        branch: Final = expression.else_branch
        otherwise: Final = constant(None) if branch is None else self.arm(branch, statement=statement)
        condition: Final = expression.condition
        if isinstance(condition, ast.LetCondition):
            pattern = condition.pattern
            type_ = self.type(condition.value)
            if isinstance(pattern, ast.BindingPattern) and isinstance(type_, OptionType):
                # `if let x = option` is short for `if let Option::Some(x) = option` (§4.5).
                pattern = ast.VariantPattern(
                    library=None,
                    enum=ast.Name(text="Option", span=pattern.span),
                    variant=ast.Name(text="Some", span=pattern.span),
                    arguments=(pattern,),
                    span=pattern.span,
                )
            return self.match_arms(condition.value, [(self.matcher(pattern, type_), then_), (None, otherwise)])
        test: Final = self.expression(condition)
        if not (test.suspends or then_.suspends or otherwise.suspends):
            c, t, o = test.fn, then_.fn, otherwise.fn
            return Code(lambda frame: t(frame) if c(frame) else o(frame), suspends=False)
        ac, at, ao = asynchronous(test), asynchronous(then_), asynchronous(otherwise)

        async def if_async(frame: Frame) -> Value:
            return await at(frame) if await ac(frame) else await ao(frame)

        return Code(if_async, suspends=True)

    def match(self, expression: ast.MatchExpression, *, statement: bool) -> Code:
        type_: Final = self.type(expression.scrutinee)
        arms: Final = [
            (self.matcher(arm.pattern, type_), self.arm(arm.body, statement=statement)) for arm in expression.arms
        ]
        return self.match_arms(expression.scrutinee, arms)

    def match_arms(self, scrutinee: ast.Expression, arms: list[tuple[Optional[Matcher], Code]]) -> Code:
        """Evaluates `scrutinee`, then the first arm whose matcher matches (`None`: anything)."""
        value: Final = self.expression(scrutinee)
        if not (value.suspends or any(code.suspends for _, code in arms)):
            scrutinize = value.fn
            table = [(test, code.fn) for test, code in arms]

            def match(frame: Frame) -> Value:
                subject = scrutinize(frame)
                for test, body in table:
                    if test is None or test(frame, subject):
                        return body(frame)
                raise AssertionError("no arm matched")

            return Code(match, suspends=False)
        avalue: Final = asynchronous(value)
        atable: Final = [(test, asynchronous(code)) for test, code in arms]

        async def match_async(frame: Frame) -> Value:
            subject = await avalue(frame)
            for test, body in atable:
                if test is None or test(frame, subject):
                    return await body(frame)
            raise AssertionError("no arm matched")

        return Code(match_async, suspends=True)

    def statements(self, statements: Sequence[ast.Statement]) -> Code:
        from chatbot2k.scripting.compiler.statements import compile_statements  # noqa: PLC0415 (cycle)

        return compile_statements(self, statements)


def call_cell(cell: FunctionCell, arguments: list[Code], omitted: list[Value], *, caller: str, span: Span) -> Code:
    """A call of a compiled function: a fresh frame with the arguments, one step, the call depth, the call chain of
    errors, and (if the function suspends) a yield point."""
    fns: Final = [code.fn for code in arguments]
    name: Final = cell.name
    if not (cell.suspends or any(code.suspends for code in arguments)):

        def call(frame: Frame) -> Value:
            run = frame[0]
            callee = [run, None, *[fn(frame) for fn in fns], *omitted, *cell.padding]
            run.left -= 1
            if run.left < 0:
                run.out_of_steps(span)
            run.depth += 1
            try:
                if run.depth > run.max_depth:
                    run.too_deep(span)
                return cell.body(callee)
            except ScriptFailure as failure:
                failure.leaving(name, caller, span)
                raise
            finally:
                run.depth -= 1

        return Code(call, suspends=False)
    adapted: Final = [asynchronous(code) for code in arguments]

    async def call_async(frame: Frame) -> Value:
        run = frame[0]
        callee = [run, None, *[await fn(frame) for fn in adapted], *omitted, *cell.padding]
        run.left -= 1
        if run.left < 0:
            run.out_of_steps(span)
        run.depth += 1
        try:
            if run.depth > run.max_depth:
                run.too_deep(span)
            if not cell.suspends:
                return cell.body(callee)
            if run.left <= run.yield_at:
                await run.pause()
            return await cell.body(callee)
        except ScriptFailure as failure:
            failure.leaving(name, caller, span)
            raise
        finally:
            run.depth -= 1

    return Code(call_async, suspends=True)


def _cell_work(
    cell: FunctionCell, count: int, script: str, what: str, span: Span
) -> Callable[[Run, list[Value]], Awaitable[object]]:
    """A spawned call of a compiled function (own or library): its body in a fresh frame of the new run. An error names
    the script and the spawned function."""
    omitted: Final = [NONE] * (cell.parameter_count - count)  # Trailing `T?` parameters (§4.11).
    name: Final = cell.name

    async def work(run: Run, values: list[Value]) -> object:
        frame: Final = [run, None, *values, *omitted, *cell.padding]
        try:
            result = cell.body(frame)
            return (await result) if cell.suspends else result
        except ScriptFailure as failure:
            if failure.function is None:
                failure.function = name
            failure.chain.append((f"spawn {what}", span))
            if failure.script is None:
                failure.script = script
            raise

    return work
