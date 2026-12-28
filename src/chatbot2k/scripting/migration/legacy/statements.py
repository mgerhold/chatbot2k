from abc import ABC
from enum import StrEnum
from typing import Annotated
from typing import Literal
from typing import Optional
from typing import final

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Discriminator

from chatbot2k.scripting.migration.legacy.data_types import DataType
from chatbot2k.scripting.migration.legacy.expressions import Expression
from chatbot2k.scripting.migration.legacy.expressions import ParameterIdentifierExpression
from chatbot2k.scripting.migration.legacy.expressions import StoreIdentifierExpression
from chatbot2k.scripting.migration.legacy.expressions import VariableIdentifierExpression


class BaseStatement(BaseModel, ABC):
    # Where the statement starts in the source code (1-based), e.g. to tell where a script failed. `None` for scripts
    # saved before it was recorded.
    line: Optional[int] = None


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


@final
class AssignmentStatement(BaseStatement):
    model_config = ConfigDict(frozen=True)

    kind: Literal[StatementKind.ASSIGNMENT] = StatementKind.ASSIGNMENT
    assignment_target: StoreIdentifierExpression | ParameterIdentifierExpression | VariableIdentifierExpression
    expression: Expression  # The rvalue.


@final
class VariableDefinitionStatement(BaseStatement):
    model_config = ConfigDict(frozen=True)

    kind: Literal[StatementKind.VARIABLE_DEFINITION] = StatementKind.VARIABLE_DEFINITION
    variable_name: str
    data_type: DataType
    initial_value: Expression


@final
class CallStatement(BaseStatement):
    """A call as a statement (#329), e.g. `chat_send('hi');`: the result, if any, is discarded."""

    model_config = ConfigDict(frozen=True)

    kind: Literal[StatementKind.CALL] = StatementKind.CALL
    # A `CallOperationExpression` or a `BuiltinCallExpression`.
    call: Expression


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


@final
class WhileStatement(BaseStatement):
    """`WHILE condition { ... }` (#330): runs the body as long as the condition is true. Every evaluation of the
    condition counts as a step, so an endless loop ends with the step budget (or the time limit)."""

    model_config = ConfigDict(frozen=True)

    kind: Literal[StatementKind.WHILE] = StatementKind.WHILE
    condition: Expression
    body: "list[Statement]"


@final
class BreakStatement(BaseStatement):
    """`BREAK;` (#330): ends the innermost `WHILE` (the parser only allows it inside one)."""

    model_config = ConfigDict(frozen=True)

    kind: Literal[StatementKind.BREAK] = StatementKind.BREAK


@final
class ContinueStatement(BaseStatement):
    """`CONTINUE;` (#330): goes on with the next evaluation of the innermost `WHILE`'s condition."""

    model_config = ConfigDict(frozen=True)

    kind: Literal[StatementKind.CONTINUE] = StatementKind.CONTINUE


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
