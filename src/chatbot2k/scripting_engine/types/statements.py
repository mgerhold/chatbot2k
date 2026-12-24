from abc import ABC
from abc import abstractmethod
from collections.abc import Sequence
from enum import StrEnum
from typing import Annotated
from typing import Final
from typing import Literal
from typing import Optional
from typing import final
from typing import override

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Discriminator

from chatbot2k.scripting_engine.stores import StoreKey
from chatbot2k.scripting_engine.types.data_types import DataType
from chatbot2k.scripting_engine.types.execution_context import ExecutionContext
from chatbot2k.scripting_engine.types.execution_context import ScriptModule
from chatbot2k.scripting_engine.types.execution_error import ExecutionError
from chatbot2k.scripting_engine.types.expressions import Expression
from chatbot2k.scripting_engine.types.expressions import ParameterIdentifierExpression
from chatbot2k.scripting_engine.types.expressions import StoreIdentifierExpression
from chatbot2k.scripting_engine.types.expressions import VariableIdentifierExpression
from chatbot2k.scripting_engine.types.value import BoolValue
from chatbot2k.scripting_engine.types.value import ListValue
from chatbot2k.scripting_engine.types.value import MapValue
from chatbot2k.scripting_engine.types.value import NumberValue
from chatbot2k.scripting_engine.types.value import RecordValue
from chatbot2k.scripting_engine.types.value import Value


class BaseStatement(BaseModel, ABC):
    # Where the statement starts in the source code (1-based), e.g. to tell where a script failed. `None` for scripts
    # saved before it was recorded.
    line: Optional[int] = None

    @abstractmethod
    async def execute(
        self,
        context: ExecutionContext,
    ) -> Optional[str]: ...


@final
class StatementKind(StrEnum):
    PRINT = "print"
    ASSIGNMENT = "assignment"
    VARIABLE_DEFINITION = "variable_definition"
    CALL = "call"
    IF = "if"
    WHILE = "while"
    BREAK = "break"
    CONTINUE = "continue"
    RETURN = "return"


@final
class PrintStatement(BaseStatement):
    model_config = ConfigDict(frozen=True)

    kind: Literal[StatementKind.PRINT] = StatementKind.PRINT
    argument: Expression

    @override
    async def execute(
        self,
        context: ExecutionContext,
    ) -> Optional[str]:
        value: Final = await self.argument.evaluate(context)
        return value.to_string()


@final
class FieldStep(BaseModel):
    """`.name` in the place of an assignment (#332): a field of a record."""

    model_config = ConfigDict(frozen=True)

    step: Literal["field"] = "field"
    name: str


@final
class IndexStep(BaseModel):
    """`[index]` in the place of an assignment (#332): an entry of a map (inserted or replaced) or an element of a list
    (replaced; the index must exist)."""

    model_config = ConfigDict(frozen=True)

    step: Literal["index"] = "index"
    index: Expression


type PlaceStep = Annotated[FieldStep | IndexStep, Discriminator("step")]


def _updated(value: Value, steps: Sequence[PlaceStep], keys: Sequence[Optional[Value]], new: Value) -> Value:
    """`value` with the part that `steps` lead to replaced by `new` (values are values: a new value is made)."""
    if not steps:
        return new
    step: Final = steps[0]
    key: Final = keys[0]
    match step, value:
        case FieldStep(name=name), RecordValue():
            if name not in value.fields:
                raise ExecutionError(f"A {value.get_data_type()} has no field '{name}'.")
            return value.with_field(name, _updated(value.fields[name], steps[1:], keys[1:], new))
        case IndexStep(), MapValue() if key is not None:
            if len(steps) == 1:
                return value.with_entry(key, new)
            inner = value.get(key)
            if inner is None:
                raise ExecutionError(f"The map has no key '{key.to_string()}'.")
            return value.with_entry(key, _updated(inner, steps[1:], keys[1:], new))
        case IndexStep(), ListValue() if isinstance(key, NumberValue):
            if not key.value.is_integer() or int(key.value) not in range(len(value.elements)):
                msg = f"List index {key.to_string()} out of range for list of length {len(value.elements)}"
                raise ExecutionError(msg)
            index = int(key.value)
            elements = list(value.elements)
            elements[index] = _updated(elements[index], steps[1:], keys[1:], new)
            return ListValue(element_type=value.element_type, elements=elements)
        case _:
            raise ExecutionError(f"Can't assign to a part of a {value.get_data_type()}.")


@final
class AssignmentStatement(BaseStatement):
    model_config = ConfigDict(frozen=True)

    kind: Literal[StatementKind.ASSIGNMENT] = StatementKind.ASSIGNMENT
    assignment_target: StoreIdentifierExpression | ParameterIdentifierExpression | VariableIdentifierExpression
    # The fields and indices after the target (#332): `e.amount = 1;`, `counts['x'] = 2;`, `l[0].name = 'y';`. Empty
    # when the whole variable, parameter or store is assigned.
    path: list[PlaceStep] = []
    expression: Expression  # The rvalue.

    @property
    def index_expressions(self) -> list[Expression]:
        return [step.index for step in self.path if isinstance(step, IndexStep)]

    @override
    async def execute(self, context: ExecutionContext) -> Optional[str]:
        if self.path:
            return await self._execute_path(context)
        match self.assignment_target:
            case StoreIdentifierExpression(store_name=store_name):
                store_key: Final = StoreKey(
                    script_name=context.call_stack[-1],
                    store_name=store_name,
                )
                value = context.stores.get(store_key)
                if value is None:
                    msg = f"Store '{store_name}' not found in script '{context.call_stack[-1]}'"
                    raise ExecutionError(msg)
                if value.get_data_type() != self.expression.get_data_type():
                    msg = (
                        f"Type mismatch when assigning to store '{store_name}': "
                        + f"expected {value.get_data_type()}, got {self.expression.get_data_type()}"
                    )
                    raise ExecutionError(msg)
                context.stores[store_key] = await self.expression.evaluate(context)
                return None
            case ParameterIdentifierExpression(parameter_name=parameter_name):
                if parameter_name not in context.parameters:
                    msg = f"Parameter '{parameter_name}' not defined"
                    raise ExecutionError(msg)
                value = context.parameters[parameter_name]
                if value.get_data_type() != self.expression.get_data_type():
                    msg = (
                        f"Type mismatch when assigning to parameter '{parameter_name}': "
                        + f"expected {value.get_data_type()}, got {self.expression.get_data_type()}"
                    )
                    raise ExecutionError(msg)
                context.parameters[parameter_name] = await self.expression.evaluate(context)
                return None
            case VariableIdentifierExpression(variable_name=variable_name):
                if variable_name not in context.variables:
                    msg = f"Variable '{variable_name}' not defined"
                    raise ExecutionError(msg)
                value = context.variables[variable_name]
                if value.get_data_type() != self.expression.get_data_type():
                    msg = (
                        f"Type mismatch when assigning to variable '{variable_name}': "
                        + f"expected {value.get_data_type()}, got {self.expression.get_data_type()}"
                    )
                    raise ExecutionError(msg)
                context.variables[variable_name] = await self.expression.evaluate(context)
                return None

    async def _execute_path(self, context: ExecutionContext) -> Optional[str]:
        # The indices first (left to right), then the value; the target is read last, so that the new value is put into
        # its current value.
        keys: Final[list[Optional[Value]]] = [
            await step.index.evaluate(context) if isinstance(step, IndexStep) else None for step in self.path
        ]
        new_value: Final = await self.expression.evaluate(context)
        match self.assignment_target:
            case StoreIdentifierExpression(store_name=store_name):
                store_key: Final = StoreKey(script_name=context.call_stack[-1], store_name=store_name)
                current = context.stores.get(store_key)
                if current is None:
                    raise ExecutionError(f"Store '{store_name}' not found in script '{context.call_stack[-1]}'")
                context.stores[store_key] = _updated(current, self.path, keys, new_value)
            case VariableIdentifierExpression(variable_name=variable_name):
                current = context.variables.get(variable_name)
                if current is None:
                    raise ExecutionError(f"Variable '{variable_name}' not defined")
                context.variables[variable_name] = _updated(current, self.path, keys, new_value)
            case ParameterIdentifierExpression(parameter_name=parameter_name):
                raise ExecutionError(f"Parameter '{parameter_name}' is a string: it has no parts to assign to.")
        return None


@final
class VariableDefinitionStatement(BaseStatement):
    model_config = ConfigDict(frozen=True)

    kind: Literal[StatementKind.VARIABLE_DEFINITION] = StatementKind.VARIABLE_DEFINITION
    variable_name: str
    data_type: DataType
    initial_value: Expression

    @override
    async def execute(self, context: ExecutionContext) -> Optional[str]:
        if self.variable_name in context.variables:
            msg = f"Variable '{self.variable_name}' already defined"
            raise ExecutionError(msg)
        if self.initial_value.get_data_type() != self.data_type:
            msg = (
                f"Type mismatch when defining variable '{self.variable_name}': "
                + f"expected {self.data_type}, got {self.initial_value.get_data_type()}"
            )
            raise ExecutionError(msg)
        context.variables[self.variable_name] = await self.initial_value.evaluate(context)
        return None


@final
class CallStatement(BaseStatement):
    """A call as a statement (#329), e.g. `chat_send('hi');`: the result, if any, is discarded."""

    model_config = ConfigDict(frozen=True)

    kind: Literal[StatementKind.CALL] = StatementKind.CALL
    # A `CallOperationExpression` or a `BuiltinCallExpression`.
    call: Expression

    @override
    async def execute(self, context: ExecutionContext) -> Optional[str]:
        await self.call.evaluate(context)
        return None


@final
class IfStatement(BaseStatement):
    """`IF condition { ... } ELSE IF condition { ... } ELSE { ... }` (#330). An `ELSE IF` is an `IF` statement as the
    only statement of the `else_body`."""

    model_config = ConfigDict(frozen=True)

    kind: Literal[StatementKind.IF] = StatementKind.IF
    condition: Expression
    then_body: "list[Statement]"
    # `None` without `ELSE`.
    else_body: "Optional[list[Statement]]" = None

    @override
    async def execute(self, context: ExecutionContext) -> Optional[str]:
        if await _evaluate_condition(self.condition, "IF", context):
            return await execute_block(self.then_body, context)
        if self.else_body is None:
            return None
        return await execute_block(self.else_body, context)


@final
class WhileStatement(BaseStatement):
    """`WHILE condition { ... }` (#330): runs the body as long as the condition is true. Every evaluation of the
    condition counts as a step, so an endless loop ends with the step budget (or the time limit)."""

    model_config = ConfigDict(frozen=True)

    kind: Literal[StatementKind.WHILE] = StatementKind.WHILE
    condition: Expression
    body: "list[Statement]"

    @override
    async def execute(self, context: ExecutionContext) -> Optional[str]:
        output: Optional[str] = None
        while True:
            await context.environment.budget.step()
            if not await _evaluate_condition(self.condition, "WHILE", context):
                return output
            try:
                result = await execute_block(self.body, context)
            except _Break as signal:
                return _joined(output, signal.output)
            except _Continue as signal:
                result = signal.output
            except _Return as signal:
                # Leaves the loop and its function, with what the loop printed so far.
                signal.output = _joined(output, signal.output)
                raise
            output = _joined(output, result)


@final
class BreakStatement(BaseStatement):
    """`BREAK;` (#330): ends the innermost `WHILE` (the parser only allows it inside one)."""

    model_config = ConfigDict(frozen=True)

    kind: Literal[StatementKind.BREAK] = StatementKind.BREAK

    @override
    async def execute(self, context: ExecutionContext) -> Optional[str]:
        raise _Break()


@final
class ContinueStatement(BaseStatement):
    """`CONTINUE;` (#330): goes on with the next evaluation of the innermost `WHILE`'s condition."""

    model_config = ConfigDict(frozen=True)

    kind: Literal[StatementKind.CONTINUE] = StatementKind.CONTINUE

    @override
    async def execute(self, context: ExecutionContext) -> Optional[str]:
        raise _Continue()


@final
class ReturnStatement(BaseStatement):
    """`RETURN value;` or `RETURN;` (#331): ends the function (the parser only allows it inside one)."""

    model_config = ConfigDict(frozen=True)

    kind: Literal[StatementKind.RETURN] = StatementKind.RETURN
    value: Optional[Expression] = None

    @override
    async def execute(self, context: ExecutionContext) -> Optional[str]:
        raise _Return(None if self.value is None else await self.value.evaluate(context))


class _Signal(Exception):
    """Raised by `BREAK` and `CONTINUE` up to their `WHILE`, and by `RETURN` up to its function. Carries the output
    printed on the way (in the blocks that the signal leaves early)."""

    def __init__(self) -> None:
        super().__init__()
        self.output: Optional[str] = None


class _LoopSignal(_Signal): ...


@final
class _Break(_LoopSignal): ...


@final
class _Continue(_LoopSignal): ...


@final
class _Return(_Signal):
    def __init__(self, value: Optional[Value]) -> None:
        super().__init__()
        self.value: Final = value


@final
class FunctionParameter(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    data_type: DataType


@final
class FunctionDefinition(BaseModel):
    """`FUNCTION name(a: number, b: string) ~> string { ... }` (#331). `return_type` is `None` for a function without a
    value."""

    model_config = ConfigDict(frozen=True)

    name: str
    parameters: list[FunctionParameter]
    return_type: Optional[DataType] = None
    body: "list[Statement]"
    # Where the definition starts in the source code (1-based).
    line: Optional[int] = None


async def call_function(
    function: FunctionDefinition, arguments: list[Value], module: ScriptModule, context: ExecutionContext
) -> Optional[Value]:
    """Runs a function (#331) of `module` (the calling script's own, or a library's) inside the calling run: same
    budgets, effects and stores; its parameters are its only variables. What it prints goes to the output of the
    statement that called it. Returns its value (`None` for a function without a value)."""
    is_library: Final = context.module is None or module.name != context.module.name
    if is_library:
        # The library's stores, unless the run has loaded them before.
        missing: Final = {
            key
            for name in module.store_names
            if (key := StoreKey(script_name=module.name, store_name=name)) not in context.stores
        }
        if missing:
            context.stores.update(context.environment.persistent_store.read_values(missing))
    frame: Final = ExecutionContext(
        app_state=context.app_state,
        # Another library's code reads and writes its own stores; its lines aren't the calling script's.
        call_stack=[module.name] if is_library else context.call_stack,
        stores=context.stores,
        parameters={},
        variables={parameter.name: value for parameter, value in zip(function.parameters, arguments, strict=True)},
        call_script=context.call_script,
        environment=context.environment,
        printed=[],
        module=module,
    )
    budget: Final = context.environment.budget
    await budget.step()
    result: Optional[Value] = None
    with budget.call():
        try:
            output = await execute_statements(function.body, frame)
        except _Return as signal:
            output = signal.output
            result = signal.value
    if output is not None:
        context.printed.append(output)
    return result


def _joined(first: Optional[str], second: Optional[str]) -> Optional[str]:
    if first is None:
        return second
    if second is None:
        return first
    return first + second


async def _evaluate_condition(condition: Expression, keyword: str, context: ExecutionContext) -> bool:
    value: Final = await condition.evaluate(context)
    if not isinstance(value, BoolValue):
        msg: Final = f"The condition of {keyword} must be a bool, got {value.get_data_type()}."
        raise ExecutionError(msg)
    return value.value


async def execute_statements(statements: "Sequence[Statement]", context: ExecutionContext) -> Optional[str]:
    """Runs statements in order and returns what they printed (`None` if nothing). Each statement counts as a step and
    is recorded in the trace (to tell where a script failed)."""
    trace: Final = context.environment.trace
    output: Optional[str] = None
    try:
        for statement in statements:
            if trace is not None:
                trace.record(context.call_stack[0], statement.line)
            await context.environment.budget.step()
            result = await statement.execute(context)
            output = _joined(output, _joined(_take_printed(context), result))
    except _Signal as signal:
        signal.output = _joined(output, _joined(_take_printed(context), signal.output))
        raise
    return output


def _take_printed(context: ExecutionContext) -> Optional[str]:
    """What functions printed while the current statement ran (#331), which then belongs to its output."""
    if not context.printed:
        return None
    printed: Final = "".join(context.printed)
    context.printed.clear()
    return printed


async def execute_block(statements: "Sequence[Statement]", context: ExecutionContext) -> Optional[str]:
    """Runs the statements of a block (#330): the variables defined in it (`LET`) end with it. Variables from outside
    the block keep the values assigned to them."""
    defined_before: Final = set(context.variables)
    try:
        return await execute_statements(statements, context)
    finally:
        for name in [name for name in context.variables if name not in defined_before]:
            del context.variables[name]


def is_not_empty[T](values: list[T]) -> list[T]:
    if not values:
        raise ValueError("List must not be empty")
    return values


type Statement = Annotated[
    PrintStatement
    | AssignmentStatement
    | VariableDefinitionStatement
    | CallStatement
    | IfStatement
    | WhileStatement
    | BreakStatement
    | ContinueStatement
    | ReturnStatement,
    Discriminator("kind"),
]

IfStatement.model_rebuild()
WhileStatement.model_rebuild()
FunctionDefinition.model_rebuild()
