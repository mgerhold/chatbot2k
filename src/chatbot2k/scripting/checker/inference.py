"""Type relations of the expression checker (spec §4.5, §4.7, §4.8, §4.10, §4.13).

The rules that don't depend on the syntax tree: implicit wrapping into `Option` (the only implicit conversion),
instantiating generic built-ins (binding their `TypeParameter`s from the receiver and the arguments, left to right), the
operator table, ordering, text-likeness and the cast and `parse` tables.

Three pseudo-types exist only inside the checker and can't be written: `NOTHING` (the "type" of a call that returns
nothing, of an `if` without `else` and of a block without a value), `NEVER` (a block that ends in `return`, `break` or
`continue`: it fits every expected type and doesn't take part in arm typing) and `NONE_LITERAL` (a `none` checked
against a type that isn't optional, so that the mismatch can name it).
"""

from collections.abc import Mapping
from typing import Final
from typing import Optional

from chatbot2k.scripting.ast import BinaryOperator
from chatbot2k.scripting.checker.types import BOOL
from chatbot2k.scripting.checker.types import DURATION
from chatbot2k.scripting.checker.types import FLOAT
from chatbot2k.scripting.checker.types import INT
from chatbot2k.scripting.checker.types import STRING
from chatbot2k.scripting.checker.types import TIMESTAMP
from chatbot2k.scripting.checker.types import USER
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.checker.types import FunctionType
from chatbot2k.scripting.checker.types import ListType
from chatbot2k.scripting.checker.types import MapType
from chatbot2k.scripting.checker.types import OptionType
from chatbot2k.scripting.checker.types import PrimitiveType
from chatbot2k.scripting.checker.types import StoreEntryType
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.checker.types import TypeParameter

NOTHING: Final = PrimitiveType("nothing")
NEVER: Final = PrimitiveType("never")
NONE_LITERAL: Final = PrimitiveType("none")

# The ordered types (§4.8.2).
ORDERED: Final = (INT, FLOAT, STRING, DURATION, TIMESTAMP)

type Bindings = dict[TypeParameter, Type]


def wraps(actual: Type, expected: Type) -> bool:
    """Whether `actual` fits `expected` only through implicit wrapping into `Some` (§4.5)."""
    return isinstance(expected, OptionType) and expected.inner == actual


def accepts(actual: Type, expected: Type) -> bool:
    """Whether a value of `actual` fits where `expected` is expected: the same type, or `T` where `T?` is expected."""
    return actual in (expected, NEVER) or wraps(actual, expected)


def unify(pattern: Type, actual: Type, bindings: Bindings) -> bool:
    """Matches a built-in's parameter type against an argument's type, binding unbound `TypeParameter`s.

    Bounds (`T: Int | Float`) aren't checked here: `bound_violation()` reports them.
    """
    match pattern:
        case TypeParameter():
            bound: Final = bindings.get(pattern)
            if bound is None:
                bindings[pattern] = actual
                return True
            return bound == actual
        case ListType(element=element):
            return isinstance(actual, ListType) and unify(element, actual.element, bindings)
        case MapType(key=key, value=value):
            if not isinstance(actual, MapType):
                return False
            return unify(key, actual.key, bindings) and unify(value, actual.value, bindings)
        case OptionType(inner=inner):
            return isinstance(actual, OptionType) and unify(inner, actual.inner, bindings)
        case StoreEntryType(value=value):
            return isinstance(actual, StoreEntryType) and unify(value, actual.value, bindings)
        case _:
            return pattern == actual


def substitute(type_: Type, bindings: Mapping[TypeParameter, Type]) -> Type:
    """`type_` with its bound `TypeParameter`s replaced; unbound ones stay."""
    match type_:
        case TypeParameter():
            return bindings.get(type_, type_)
        case ListType(element=element):
            return ListType(substitute(element, bindings))
        case MapType(key=key, value=value):
            return MapType(substitute(key, bindings), substitute(value, bindings))
        case OptionType(inner=inner):
            return OptionType(substitute(inner, bindings))
        case StoreEntryType(value=value):
            return StoreEntryType(substitute(value, bindings))
        case FunctionType(parameters=parameters, result=result):
            return FunctionType(tuple(substitute(p, bindings) for p in parameters), substitute(result, bindings))
        case _:
            return type_


def is_open(type_: Type) -> bool:
    """Whether `type_` still contains a `TypeParameter` (after `substitute()`: one that isn't bound yet)."""
    match type_:
        case TypeParameter():
            return True
        case ListType(element=inner) | OptionType(inner=inner) | StoreEntryType(value=inner):
            return is_open(inner)
        case MapType(key=key, value=value):
            return is_open(key) or is_open(value)
        case FunctionType(parameters=parameters, result=result):
            return any(is_open(parameter) for parameter in parameters) or is_open(result)
        case _:
            return False


def bound_violation(bindings: Mapping[TypeParameter, Type]) -> Optional[tuple[TypeParameter, Type]]:
    """The first generic parameter bound to a type outside its bound (`T: Int | Float` bound to `String`)."""
    for parameter, bound in bindings.items():
        if parameter.bound is not None and bound not in parameter.bound:
            return parameter, bound
    return None


def describe_bound(parameter: TypeParameter) -> str:
    """`` `Int` or `Float` `` for the bound `Int | Float`."""
    names: Final = [f"`{type_.name}`" for type_ in parameter.bound or () if isinstance(type_, PrimitiveType)]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + f" or {names[-1]}"


def arithmetic_result(operator: BinaryOperator, left: Type, right: Type) -> Optional[Type]:
    """The result of `left operator right` for `+ - * / %` (§4.8), or `None` if the operands don't fit."""
    o: Final = BinaryOperator
    same: Final = left == right
    if same and left in (INT, FLOAT):
        return left
    if operator is o.ADD and same and (left == STRING or isinstance(left, ListType)):
        return left
    if operator in (o.ADD, o.SUBTRACT) and same and left == DURATION:
        return DURATION
    if operator is o.MULTIPLY and {left, right} == {DURATION, INT}:
        return DURATION
    if operator in (o.ADD, o.SUBTRACT) and left == TIMESTAMP and right == DURATION:
        return TIMESTAMP
    if operator is o.SUBTRACT and same and left == TIMESTAMP:
        return DURATION
    return None


def is_text_like(type_: Type) -> bool:
    """Types with a plain text form (§2.7): allowed in `{x}` and in `as<String>(x)`."""
    if isinstance(type_, PrimitiveType):
        return type_.name_type or type_ in (STRING, INT, FLOAT, BOOL, DURATION, TIMESTAMP)
    if isinstance(type_, EnumType):
        return not type_.has_data
    return type_ is USER


def cast_allowed(source: Type, target: Type) -> bool:
    """The conversions of `as<T>(x)` (§4.13), without `T` to `T` (allowed, but a "needless cast" error)."""
    return (source, target) in ((INT, FLOAT), (FLOAT, INT), (BOOL, INT)) or (target == STRING and is_text_like(source))


def parse_allowed(target: Type) -> bool:
    """The targets of `parse<T>(s)` (§4.13): every enum without data (the script's own, libraries' and built-in ones),
    but not `Trigger`, which can't be built in code."""
    if isinstance(target, PrimitiveType):
        return target.name_type or target in (INT, FLOAT, BOOL, DURATION)
    return isinstance(target, EnumType) and target.constructible and not target.has_data
