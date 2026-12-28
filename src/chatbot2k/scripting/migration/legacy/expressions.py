from abc import ABC
from abc import abstractmethod
from enum import StrEnum
from typing import Annotated
from typing import Final
from typing import Literal
from typing import Optional
from typing import Self
from typing import final
from typing import override

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Discriminator

from chatbot2k.script_runs.errors import ExecutionError
from chatbot2k.scripting.migration.legacy.data_types import BoolType
from chatbot2k.scripting.migration.legacy.data_types import DataType
from chatbot2k.scripting.migration.legacy.data_types import ListType
from chatbot2k.scripting.migration.legacy.data_types import NumberType
from chatbot2k.scripting.migration.legacy.data_types import StringType
from chatbot2k.scripting.migration.legacy.escape_characters import ESCAPE_CHARACTERS


@final
class ExpressionType(StrEnum):
    STRING_LITERAL = "string_literal"
    NUMBER_LITERAL = "number_literal"
    BOOL_LITERAL = "bool_literal"
    STORE_IDENTIFIER = "store_identifier"
    PARAMETER_IDENTIFIER = "parameter_identifier"
    VARIABLE_IDENTIFIER = "variable_identifier"
    UNARY_OPERATION = "unary_operation"
    BINARY_OPERATION = "binary_operation"
    TERNARY_OPERATION = "ternary_operation"
    CALL_OPERATION = "call_operation"
    BUILTIN_CALL = "builtin_call"
    EMPTY_LIST_LITERAL = "empty_list_literal"
    LIST_OF_EMPTY_LISTS_LITERAL = "list_of_empty_lists_literal"
    LIST_LITERAL = "list_literal"
    SUBSCRIPT_OPERATION = "subscript_operation"
    LIST_COMPREHENSION = "list_comprehension"
    FOLD = "fold"
    SPLIT_OPERATION = "split_operation"
    JOIN_OPERATION = "join_operation"
    SORT_OPERATION = "sort_operation"


class BaseExpression(BaseModel, ABC):
    @abstractmethod
    def get_data_type(self) -> DataType: ...


@final
class StringLiteralExpression(BaseExpression):
    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.STRING_LITERAL] = ExpressionType.STRING_LITERAL
    value: str

    @override
    def get_data_type(self) -> DataType:
        return StringType()

    @classmethod
    def from_lexeme(cls, lexeme: str) -> Self:
        if not lexeme.startswith("'") or not lexeme.endswith("'"):
            msg = f"Invalid string lexeme: {lexeme}"
            raise AssertionError(msg)
        escaped_string = ""

        i = 1
        while i < len(lexeme) - 1:
            current = lexeme[i]
            if current == "\\" and i + 1 < len(lexeme) - 1:
                next_ = lexeme[i + 1]
                escaped_char = ESCAPE_CHARACTERS.get(next_)
                if escaped_char is None:
                    msg = f"Invalid escape sequence: \\{next_}"
                    raise AssertionError(msg)
                escaped_string += escaped_char
                i += 2
            else:
                escaped_string += current
                i += 1

        return cls(value=escaped_string)


@final
class NumberLiteralExpression(BaseExpression):
    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.NUMBER_LITERAL] = ExpressionType.NUMBER_LITERAL
    value: float

    @override
    def get_data_type(self) -> DataType:
        return NumberType()


@final
class BoolLiteralExpression(BaseExpression):
    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.BOOL_LITERAL] = ExpressionType.BOOL_LITERAL
    value: bool

    @override
    def get_data_type(self) -> DataType:
        return BoolType()


@final
class StoreIdentifierExpression(BaseExpression):
    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.STORE_IDENTIFIER] = ExpressionType.STORE_IDENTIFIER
    store_name: str
    data_type: DataType

    @override
    def get_data_type(self) -> DataType:
        return self.data_type


@final
class ParameterIdentifierExpression(BaseExpression):
    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.PARAMETER_IDENTIFIER] = ExpressionType.PARAMETER_IDENTIFIER
    parameter_name: str

    @override
    def get_data_type(self) -> DataType:
        # All parameters are strings.
        return StringType()


@final
class VariableIdentifierExpression(BaseExpression):
    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.VARIABLE_IDENTIFIER] = ExpressionType.VARIABLE_IDENTIFIER
    variable_name: str
    data_type: DataType

    @override
    def get_data_type(self) -> DataType:
        return self.data_type


@final
class BinaryOperator(StrEnum):
    ADD = "+"
    SUBTRACT = "-"
    MULTIPLY = "*"
    DIVIDE = "/"
    MODULO = "%"

    EQUALS = "=="
    NOT_EQUALS = "!="
    LESS_THAN = "<"
    LESS_THAN_OR_EQUAL = "<="
    GREATER_THAN = ">"
    GREATER_THAN_OR_EQUAL = ">="

    AND = "and"
    OR = "or"

    RANGE_INCLUSIVE = "..="
    RANGE_EXCLUSIVE = "..<"


@final
class UnaryOperator(StrEnum):
    PLUS = "+"
    NEGATE = "-"
    TO_NUMBER = "$"
    TO_STRING = "#"
    TO_BOOL = "?"
    EVALUATE = "!"
    NOT = "not"


@final
class UnaryOperationExpression(BaseExpression):
    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.UNARY_OPERATION] = ExpressionType.UNARY_OPERATION
    operator: UnaryOperator
    operand: "Expression"

    @override
    def get_data_type(self) -> DataType:
        operand_type: Final = self.operand.get_data_type()
        match self.operator, operand_type:
            case (UnaryOperator.PLUS | UnaryOperator.NEGATE, NumberType()):
                return NumberType()
            case (UnaryOperator.NOT, BoolType()):
                return BoolType()
            case (UnaryOperator.TO_NUMBER, BoolType() | NumberType() | StringType()):
                return NumberType()
            case (UnaryOperator.TO_STRING, BoolType() | NumberType() | StringType()):
                return StringType()
            case (UnaryOperator.TO_BOOL, BoolType() | NumberType() | StringType()):
                return BoolType()
            case (UnaryOperator.EVALUATE, StringType()):
                return StringType()
            case (
                UnaryOperator.PLUS
                | UnaryOperator.NEGATE
                | UnaryOperator.TO_NUMBER
                | UnaryOperator.TO_BOOL
                | UnaryOperator.TO_STRING
                | UnaryOperator.EVALUATE
                | UnaryOperator.NOT,
                _,
            ):
                msg: Final = f"Unary operator {self.operator} is not supported for {operand_type} operands"
                raise TypeError(msg)


@final
class BinaryOperationExpression(BaseExpression):
    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.BINARY_OPERATION] = ExpressionType.BINARY_OPERATION
    left: "Expression"
    operator: BinaryOperator
    right: "Expression"

    @override
    def get_data_type(self) -> DataType:
        match self.left.get_data_type(), self.operator, self.right.get_data_type():
            case (
                (BoolType(), BinaryOperator.EQUALS, BoolType())
                | (BoolType(), BinaryOperator.NOT_EQUALS, BoolType())
                | (NumberType(), BinaryOperator.EQUALS, NumberType())
                | (NumberType(), BinaryOperator.NOT_EQUALS, NumberType())
                | (NumberType(), BinaryOperator.LESS_THAN, NumberType())
                | (NumberType(), BinaryOperator.LESS_THAN_OR_EQUAL, NumberType())
                | (NumberType(), BinaryOperator.GREATER_THAN, NumberType())
                | (NumberType(), BinaryOperator.GREATER_THAN_OR_EQUAL, NumberType())
                | (StringType(), BinaryOperator.EQUALS, StringType())
                | (StringType(), BinaryOperator.NOT_EQUALS, StringType())
                | (StringType(), BinaryOperator.LESS_THAN, StringType())
                | (StringType(), BinaryOperator.LESS_THAN_OR_EQUAL, StringType())
                | (StringType(), BinaryOperator.GREATER_THAN, StringType())
                | (StringType(), BinaryOperator.GREATER_THAN_OR_EQUAL, StringType())
            ):
                return BoolType()
            case (BoolType(), BinaryOperator.AND, BoolType()) | (BoolType(), BinaryOperator.OR, BoolType()):
                return BoolType()
            case (
                (NumberType(), BinaryOperator.ADD, NumberType())
                | (NumberType(), BinaryOperator.SUBTRACT, NumberType())
                | (NumberType(), BinaryOperator.MULTIPLY, NumberType())
                | (NumberType(), BinaryOperator.DIVIDE, NumberType())
                | (NumberType(), BinaryOperator.MODULO, NumberType())
            ):
                return NumberType()
            case (StringType(), BinaryOperator.ADD, StringType()):
                return StringType()
            case (NumberType(), BinaryOperator.RANGE_INCLUSIVE, NumberType()) | (
                NumberType(),
                BinaryOperator.RANGE_EXCLUSIVE,
                NumberType(),
            ):
                return ListType(of_type=NumberType())
            case (_, BinaryOperator.RANGE_INCLUSIVE, _) | (_, BinaryOperator.RANGE_EXCLUSIVE, _):
                operator_name: Final = "..=" if self.operator == BinaryOperator.RANGE_INCLUSIVE else "..<"
                left_data_type: Final = self.left.get_data_type()
                right_data_type: Final = self.right.get_data_type()
                if left_data_type != NumberType():
                    msg = f"Range operator {operator_name} requires number operands, got '{left_data_type}' for start"
                else:
                    msg = f"Range operator {operator_name} requires number operands, got '{right_data_type}' for end"
                raise TypeError(msg)
            case (ListType(of_type=left_type), BinaryOperator.ADD, ListType(of_type=right_type)):
                if left_type != right_type:
                    msg = f"Operator {self.operator} is not supported for list operands of different element types"
                    raise TypeError(msg)
                return ListType(of_type=left_type)
            case (NumberType(), _, _) | (_, _, NumberType()):
                msg = (
                    f"Operator {self.operator} is not supported for number operands "
                    + f"(got '{self.left.get_data_type()}' and '{self.right.get_data_type()}')"
                )
                raise TypeError(msg)
            case (StringType(), _, _) | (_, _, StringType()):
                msg = f"Operator {self.operator} is not supported for string operands"
                raise TypeError(msg)
            # TODO: Create minimal example and file a Pyright issue about this false positive.
            case (BoolType(), _, _) | (_, _, BoolType()):  # type: ignore[reportUnnecessaryComparison]
                msg = f"Operator {self.operator} is not supported for boolean operands"
                raise TypeError(msg)
            case (ListType(), _, _) | (_, _, ListType()):
                msg = f"Operator {self.operator} is not supported for list operands"
                raise TypeError(msg)
            case _:
                # Pyright's exhaustiveness check doesn't seem to work here. We should
                # not really need the default case.
                msg = (
                    f"Operator {self.operator} is not supported for the given operand types "
                    + f"'{self.left.get_data_type()}' and '{self.right.get_data_type()}'"
                )
                raise TypeError(msg)


@final
class TernaryOperationExpression(BaseExpression):
    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.TERNARY_OPERATION] = ExpressionType.TERNARY_OPERATION
    condition: "Expression"
    true_expression: "Expression"
    false_expression: "Expression"
    data_type: DataType

    @override
    def get_data_type(self) -> DataType:
        return self.data_type


@final
class CallOperationExpression(BaseExpression):
    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.CALL_OPERATION] = ExpressionType.CALL_OPERATION
    callee: "Expression"
    arguments: "list[Expression]"

    @override
    def get_data_type(self) -> DataType:
        return StringType()


@final
class BuiltinCallExpression(BaseExpression):
    """
    A typed call of a built-in function (language v2, #329): bare (`length(names)`, `chat_send('hi')`) or namespaced
    (`chat.send('hi')`). Unlike the quoted v1 form (`CallOperationExpression`), the parser checked the arguments against
    the function's signature (see `builtin_signatures`), and the result has the function's type. A function without a
    result (e.g. `chat_send`) can only be called as a statement.
    """

    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.BUILTIN_CALL] = ExpressionType.BUILTIN_CALL
    # The v1 name of the function in `BUILTIN_FUNCTIONS`, e.g. "chat_send" for `chat.send`.
    function_name: str
    # The name as written, for messages, e.g. "chat.send".
    written_name: str
    arguments: "list[Expression]"
    # `None`: the function returns nothing.
    result_type: Optional[DataType]

    @property
    def returns_nothing(self) -> bool:
        return self.result_type is None

    @override
    def get_data_type(self) -> DataType:
        if self.result_type is None:
            msg: Final = f"'{self.written_name}' doesn't return a value, so it can only be called as a statement."
            raise TypeError(msg)
        return self.result_type


@final
class ListOfEmptyListsLiteralExpression(BaseExpression):
    """
    Helper type to represent a list literal containing only empty lists during parsing.
    This type should never be used during evaluation. After determining the concrete
    element type, this expression type must be replaced with a `ListLiteralExpression`
    with an explicit element type.
    """

    model_config = ConfigDict(frozen=True)
    expression_type: Literal[ExpressionType.LIST_OF_EMPTY_LISTS_LITERAL] = ExpressionType.LIST_OF_EMPTY_LISTS_LITERAL
    nested_empty_lists: list["ListOfEmptyListsLiteralExpression"]  # Empty if this is an empty list literal by itself.

    @override
    def get_data_type(self) -> DataType:
        raise ExecutionError("Unable to deduce type of empty list literal.")


@final
class ListLiteralExpression(BaseExpression):
    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.LIST_LITERAL] = ExpressionType.LIST_LITERAL
    elements: "list[Expression]"
    element_type: DataType

    @override
    def get_data_type(self) -> DataType:
        return ListType(of_type=self.element_type)


@final
class SubscriptOperationExpression(BaseExpression):
    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.SUBSCRIPT_OPERATION] = ExpressionType.SUBSCRIPT_OPERATION
    operand: "Expression"
    index: "Expression"
    data_type: DataType

    @override
    def get_data_type(self) -> DataType:
        return self.data_type


@final
class ListComprehensionExpression(BaseExpression):
    """
    Expression of the form `for <iterable> as <element> yield <expression>`, where `<iterable>`
    can either be a list or a string. The type of `<element>` is determined by the type of
    elements in `<iterable>`, and the type of the whole expression is a list of the type of
    `<expression>`.
    Evaluating the expression does not open a scope; however, the variable named `<element>`
    is not allowed to shadow any existing variable in the context. Therefore, the expression
    acts *as if* it opened a new scope for the variable. The shadowing is prevented by the
    parser.
    """

    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.LIST_COMPREHENSION] = ExpressionType.LIST_COMPREHENSION
    iterable: "Expression"
    element_variable_name: str
    condition: Optional["Expression"]
    expression: "Expression"

    @override
    def get_data_type(self) -> DataType:
        return ListType(of_type=self.expression.get_data_type())


@final
class FoldExpression(BaseExpression):
    """
    Expression of the form `fold <iterable> as <start>, <accumulator>, <element> with <expression>`,
    where `<iterable>` can either be a list or a string (possibly empty). `<start>` is the initial
    value of the accumulator, whose type may differ from the element type of `<iterable>`.
    `<accumulator>` and `<element>` are variable names that can be freely chosen as long as they don't
    shadow existing names in the context. The type of `<expression>` must match the type of `<start>`,
    and is also the type of the whole fold expression.
    """

    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.FOLD] = ExpressionType.FOLD
    iterable: "Expression"
    start: "Expression"
    accumulator_variable_name: str
    element_variable_name: str
    expression: "Expression"

    @override
    def get_data_type(self) -> DataType:
        return self.expression.get_data_type()


@final
class SplitExpression(BaseExpression):
    """
    Expression of the form `split(<string>)` or `split(<string>, <delimiter>)`.
    Splits the string by the delimiter (or by space if no delimiter is provided).
    Always returns a `list<string>`.
    """

    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.SPLIT_OPERATION] = ExpressionType.SPLIT_OPERATION
    string_expression: "Expression"
    delimiter_expression: Optional["Expression"]

    @override
    def get_data_type(self) -> DataType:
        return ListType(of_type=StringType())


class JoinExpression(BaseExpression):
    """
    Expression of the form `join(<list<string>>)` or `join(<list<string>>, <delimiter>)`.
    Joins the list of strings with the delimiter (or with no separator if no delimiter is provided).
    Always returns a `string`.
    """

    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.JOIN_OPERATION] = ExpressionType.JOIN_OPERATION
    list_expression: "Expression"
    delimiter_expression: Optional["Expression"]

    @override
    def get_data_type(self) -> DataType:
        return StringType()


class SortExpression(BaseExpression):
    """
    Expression of the form `sort(<list>)` or `sort(<list>; <lhs>, <rhs> yeet <comparison>)`.
    For list<number>, the comparison expression is optional and defaults to ascending numeric order.
    For other list types, a custom comparison expression is required.
    The comparison expression should evaluate to true if lhs < rhs.
    Returns a sorted list of the same type.
    """

    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.SORT_OPERATION] = ExpressionType.SORT_OPERATION
    list_expression: "Expression"
    lhs_variable_name: Optional[str]
    rhs_variable_name: Optional[str]
    comparison_expression: Optional["Expression"]

    @override
    def get_data_type(self) -> DataType:
        return self.list_expression.get_data_type()


type Expression = Annotated[
    StringLiteralExpression
    | NumberLiteralExpression
    | BoolLiteralExpression
    | StoreIdentifierExpression
    | ParameterIdentifierExpression
    | VariableIdentifierExpression
    | UnaryOperationExpression
    | BinaryOperationExpression
    | TernaryOperationExpression
    | CallOperationExpression
    | BuiltinCallExpression
    | ListOfEmptyListsLiteralExpression
    | ListLiteralExpression
    | SubscriptOperationExpression
    | ListComprehensionExpression
    | FoldExpression
    | SplitExpression
    | JoinExpression
    | SortExpression,
    Discriminator("expression_type"),
]


# Rebuild all models because of forward references.
StringLiteralExpression.model_rebuild()
NumberLiteralExpression.model_rebuild()
BoolLiteralExpression.model_rebuild()
StoreIdentifierExpression.model_rebuild()
ParameterIdentifierExpression.model_rebuild()
VariableIdentifierExpression.model_rebuild()
UnaryOperationExpression.model_rebuild()
BinaryOperationExpression.model_rebuild()
TernaryOperationExpression.model_rebuild()
CallOperationExpression.model_rebuild()
BuiltinCallExpression.model_rebuild()
SubscriptOperationExpression.model_rebuild()
ListOfEmptyListsLiteralExpression.model_rebuild()
ListComprehensionExpression.model_rebuild()
FoldExpression.model_rebuild()
SplitExpression.model_rebuild()
JoinExpression.model_rebuild()
SortExpression.model_rebuild()
