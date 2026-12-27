"""Patterns (spec §3.6, §4.9) as matchers `m(frame, value) -> bool` that bind the pattern's names into slots."""

from collections.abc import Callable
from typing import Any
from typing import Final
from typing import Optional

from chatbot2k.scripting import ast
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.checker.types import OptionType
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.runtime.values import NONE
from chatbot2k.scripting.runtime.values import unwrap
from chatbot2k.scripting.runtime.values import variant_class
from chatbot2k.scripting.runtime.values import variant_value

type Matcher = Callable[[list[Any], Any], bool]

_OPTION: Final = "Option"


def matcher(pattern: ast.Pattern, type_: Type, slot: Callable[[ast.Name], Optional[int]]) -> Optional[Matcher]:  # noqa: C901, PLR0911
    """The matcher of `pattern` for values of `type_`; `None` for a pattern that matches anything without binding."""
    match pattern:
        case ast.WildcardPattern():
            return None
        case ast.BindingPattern(name=name):
            index = slot(name)
            if index is None:
                return None

            def bind(frame: list[Any], value: Any) -> bool:  # noqa: ANN401
                frame[index] = value
                return True

            return bind
        case ast.IntPattern(value=literal) | ast.StringPattern(value=literal) | ast.BoolPattern(value=literal):
            return lambda _frame, value: value == literal
        case ast.RangePattern(low=low, high=high, inclusive=True):
            return lambda _frame, value: low <= value <= high
        case ast.RangePattern(low=low, high=high):
            return lambda _frame, value: low <= value < high
        case ast.AlternativePattern(alternatives=alternatives):
            found = [matcher(alternative, type_, slot) for alternative in alternatives]
            if any(m is None for m in found):
                return None
            matchers = [m for m in found if m is not None]
            return lambda frame, value: any(m(frame, value) for m in matchers)
        case ast.VariantPattern() if isinstance(type_, OptionType):
            return _option(pattern, type_, slot)
        case ast.VariantPattern(variant=variant, arguments=arguments):
            if not (isinstance(type_, EnumType)):
                raise AssertionError
            fields = type_.variant(variant.text)
            if not (fields is not None):
                raise AssertionError
            if fields.fields is None:
                singleton = variant_value(type_, variant.text)
                return lambda _frame, value: value is singleton
            class_ = variant_class(type_, variant.text)
            if arguments is None:
                return lambda _frame, value: type(value) is class_
            parts = [
                (index, found)
                for index, (argument, field) in enumerate(zip(arguments, fields.fields, strict=True))
                if (found := matcher(argument, field.type, slot)) is not None
            ]

            def match_variant(frame: list[Any], value: Any) -> bool:  # noqa: ANN401
                if type(value) is not class_:
                    return False
                return all(part(frame, value[index]) for index, part in parts)

            return match_variant


def _option(
    pattern: ast.VariantPattern, type_: OptionType, slot: Callable[[ast.Name], Optional[int]]
) -> Optional[Matcher]:
    if pattern.variant.text == "None":
        return lambda _frame, value: value is NONE
    inner: Final = None if pattern.arguments is None else matcher(pattern.arguments[0], type_.inner, slot)
    if inner is None:
        return lambda _frame, value: value is not NONE
    nested: Final = isinstance(type_.inner, OptionType)
    return lambda frame, value: value is not NONE and inner(frame, unwrap(value) if nested else value)
