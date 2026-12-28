"""Statements (spec §3.4, §4.14): closures `f(frame) -> signal` (`None`, `BREAK`, `CONTINUE` or `RETURN`)."""

from collections.abc import Callable
from collections.abc import Sequence
from typing import Final
from typing import Optional

from chatbot2k.scripting import ast
from chatbot2k.scripting.checker.scopes import SymbolKind
from chatbot2k.scripting.checker.types import ListType
from chatbot2k.scripting.checker.types import MapType
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.compiler import operators
from chatbot2k.scripting.compiler.analysis import RETURN_SLOT
from chatbot2k.scripting.compiler.code import BREAK
from chatbot2k.scripting.compiler.code import CONTINUE
from chatbot2k.scripting.compiler.code import RETURN
from chatbot2k.scripting.compiler.code import Code
from chatbot2k.scripting.compiler.code import Frame
from chatbot2k.scripting.compiler.code import FunctionCompiler
from chatbot2k.scripting.compiler.code import Jump
from chatbot2k.scripting.compiler.code import Value
from chatbot2k.scripting.compiler.code import apply
from chatbot2k.scripting.compiler.code import as_tuple
from chatbot2k.scripting.compiler.code import asynchronous
from chatbot2k.scripting.compiler.code import constant
from chatbot2k.scripting.compiler.code import discard
from chatbot2k.scripting.compiler.code import has_jump
from chatbot2k.scripting.compiler.code import indexer
from chatbot2k.scripting.compiler.code import outside
from chatbot2k.scripting.compiler.shared import CompileError
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.run import Stores
from chatbot2k.scripting.source import Span

_ASSIGN_OPERATORS: Final = {
    ast.AssignOperator.ADD: ast.BinaryOperator.ADD,
    ast.AssignOperator.SUBTRACT: ast.BinaryOperator.SUBTRACT,
    ast.AssignOperator.MULTIPLY: ast.BinaryOperator.MULTIPLY,
    ast.AssignOperator.DIVIDE: ast.BinaryOperator.DIVIDE,
    ast.AssignOperator.REMAINDER: ast.BinaryOperator.REMAINDER,
}


def compile_statements(compiler: FunctionCompiler, statements: Sequence[ast.Statement]) -> Code:
    """The statements of a block, one step each; stops at the first signal and returns it."""
    codes: Final = [_catching(_statement(compiler, statement), statement) for statement in statements]
    spans: Final = [statement.span for statement in statements]
    if not any(code.suspends for code in codes):
        items = list(zip([code.fn for code in codes], spans, strict=True))

        def run_statements(frame: Frame) -> Value:
            run = frame[0]
            for statement, span in items:
                run.left -= 1
                if run.left < 0:
                    run.out_of_steps(span)
                signal = statement(frame)
                if signal is not None:
                    return signal
            return None

        return Code(run_statements, suspends=False)
    async_items: Final = [(code.fn, code.suspends, span) for code, span in zip(codes, spans, strict=True)]

    async def run_statements_async(frame: Frame) -> Value:
        run = frame[0]
        for statement, suspends, span in async_items:
            run.left -= 1
            if run.left < 0:
                run.out_of_steps(span)
            signal = (await statement(frame)) if suspends else statement(frame)
            if signal is not None:
                return signal
        return None

    return Code(run_statements_async, suspends=True)


def _catching(code: Code, statement: ast.Statement) -> Code:
    """Turns a `Jump` out of a block in value position inside `statement` back into a signal."""
    if isinstance(statement, ast.BreakStatement | ast.ContinueStatement) or not has_jump(statement):
        return code
    fn: Final = code.fn
    if not code.suspends:

        def catching(frame: Frame) -> Value:
            try:
                return fn(frame)
            except Jump as jump:
                return jump.signal

        return Code(catching, suspends=False)

    async def catching_async(frame: Frame) -> Value:
        try:
            return await fn(frame)
        except Jump as jump:
            return jump.signal

    return Code(catching_async, suspends=True)


def _statement(compiler: FunctionCompiler, statement: ast.Statement) -> Code:  # noqa: PLR0911
    match statement:
        case ast.LetStatement(target=target, value=value):
            code = compiler.expression(value)
            test = compiler.matcher(target, compiler.type(value))
            if test is None:
                return apply(discard, [code])
            if isinstance(target, ast.BindingPattern):
                slot = compiler.slot(target.name)
                if not (slot is not None):
                    raise AssertionError
                return _then_none(code, lambda frame, value: frame.__setitem__(slot, value))
            return _then_none(code, test)
        case ast.AssignStatement():
            return _assignment(compiler, statement)
        case ast.ExpressionStatement(expression=expression):
            if isinstance(expression, ast.Block | ast.IfExpression | ast.MatchExpression):
                return compiler.arm(expression, statement=True)
            return apply(discard, [compiler.expression(expression)])
        case ast.ForStatement():
            return _for(compiler, statement)
        case ast.WhileStatement(condition=condition, body=body):
            return _loop(compiler, None, compiler.expression(condition), compiler.statement_block(body), statement.span)
        case ast.BreakStatement():
            return constant(BREAK)
        case ast.ContinueStatement():
            return constant(CONTINUE)
        case ast.ReturnStatement(value=None):
            return constant(RETURN)
        case ast.ReturnStatement(value=value) if value is not None:
            return _then_signal(compiler.expression(value), lambda frame, value: frame.__setitem__(RETURN_SLOT, value))
        case ast.SpawnStatement():
            raise CompileError("`spawn` isn't supported yet", statement.span)
        case _:
            raise AssertionError(statement)


def _then_none(code: Code, effect: Callable[[Frame, Value], object]) -> Code:
    fn: Final = code.fn
    if not code.suspends:

        def run(frame: Frame) -> Value:
            effect(frame, fn(frame))

        return Code(run, suspends=False)

    async def run_async(frame: Frame) -> Value:
        effect(frame, await fn(frame))

    return Code(run_async, suspends=True)


def _then_signal(code: Code, effect: Callable[[Frame, Value], object]) -> Code:
    fn: Final = code.fn
    if not code.suspends:

        def run(frame: Frame) -> Value:
            effect(frame, fn(frame))
            return RETURN

        return Code(run, suspends=False)

    async def run_async(frame: Frame) -> Value:
        effect(frame, await fn(frame))
        return RETURN

    return Code(run_async, suspends=True)


def _for(compiler: FunctionCompiler, statement: ast.ForStatement) -> Code:
    iterable_type: Final = compiler.type(statement.iterable)
    first: Final = compiler.slot(statement.first)
    second: Final = None if statement.second is None else compiler.slot(statement.second)
    items: Callable[[Value], Value]
    if isinstance(iterable_type, MapType):
        items = lambda m: iter(m.items())  # noqa: E731
    elif isinstance(iterable_type, ListType):
        items = iter
    else:
        items = lambda r: iter(r.range)  # noqa: E731  # A `RangeValue`.

    def bind(frame: Frame, item: Value) -> None:
        if second is None:
            if first is not None:
                frame[first] = item
            return
        if first is not None:
            frame[first] = item[0]
        frame[second] = item[1]

    iterable: Final = apply(items, [compiler.expression(statement.iterable)])
    return _loop(compiler, bind, iterable, compiler.statement_block(statement.body), statement.span)


def _loop(
    compiler: FunctionCompiler,
    bind: Optional[Callable[[Frame, Value], None]],
    head: Code,
    body: Code,
    span: Span,
) -> Code:
    """A `for` loop over `head`'s iterator (with `bind`) or a `while` loop with the condition `head`: one step per
    iteration; in async code, each iteration is a yield point."""
    head_fn: Final = head.fn
    body_fn: Final = body.fn
    if compiler.sync and not (head.suspends or body.suspends):

        def run_loop(frame: Frame) -> Value:
            run = frame[0]
            iterator: Value = head_fn(frame) if bind is not None else None
            while True:
                if bind is None:
                    if not head_fn(frame):
                        return None
                else:
                    item = next(iterator, _END)
                    if item is _END:
                        return None
                    bind(frame, item)
                run.left -= 1
                if run.left < 0:
                    run.out_of_steps(span)
                signal = body_fn(frame)
                if signal is not None and signal is not CONTINUE:
                    return None if signal is BREAK else signal

        return Code(run_loop, suspends=False)
    ahead: Final = asynchronous(head)
    abody: Final = asynchronous(body)

    async def run_loop_async(frame: Frame) -> Value:
        run = frame[0]
        iterator: Value = (await ahead(frame)) if bind is not None else None
        while True:
            if bind is None:
                if not await ahead(frame):
                    return None
            else:
                item = next(iterator, _END)
                if item is _END:
                    return None
                bind(frame, item)
            run.left -= 1
            if run.left < 0:
                run.out_of_steps(span)
            if run.left <= run.yield_at:
                await run.pause()
            signal = await abody(frame)
            if signal is not None and signal is not CONTINUE:
                return None if signal is BREAK else signal

    return Code(run_loop_async, suspends=True)


_END: Final = object()


# Assignments: `x = v`, `x += v`, `xs[i][j] = v`, `store = v`, `points[user] += v` (§4.14: value semantics).


def _assignment(compiler: FunctionCompiler, statement: ast.AssignStatement) -> Code:
    place: Final = statement.place
    indices: Final = list(place.indices)
    codes: Final[list[Code]] = []
    library: Optional[str] = None
    store_name: Optional[str] = None  # `None` for a variable or parameter.
    per_user = False
    type_: Type
    if place.library is not None:  # A library store (§5.6).
        owner = compiler.shared.references.get(place.library)
        if owner is None or owner.library is None:
            raise AssertionError
        library = owner.library
        compiled = compiler.shared.libraries[library]
        store_name = place.name.text
        per_user = store_name in compiled.per_user_stores
        type_ = compiled.store_types[store_name]
    else:
        symbol = compiler.shared.references.get(place.name)
        if not (symbol is not None and symbol.type is not None):
            raise AssertionError
        if symbol.kind is SymbolKind.STORE:
            store_name, per_user = symbol.name, symbol.per_user
        type_ = symbol.type
    is_store: Final = store_name is not None
    if store_name is not None:
        store = store_name
        stores = compiler.shared.stores(library)
        user_code = compiler.expression(indices.pop(0)) if per_user else constant(None)
        codes.append(user_code)

        def read(frame: Frame, user: Value) -> Value:
            return stores(frame[0]).get(store, user)

        def write(frame: Frame, user: Value, value: Value) -> None:
            stores(frame[0]).set(store, user, value)

    else:
        symbol = compiler.shared.references[place.name]
        slot = compiler.layout.names[symbol]
        codes.append(constant(None))

        def read(frame: Frame, user: Value) -> Value:
            return frame[slot]

        def write(frame: Frame, user: Value, value: Value) -> None:
            frame[slot] = value

    types: Final[list[Type]] = [type_]
    for _ in indices:
        container = types[-1]
        if isinstance(container, ListType):
            types.append(container.element)
        elif isinstance(container, MapType):
            types.append(container.value)
        else:
            raise AssertionError(container)
    codes.extend(compiler.expression(index) for index in indices)
    codes.append(compiler.expression(statement.value))
    getters: Final = [indexer(type_, place.span) for type_ in types[:-1]]
    setters: Final = [_setter(type_, place.span) for type_ in types[:-1]]
    combine: Final = (
        None
        if statement.operator is ast.AssignOperator.ASSIGN
        else operators.binary(
            _ASSIGN_OPERATORS[statement.operator], types[-1], compiler.type(statement.value), statement.value.span
        )
    )
    count: Final = len(indices)

    def assign(frame: Frame, values: tuple[Value, ...]) -> None:
        user, keys, value = values[0], values[1 : 1 + count], values[-1]
        current = read(frame, user)
        if not keys:
            write(frame, user, value if combine is None else combine(current, value))
            return
        containers = [current]
        for get, key in zip(getters[:-1], keys[:-1], strict=True):
            containers.append(get(containers[-1], key))
        if combine is not None:
            value = combine(getters[-1](containers[-1], keys[-1]), value)
        for container, key, set_ in zip(reversed(containers), reversed(keys), reversed(setters), strict=True):
            value = set_(container, key, value)
        write(frame, user, value)

    evaluated: Final = apply(as_tuple, codes)
    if is_store and evaluated.suspends and statement.span in compiler.shared.pure_store_assignments:
        return _atomic(evaluated, compiler.shared.stores(library), store_name or "", assign)
    return _then_none(evaluated, assign)


def _atomic(
    evaluated: Code,
    stores: Callable[[Run], Stores],
    store: str,
    assign: Callable[[Frame, tuple[Value, ...]], None],
) -> Code:
    """A store assignment with a pure right-hand side that may yield (in a loop or a higher-order call): if the store
    was written while it yielded, it's evaluated again without yielding (§5.6 rule 1)."""
    fn: Final = evaluated.fn

    async def run_atomic(frame: Frame) -> Value:
        run = frame[0]
        before = stores(run).version(store)
        values = await fn(frame)
        if stores(run).version(store) != before:
            run.no_yield = True
            try:
                values = await fn(frame)
            finally:
                run.no_yield = False
        assign(frame, values)

    return Code(run_atomic, suspends=True)


def _setter(type_: Type, span: Span) -> Callable[[Value, Value, Value], Value]:
    """A changed copy of a list or map (§4.14: index assignment builds the changed value)."""
    if isinstance(type_, ListType):

        def set_element(items: Value, index: Value, value: Value) -> Value:
            if 0 <= index < len(items):
                return (*items[:index], value, *items[index + 1 :])
            raise outside(index, len(items), span)

        return set_element

    def set_value(items: Value, key: Value, value: Value) -> Value:
        return {**items, key: value}

    return set_value
