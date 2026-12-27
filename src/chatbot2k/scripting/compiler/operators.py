"""Operators (spec §4.8) and `as<T>` casts (§4.13) as plain functions of their operand values.

Every operator is picked once per expression from the operand types the checker found, so the compiled code does no
type dispatch. The checks of §4.2 and §7.5 happen here: `Int` results beyond 2^4096 in magnitude, NaN or infinite
`Float`s and division by zero fail the run. `Int` division and remainder round down (Python's `//` and `%`).
"""

import math
import operator
from collections.abc import Callable
from typing import Any
from typing import Final
from typing import Optional

from chatbot2k.scripting import ast
from chatbot2k.scripting.checker.types import BOOL
from chatbot2k.scripting.checker.types import DURATION
from chatbot2k.scripting.checker.types import FLOAT
from chatbot2k.scripting.checker.types import INT
from chatbot2k.scripting.checker.types import STRING
from chatbot2k.scripting.checker.types import TIMESTAMP
from chatbot2k.scripting.checker.types import ListType
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.checker.types import describe
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.runtime.text import formatter
from chatbot2k.scripting.runtime.values import INT_LIMIT
from chatbot2k.scripting.runtime.values import Duration
from chatbot2k.scripting.runtime.values import RangeValue
from chatbot2k.scripting.runtime.values import Timestamp
from chatbot2k.scripting.source import Span

Op = ast.BinaryOperator
type Binary = Callable[[Any, Any], Any]

_COMPARISONS: Final[dict[Op, Binary]] = {
    Op.EQUAL: operator.eq,
    Op.NOT_EQUAL: operator.ne,
    Op.LESS: operator.lt,
    Op.LESS_EQUAL: operator.le,
    Op.GREATER: operator.gt,
    Op.GREATER_EQUAL: operator.ge,
}

_ARITHMETIC: Final[dict[Op, Binary]] = {
    Op.ADD: operator.add,
    Op.SUBTRACT: operator.sub,
    Op.MULTIPLY: operator.mul,
    Op.DIVIDE: lambda a, b: a // b,
    Op.REMAINDER: operator.mod,
}

_FLOAT_ARITHMETIC: Final[dict[Op, Binary]] = {
    Op.ADD: operator.add,
    Op.SUBTRACT: operator.sub,
    Op.MULTIPLY: operator.mul,
    Op.DIVIDE: lambda a, b: a / b,
    Op.REMAINDER: operator.mod,
}


def int_too_large(span: Optional[Span]) -> ScriptFailure:
    return ScriptFailure("the result is too large: whole numbers can have at most 2^4096 in magnitude", span)


def not_finite(span: Optional[Span]) -> ScriptFailure:
    return ScriptFailure("the result isn't a finite number (it's NaN or infinite)", span)


def division_by_zero(span: Optional[Span]) -> ScriptFailure:
    return ScriptFailure("division by zero", span)


def checked_int(value: int, span: Optional[Span]) -> int:
    if -INT_LIMIT <= value <= INT_LIMIT:
        return value
    raise int_too_large(span)


def binary(operator_: Op, left: Type, right: Type, span: Span) -> Binary:  # noqa: PLR0911
    """The function for `left operator right` with these operand types (as the checker accepted them)."""
    if operator_ in _COMPARISONS:
        return _COMPARISONS[operator_]
    if operator_ in (Op.RANGE_EXCLUSIVE, Op.RANGE_INCLUSIVE):
        inclusive = operator_ is Op.RANGE_INCLUSIVE
        return lambda low, high: RangeValue(low, high, inclusive=inclusive)
    if left == INT and right == INT:
        return _int_operator(operator_, span)
    if left == FLOAT and right == FLOAT:
        return _float_operator(operator_, span)
    if left == STRING:
        return operator.add
    if isinstance(left, ListType):
        return operator.add  # The compiled code counts the elements (as steps).
    return _time_operator(operator_, left, right, span)


def _int_operator(operator_: Op, span: Span) -> Binary:
    function: Final = _ARITHMETIC[operator_]
    if operator_ in (Op.DIVIDE, Op.REMAINDER):

        def divide(a: int, b: int) -> int:
            if b == 0:
                raise division_by_zero(span)
            return function(a, b)

        return divide

    def arithmetic(a: int, b: int) -> int:
        result: int = function(a, b)
        if -INT_LIMIT <= result <= INT_LIMIT:
            return result
        raise int_too_large(span)

    return arithmetic


def _float_operator(operator_: Op, span: Span) -> Binary:
    function: Final = _FLOAT_ARITHMETIC[operator_]
    isfinite: Final = math.isfinite
    divides: Final = operator_ in (Op.DIVIDE, Op.REMAINDER)

    def arithmetic(a: float, b: float) -> float:
        if divides and b == 0.0:
            raise division_by_zero(span)
        result: float = function(a, b)
        if isfinite(result):
            return result
        raise not_finite(span)

    return arithmetic


def _time_operator(operator_: Op, left: Type, right: Type, span: Span) -> Binary:  # noqa: PLR0911
    def duration(ms: int) -> Duration:
        return Duration(checked_int(ms, span))

    match operator_, left, right:
        case Op.ADD, _, _ if left == right == DURATION:
            return lambda a, b: duration(a.ms + b.ms)
        case Op.SUBTRACT, _, _ if left == right == DURATION:
            return lambda a, b: duration(a.ms - b.ms)
        case Op.MULTIPLY, _, _ if left == DURATION:
            return lambda a, b: duration(a.ms * b)
        case Op.MULTIPLY, _, _:
            return lambda a, b: duration(a * b.ms)
        case Op.ADD, _, _:
            return lambda a, b: Timestamp(checked_int(a.ms + b.ms, span))
        case Op.SUBTRACT, _, _ if right == DURATION:
            return lambda a, b: Timestamp(checked_int(a.ms - b.ms, span))
        case Op.SUBTRACT, _, _ if left == TIMESTAMP:
            return lambda a, b: duration(a.ms - b.ms)
        case _:
            raise AssertionError(f"no operator `{operator_}` for `{describe(left)}` and `{describe(right)}`")


def negate(type_: Type) -> Callable[[Any], Any]:
    if type_ == DURATION:
        return lambda value: Duration(-value.ms)
    return operator.neg


def cast(source: Type, target: Type, span: Span) -> Callable[[Any], Any]:
    """`as<target>(x)` with `x: source` (§4.13); the checker refused every other pair."""
    if source == INT and target == FLOAT:

        def to_float(value: int) -> float:
            try:
                return float(value)
            except OverflowError:
                raise not_finite(span) from None

        return to_float
    if source == FLOAT and target == INT:
        return lambda value: int(value)  # Toward zero.
    if source == BOOL and target == INT:
        return lambda value: 1 if value else 0
    return formatter(source, debug=False)  # Text-like types to `String`.
