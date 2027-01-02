"""Chat command arguments (spec §5.4): the parameters of `main` after the optional `Trigger` parameter.

The bot splits the message after the command name like for every command (`ChatCommand`: whitespace separates, `"…"`
keeps spaces, `\\` escapes). Before the run, each word is parsed by its parameter's type (`parse_arguments()`). If
anything doesn't fit, the script doesn't run, and the bot replies with what went wrong and the usage line generated from
the signature (`usage_line()`):

    'abc' is not a whole number (amount). Usage: !give <target: user> <amount: 1..=100>

`User` arguments are looked up on the trigger's platform by a `UserLookup` (the run entry of `runtime/runs.py` provides
the bot's: known users, then Twitch for Twitch commands; known users and mentions for Discord commands).
"""

from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting import ast
from chatbot2k.scripting.builtins.parse import parse_bool
from chatbot2k.scripting.builtins.parse import parse_duration
from chatbot2k.scripting.builtins.parse import parse_float
from chatbot2k.scripting.builtins.parse import parse_int
from chatbot2k.scripting.builtins.parse import snake_case
from chatbot2k.scripting.builtins.parse import variant_named
from chatbot2k.scripting.checker.main import main_function
from chatbot2k.scripting.checker.script import ScriptCheck
from chatbot2k.scripting.checker.types import BOOL
from chatbot2k.scripting.checker.types import DURATION
from chatbot2k.scripting.checker.types import FLOAT
from chatbot2k.scripting.checker.types import INT
from chatbot2k.scripting.checker.types import STRING
from chatbot2k.scripting.checker.types import USER
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.checker.types import ListType
from chatbot2k.scripting.checker.types import OptionType
from chatbot2k.scripting.checker.types import PrimitiveType
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.runtime.values import NONE
from chatbot2k.scripting.runtime.values import UserValue

# Looks up a `User` argument (the word as written, `@` included) on the trigger's platform; `None`: not found.
type UserLookup = Callable[[str], Awaitable[Optional[UserValue]]]
# The value of a name of a name type (`"Clip"`, `"Asset"`, `"Template"`, `"Layer"`; the name in lowercase) if it
# exists, else `None`: the name itself, or an asset's ID for its name (#704: viewers type names, scripts get IDs).
type NameResolver = Callable[[str, str], Optional[str]]

# How the other argument types read in the usage line.
_PRIMITIVE_TEXTS: Final = {"Int": "whole number", "Float": "number", "Bool": "yes/no", "String": "word"}
# What a name type is called in messages.
_NAME_TYPES: Final = {"Asset": "Stage asset", "Clip": "soundboard clip", "Template": "template", "Layer": "layer"}


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Bounds:
    """The range of a bounded parameter type (`Int(1..=100)`, `Float(0.0..<1.0)`)."""

    low: int | float
    high: int | float
    inclusive: bool

    def contains(self, value: int | float) -> bool:
        return self.low <= value <= self.high if self.inclusive else self.low <= value < self.high

    @property
    def text(self) -> str:
        return f"{self.low}{'..=' if self.inclusive else '..<'}{self.high}"


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ArgumentParameter:
    """A command argument of `main`."""

    name: str
    type: Type  # The word's type: `T` of `T?` and of `List<T>`; `Int`/`Float` for bounded types.
    bounds: Optional[Bounds] = None
    optional: bool = False  # `T?`: the word may be missing (trailing parameters only).
    rest: bool = False  # `List<T>`: all remaining words (the last parameter only).

    @property
    def usage(self) -> str:
        """`<name: type>`, `[name: type]` for optional parameters, `<name: type…>` for a list."""
        text: Final = f"{self.name}: {_type_text(self.type, self.bounds)}{'…' if self.rest else ''}"
        return f"[{text}]" if self.optional else f"<{text}>"


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class CommandSignature:
    """What `main` takes: whether its first parameter is the `Trigger`, and the command arguments after it."""

    takes_trigger: bool
    arguments: tuple[ArgumentParameter, ...]


@final
@dataclass(frozen=True, slots=True)
class ArgumentError:
    """Why the arguments don't fit (one sentence); the reply adds the usage line."""

    message: str


def command_signature(script: ast.Script, check: ScriptCheck, constants: Mapping[str, object]) -> CommandSignature:
    """The signature of the checked script's `main` (which must exist). `constants` are the computed constants, for
    bounds like `Int(1..=MAX_AMOUNT)`."""
    main: Final = main_function(script)
    if main is None:
        raise ValueError("the script has no `main`")
    trigger: Final = check.declarations.types.get("Trigger")
    parameters: Final = list(main.parameters)
    takes_trigger: Final = (
        bool(parameters)
        and trigger is not None
        and not isinstance(parameters[0].type, ast.BoundedType)
        and check.declarations.annotations.get(parameters[0].type) is trigger
    )
    if takes_trigger:
        parameters.pop(0)
    return CommandSignature(
        takes_trigger=takes_trigger,
        arguments=tuple(_argument(parameter, check, constants) for parameter in parameters),
    )


def _argument(parameter: ast.Parameter, check: ScriptCheck, constants: Mapping[str, object]) -> ArgumentParameter:
    name: Final = parameter.name.text
    written: Final = parameter.type
    if isinstance(written, ast.BoundedType):
        low, high = (_bound(bound, constants) for bound in (written.low, written.high))
        base: Final = INT if written.base.text == INT.name else FLOAT
        return ArgumentParameter(name=name, type=base, bounds=Bounds(low=low, high=high, inclusive=written.inclusive))
    type_: Final = check.declarations.annotations[written]
    match type_:
        case OptionType(inner=inner):
            return ArgumentParameter(name=name, type=inner, optional=True)
        case ListType(element=element):
            return ArgumentParameter(name=name, type=element, rest=True)
        case _:
            return ArgumentParameter(name=name, type=type_)


def _bound(bound: ast.BoundValue, constants: Mapping[str, object]) -> int | float:
    match bound:
        case ast.NumberBound(value=value):
            return value
        case ast.ConstantBound(name=name):
            value = constants[name.text]
            if not isinstance(value, int | float):
                raise TypeError(f"the bound `{name.text}` isn't a number")
            return value


def usage_line(command: str, signature: CommandSignature) -> str:
    """`Usage: !give <target: user> <amount: 1..=100>`."""
    return " ".join([f"Usage: !{command}", *(parameter.usage for parameter in signature.arguments)])


def _type_text(type_: Type, bounds: Optional[Bounds]) -> str:
    """How a parameter's type reads in the usage line: lowercase, a range for bounded numbers, the variants of an
    enum."""
    if bounds is not None:
        return bounds.text
    if isinstance(type_, EnumType):
        return "|".join(snake_case(variant.name) for variant in type_.variants)
    if isinstance(type_, PrimitiveType) and type_.name_type:
        return _NAME_TYPES[type_.name]
    if type_ is USER:
        return "user"
    if isinstance(type_, PrimitiveType):
        return _PRIMITIVE_TEXTS.get(type_.name, type_.name.lower())
    return "value"


async def parse_arguments(
    words: Sequence[str],
    signature: CommandSignature,
    *,
    find_user: UserLookup,
    resolve_name: NameResolver,
) -> list[object] | ArgumentError:
    """The values of the command arguments for `main` (without the trigger), or why the words don't fit."""
    values: Final[list[object]] = []
    position = 0
    for parameter in signature.arguments:
        if parameter.rest:
            items: list[object] = []
            for word in words[position:]:
                value = await _parse_word(word, parameter, find_user, resolve_name)
                if isinstance(value, ArgumentError):
                    return value
                items.append(value)
            values.append(tuple(items))
            position = len(words)
            continue
        if position >= len(words):
            if not parameter.optional:
                return ArgumentError(f"The argument {parameter.name} is missing.")
            values.append(NONE)
            continue
        value = await _parse_word(words[position], parameter, find_user, resolve_name)
        if isinstance(value, ArgumentError):
            return value
        values.append(value)
        position += 1
    if position < len(words):
        extra: Final = len(words) - position
        return ArgumentError(f"There {'is one word' if extra == 1 else f'are {extra} words'} too many.")
    return values


async def _parse_word(  # noqa: PLR0911
    word: str, parameter: ArgumentParameter, find_user: UserLookup, resolve_name: NameResolver
) -> object:
    type_: Final = parameter.type
    name: Final = parameter.name

    def error(what: str) -> ArgumentError:
        return ArgumentError(f"'{word}' {what} ({name}).")

    if type_ == STRING:
        return word
    if type_ == INT or type_ == FLOAT:
        number: Final = parse_int(word) if type_ == INT else parse_float(word)
        if number is None:
            return error("is not a whole number" if type_ == INT else "is not a number")
        bounds: Final = parameter.bounds
        if bounds is not None and not bounds.contains(number):
            to: Final = "to" if bounds.inclusive else "to below"
            return error(f"is not from {bounds.low} {to} {bounds.high}")
        return number
    if type_ == BOOL:
        flag: Final = parse_bool(word)
        return error("is not yes or no (true/false, yes/no, on/off)") if flag is None else flag
    if type_ == DURATION:
        duration: Final = parse_duration(word)
        if duration is None:
            return error("is not a duration like 30s, 5m or 1m30s")
        return error("is not longer than 0s") if duration.ms <= 0 else duration
    if type_ is USER:
        user: Final = await find_user(word)
        return error("is not a user the bot can find") if user is None else user
    if isinstance(type_, EnumType):
        variant: Final = variant_named(type_, word)
        if variant is None:
            return error(f"is not one of: {', '.join(snake_case(v.name) for v in type_.variants)}")
        return variant
    if isinstance(type_, PrimitiveType) and type_.name_type:
        lowered: Final = word.strip().lower()
        resolved: Final = resolve_name(type_.name, lowered) if lowered else None
        if resolved is None:
            return error(f"is not a {_NAME_TYPES[type_.name]}")
        return resolved
    raise AssertionError(f"`{type_}` can't be a command argument (the checker refuses it)")
