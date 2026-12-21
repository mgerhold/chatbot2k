from abc import ABC
from abc import abstractmethod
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


def is_not_empty[T](values: list[T]) -> list[T]:
    if not values:
        raise ValueError("List must not be empty")
    return values


type Statement = Annotated[
    PrintStatement | AssignmentStatement | VariableDefinitionStatement | CallStatement,
    Discriminator("kind"),
]
