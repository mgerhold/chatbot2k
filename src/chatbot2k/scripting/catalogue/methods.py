"""The methods of built-in types (spec §6.4).

All methods are pure, may be called from every trigger kind, and may be used in constant initializers (§5.1), except
`User.has_role` (#505): it **waits** (it may ask Twitch or Discord about the other role's rule), and only role rules
may call it until scripts get it (R8). Its parameter's type `Role` stands for the generated `Role` enum of the check
context (`ROLE_PLACEHOLDER`). In role rules, the `Level`-based `User` methods aren't allowed (they're replaced by roles,
R8). Each
entry is the receiver type and the method's signature as the spec writes them. A receiver may restrict its generic
parameters: `List<String>` for `join`, `List<T: Int | Float>` for `sum`, and the *ordered* types of §4.8.2 for
`sort`, `min` and `max`. Indexing (`xs[i]`, `m[key]`) is syntax, not a method.

Methods are listed by the receiver's type name (`String`, `List`, …); a name has one method per receiver type name, so
there's no overloading (`pow` exists once on `Int` and once on `Float`).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import replace
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting.catalogue.records import CATALOGUE_TYPES
from chatbot2k.scripting.catalogue.signatures import Signature
from chatbot2k.scripting.catalogue.signatures import parse_receiver
from chatbot2k.scripting.catalogue.signatures import parse_signature
from chatbot2k.scripting.checker.types import ListType
from chatbot2k.scripting.checker.types import MapType
from chatbot2k.scripting.checker.types import OptionType
from chatbot2k.scripting.checker.types import PrimitiveType
from chatbot2k.scripting.checker.types import RecordType
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.checker.types import TypeParameter

# The ordered types (§4.8.2), as a bound: `T: Int | Float | String | Duration | Timestamp`.
_ORDERED: Final = "Int | Float | String | Duration | Timestamp"


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Method:
    receiver: Type
    receiver_parameters: tuple[TypeParameter, ...]  # The receiver's generic parameters (`T` of `List<T>`).
    signature: Signature
    text: str  # Receiver and signature as written in the catalogue.
    waits: bool = False  # Suspends the run (`User.has_role`): not pure.
    in_rules: bool = True  # Role rules may call it (#505).
    in_scripts: bool = True  # Scripts may call it (`False` for `User.has_role` until R8).
    trusted: bool = True  # A rule that calls it can still be trusted (`has_role`: if the role is, see `role_rules`).

    @property
    def name(self) -> str:
        return self.signature.name


# The type of `User.has_role`'s parameter: the generated `Role` enum of the check context (#505), bound to it when the
# method is checked.
ROLE_PLACEHOLDER: Final = TypeParameter("Role")


def _methods(receiver_text: str, *signatures: str) -> list[Method]:
    receiver, receiver_parameters = parse_receiver(receiver_text, CATALOGUE_TYPES)
    types: Final = {**CATALOGUE_TYPES, ROLE_PLACEHOLDER.name: ROLE_PLACEHOLDER}
    return [
        Method(
            receiver=receiver,
            receiver_parameters=receiver_parameters,
            signature=parse_signature(text, types, outer=receiver_parameters).signature,
            text=f"{receiver_text}.{text}",
        )
        for text in signatures
    ]


def _rules_only(methods: list[Method], *, waits: bool) -> list[Method]:
    return [replace(method, waits=waits, in_scripts=False) for method in methods]


def _not_in_rules(methods: list[Method]) -> list[Method]:
    return [replace(method, in_rules=False) for method in methods]


_METHODS: Final = (
    *_methods(
        "String",
        "length() ~> Int",
        "is_empty() ~> Bool",
        "upper() ~> String",
        "lower() ~> String",
        "trim() ~> String",
        "trim_start() ~> String",
        "trim_end() ~> String",
        "contains(part: String) ~> Bool",
        "starts_with(prefix: String) ~> Bool",
        "ends_with(suffix: String) ~> Bool",
        "replace(old: String, new: String) ~> String",
        'split(separator: String = " ") ~> List<String>',
        "substring(start: Int, end: Int? = none) ~> String",
        "char_at(index: Int) ~> String?",
        "chars() ~> List<String>",
        "index_of(part: String) ~> Int?",
        "repeat(count: Int) ~> String",
        "matches(regex: String) ~> Bool",
    ),
    *_methods(
        "Int",
        "abs() ~> Int",
        "min(other: Int) ~> Int",
        "max(other: Int) ~> Int",
        "clamp(low: Int, high: Int) ~> Int",
        "pow(exponent: Int) ~> Int",
    ),
    *_methods(
        "Float",
        "abs() ~> Float",
        "min(other: Float) ~> Float",
        "max(other: Float) ~> Float",
        "clamp(low: Float, high: Float) ~> Float",
        "pow(exponent: Float) ~> Float",
        "sqrt() ~> Float",
        "round() ~> Int",
        "floor() ~> Int",
        "ceil() ~> Int",
        "to_fixed(digits: Int) ~> String",
    ),
    *_methods("Duration", "total_ms() ~> Int", "total_seconds() ~> Float"),
    *_methods("Timestamp", "format(pattern: String) ~> String", "unix() ~> Int"),
    *_methods(
        "List<T>",
        "length() ~> Int",
        "is_empty() ~> Bool",
        "get(index: Int) ~> T?",
        "first() ~> T?",
        "last() ~> T?",
        "contains(x: T) ~> Bool",
        "index_of(x: T) ~> Int?",
        "map<U>(f: |T| ~> U) ~> List<U>",
        "filter(f: |T| ~> Bool) ~> List<T>",
        "fold<A>(initial: A, f: |A, T| ~> A) ~> A",
        "any(f: |T| ~> Bool) ~> Bool",
        "all(f: |T| ~> Bool) ~> Bool",
        "find(f: |T| ~> Bool) ~> T?",
        "count(f: |T| ~> Bool) ~> Int",
        "sort_by(less: |T, T| ~> Bool) ~> List<T>",
        f"sort_by_key<K: {_ORDERED}>(key: |T| ~> K) ~> List<T>",
        "reverse() ~> List<T>",
        "take(n: Int) ~> List<T>",
        "skip(n: Int) ~> List<T>",
        "slice(start: Int, end: Int? = none) ~> List<T>",
        "with(index: Int, value: T) ~> List<T>",
        "distinct() ~> List<T>",
    ),
    *_methods(f"List<T: {_ORDERED}>", "sort() ~> List<T>", "min() ~> T?", "max() ~> T?"),
    *_methods("List<String>", 'join(separator: String = "") ~> String'),
    *_methods("List<T: Int | Float>", "sum() ~> T"),
    *_methods(
        "Map<K, V>",
        "length() ~> Int",
        "is_empty() ~> Bool",
        "get(key: K) ~> V?",
        "has(key: K) ~> Bool",
        "keys() ~> List<K>",
        "values() ~> List<V>",
        "with(key: K, value: V) ~> Map<K, V>",
        "without(key: K) ~> Map<K, V>",
        "map_values<U>(f: |V| ~> U) ~> Map<K, U>",
        "filter(f: |K, V| ~> Bool) ~> Map<K, V>",
    ),
    *_methods(
        "Option<T>",
        "is_some() ~> Bool",
        "is_none() ~> Bool",
        "unwrap_or(default: T) ~> T",
        "unwrap() ~> T",
        "map<U>(f: |T| ~> U) ~> U?",
    ),
    *_methods("Range", "contains(x: Int) ~> Bool", "length() ~> Int", "to_list() ~> List<Int>", "rev() ~> List<Int>"),
    *_not_in_rules(_methods("User", "is_moderator() ~> Bool", "is_vip() ~> Bool")),
    *_methods("User", "is_broadcaster() ~> Bool"),
    *_not_in_rules(_methods("User", "has_level(min: Level) ~> Bool")),
    *_rules_only(_methods("User", "has_role(role: Role) ~> Bool"), waits=True),
)


def receiver_name(type_: Type) -> Optional[str]:
    """The name under which the methods of `type_` are listed; `None` for types without methods."""
    match type_:
        case PrimitiveType(name=name):
            return name
        case ListType():
            return "List"
        case MapType():
            return "Map"
        case OptionType():
            return "Option"
        case RecordType(name="User", builtin=True):
            return "User"
        case _:
            return None


def _index() -> dict[str, dict[str, Method]]:
    methods: Final[dict[str, dict[str, Method]]] = {}
    for method in _METHODS:
        name = receiver_name(method.receiver)
        if name is None:
            raise ValueError(f"`{method.text}`: this receiver type can't have methods")
        table = methods.setdefault(name, {})
        if method.name in table:
            raise ValueError(f"`{name}.{method.name}` is listed twice")
        table[method.name] = method
    return methods


# Methods by receiver type name and method name.
METHODS: Final[Mapping[str, Mapping[str, Method]]] = _index()


def method(receiver: Type, name: str) -> Optional[Method]:
    """The method `name` of the receiver's type name; whether the receiver fits a restricted receiver (`List<String>`
    for `join`) is checked by matching it against `Method.receiver`."""
    found: Final = receiver_name(receiver)
    return None if found is None else METHODS.get(found, {}).get(name)
