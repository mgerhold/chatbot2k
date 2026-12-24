from abc import ABC
from abc import abstractmethod
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from math import ceil as math_ceil
from math import floor as math_floor
from math import sqrt as math_sqrt
from random import Random
from typing import TYPE_CHECKING
from typing import Final
from typing import NamedTuple
from typing import Optional
from typing import Self
from typing import cast
from typing import final
from typing import override

from chatbot2k.moderation.checks import CheckResult
from chatbot2k.moderation.checks import Verdict
from chatbot2k.moderation.cleaning import clean_text
from chatbot2k.moderation.reviews import ReviewDecision
from chatbot2k.moderation.text_moderation import check_texts
from chatbot2k.scripting_engine.environment import DiscordMessage
from chatbot2k.scripting_engine.environment import Redemption
from chatbot2k.scripting_engine.environment import RedemptionContext
from chatbot2k.scripting_engine.environment import RedemptionDecision
from chatbot2k.scripting_engine.environment import RedemptionDecisionKind
from chatbot2k.scripting_engine.environment import TtsSayOutcome
from chatbot2k.scripting_engine.event_data import EVENT_FIELDS
from chatbot2k.scripting_engine.event_data import EventContext
from chatbot2k.scripting_engine.event_data import format_field
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.scripting_engine.types.data_types import ListType
from chatbot2k.scripting_engine.types.data_types import NumberType
from chatbot2k.scripting_engine.types.execution_error import ExecutionError
from chatbot2k.scripting_engine.types.value import BoolValue
from chatbot2k.scripting_engine.types.value import ListValue
from chatbot2k.scripting_engine.types.value import NumberValue
from chatbot2k.scripting_engine.types.value import StringValue
from chatbot2k.scripting_engine.types.value import Value
from chatbot2k.stage.animations import Animation
from chatbot2k.stage.animations import AnimationPhase
from chatbot2k.stage.animations import UnknownAnimationError
from chatbot2k.stage.animations import parse_animation
from chatbot2k.stage.assets import AssetKind
from chatbot2k.stage.assets import asset_resolver
from chatbot2k.stage.elements import ElementError
from chatbot2k.stage.elements import resolve_layer
from chatbot2k.stage.script_effects import ElementRequest
from chatbot2k.stage.templates import MAX_DURATION_MS
from chatbot2k.stage.templates import TemplateError
from chatbot2k.stage.templates import fill_template
from chatbot2k.stage.templates import require_template
from chatbot2k.tts.types import TtsLanguage

if TYPE_CHECKING:
    from chatbot2k.scripting_engine.types.execution_context import ExecutionContext
    from chatbot2k.scripting_engine.types.expressions import Expression

_random: Final = Random()  # noqa: S311


def _format_number(value: float) -> str:
    """Format a number as an integer if it's a whole number, otherwise as a float."""
    return str(int(value)) if value.is_integer() else str(value)


@final
class _Variadic(NamedTuple):
    """Object to mark a function as variadic (accepting a varying number of arguments)."""

    min_num_arguments: Optional[int]
    max_num_arguments: Optional[int] = None

    @classmethod
    def with_min_num_arguments(cls, min_num_arguments: int) -> Self:
        """Create a Variadic instance with a minimum number of arguments."""
        return cls(min_num_arguments=min_num_arguments)

    @classmethod
    def with_num_arguments_between(cls, min_num_arguments: int, max_num_arguments: int) -> Self:
        """Create a Variadic instance with a minimum and a maximum number of arguments (both inclusive)."""
        return cls(min_num_arguments=min_num_arguments, max_num_arguments=max_num_arguments)


class BuiltinFunction(ABC):
    @property
    @abstractmethod
    def name(self) -> str:
        """Return the name of this builtin function."""

    @property
    @abstractmethod
    def arity(self) -> int | _Variadic:
        """Return the number of arguments this builtin function expects, or Variadic for variadic functions."""

    @abstractmethod
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        """Execute the builtin function with the given arguments."""

    @property
    def must_be_called_by_name(self) -> bool:
        """
        Whether calls must name this function with a string literal, e.g. `'redeem_fulfill'()`.
        A computed name (e.g. `('redeem_' + x)()`) would escape the static checks of reward scripts.
        """
        return False

    @final
    async def __call__(self, *args: "Expression", context: "ExecutionContext") -> str:
        match self.arity:
            case int() as arity:
                if len(args) != arity:
                    msg = (
                        f"Expected {arity} argument(s), got {len(args)} argument(s) for built-in function {self.name}."
                    )
                    raise ExecutionError(msg)
            case _Variadic() as variadic:
                if variadic.min_num_arguments is not None and len(args) < variadic.min_num_arguments:
                    msg = (
                        f"Expected at least {variadic.min_num_arguments} argument(s), "
                        + f"got {len(args)} for built-in function {self.name}."
                    )
                    raise ExecutionError(msg)
                if variadic.max_num_arguments is not None and len(args) > variadic.max_num_arguments:
                    msg = (
                        f"Expected at most {variadic.max_num_arguments} argument(s), "
                        + f"got {len(args)} for built-in function {self.name}."
                    )
                    raise ExecutionError(msg)
        return await self.execute(*args, context=context)


@final
class _TypeFunction(BuiltinFunction):
    """Builtin function that returns the data type of its argument as a string."""

    @property
    @override
    def name(self) -> str:
        return "type"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 1

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        if len(args) != 1:
            raise AssertionError
        return str(args[0].get_data_type())


@final
class _LengthFunction(BuiltinFunction):
    """Builtin function that returns the length of a string argument."""

    @property
    @override
    def name(self) -> str:
        return "length"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 1

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        if len(args) != 1:
            raise AssertionError
        value: Final = await args[0].evaluate(context)
        match value:
            case StringValue():
                return str(len(value.value))
            case ListValue():
                return str(len(value.elements))
            case _:
                msg: Final = f"'length' requires a string or list argument, got '{value.get_data_type()}'"
                raise ExecutionError(msg)


@final
class _UpperFunction(BuiltinFunction):
    """Builtin function that converts a string argument to uppercase."""

    @property
    @override
    def name(self) -> str:
        return "upper"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 1

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        if len(args) != 1:
            raise AssertionError
        value: Final = await args[0].evaluate(context)
        if not isinstance(value, StringValue):
            msg: Final = f"'upper' requires a string argument, got '{value.get_data_type()}'"
            raise ExecutionError(msg)
        return value.value.upper()


@final
class _LowerFunction(BuiltinFunction):
    """Builtin function that converts a string argument to lowercase."""

    @property
    @override
    def name(self) -> str:
        return "lower"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 1

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        if len(args) != 1:
            raise AssertionError
        value: Final = await args[0].evaluate(context)
        if not isinstance(value, StringValue):
            msg: Final = f"'lower' requires a string argument, got '{value.get_data_type()}'"
            raise ExecutionError(msg)
        return value.value.lower()


@final
class _TrimFunction(BuiltinFunction):
    """Builtin function that trims whitespace from both ends of a string argument."""

    @property
    @override
    def name(self) -> str:
        return "trim"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 1

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        if len(args) != 1:
            raise AssertionError
        value: Final = await args[0].evaluate(context)
        if not isinstance(value, StringValue):
            msg: Final = f"'trim' requires a string argument, got '{value.get_data_type()}'"
            raise ExecutionError(msg)
        return value.value.strip()


@final
class _ReplaceFunction(BuiltinFunction):
    """Builtin function that replaces occurrences of a substring in a string argument."""

    @property
    @override
    def name(self) -> str:
        return "replace"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 3

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        if len(args) != 3:
            raise AssertionError
        text_value: Final = await args[0].evaluate(context)
        if not isinstance(text_value, StringValue):
            msg = (
                "'replace' can only replace substrings in string arguments, "
                + f"got '{text_value.get_data_type()}' instead"
            )
            raise ExecutionError(msg)
        old_value: Final = await args[1].evaluate(context)
        if not isinstance(old_value, StringValue):
            msg = (
                "'replace' requires a string as the second argument for the substring to be replaced, "
                + f"got '{old_value.get_data_type()}' instead"
            )
            raise ExecutionError(msg)
        new_value: Final = await args[2].evaluate(context)
        if not isinstance(new_value, StringValue):
            msg = (
                "'replace' requires a string as the third argument for the replacement substring, "
                + f"got '{new_value.get_data_type()}' instead"
            )
            raise ExecutionError(msg)

        return text_value.value.replace(old_value.value, new_value.value)


@final
class _SubstringFunction(BuiltinFunction):
    """
    Builtin function that returns a part of a string argument: `'substring'(text, start)` or
    `'substring'(text, start, end)`. The indices are 0-based like string subscripts, `start` is inclusive, `end` is
    exclusive (without it, the part goes up to the end of the text). Indices outside of the text are clamped to it
    (there is no negative indexing), and if `end` is before `start`, the result is empty.
    """

    @property
    @override
    def name(self) -> str:
        return "substring"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return _Variadic.with_num_arguments_between(2, 3)

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        if len(args) not in (2, 3):
            raise AssertionError
        text_value: Final = await args[0].evaluate(context)
        if not isinstance(text_value, StringValue):
            msg: Final = f"'substring' requires a string as the first argument, got '{text_value.get_data_type()}'"
            raise ExecutionError(msg)
        text: Final = text_value.value
        start: Final = await self._evaluate_index(args[1], "start", len(text), context)
        end: Final = len(text) if len(args) == 2 else await self._evaluate_index(args[2], "end", len(text), context)
        return text[start:end] if start <= end else ""

    @staticmethod
    async def _evaluate_index(argument: "Expression", what: str, length: int, context: "ExecutionContext") -> int:
        """Evaluate an index argument, check that it is a whole number and clamp it to `0..length`."""
        value: Final = await argument.evaluate(context)
        if not isinstance(value, NumberValue):
            msg = f"'substring' requires a number as the {what} index, got '{value.get_data_type()}'"
            raise ExecutionError(msg)
        if not value.value.is_integer():
            msg = f"'substring' requires a whole number as the {what} index, got {value.value}"
            raise ExecutionError(msg)
        return max(0, min(int(value.value), length))


@final
class _ContainsFunction(BuiltinFunction):
    """Builtin function that checks if a string contains a substring."""

    @property
    @override
    def name(self) -> str:
        return "contains"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 2

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        if len(args) != 2:
            raise AssertionError
        haystack: Final = await args[0].evaluate(context)
        needle: Final = await args[1].evaluate(context)
        match needle, haystack:
            case StringValue(), StringValue():
                return "true" if needle.value in haystack.value else "false"
            case _, ListValue() as list_:
                if needle.get_data_type() != cast(ListType, list_.get_data_type()).of_type:
                    msg = (
                        "'contains' requires the needle to be of the same type as the elements of the haystack list, "
                        + f"got '{needle.get_data_type()}' and '{list_.get_data_type()}'"
                    )
                    raise ExecutionError(msg)
                return (
                    "true" if any(_ContainsFunction.equals(needle, element) for element in list_.elements) else "false"
                )
            case _:
                msg = (
                    "'contains' requires either both arguments to be strings, "
                    + "or the first argument to be a value and the second argument to be a list"
                )
                raise ExecutionError(msg)

    @staticmethod
    def equals(lhs: Value, rhs: Value) -> bool:
        match lhs, rhs:
            case StringValue(), StringValue():
                return lhs.value == rhs.value
            case NumberValue(), NumberValue():
                return lhs.value == rhs.value
            case BoolValue(), BoolValue():
                return lhs.value == rhs.value
            case ListValue(), ListValue():
                if lhs.get_data_type() != rhs.get_data_type():
                    return False
                if len(lhs.elements) != len(rhs.elements):
                    return False
                return all(
                    _ContainsFunction.equals(left, right)
                    for left, right in zip(lhs.elements, rhs.elements, strict=True)
                )
            case _:
                raise AssertionError("Unreachable")


@final
class _StartsWithFunction(BuiltinFunction):
    """Builtin function that checks if a string starts with a given prefix."""

    @property
    @override
    def name(self) -> str:
        return "starts_with"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 2

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        if len(args) != 2:
            raise AssertionError
        text_value: Final = await args[0].evaluate(context)
        prefix_value: Final = await args[1].evaluate(context)
        if not isinstance(text_value, StringValue) or not isinstance(prefix_value, StringValue):
            msg: Final = (
                "'starts_with' requires string arguments, "
                + f"got '{text_value.get_data_type()}' and '{prefix_value.get_data_type()}'"
            )
            raise ExecutionError(msg)
        result: Final = text_value.value.startswith(prefix_value.value)
        return "true" if result else "false"


@final
class _EndsWithFunction(BuiltinFunction):
    """Builtin function that checks if a string ends with a given suffix."""

    @property
    @override
    def name(self) -> str:
        return "ends_with"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 2

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        if len(args) != 2:
            raise AssertionError
        text_value: Final = await args[0].evaluate(context)
        suffix_value: Final = await args[1].evaluate(context)
        if not isinstance(text_value, StringValue) or not isinstance(suffix_value, StringValue):
            msg: Final = (
                "'ends_with' requires string arguments, "
                + f"got '{text_value.get_data_type()}' and '{suffix_value.get_data_type()}'"
            )
            raise ExecutionError(msg)
        result: Final = text_value.value.endswith(suffix_value.value)
        return "true" if result else "false"


@final
class _AbsFunction(BuiltinFunction):
    """Builtin function that returns the absolute value of a number."""

    @property
    @override
    def name(self) -> str:
        return "abs"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 1

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        if len(args) != 1:
            raise AssertionError
        value: Final = await args[0].evaluate(context)
        if not isinstance(value, NumberValue):
            msg: Final = f"'abs' requires a number argument, got {value.get_data_type()}"
            raise ExecutionError(msg)
        return _format_number(abs(value.value))


@final
class _MinFunction(BuiltinFunction):
    """Builtin function that returns the minimum value among its number arguments."""

    @property
    @override
    def name(self) -> str:
        return "min"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return _Variadic.with_min_num_arguments(1)

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        if len(args) < 1:
            raise AssertionError
        values: Final = [await arg.evaluate(context) for arg in args]

        first_element: Final = values[0]
        if len(values) == 1 and isinstance(first_element, ListValue):
            element_type: Final = first_element.get_data_type()
            if not isinstance(element_type, ListType):
                raise AssertionError
            if not isinstance(element_type.of_type, NumberType):
                msg = f"'min' requires number arguments, got list of {element_type.of_type}"
                raise ExecutionError(msg)
            return _format_number(min(cast(NumberValue, v).value for v in first_element.elements))

        # Check all are numbers.
        for i, val in enumerate(values):
            if not isinstance(val, NumberValue):
                msg = f"'min' requires number arguments, got {val.get_data_type()} at position {i + 1}"
                raise ExecutionError(msg)

        number_values: Final = [cast(NumberValue, v).value for v in values]
        result: Final = min(number_values)
        return _format_number(result)


@final
class _MaxFunction(BuiltinFunction):
    """Builtin function that returns the maximum value among its number arguments."""

    @property
    @override
    def name(self) -> str:
        return "max"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return _Variadic.with_min_num_arguments(1)

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        if len(args) < 1:
            raise AssertionError
        values: Final = [await arg.evaluate(context) for arg in args]

        first_element: Final = values[0]
        if len(values) == 1 and isinstance(first_element, ListValue):
            element_type: Final = first_element.get_data_type()
            if not isinstance(element_type, ListType):
                raise AssertionError
            if not isinstance(element_type.of_type, NumberType):
                msg = f"'max' requires number arguments, got list of {element_type.of_type}"
                raise ExecutionError(msg)
            return _format_number(max(cast(NumberValue, v).value for v in first_element.elements))

        # Check all are numbers.
        for i, val in enumerate(values):
            if not isinstance(val, NumberValue):
                error_msg = f"'max' requires number arguments, got {val.get_data_type()} at position {i + 1}"
                raise ExecutionError(error_msg)

        number_values: Final = [cast(NumberValue, v).value for v in values]
        result: Final = max(number_values)
        return _format_number(result)


@final
class _RoundFunction(BuiltinFunction):
    """Builtin function that rounds a number to the nearest integer."""

    @property
    @override
    def name(self) -> str:
        return "round"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 1

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        if len(args) != 1:
            raise AssertionError
        value: Final = await args[0].evaluate(context)
        if not isinstance(value, NumberValue):
            msg: Final = f"'round' requires a number argument, got {value.get_data_type()}"
            raise ExecutionError(msg)
        return _format_number(round(value.value))


@final
class _FloorFunction(BuiltinFunction):
    """Builtin function that returns the largest integer less than or equal to a number."""

    @property
    @override
    def name(self) -> str:
        return "floor"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 1

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        if len(args) != 1:
            raise AssertionError
        value: Final = await args[0].evaluate(context)
        if not isinstance(value, NumberValue):
            msg: Final = f"'floor' requires a number argument, got {value.get_data_type()}"
            raise ExecutionError(msg)
        return _format_number(float(math_floor(value.value)))


@final
class _CeilFunction(BuiltinFunction):
    """Builtin function that returns the smallest integer greater than or equal to a number."""

    @property
    @override
    def name(self) -> str:
        return "ceil"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 1

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        if len(args) != 1:
            raise AssertionError
        value: Final = await args[0].evaluate(context)
        if not isinstance(value, NumberValue):
            msg: Final = f"'ceil' requires a number argument, got {value.get_data_type()}"
            raise ExecutionError(msg)
        return _format_number(float(math_ceil(value.value)))


@final
class _SqrtFunction(BuiltinFunction):
    """Builtin function that returns the square root of a number."""

    @property
    @override
    def name(self) -> str:
        return "sqrt"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 1

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        if len(args) != 1:
            raise AssertionError
        value: Final = await args[0].evaluate(context)
        if not isinstance(value, NumberValue):
            msg: Final = f"'sqrt' requires a number argument, got {value.get_data_type()}"
            raise ExecutionError(msg)
        if value.value < 0:
            negative_msg: Final = f"'sqrt' requires a non-negative argument, got {value.value}"
            raise ExecutionError(negative_msg)
        return _format_number(math_sqrt(value.value))


@final
class _PowFunction(BuiltinFunction):
    """Builtin function that raises a number to the power of another number."""

    @property
    @override
    def name(self) -> str:
        return "pow"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 2

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        if len(args) != 2:
            raise AssertionError
        values: Final = [await arg.evaluate(context) for arg in args]
        for i, val in enumerate(values):
            if not isinstance(val, NumberValue):
                error_msg = f"'pow' requires number arguments, got {val.get_data_type()} at position {i + 1}"
                raise ExecutionError(error_msg)
        base: Final = values[0]
        exponent: Final = values[1]
        if not isinstance(base, NumberValue) or not isinstance(exponent, NumberValue):
            raise AssertionError
        return _format_number(base.value**exponent.value)


@final
class _RandomFunction(BuiltinFunction):
    """Builtin function that returns a random number between two given numbers."""

    @property
    @override
    def name(self) -> str:
        return "random"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 2

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        if len(args) != 2:
            raise AssertionError
        values: Final = [await arg.evaluate(context) for arg in args]
        for i, val in enumerate(values):
            if not isinstance(val, NumberValue):
                error_msg = f"'random' requires number arguments, got {val.get_data_type()} at position {i + 1}"
                raise ExecutionError(error_msg)
        min_val: Final = values[0]
        max_val: Final = values[1]
        if not isinstance(min_val, NumberValue) or not isinstance(max_val, NumberValue):
            raise AssertionError
        result: Final = _random.uniform(min_val.value, max_val.value)
        return _format_number(result)


@final
class _TimestampFunction(BuiltinFunction):
    """Builtin function that returns the current timestamp."""

    @property
    @override
    def name(self) -> str:
        return "timestamp"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 0

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        if len(args) != 0:
            raise AssertionError
        timestamp: Final = datetime.now(UTC).timestamp()
        return _format_number(timestamp)


@final
class _TriggerFunction(BuiltinFunction):
    """Which kind of trigger started the run: 'command', 'reward' or 'event:<kind>' (e.g. 'event:follow'). Scripts
    called by other scripts get the trigger of the script that started the run."""

    @property
    @override
    def name(self) -> str:
        return "trigger"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 0

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        trigger: Final = context.environment.trigger
        if trigger is None:
            raise ExecutionError("'trigger' is not available here.")
        return trigger


@final
class _DateFunction(BuiltinFunction):
    """Builtin function that returns the current date formatted according to a given format string."""

    @property
    @override
    def name(self) -> str:
        return "date"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 1

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        if len(args) != 1:
            raise AssertionError
        format_value: Final = await args[0].evaluate(context)
        if not isinstance(format_value, StringValue):
            msg = f"'date' requires a string argument, got {format_value.get_data_type()}"
            raise ExecutionError(msg)
        now: Final = datetime.now(UTC)
        return now.strftime(format_value.value)


@final
class _ReadFileFunction(BuiltinFunction):
    """Builtin function that reads the content of a file given its path relative
    to the root data path (see `Config` class)."""

    @property
    @override
    def name(self) -> str:
        return "read_file"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 1

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        if len(args) != 1:
            raise AssertionError
        path_value: Final = await args[0].evaluate(context)
        if not isinstance(path_value, StringValue):
            msg = f"'read_file' requires a string argument for the file path, got {path_value.get_data_type()}"
            raise ExecutionError(msg)
        path: Final = (context.app_state.config.data_root_path / path_value.value).resolve()

        # Make sure that the path is within the data root path to prevent directory traversal attacks.
        resolved_root: Final = context.app_state.config.data_root_path.resolve()
        if resolved_root not in path.parents:
            msg = f"Access to file '{path_value.value}' is outside of the data root path"
            raise ExecutionError(msg)
        try:
            return path.read_text(encoding="utf-8")
        except FileNotFoundError as e:
            raise ExecutionError(f"File not found: '{path_value.value}'") from e
        except Exception as e:
            raise ExecutionError(f"Error reading file '{path_value.value}': {e}") from e


async def _evaluate_string(function_name: str, argument: "Expression", context: "ExecutionContext") -> str:
    value: Final = await argument.evaluate(context)
    if not isinstance(value, StringValue):
        msg: Final = f"'{function_name}' requires a string argument, got {value.get_data_type()}"
        raise ExecutionError(msg)
    return value.value


def _check_text(text: str, context: "ExecutionContext") -> CheckResult:
    """Checks the text against the blocked terms. Texts a moderator allowed for this redemption are skipped."""
    redemption: Final = context.environment.redemption
    approved: Final = () if redemption is None else redemption.approved_texts
    return check_texts(context.app_state.database, [text], approved=approved)


def _redemption_context(function_name: str, context: "ExecutionContext") -> RedemptionContext:
    redemption: Final = context.environment.redemption
    if redemption is None:
        raise ExecutionError(f"'{function_name}' is only available in reward scripts.")
    return redemption


def _event_context(function_name: str, context: "ExecutionContext") -> EventContext:
    event: Final = context.environment.event
    if event is None:
        raise ExecutionError(f"'{function_name}' is only available in event scripts.")
    return event


@final
class _ChatSendFunction(BuiltinFunction):
    """Sends a chat message right away (the script's output is sent when the script has finished)."""

    @property
    @override
    def name(self) -> str:
        return "chat_send"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 1

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        text: Final = await _evaluate_string(self.name, args[0], context)
        await context.environment.effects.send_chat_message(text)
        return ""


@final
class _DiscordSendFunction(BuiltinFunction):
    """
    Posts a message to a Discord channel right away. The channel is a name configured in the admin area (Discord
    Channels), never a Discord channel ID. Returns 'sent', 'unknown_channel' (no channel has that name) or 'failed'
    (Discord isn't connected, the bot can't post there, or the text is empty) instead of failing the script. Texts
    longer than Discord allows are cut. Counts against the same limit as 'chat_send' (together). Mentions only ping if
    the channel allows it (@everyone, @here and roles; never users). Only available in reward and event scripts, so
    that viewers can't post to Discord with a chat command.
    """

    @property
    @override
    def name(self) -> str:
        return "discord_send"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 2

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        if context.environment.redemption is None and context.environment.event is None:
            raise ExecutionError(f"'{self.name}' is only available in reward scripts and event scripts.")
        channel: Final = (await _evaluate_string(self.name, args[0], context)).strip().lower()
        text: Final = await _evaluate_string(self.name, args[1], context)
        configured: Final = context.app_state.database.get_discord_script_channel(channel) if channel else None
        message: Final = DiscordMessage.of(
            channel,
            None if configured is None else configured.discord_channel_id,
            text,
            allow_pings=configured is not None and configured.allow_pings,
        )
        outcome: Final = await context.environment.effects.send_discord_message(message)
        return outcome.value


@final
class _TtsSayFunction(BuiltinFunction):
    """
    Reads a text out on the overlay and waits until it has been played. Returns 'played', 'failed',
    'rejected' (e.g. too long or too many texts waiting) or 'skipped' (it was skipped, or TTS
    is off). The language ('en' or 'de') is optional;
    without it, it is detected. Only available in reward and event scripts, so that viewers can only start TTS with
    channel points, subs, bits and the like, not with a chat command.

    The text is checked against the blocked terms first, whatever the script did before: if it contains
    one, nothing is read out and 'blocked' (or 'uncertain', if a moderator could allow it) is returned.
    """

    @property
    @override
    def name(self) -> str:
        return "tts_say"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return _Variadic.with_min_num_arguments(1)

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        if context.environment.redemption is None and context.environment.event is None:
            raise ExecutionError(f"'{self.name}' is only available in reward scripts and event scripts.")
        match args:
            case (text_argument,):
                language_argument = None
            case (text_argument, language_argument):
                pass
            case _:
                msg = f"'{self.name}' takes a text and optionally a language, got {len(args)} arguments."
                raise ExecutionError(msg)
        text: Final = await _evaluate_string(self.name, text_argument, context)
        language: Optional[TtsLanguage] = None
        if language_argument is not None:
            language_code = await _evaluate_string(self.name, language_argument, context)
            try:
                language = TtsLanguage(language_code)
            except ValueError:
                supported = ", ".join(f"'{supported_language.value}'" for supported_language in TtsLanguage)
                raise ExecutionError(
                    f"'{self.name}' doesn't support the language '{language_code}' (supported: {supported})."
                ) from None
        checked: Final = _check_text(text, context)
        match checked.verdict:
            case Verdict.BLOCKED:
                skipped = TtsSayOutcome.BLOCKED
            case Verdict.UNCERTAIN:
                skipped = TtsSayOutcome.UNCERTAIN
            case Verdict.ALLOWED:
                skipped = None
        if skipped is not None:
            await context.environment.effects.skip_say(text, language, skipped, checked.describe())
            return skipped.value
        async with context.environment.budget.waiting():
            outcome: Final = await context.environment.effects.say(text, language)
        return outcome.value


@final
class _TextCheckFunction(BuiltinFunction):
    """
    Checks a text against the blocked terms of the text moderation. Returns 'allowed', 'blocked' or
    'uncertain' (it may contain a blocked term; 'moderator_review' can ask a moderator).
    """

    @property
    @override
    def name(self) -> str:
        return "text_check"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 1

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        return _check_text(await _evaluate_string(self.name, args[0], context), context).verdict.value


@final
class _TextCleanFunction(BuiltinFunction):
    """Removes links and noise (long runs of digits or symbols) from a text, as before reading it out."""

    @property
    @override
    def name(self) -> str:
        return "text_clean"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 1

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        return clean_text(await _evaluate_string(self.name, args[0], context))


@final
class _TextLanguageFunction(BuiltinFunction):
    """Guesses the language of a text: 'en' or 'de' (the languages TTS reads), like 'tts_say' does."""

    @property
    @override
    def name(self) -> str:
        return "text_language"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 1

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        text: Final = await _evaluate_string(self.name, args[0], context)
        return context.app_state.tts_player.detect_language(text).value


@final
class _ModeratorReviewFunction(BuiltinFunction):
    """
    Asks a moderator whether a text may be used, and waits for the decision: 'allowed', 'refused',
    'timeout' (nobody decided within 10 minutes) or 'withdrawn' (TTS was turned off). Afterwards,
    'text_check' and 'tts_say' accept an allowed text. Only the reward script itself may ask.
    """

    @property
    @override
    def name(self) -> str:
        return "moderator_review"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 1

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        redemption: Final = _redemption_context(self.name, context)
        if not context.environment.may_decide:
            raise ExecutionError(
                f"'{self.name}' can only be called by the reward script itself, "
                + "not by scripts it calls or code it evaluates."
            )
        text: Final = await _evaluate_string(self.name, args[0], context)
        async with context.environment.budget.waiting():
            decision: Final = await context.environment.effects.request_review(text)
        if decision == ReviewDecision.ALLOWED:
            redemption.approved_texts.append(text)
        return decision.value


@final
class _RedemptionInfoFunction(BuiltinFunction):
    """Returns a piece of information about the redemption the reward script runs for."""

    def __init__(self, name: str, getter: Callable[[Redemption], str]) -> None:
        self._name: Final = name
        self._getter: Final = getter

    @property
    @override
    def name(self) -> str:
        return self._name

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 0

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        return self._getter(_redemption_context(self.name, context).redemption)


@final
class _EventInfoFunction(BuiltinFunction):
    """`'event_type'()`, `'event_user'()` and `'event_user_login'()`: a field of the event the event script runs for,
    without having to name it."""

    def __init__(self, name: str, field: str) -> None:
        self._name: Final = name
        self._field: Final = field

    @property
    @override
    def name(self) -> str:
        return self._name

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 0

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        return format_field(_event_context(self.name, context).fields[self._field])


@final
class _EventFieldFunction(BuiltinFunction):
    """
    `'event_field'(name)`: a field of the event the event script runs for (see `EVENT_FIELDS`), e.g.
    `'event_field'('months')`. Fields that don't apply to the event's kind return their empty value ('', 0 or false).
    """

    @property
    @override
    def name(self) -> str:
        return "event_field"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 1

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        event: Final = _event_context(self.name, context)
        field: Final = await _evaluate_string(self.name, args[0], context)
        if field not in EVENT_FIELDS:
            raise ExecutionError(unknown_event_field_message(field))
        return format_field(event.fields[field])


def unknown_event_field_message(field: str) -> str:
    return f"Events have no field '{field}'. The fields are: {', '.join(EVENT_FIELDS)}."


@final
class _RedemptionDecisionFunction(BuiltinFunction):
    """`redeem_fulfill()` and `redeem_refund(reason)`: a reward script calls exactly one of them, exactly once."""

    def __init__(self, kind: RedemptionDecisionKind) -> None:
        self._kind: Final = kind

    @property
    @override
    def name(self) -> str:
        return f"redeem_{self._kind.value}"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 1 if self._kind == RedemptionDecisionKind.REFUND else 0

    @property
    @override
    def must_be_called_by_name(self) -> bool:
        return True

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        redemption: Final = _redemption_context(self.name, context)
        if not context.environment.may_decide:
            raise ExecutionError(
                f"'{self.name}' can only be called by the reward script itself, "
                + "not by scripts it calls or code it evaluates."
            )
        reason: Final = await _evaluate_string(self.name, args[0], context) if args else None
        redemption.decide(RedemptionDecision(kind=self._kind, reason=reason))
        return ""


def _stage_error(error: ValueError) -> ExecutionError:
    return ExecutionError(str(error))


async def _evaluate_animation(
    function_name: str, argument: Optional["Expression"], phase: AnimationPhase, context: "ExecutionContext"
) -> Optional[Animation]:
    """The animation a script names (`None`: none named, or '': the template's)."""
    if argument is None:
        return None
    name: Final = await _evaluate_string(function_name, argument, context)
    if not name.strip():
        return None
    try:
        return parse_animation(name, phase)
    except UnknownAnimationError as e:
        raise ExecutionError(f"'{function_name}': {e}") from None


@final
class _OverlayShowFunction(BuiltinFunction):
    """
    Shows an element on the overlay, made from a template, and returns its handle at once (without waiting for the
    enter animation): `'overlay_show'(template)`, `(template, text)`, `(template, text, animation)` or
    `(template, text, animation, layer)`. The element leaves when the script ends, unless it is made persistent.
    """

    @property
    @override
    def name(self) -> str:
        return "overlay_show"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return _Variadic.with_num_arguments_between(1, 4)

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        template_name: Final = await _evaluate_string(self.name, args[0], context)
        text: Final = await _evaluate_string(self.name, args[1], context) if len(args) > 1 else ""
        enter: Final = await _evaluate_animation(
            self.name, args[2] if len(args) > 2 else None, AnimationPhase.ENTER, context
        )
        layer_name: Final = await _evaluate_string(self.name, args[3], context) if len(args) > 3 else ""
        try:
            template = require_template(template_name)
            filled = fill_template(template, text, asset_resolver(context.app_state.database))
            layer_id = resolve_layer(context.app_state, layer_name or None)
            request = ElementRequest(
                template=template,
                root=filled.root,
                text=text,
                enter=enter or parse_animation(template.enter, AnimationPhase.ENTER),
                exit=parse_animation(template.exit, AnimationPhase.EXIT),
                layer_id=layer_id,
                layer_name=layer_name or None,
            )
            stage = context.environment.effects.stage
            for warning in filled.warnings:
                await stage.warn(f"'{self.name}' with the template '{template.name}': {warning}")
            return await stage.show(request)
        except (TemplateError, ElementError) as e:
            raise _stage_error(e) from None


@final
class _OverlayHideFunction(BuiltinFunction):
    """
    Lets an element leave, with the template's exit animation or the one named: `'overlay_hide'(handle)` or
    `(handle, animation)`. Returns at once: 'true', or 'false' if the element doesn't show (any more).
    """

    @property
    @override
    def name(self) -> str:
        return "overlay_hide"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return _Variadic.with_num_arguments_between(1, 2)

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        handle: Final = await _evaluate_string(self.name, args[0], context)
        exit: Final = await _evaluate_animation(
            self.name, args[1] if len(args) > 1 else None, AnimationPhase.EXIT, context
        )
        return "true" if await context.environment.effects.stage.hide(handle, exit) else "false"


@final
class _OverlayWaitFunction(BuiltinFunction):
    """
    Waits until an element has entered and then shown for its template's duration, or for the milliseconds given:
    `'overlay_wait'(handle)` or `(handle, milliseconds)`. Returns 'true', or 'false' (at once) if the element doesn't
    show (any more). Doesn't count against the script timeout.
    """

    @property
    @override
    def name(self) -> str:
        return "overlay_wait"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return _Variadic.with_num_arguments_between(1, 2)

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        handle: Final = await _evaluate_string(self.name, args[0], context)
        duration_ms: Optional[int] = None
        if len(args) > 1:
            value = await args[1].evaluate(context)
            if not isinstance(value, NumberValue):
                raise ExecutionError(f"'{self.name}' requires a number of milliseconds, got {value.get_data_type()}")
            if not 0 <= value.value <= MAX_DURATION_MS:
                raise ExecutionError(f"'{self.name}' can wait between 0 and {MAX_DURATION_MS} milliseconds.")
            duration_ms = round(value.value)
        async with context.environment.budget.waiting():
            found: Final = await context.environment.effects.stage.wait(handle, duration_ms)
        return "true" if found else "false"


@final
class _OverlayPersistFunction(BuiltinFunction):
    """
    Keeps an element on the overlay after the script has ended, also when the bot restarts, until a script hides it
    or it's removed on the Stage page. Returns 'true', or 'false' if the element doesn't show (any more).
    """

    @property
    @override
    def name(self) -> str:
        return "overlay_persist"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 1

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        handle: Final = await _evaluate_string(self.name, args[0], context)
        try:
            return "true" if await context.environment.effects.stage.persist(handle) else "false"
        except ElementError as e:
            raise _stage_error(e) from None


@final
class _OverlayConnectedFunction(BuiltinFunction):
    """
    Whether an overlay (an OBS browser source with the overlay URL) is connected: 'true' or 'false'. Without one, the
    overlay functions work, but nothing shows, so a script can e.g. post to chat instead.
    """

    @property
    @override
    def name(self) -> str:
        return "overlay_connected"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 0

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        return "true" if context.environment.effects.stage.is_overlay_connected() else "false"


@final
class _SoundPlayFunction(BuiltinFunction):
    """
    Plays a sound on the overlay (in the mixer channel "Overlay") and returns at once. A sound that doesn't exist (any
    more) plays nothing; the script run gets a warning.
    """

    @property
    @override
    def name(self) -> str:
        return "sound_play"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 1

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        name: Final = await _evaluate_string(self.name, args[0], context)
        asset: Final = asset_resolver(context.app_state.database).find(name)
        stage: Final = context.environment.effects.stage
        if asset is None or asset.kind != AssetKind.SOUND:
            what: Final = "doesn't exist" if asset is None else f"is a {asset.kind.value}, not a sound"
            await stage.warn(f"'{self.name}': the asset '{name}' {what}, so no sound plays.")
            return ""
        await stage.play_sound(asset)
        return ""


@final
class _LaneBusyFunction(BuiltinFunction):
    """Whether a run is running or waiting in the lane (#342): 'true' or 'false'. A run in the lane sees itself, so
    `lane.busy` of its own lane is always true. Lanes no script uses are never busy."""

    @property
    @override
    def name(self) -> str:
        return "lane_busy"

    @property
    @override
    def arity(self) -> int | _Variadic:
        return 1

    @override
    async def execute(self, *args: "Expression", context: "ExecutionContext") -> str:
        lane: Final = await _evaluate_string(self.name, args[0], context)
        return "true" if context.app_state.lanes.is_busy(lane) else "false"


_BUILTIN_FUNCTION_LIST: list[BuiltinFunction] = [
    _TypeFunction(),
    _LengthFunction(),
    _UpperFunction(),
    _LowerFunction(),
    _TrimFunction(),
    _ReplaceFunction(),
    _SubstringFunction(),
    _ContainsFunction(),
    _StartsWithFunction(),
    _EndsWithFunction(),
    _AbsFunction(),
    _MinFunction(),
    _MaxFunction(),
    _RoundFunction(),
    _FloorFunction(),
    _CeilFunction(),
    _SqrtFunction(),
    _PowFunction(),
    _RandomFunction(),
    _TimestampFunction(),
    _DateFunction(),
    _TriggerFunction(),
    _ReadFileFunction(),
    _ChatSendFunction(),
    _DiscordSendFunction(),
    _TtsSayFunction(),
    _TextCheckFunction(),
    _TextCleanFunction(),
    _TextLanguageFunction(),
    _ModeratorReviewFunction(),
    _RedemptionInfoFunction("redeem_user", lambda redemption: redemption.user_display_name),
    _RedemptionInfoFunction("redeem_user_login", lambda redemption: redemption.user_login),
    _RedemptionInfoFunction("redeem_input", lambda redemption: redemption.user_input),
    _RedemptionInfoFunction("redeem_input_raw", lambda redemption: redemption.user_input_raw),
    _RedemptionInfoFunction("redeem_reward", lambda redemption: redemption.reward_title),
    _RedemptionInfoFunction("redeem_cost", lambda redemption: str(redemption.cost)),
    _RedemptionDecisionFunction(RedemptionDecisionKind.FULFILL),
    _RedemptionDecisionFunction(RedemptionDecisionKind.REFUND),
    _EventInfoFunction("event_type", "kind"),
    _EventInfoFunction("event_user", "user"),
    _EventInfoFunction("event_user_login", "user_login"),
    _EventFieldFunction(),
    _OverlayShowFunction(),
    _OverlayHideFunction(),
    _OverlayWaitFunction(),
    _OverlayPersistFunction(),
    _OverlayConnectedFunction(),
    _SoundPlayFunction(),
    _LaneBusyFunction(),
]

# Functions that only reward scripts may call (see `FUNCTION_TRIGGER_KINDS`).
REWARD_SCRIPT_ONLY_FUNCTIONS: Final = frozenset(
    {
        "redeem_user",
        "redeem_user_login",
        "redeem_input",
        "redeem_input_raw",
        "redeem_reward",
        "redeem_cost",
        "redeem_fulfill",
        "redeem_refund",
        "moderator_review",
    }
)
# Functions that only event scripts may call (see `FUNCTION_TRIGGER_KINDS`).
EVENT_SCRIPT_ONLY_FUNCTIONS: Final = frozenset({"event_type", "event_user", "event_user_login", "event_field"})
# The functions that only scripts with certain triggers may call, with those kinds of triggers. The static checks allow
# such a function only if every trigger of the script allows it. Every other function may be called by all scripts.
FUNCTION_TRIGGER_KINDS: Final[dict[str, frozenset[TriggerKind]]] = {
    **{name: frozenset({TriggerKind.REWARD}) for name in REWARD_SCRIPT_ONLY_FUNCTIONS},
    **{name: frozenset({TriggerKind.EVENT}) for name in EVENT_SCRIPT_ONLY_FUNCTIONS},
    # Viewers start TTS with channel points, or with subs, bits and the like, but not with a chat command.
    "tts_say": frozenset({TriggerKind.REWARD, TriggerKind.EVENT}),
    # Likewise, viewers can't post to Discord with a chat command.
    "discord_send": frozenset({TriggerKind.REWARD, TriggerKind.EVENT}),
}
# A reward script must call exactly one of these, exactly once, on every path.
REDEMPTION_DECISION_FUNCTIONS: Final = frozenset({"redeem_fulfill", "redeem_refund"})

BUILTIN_FUNCTIONS: dict[str, BuiltinFunction] = {func.name: func for func in _BUILTIN_FUNCTION_LIST}
