"""Signatures of built-ins, written as in the spec and parsed into types (spec §6.1).

The catalogue writes every signature as text, the way §6 writes it, e.g.
`chat.wait(pattern: String, timeout: Duration, from: User? = none) ~> ChatMessage?`, and `parse_signature()` turns it
into a `Signature` with checker types. The notation is the spec's:

- `name: T = default` is a trailing optional parameter (built-ins only); a default is `none` or a string literal.
- `<T>` declares generic parameters; `<T: Int | Float>` restricts one to the listed types.
- `|A, B| ~> C` is the type of a lambda argument.
- `per User T` is a whole per-user store of `T` (`store.top`); it's notation, not syntax of the language.

Method receivers are written as types whose unknown names are the receiver's own generic parameters: `List<T>`,
`Map<K, V>`, `List<T: Int | Float>` (§6.4).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting.checker.types import GENERIC_TYPES
from chatbot2k.scripting.checker.types import FunctionType
from chatbot2k.scripting.checker.types import OptionType
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.checker.types import TypeParameter
from chatbot2k.scripting.checker.types import describe
from chatbot2k.scripting.checker.types import generic_type
from chatbot2k.scripting.lexer import Token
from chatbot2k.scripting.lexer import TokenKind
from chatbot2k.scripting.lexer import tokenize

K: Final = TokenKind


@final
class ParameterMode(StrEnum):
    VALUE = "value"  # An ordinary argument.
    STORE_PLACE = "store place"  # A store place (`s`, `lib.s`, `points[user]`), resolved when saving (§6.3.6).
    PER_USER_STORE = "per-user store"  # A whole per-user store (`points`, `lib.points`), written `per User T`.


@final
@dataclass(frozen=True, slots=True)
class Default:
    """The default value of an optional built-in parameter: `None` for `none`, or a string (the spec has no others)."""

    value: Optional[str]

    def describe(self) -> str:
        if self.value is None:
            return "none"
        return '"' + self.value.replace("\\", "\\\\").replace('"', '\\"') + '"'


@final
@dataclass(frozen=True, slots=True)
class Parameter:
    name: str
    type: Type
    default: Optional[Default] = None  # `None`: required.
    mode: ParameterMode = ParameterMode.VALUE


@final
@dataclass(frozen=True, slots=True)
class Signature:
    """A built-in's name, generic parameters, parameters and result (`None`: returns nothing)."""

    name: str
    type_parameters: tuple[TypeParameter, ...]
    parameters: tuple[Parameter, ...]
    result: Optional[Type]

    @property
    def required_count(self) -> int:
        return sum(1 for parameter in self.parameters if parameter.default is None)

    def describe(self) -> str:
        """The signature in the spec's notation (without a namespace or receiver)."""
        generics: Final = (
            "<" + ", ".join(_describe_type_parameter(parameter) for parameter in self.type_parameters) + ">"
            if self.type_parameters
            else ""
        )
        parameters: Final = ", ".join(_describe_parameter(parameter) for parameter in self.parameters)
        result: Final = "" if self.result is None else f" ~> {describe(self.result)}"
        return f"{self.name}{generics}({parameters}){result}"


def _describe_type_parameter(parameter: TypeParameter) -> str:
    if parameter.bound is None:
        return parameter.name
    return f"{parameter.name}: " + " | ".join(describe(type_) for type_ in parameter.bound)


def _describe_parameter(parameter: Parameter) -> str:
    per_user: Final = "per User " if parameter.mode is ParameterMode.PER_USER_STORE else ""
    default: Final = "" if parameter.default is None else f" = {parameter.default.describe()}"
    return f"{parameter.name}: {per_user}{describe(parameter.type)}{default}"


@final
class SignatureError(ValueError):
    """A signature text of the catalogue doesn't parse or names an unknown type (a bug in the catalogue)."""


@final
@dataclass(frozen=True, slots=True)
class ParsedFunction:
    namespace: Optional[str]  # `chat` in `chat.send(…)`; `None` for a free built-in (`log`).
    signature: Signature


def parse_signature(text: str, types: Mapping[str, Type], *, outer: tuple[TypeParameter, ...] = ()) -> ParsedFunction:
    """Parses `[namespace.]name[<generics>](parameters)[ ~> result]`; `types` are the known type names and `outer`
    the generic parameters of a method's receiver."""
    parser: Final = _SignatureParser(text, types, outer)
    return parser.function()


def parse_receiver(text: str, types: Mapping[str, Type]) -> tuple[Type, tuple[TypeParameter, ...]]:
    """Parses a method receiver (`List<T>`, `List<T: Int | Float>`, `String`) into its type and generic parameters."""
    parser: Final = _SignatureParser(text, types, ())
    return parser.receiver()


@final
class _SignatureParser:
    def __init__(self, text: str, types: Mapping[str, Type], outer: tuple[TypeParameter, ...]) -> None:
        lexed: Final = tokenize(text)
        if lexed.diagnostics:
            raise SignatureError(f"`{text}`: {lexed.diagnostics[0].message}")
        self._text: Final = text
        self._tokens: Final = lexed.tokens
        self._index = 0
        self._types: Final = types
        self._parameters: dict[str, TypeParameter] = {parameter.name: parameter for parameter in outer}
        self._declaring_receiver = False

    def _error(self, message: str) -> SignatureError:
        return SignatureError(f"`{self._text}`: {message} at `{self._current().lexeme or 'the end'}`")

    def _current(self) -> Token:
        return self._tokens[self._index]

    def _at(self, kind: TokenKind) -> bool:
        return self._current().kind is kind

    def _accept(self, kind: TokenKind) -> bool:
        if self._at(kind):
            self._index += 1
            return True
        return False

    def _expect(self, kind: TokenKind, what: str) -> Token:
        token: Final = self._current()
        if token.kind is not kind:
            raise self._error(f"expected {what}")
        self._index += 1
        return token

    def _identifier(self, what: str) -> str:
        return self._expect(K.IDENTIFIER, what).lexeme

    def _end(self) -> None:
        if not self._at(K.END_OF_INPUT):
            raise self._error("unexpected text")

    def function(self) -> ParsedFunction:
        first: Final = self._identifier("a name")
        namespace: Optional[str] = None
        name = first
        if self._accept(K.DOT):
            namespace = first
            name = self._identifier("a function name")
        type_parameters: Final = self._type_parameters() if self._at(K.LESS) else ()
        self._expect(K.LEFT_PARENTHESIS, "`(`")
        parameters: Final[list[Parameter]] = []
        while not self._accept(K.RIGHT_PARENTHESIS):
            if parameters:
                self._expect(K.COMMA, "`,` or `)`")
            parameters.append(self._parameter())
        result: Final = self._type() if self._accept(K.TILDE_ARROW) else None
        self._end()
        names: Final = [parameter.name for parameter in parameters]
        if len(set(names)) != len(names):
            raise self._error("duplicate parameter name")
        seen_default = False
        for parameter in parameters:
            if parameter.default is not None:
                seen_default = True
            elif seen_default:
                raise self._error("only trailing parameters can have defaults")
        return ParsedFunction(namespace, Signature(name, type_parameters, tuple(parameters), result))

    def receiver(self) -> tuple[Type, tuple[TypeParameter, ...]]:
        self._declaring_receiver = True
        type_: Final = self._type()
        self._end()
        return type_, tuple(self._parameters.values())

    def _type_parameters(self) -> tuple[TypeParameter, ...]:
        self._expect(K.LESS, "`<`")
        declared: Final[list[TypeParameter]] = []
        while True:
            declared.append(self._declare_type_parameter(self._identifier("a generic parameter")))
            if self._accept(K.GREATER):
                return tuple(declared)
            self._expect(K.COMMA, "`,` or `>`")

    def _declare_type_parameter(self, name: str) -> TypeParameter:
        if name in self._parameters or name in self._types:
            raise self._error(f"`{name}` is already a type")
        bound: Optional[tuple[Type, ...]] = None
        if self._accept(K.COLON):
            alternatives: Final[list[Type]] = [self._named_type()]
            while self._accept(K.PIPE):
                alternatives.append(self._named_type())
            bound = tuple(alternatives)
        parameter: Final = TypeParameter(name, bound)
        self._parameters[name] = parameter
        return parameter

    def _parameter(self) -> Parameter:
        name: Final = self._identifier("a parameter name")
        self._expect(K.COLON, "`:`")
        mode = ParameterMode.VALUE
        if self._current().is_contextual_keyword("per"):
            self._index += 1
            if self._identifier("`User` after `per`") != "User":
                raise self._error("expected `User` after `per`")
            mode = ParameterMode.PER_USER_STORE
        type_: Final = self._type()
        default: Final = self._default(type_) if self._accept(K.EQUALS) else None
        return Parameter(name, type_, default, mode)

    def _default(self, type_: Type) -> Default:
        token: Final = self._current()
        self._index += 1
        match token.kind:
            case K.NONE:
                if not isinstance(type_, OptionType):
                    raise self._error("`none` is only a default of an optional type")
                return Default(None)
            case K.STRING_START:
                text = ""
                value = self._current().value
                if self._at(K.STRING_TEXT) and isinstance(value, str):
                    text = value
                    self._index += 1
                self._expect(K.STRING_END, "the end of the string (no interpolation in defaults)")
                return Default(text)
            case _:
                self._index -= 1
                raise self._error("expected a default value")

    def _type(self) -> Type:
        type_: Type
        if self._accept(K.PIPE):
            parameters: Final[list[Type]] = []
            while not self._accept(K.PIPE):
                if parameters:
                    self._expect(K.COMMA, "`,` or `|`")
                parameters.append(self._type())
            self._expect(K.TILDE_ARROW, "`~>` after a lambda's parameters")
            type_ = FunctionType(tuple(parameters), self._type())
        else:
            type_ = self._named_type()
        while self._accept(K.QUESTION):
            type_ = OptionType(type_)
        return type_

    def _named_type(self) -> Type:
        name: Final = self._identifier("a type")
        if name in GENERIC_TYPES:
            self._expect(K.LESS, f"`<` after `{name}`")
            arguments: Final[list[Type]] = []
            while not self._accept(K.GREATER):
                if arguments:
                    self._expect(K.COMMA, "`,` or `>`")
                arguments.append(self._type_argument())
            if len(arguments) != GENERIC_TYPES[name]:
                raise self._error(f"wrong number of type arguments for `{name}`")
            return generic_type(name, tuple(arguments))
        found: Final = self._parameters.get(name) or self._types.get(name)
        if found is None:
            raise self._error(f"unknown type `{name}`")
        return found

    def _type_argument(self) -> Type:
        # In a receiver, an unknown name declares one of the receiver's generic parameters (`List<T: Int | Float>`).
        token: Final = self._current()
        if (
            self._declaring_receiver
            and token.kind is K.IDENTIFIER
            and token.lexeme not in self._types
            and token.lexeme not in GENERIC_TYPES
            and token.lexeme not in self._parameters
        ):
            self._index += 1
            return self._declare_type_parameter(token.lexeme)
        return self._type()
