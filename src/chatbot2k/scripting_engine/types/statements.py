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
from chatbot2k.scripting_engine.types.execution_error import ExecutionError
from chatbot2k.scripting_engine.types.expressions import Expression
from chatbot2k.scripting_engine.types.expressions import ParameterIdentifierExpression
from chatbot2k.scripting_engine.types.expressions import StoreIdentifierExpression
from chatbot2k.scripting_engine.types.expressions import VariableIdentifierExpression
from chatbot2k.scripting_engine.types.value import BoolValue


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
class AssignmentStatement(BaseStatement):
    model_config = ConfigDict(frozen=True)

    kind: Literal[StatementKind.ASSIGNMENT] = StatementKind.ASSIGNMENT
    assignment_target: StoreIdentifierExpression | ParameterIdentifierExpression | VariableIdentifierExpression
    expression: Expression  # The rvalue.

    @override
    async def execute(self, context: ExecutionContext) -> Optional[str]:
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
                print(f"Assigned '{context.parameters[parameter_name]}' to parameter {parameter_name}")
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


class _LoopSignal(Exception):
    """Raised by `BREAK` and `CONTINUE` up to their `WHILE`. Carries the output printed on the way (in the blocks that
    the signal leaves early)."""

    def __init__(self) -> None:
        super().__init__()
        self.output: Optional[str] = None


@final
class _Break(_LoopSignal): ...


@final
class _Continue(_LoopSignal): ...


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
            output = _joined(output, await statement.execute(context))
    except _LoopSignal as signal:
        signal.output = _joined(output, signal.output)
        raise
    return output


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
    | ContinueStatement,
    Discriminator("kind"),
]

IfStatement.model_rebuild()
WhileStatement.model_rebuild()
