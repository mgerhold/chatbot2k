from abc import ABC
from abc import abstractmethod
from dataclasses import replace
from enum import StrEnum
from typing import Annotated
from typing import Final
from typing import Literal
from typing import Optional
from typing import Self
from typing import cast
from typing import final
from typing import override

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Discriminator

from chatbot2k.scripting_engine.escape_characters import ESCAPE_CHARACTERS
from chatbot2k.scripting_engine.lexer import LexerError
from chatbot2k.scripting_engine.stores import AlwaysEmptyPersistentStore
from chatbot2k.scripting_engine.stores import StoreKey
from chatbot2k.scripting_engine.token_types import TokenType
from chatbot2k.scripting_engine.types.builtins import BUILTIN_FUNCTIONS
from chatbot2k.scripting_engine.types.data_types import BoolType
from chatbot2k.scripting_engine.types.data_types import DataType
from chatbot2k.scripting_engine.types.data_types import ListType
from chatbot2k.scripting_engine.types.data_types import MapType
from chatbot2k.scripting_engine.types.data_types import NumberType
from chatbot2k.scripting_engine.types.data_types import RecordType
from chatbot2k.scripting_engine.types.data_types import StringType
from chatbot2k.scripting_engine.types.execution_context import ExecutionContext
from chatbot2k.scripting_engine.types.execution_error import ExecutionError
from chatbot2k.scripting_engine.types.typed_builtins import TYPED_BUILTINS
from chatbot2k.scripting_engine.types.value import BoolValue
from chatbot2k.scripting_engine.types.value import ListValue
from chatbot2k.scripting_engine.types.value import MapValue
from chatbot2k.scripting_engine.types.value import NumberValue
from chatbot2k.scripting_engine.types.value import RecordValue
from chatbot2k.scripting_engine.types.value import StringValue
from chatbot2k.scripting_engine.types.value import Value
from chatbot2k.scripting_engine.types.value import values_equal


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
    RECORD_LITERAL = "record_literal"
    FIELD_ACCESS = "field_access"
    MAP_LITERAL = "map_literal"
    EMPTY_MAP_LITERAL = "empty_map_literal"
    FUNCTION_CALL = "function_call"


class BaseExpression(BaseModel, ABC):
    @abstractmethod
    def get_data_type(self) -> DataType: ...

    @abstractmethod
    async def evaluate(
        self,
        context: ExecutionContext,
    ) -> Value: ...


@final
class StringLiteralExpression(BaseExpression):
    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.STRING_LITERAL] = ExpressionType.STRING_LITERAL
    value: str

    @override
    def get_data_type(self) -> DataType:
        return StringType()

    @override
    async def evaluate(self, context: ExecutionContext) -> Value:
        return StringValue(value=self.value)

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

    @override
    async def evaluate(
        self,
        context: ExecutionContext,
    ) -> Value:
        return NumberValue(value=self.value)


@final
class BoolLiteralExpression(BaseExpression):
    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.BOOL_LITERAL] = ExpressionType.BOOL_LITERAL
    value: bool

    @override
    def get_data_type(self) -> DataType:
        return BoolType()

    @override
    async def evaluate(
        self,
        context: ExecutionContext,
    ) -> Value:
        return BoolValue(value=self.value)


@final
class StoreIdentifierExpression(BaseExpression):
    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.STORE_IDENTIFIER] = ExpressionType.STORE_IDENTIFIER
    store_name: str
    data_type: DataType

    @override
    def get_data_type(self) -> DataType:
        return self.data_type

    @override
    async def evaluate(
        self,
        context: ExecutionContext,
    ) -> Value:
        store_key: Final = StoreKey(
            script_name=context.call_stack[-1],
            store_name=self.store_name,
        )
        value: Final = context.stores.get(store_key)
        if value is None:
            msg = f"Store '{self.store_name}' not found."
            raise ExecutionError(msg)
        if value.get_data_type() != self.data_type:
            msg = (
                f"Type mismatch when accessing store '{self.store_name}': "
                + f"expected {self.data_type}, got {value.get_data_type()}"
            )
            raise ExecutionError(msg)
        return value


@final
class ParameterIdentifierExpression(BaseExpression):
    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.PARAMETER_IDENTIFIER] = ExpressionType.PARAMETER_IDENTIFIER
    parameter_name: str

    @override
    def get_data_type(self) -> DataType:
        # All parameters are strings.
        return StringType()

    @override
    async def evaluate(
        self,
        context: ExecutionContext,
    ) -> Value:
        value: Final = context.parameters.get(self.parameter_name)
        if value is None:
            msg = f"Parameter '{self.parameter_name}' not defined."
            raise ExecutionError(msg)
        if value.get_data_type() != StringType():
            msg = (
                f"Type mismatch when accessing parameter '{self.parameter_name}': "
                + f"expected {StringType()}, got {value.get_data_type()}"
            )
            raise ExecutionError(msg)
        return value


@final
class VariableIdentifierExpression(BaseExpression):
    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.VARIABLE_IDENTIFIER] = ExpressionType.VARIABLE_IDENTIFIER
    variable_name: str
    data_type: DataType

    @override
    def get_data_type(self) -> DataType:
        return self.data_type

    @override
    async def evaluate(
        self,
        context: ExecutionContext,
    ) -> Value:
        value: Final = context.variables.get(self.variable_name)
        if value is None:
            msg = f"Variable '{self.variable_name}' not defined."
            raise ExecutionError(msg)
        if value.get_data_type() != self.data_type:
            msg = (
                f"Type mismatch when accessing variable '{self.variable_name}': "
                + f"expected {self.data_type}, got {value.get_data_type()}"
            )
            raise ExecutionError(msg)
        return value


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
            case (UnaryOperator.TO_STRING, _):
                # Every type has a text (#332): lists, records and maps as `PRINT` shows them.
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

    @override
    async def evaluate(
        self,
        context: ExecutionContext,
    ) -> Value:
        from chatbot2k.scripting_engine.lexer import Lexer
        from chatbot2k.scripting_engine.parser import Parser

        operand_value: Final = await self.operand.evaluate(context)
        match self.operator, operand_value:
            case UnaryOperator.PLUS | UnaryOperator.TO_NUMBER, NumberValue(value=v):
                return NumberValue(value=v)
            case UnaryOperator.NEGATE, NumberValue(value=v):
                return NumberValue(value=-v)
            case UnaryOperator.NOT, BoolValue(value=v):
                return BoolValue(value=not v)
            case UnaryOperator.TO_NUMBER, BoolValue(value=value):
                return NumberValue(value=1 if value else 0)
            case UnaryOperator.TO_NUMBER, StringValue(value=value):
                try:
                    lexer = Lexer(value)
                    tokens: Final = lexer.tokenize()
                except LexerError as e:
                    msg = f"Failed to lex string '{value}' for number conversion: {str(e)}"
                    raise ExecutionError(msg) from e
                msg = f"String '{value}' does not represent a valid number"
                if len(tokens) < 2:
                    raise ExecutionError(msg)
                match tokens[0].type, tokens[1].type:
                    case TokenType.NUMBER_LITERAL, TokenType.END_OF_INPUT:
                        return NumberValue(value=float(tokens[0].source_location.lexeme))
                    case TokenType.PLUS, TokenType.NUMBER_LITERAL:
                        return NumberValue(value=float(tokens[1].source_location.lexeme))
                    case TokenType.MINUS, TokenType.NUMBER_LITERAL:
                        return NumberValue(value=-float(tokens[1].source_location.lexeme))
                    case _:
                        raise ExecutionError(msg)
            case UnaryOperator.EVALUATE, StringValue(value=source_code):
                try:
                    lexer = Lexer(source_code)
                    parser: Final = Parser("", lexer.tokenize())
                    script: Final = parser.parse()
                except Exception as e:
                    msg = f"Failed to parse code for evaluation: {str(e)}"
                    raise ExecutionError(msg) from e
                if script.stores:
                    raise ExecutionError("Stores inside evaluated code are not supported")
                if script.parameters:
                    raise ExecutionError("Parameters inside evaluated code are not supported")
                # Evaluated code is treated like a called script: it can't decide about a redemption.
                script_output: Final = await script.execute(
                    [],
                    environment=replace(
                        context.environment.for_nested_script(),
                        persistent_store=AlwaysEmptyPersistentStore(),
                    ),
                    call_script=context.call_script,
                    app_state=context.app_state,
                )
                if script_output is None:
                    raise ExecutionError("Evaluated script did not produce any output")
                return StringValue(value=script_output)
            case (UnaryOperator.TO_STRING, BoolValue(value=v)):
                return StringValue(value="true" if v else "false")
            case (UnaryOperator.TO_STRING, NumberValue(value=v)):
                return StringValue(value=str(int(v)) if v.is_integer() else str(v))
            case (UnaryOperator.TO_STRING, StringValue(value=v)):
                return StringValue(value=v)
            case (UnaryOperator.TO_STRING, ListValue() | RecordValue() | MapValue()):
                return StringValue(value=operand_value.to_string())
            case (UnaryOperator.TO_BOOL, BoolValue(value=v)):
                return BoolValue(value=v)
            case (UnaryOperator.TO_BOOL, NumberValue(value=v)):
                return BoolValue(value=v != 0.0)
            case (UnaryOperator.TO_BOOL, StringValue(value=v)):
                match v:
                    case "true":
                        return BoolValue(value=True)
                    case "false":
                        return BoolValue(value=False)
                    case _:
                        msg = f"String '{v}' cannot be converted to boolean"
                        raise ExecutionError(msg)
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
                msg = f"Unary operator {self.operator} is not supported for {operand_value.get_data_type()} operands"
                raise ExecutionError(msg)


async def _range_list(numbers: range, context: ExecutionContext) -> ListValue:
    """The list of a range operator. Each element counts as a step, so that a huge range ends with an error (step
    budget) before it is created, and creating a large one doesn't block the bot."""
    budget: Final = context.environment.budget
    if budget.steps + len(numbers) > budget.max_steps:
        await budget.step(len(numbers))  # Raises.
    elements: Final[list[Value]] = []
    chunk_size: Final = budget.yield_interval
    for chunk_start in range(0, len(numbers), chunk_size):
        chunk = numbers[chunk_start : chunk_start + chunk_size]
        await budget.step(len(chunk))
        elements.extend(NumberValue(value=float(i)) for i in chunk)
    return ListValue(elements=elements, element_type=NumberType())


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
            case (left_type, BinaryOperator.EQUALS | BinaryOperator.NOT_EQUALS, right_type) if left_type == right_type:
                # Lists, records and maps compare deeply (#332).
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

    @override
    async def evaluate(
        self,
        context: ExecutionContext,
    ) -> Value:
        left_value: Final = await self.left.evaluate(context)
        # Special cases for short-circuiting logical operators.
        match left_value, self.operator:
            case BoolValue(value=l), BinaryOperator.AND:
                if not l:
                    return BoolValue(value=False)
                right_value = await self.right.evaluate(context)
                if not isinstance(right_value, BoolValue):
                    msg = f"Operator {self.operator} requires boolean operands, got '{right_value.get_data_type()}'"
                    raise ExecutionError(msg)
                return BoolValue(value=right_value.value)
            case BoolValue(value=l), BinaryOperator.OR:
                if l:
                    return BoolValue(value=True)
                right_value = await self.right.evaluate(context)
                if not isinstance(right_value, BoolValue):
                    msg = f"Operator {self.operator} requires boolean operands, got '{right_value.get_data_type()}'"
                    raise ExecutionError(msg)
                return BoolValue(value=right_value.value)
            case _:
                # Other cases are handled below.
                pass

        right_value = await self.right.evaluate(context)
        match left_value, self.operator, right_value:
            case (
                (BoolValue(value=l), BinaryOperator.EQUALS, BoolValue(value=r))
                | (NumberValue(value=l), BinaryOperator.EQUALS, NumberValue(value=r))
                | (StringValue(value=l), BinaryOperator.EQUALS, StringValue(value=r))
            ):
                return BoolValue(value=l == r)
            case (ListValue() | RecordValue() | MapValue(), BinaryOperator.EQUALS | BinaryOperator.NOT_EQUALS, _):
                equal = left_value.get_data_type() == right_value.get_data_type() and values_equal(
                    left_value, right_value
                )
                return BoolValue(value=equal if self.operator == BinaryOperator.EQUALS else not equal)
            case (
                (BoolValue(value=l), BinaryOperator.NOT_EQUALS, BoolValue(value=r))
                | (NumberValue(value=l), BinaryOperator.NOT_EQUALS, NumberValue(value=r))
                | (StringValue(value=l), BinaryOperator.NOT_EQUALS, StringValue(value=r))
            ):
                return BoolValue(value=l != r)
            case NumberValue(value=l), BinaryOperator.LESS_THAN, NumberValue(value=r):
                return BoolValue(value=l < r)
            case NumberValue(value=l), BinaryOperator.LESS_THAN_OR_EQUAL, NumberValue(value=r):
                return BoolValue(value=l <= r)
            case NumberValue(value=l), BinaryOperator.GREATER_THAN, NumberValue(value=r):
                return BoolValue(value=l > r)
            case NumberValue(value=l), BinaryOperator.GREATER_THAN_OR_EQUAL, NumberValue(value=r):
                return BoolValue(value=l >= r)
            case StringValue(value=l), BinaryOperator.LESS_THAN, StringValue(value=r):
                return BoolValue(value=l < r)
            case StringValue(value=l), BinaryOperator.LESS_THAN_OR_EQUAL, StringValue(value=r):
                return BoolValue(value=l <= r)
            case StringValue(value=l), BinaryOperator.GREATER_THAN, StringValue(value=r):
                return BoolValue(value=l > r)
            case StringValue(value=l), BinaryOperator.GREATER_THAN_OR_EQUAL, StringValue(value=r):
                return BoolValue(value=l >= r)
            case BoolValue(), BinaryOperator.AND, BoolValue():
                raise AssertionError("Logical AND operator should have been short-circuited")
            case BoolValue(), BinaryOperator.OR, BoolValue():
                raise AssertionError("Logical OR operator should have been short-circuited")
            case NumberValue(value=l), BinaryOperator.ADD, NumberValue(value=r):
                return NumberValue(value=l + r)
            case NumberValue(value=l), BinaryOperator.SUBTRACT, NumberValue(value=r):
                return NumberValue(value=l - r)
            case NumberValue(value=l), BinaryOperator.MULTIPLY, NumberValue(value=r):
                return NumberValue(value=l * r)
            case NumberValue(value=l), BinaryOperator.DIVIDE, NumberValue(value=r):
                if r == 0:
                    msg = "Division by zero"
                    raise ExecutionError(msg)
                return NumberValue(value=l / r)
            case NumberValue(value=l), BinaryOperator.MODULO, NumberValue(value=r):
                if r == 0:
                    msg = "Modulo by zero"
                    raise ExecutionError(msg)
                return NumberValue(value=l % r)
            case StringValue(value=l), BinaryOperator.ADD, StringValue(value=r):
                return StringValue(value=l + r)
            case NumberValue(value=l), BinaryOperator.RANGE_INCLUSIVE, NumberValue(value=r):
                if not l.is_integer():
                    msg = f"Range operator ..= requires integer operands, got non-integer start value {l}"
                    raise ExecutionError(msg)
                if not r.is_integer():
                    msg = f"Range operator ..= requires integer operands, got non-integer end value {r}"
                    raise ExecutionError(msg)

                start_int = int(l)
                end_int = int(r)

                if start_int <= end_int:
                    numbers = range(start_int, end_int + 1)
                else:
                    numbers = range(start_int, end_int - 1, -1)
                return await _range_list(numbers, context)
            case NumberValue(value=l), BinaryOperator.RANGE_EXCLUSIVE, NumberValue(value=r):
                if not l.is_integer():
                    msg = f"Range operator ..< requires integer operands, got non-integer start value {l}"
                    raise ExecutionError(msg)
                if not r.is_integer():
                    msg = f"Range operator ..< requires integer operands, got non-integer end value {r}"
                    raise ExecutionError(msg)

                start_int = int(l)
                end_int = int(r)

                if start_int <= end_int:
                    numbers = range(start_int, end_int)
                else:
                    numbers = range(start_int, end_int, -1)
                return await _range_list(numbers, context)
            case (
                ListValue(elements=l, element_type=l_type),
                BinaryOperator.ADD,
                ListValue(elements=r, element_type=r_type),
            ):
                if l_type != r_type:
                    msg = "Cannot concatenate lists of different element types: " + f"'{l_type}' and '{r_type}'"
                    raise ExecutionError(msg)
                await context.environment.budget.step(len(l) + len(r))
                return ListValue(elements=l + r, element_type=l_type)
            case _:
                msg = (
                    f"Operator {self.operator} is not supported for the given operand types "
                    + f"'{left_value.get_data_type()}' and '{right_value.get_data_type()}'"
                )
                raise ExecutionError(msg)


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

    @override
    async def evaluate(
        self,
        context: ExecutionContext,
    ) -> Value:
        predicate: Final = await self.condition.evaluate(context)
        if predicate.get_data_type() != BoolType():
            msg = f"Ternary condition must be a boolean, got {predicate.get_data_type()}"
            raise ExecutionError(msg)
        if not isinstance(predicate, BoolValue):
            raise AssertionError
        if predicate.value:
            return await self.true_expression.evaluate(context)
        return await self.false_expression.evaluate(context)


@final
class CallOperationExpression(BaseExpression):
    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.CALL_OPERATION] = ExpressionType.CALL_OPERATION
    callee: "Expression"
    arguments: "list[Expression]"

    @override
    def get_data_type(self) -> DataType:
        return StringType()

    @override
    async def evaluate(
        self,
        context: ExecutionContext,
    ) -> Value:
        callee_name: Final = await self.callee.evaluate(context)
        if not isinstance(callee_name, StringValue):
            msg = f"Callee must be a string, got {callee_name.get_data_type()}."
            raise ExecutionError(msg)

        builtin_function: Final = BUILTIN_FUNCTIONS.get(callee_name.value)
        if builtin_function is not None:
            if builtin_function.must_be_called_by_name and not isinstance(self.callee, StringLiteralExpression):
                msg = f"'{builtin_function.name}' must be called by its name, e.g. '{builtin_function.name}'(...)."
                raise ExecutionError(msg)
            return StringValue(value=await builtin_function(*self.arguments, context=context))

        context.call_stack.append(callee_name.value)
        evaluated_arguments: Final = [await argument.evaluate(context) for argument in self.arguments]
        return_value: Final = await context.call_script(
            callee_name.value,
            *(argument.to_string() for argument in evaluated_arguments),
            environment=context.environment.for_nested_script(),
        )
        context.call_stack.pop()
        return StringValue(value=return_value)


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

    @override
    async def evaluate(
        self,
        context: ExecutionContext,
    ) -> Value:
        typed_builtin: Final = TYPED_BUILTINS.get(self.function_name)
        if typed_builtin is not None:
            return await typed_builtin(list(self.arguments), context)
        builtin_function: Final = BUILTIN_FUNCTIONS.get(self.function_name)
        if builtin_function is None:
            msg: Final = f"Unknown built-in function '{self.written_name}'."
            raise ExecutionError(msg)
        # The function returns its result as text, as the quoted form does.
        result: Final = await builtin_function(*self.arguments, context=context)
        match self.result_type:
            case None | StringType():
                return StringValue(value=result)
            case NumberType():
                return NumberValue(value=float(result))
            case BoolType():
                return BoolValue(value=result == "true")
            case ListType() | RecordType() | MapType():
                raise AssertionError("Only typed built-in functions return lists, records or maps.")


@final
class FunctionCallExpression(BaseExpression):
    """A call of a function defined with `FUNCTION` (#331): of the script itself (`greet('Bob')`) or of an imported
    library (`alerts.show_card(text)`). The parser checked the arguments against the parameters."""

    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.FUNCTION_CALL] = ExpressionType.FUNCTION_CALL
    function_name: str
    # The name of the library script (not the alias it is imported as); `None` for a function of the script itself.
    library: Optional[str] = None
    # The name as written, for messages, e.g. "a.show_card".
    written_name: str
    arguments: "list[Expression]"
    # `None`: the function returns nothing.
    result_type: Optional[DataType] = None

    @property
    def returns_nothing(self) -> bool:
        return self.result_type is None

    @override
    def get_data_type(self) -> DataType:
        if self.result_type is None:
            msg: Final = f"'{self.written_name}' doesn't return a value, so it can only be called as a statement."
            raise TypeError(msg)
        return self.result_type

    @override
    async def evaluate(
        self,
        context: ExecutionContext,
    ) -> Value:
        from chatbot2k.scripting_engine.libraries import load_library
        from chatbot2k.scripting_engine.types.statements import call_function

        module: Final = context.module if self.library is None else await load_library(self.library, context)
        function: Final = None if module is None else module.functions.get(self.function_name)
        if module is None or function is None:
            raise ExecutionError(f"Unknown function '{self.written_name}'.")
        if len(function.parameters) != len(self.arguments):
            raise ExecutionError(
                f"'{self.written_name}' takes {len(function.parameters)} arguments now, but got {len(self.arguments)}."
            )
        arguments: Final = [await argument.evaluate(context) for argument in self.arguments]
        result: Final = await call_function(function, arguments, module, context)
        if result is None:
            if self.result_type is not None:
                raise ExecutionError(f"'{self.written_name}' ended without returning a value.")
            return StringValue(value="")
        return result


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
    # Empty if this is an empty list literal by itself. May hold empty maps (`[[:]]`), which also need a type.
    nested_empty_lists: list["ListOfEmptyListsLiteralExpression | EmptyMapLiteralExpression"]

    @override
    def get_data_type(self) -> DataType:
        raise ExecutionError("Unable to deduce type of empty list literal.")

    @override
    async def evaluate(
        self,
        context: ExecutionContext,
    ) -> Value:
        raise AssertionError("List of empty lists literal must not be used directly without specifying element type.")


@final
class ListLiteralExpression(BaseExpression):
    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.LIST_LITERAL] = ExpressionType.LIST_LITERAL
    elements: "list[Expression]"
    element_type: DataType

    @override
    def get_data_type(self) -> DataType:
        return ListType(of_type=self.element_type)

    @override
    async def evaluate(
        self,
        context: ExecutionContext,
    ) -> Value:
        return ListValue(
            element_type=self.element_type,
            elements=[await element.evaluate(context) for element in self.elements],
        )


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

    @override
    async def evaluate(
        self,
        context: ExecutionContext,
    ) -> Value:
        operand_value: Final = await self.operand.evaluate(context)
        index_value: Final = await self.index.evaluate(context)
        match operand_value, index_value:
            case (StringValue(value=s), NumberValue(value=i)):
                if not i.is_integer():
                    msg = f"String index must be an integer, got non-integer {i}"
                    raise ExecutionError(msg)
                int_index = int(i)
                if int_index not in range(len(s)):
                    msg = f"String index {int_index} out of range for string of length {len(s)}"
                    raise ExecutionError(msg)
                return StringValue(value=s[int_index])
            case (ListValue(elements=elements), NumberValue(value=i)):
                if not i.is_integer():
                    msg = f"List index must be an integer, got non-integer {i}"
                    raise ExecutionError(msg)
                int_index = int(i)
                if int_index not in range(len(elements)):
                    msg = f"List index {int_index} out of range for list of length {len(elements)}"
                    raise ExecutionError(msg)
                return elements[int_index]
            case (MapValue(), _):
                value = operand_value.get(index_value)
                if value is None:
                    msg = (
                        f"The map has no key {_key_text(index_value)}. Use has() or get() for keys that may be missing."
                    )
                    raise ExecutionError(msg)
                return value
            case _, _:
                msg = (
                    f"Subscript operation not supported for operand type '{operand_value.get_data_type()}' "
                    + f"and index type '{index_value.get_data_type()}'"
                )
                raise ExecutionError(msg)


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

    @override
    async def evaluate(
        self,
        context: ExecutionContext,
    ) -> Value:
        iterable_value: Final = await self.iterable.evaluate(context)
        elements: Final[list[Value]] = []
        match iterable_value:
            case StringValue(value=s):
                for char in s:
                    await context.environment.budget.step()
                    context.variables[self.element_variable_name] = StringValue(value=char)
                    if self.condition is None or await self.condition.evaluate(context) == BoolValue(value=True):
                        element_value = await self.expression.evaluate(context)
                        elements.append(element_value)
            case ListValue(elements=iterable_elements):
                for item in iterable_elements:
                    await context.environment.budget.step()
                    context.variables[self.element_variable_name] = item
                    if self.condition is None or await self.condition.evaluate(context) == BoolValue(value=True):
                        element_value = await self.expression.evaluate(context)
                        elements.append(element_value)
            case _:
                msg = f"List comprehension iterable must be a string or a list, got {iterable_value.get_data_type()}"
                raise ExecutionError(msg)
        return ListValue(
            element_type=self.expression.get_data_type(),
            elements=elements,
        )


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

    @override
    async def evaluate(
        self,
        context: ExecutionContext,
    ) -> Value:
        iterable_value: Final = await self.iterable.evaluate(context)
        match iterable_value:
            case StringValue(value=s):
                return await self._evaluate_string(s, context)
            case ListValue(elements=iterable_elements):
                return await self._evaluate_list(iterable_elements, context)
            case _:
                msg = f"Fold expression iterable must be a string or a list, got {iterable_value.get_data_type()}"
                raise ExecutionError(msg)

    async def _evaluate_string(
        self,
        string: str,
        context: ExecutionContext,
    ) -> Value:
        start_value: Final = await self.start.evaluate(context)
        if start_value.get_data_type() != self.expression.get_data_type():
            msg = (
                "Fold expression start value type must match expression type: "
                + f"got start type '{start_value.get_data_type()}' and expression "
                + f"type '{self.expression.get_data_type()}'"
            )
            raise ExecutionError(msg)
        accumulator = start_value
        for char in string:
            await context.environment.budget.step()
            context.variables[self.accumulator_variable_name] = accumulator
            context.variables[self.element_variable_name] = StringValue(value=char)
            accumulator = await self.expression.evaluate(context)
            if accumulator.get_data_type() != self.expression.get_data_type():
                msg = (
                    "Fold expression accumulator type must match expression type: "
                    + f"got accumulator type '{accumulator.get_data_type()}' and expression "
                    + f"type '{self.expression.get_data_type()}'"
                )
                raise ExecutionError(msg)
        return accumulator

    async def _evaluate_list(
        self,
        elements: list[Value],
        context: ExecutionContext,
    ) -> Value:
        start_value: Final = await self.start.evaluate(context)
        if start_value.get_data_type() != self.expression.get_data_type():
            msg = (
                "Fold expression start value type must match expression type: "
                + f"got start type '{start_value.get_data_type()}' and expression "
                + f"type '{self.expression.get_data_type()}'"
            )
            raise ExecutionError(msg)
        accumulator = start_value
        for item in elements:
            await context.environment.budget.step()
            context.variables[self.accumulator_variable_name] = accumulator
            context.variables[self.element_variable_name] = item
            accumulator = await self.expression.evaluate(context)
            if accumulator.get_data_type() != self.expression.get_data_type():
                msg = (
                    "Fold expression accumulator type must match expression type: "
                    + f"got accumulator type '{accumulator.get_data_type()}' and expression "
                    + f"type '{self.expression.get_data_type()}'"
                )
                raise ExecutionError(msg)
        return accumulator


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

    @override
    async def evaluate(
        self,
        context: ExecutionContext,
    ) -> Value:
        string_value: Final = await self.string_expression.evaluate(context)
        if not isinstance(string_value, StringValue):
            msg = f"split() requires a string as first argument, got '{string_value.get_data_type()}'"
            raise ExecutionError(msg)

        delimiter = " "
        if self.delimiter_expression is not None:
            delimiter_value: Final = await self.delimiter_expression.evaluate(context)
            if not isinstance(delimiter_value, StringValue):
                msg = f"split() requires a string as delimiter argument, got '{delimiter_value.get_data_type()}'"
                raise ExecutionError(msg)
            delimiter = delimiter_value.value

        parts = string_value.value.split(delimiter)
        return ListValue(
            elements=[StringValue(value=part) for part in parts],
            element_type=StringType(),
        )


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

    @override
    async def evaluate(
        self,
        context: ExecutionContext,
    ) -> Value:
        list_value: Final = await self.list_expression.evaluate(context)
        if not isinstance(list_value, ListValue):
            msg = f"join() requires a list as first argument, got '{list_value.get_data_type()}'"
            raise ExecutionError(msg)

        # Verify all elements are strings
        string_elements: list[StringValue] = []
        for element in list_value.elements:
            if not isinstance(element, StringValue):
                msg = f"join() requires a list of strings, got list containing '{element.get_data_type()}'"
                raise ExecutionError(msg)
            string_elements.append(element)

        delimiter = ""
        if self.delimiter_expression is not None:
            delimiter_value: Final = await self.delimiter_expression.evaluate(context)
            if not isinstance(delimiter_value, StringValue):
                msg = f"join() requires a string as delimiter argument, got '{delimiter_value.get_data_type()}'"
                raise ExecutionError(msg)
            delimiter = delimiter_value.value

        string_parts = [element.value for element in string_elements]
        return StringValue(value=delimiter.join(string_parts))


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

    @override
    async def evaluate(
        self,
        context: ExecutionContext,
    ) -> Value:
        list_value: Final = await self.list_expression.evaluate(context)
        if not isinstance(list_value, ListValue):
            msg = f"sort() requires a list, got '{list_value.get_data_type()}'"
            raise ExecutionError(msg)

        if len(list_value.elements) <= 1:
            # Already sorted
            return list_value

        # If no comparison expression, use default numeric comparison for list<number>
        if self.comparison_expression is None:
            # Default sort for numbers (ascending). Python's sort is stable, like the merge sort below.
            numbers: Final[list[NumberValue]] = []
            for element in list_value.elements:
                if not isinstance(element, NumberValue):
                    msg = "Default sort requires numeric values"
                    raise ExecutionError(msg)
                numbers.append(element)
            await context.environment.budget.step(len(numbers))
            return ListValue(
                elements=cast(list[Value], sorted(numbers, key=lambda number: number.value)),
                element_type=list_value.element_type,
            )

        # Custom comparison expression provided
        async def compare(lhs: Value, rhs: Value) -> int:
            if self.lhs_variable_name is None or self.rhs_variable_name is None or self.comparison_expression is None:
                msg = "Variable names and comparison expression required for custom comparison"
                raise ExecutionError(msg)
            await context.environment.budget.step()
            context.variables[self.lhs_variable_name] = lhs
            context.variables[self.rhs_variable_name] = rhs
            result: Final = await self.comparison_expression.evaluate(context)
            if not isinstance(result, BoolValue):
                msg = f"sort() comparison expression must return a bool, got '{result.get_data_type()}'"
                raise ExecutionError(msg)

            # If lhs < rhs returns True, then lhs should come before rhs
            if result.value:
                return -1

            # Check if rhs < lhs (to determine if they're equal or rhs comes first)
            context.variables[self.lhs_variable_name] = rhs
            context.variables[self.rhs_variable_name] = lhs
            reverse_result: Final = await self.comparison_expression.evaluate(context)
            if not isinstance(reverse_result, BoolValue):
                msg = f"sort() comparison expression must return a bool, got '{reverse_result.get_data_type()}'"
                raise ExecutionError(msg)

            if reverse_result.value:
                return 1
            return 0

        # Use merge sort for O(n log n) performance with async comparison
        async def async_merge_sort(elements: list[Value]) -> list[Value]:
            if len(elements) <= 1:
                return elements

            # Divide
            mid = len(elements) // 2
            left = await async_merge_sort(elements[:mid])
            right = await async_merge_sort(elements[mid:])

            # Conquer (merge)  # noqa: ERA001 (false positive)
            result: list[Value] = []
            i = 0
            j = 0

            while i < len(left) and j < len(right):
                cmp_result = await compare(left[i], right[j])
                if cmp_result <= 0:
                    result.append(left[i])
                    i += 1
                else:
                    result.append(right[j])
                    j += 1

            # Append remaining elements
            result.extend(left[i:])
            result.extend(right[j:])
            return result

        sorted_elements = await async_merge_sort(list_value.elements)
        return ListValue(elements=sorted_elements, element_type=list_value.element_type)


def _key_text(key: Value) -> str:
    return f"'{key.to_string()}'" if isinstance(key, StringValue) else key.to_string()


@final
class RecordLiteralExpression(BaseExpression):
    """`Entry {user: 'x', amount: 1}` (#332): a value for every field of the type, in the order of the type's fields."""

    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.RECORD_LITERAL] = ExpressionType.RECORD_LITERAL
    record_type: RecordType
    fields: "dict[str, Expression]"

    @override
    def get_data_type(self) -> DataType:
        return self.record_type

    @override
    async def evaluate(self, context: ExecutionContext) -> Value:
        return RecordValue(
            record_type=self.record_type,
            fields={name: await value.evaluate(context) for name, value in self.fields.items()},
        )


@final
class FieldAccessExpression(BaseExpression):
    """`e.user` (#332): a field of a record."""

    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.FIELD_ACCESS] = ExpressionType.FIELD_ACCESS
    operand: "Expression"
    field_name: str
    data_type: DataType

    @override
    def get_data_type(self) -> DataType:
        return self.data_type

    @override
    async def evaluate(self, context: ExecutionContext) -> Value:
        record: Final = await self.operand.evaluate(context)
        if not isinstance(record, RecordValue) or self.field_name not in record.fields:
            msg: Final = f"A {record.get_data_type()} has no field '{self.field_name}'."
            raise ExecutionError(msg)
        return record.fields[self.field_name]


@final
class MapLiteralEntry(BaseModel):
    model_config = ConfigDict(frozen=True)

    key: "Expression"
    value: "Expression"


@final
class MapLiteralExpression(BaseExpression):
    """`['a': 1, 'b': 2]` (#332). A key that comes again replaces the earlier value (at its place)."""

    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.MAP_LITERAL] = ExpressionType.MAP_LITERAL
    key_type: DataType
    value_type: DataType
    entries: list[MapLiteralEntry]

    @override
    def get_data_type(self) -> DataType:
        return MapType(key_type=self.key_type, value_type=self.value_type)

    @override
    async def evaluate(self, context: ExecutionContext) -> Value:
        result = MapValue(key_type=self.key_type, value_type=self.value_type, entries=[])
        for entry in self.entries:
            key = await entry.key.evaluate(context)
            result = result.with_entry(key, await entry.value.evaluate(context))
        return result


@final
class EmptyMapLiteralExpression(BaseExpression):
    """`[:]` (#332) while parsing: like an empty list, it gets its type from where it is used (an annotation, the target
    of an assignment, ...). It is replaced by a `MapLiteralExpression` with that type and never evaluated."""

    model_config = ConfigDict(frozen=True)

    expression_type: Literal[ExpressionType.EMPTY_MAP_LITERAL] = ExpressionType.EMPTY_MAP_LITERAL

    @override
    def get_data_type(self) -> DataType:
        raise ExecutionError("Unable to deduce the type of the empty map literal.")

    @override
    async def evaluate(self, context: ExecutionContext) -> Value:
        raise AssertionError("The empty map literal must not be used without a type.")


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
    | SortExpression
    | RecordLiteralExpression
    | FieldAccessExpression
    | MapLiteralExpression
    | EmptyMapLiteralExpression
    | FunctionCallExpression,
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
FunctionCallExpression.model_rebuild()
SubscriptOperationExpression.model_rebuild()
ListOfEmptyListsLiteralExpression.model_rebuild()
ListComprehensionExpression.model_rebuild()
FoldExpression.model_rebuild()
SplitExpression.model_rebuild()
JoinExpression.model_rebuild()
SortExpression.model_rebuild()
RecordLiteralExpression.model_rebuild()
FieldAccessExpression.model_rebuild()
MapLiteralEntry.model_rebuild()
MapLiteralExpression.model_rebuild()
