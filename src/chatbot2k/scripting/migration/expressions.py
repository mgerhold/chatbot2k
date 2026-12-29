"""Converting old expressions to new ones (spec §6.6, §9.2).

Each old expression becomes an `Expr`: its new code and its new type. The code is fully parenthesized; the converter
prints the result with the canonical printer, which keeps only the parentheses the new precedence needs (§9.2
"operator precedence"). Where an operation needs the old type of a value whose new type is richer, `coerce` turns it
back (an event field that was text and is an `Int` now becomes `"{event.bits}"` where text is needed).

The types of variables and stores are found by running the conversion until they don't change any more
(`ExpressionConverter.changed`): a variable is `Int` until it gets a value that isn't whole, then `Float`; a variable
that gets both an outcome enum and a string is a `String`.
"""

from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from decimal import Decimal
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting.catalogue.records import BUILTIN_RECORDS
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.checker.types import OptionType
from chatbot2k.scripting.checker.types import PrimitiveType
from chatbot2k.scripting.checker.types import Type
from chatbot2k.scripting.migration.legacy.builtin_signatures import BUILTIN_FUNCTIONS
from chatbot2k.scripting.migration.legacy.data_types import ListType
from chatbot2k.scripting.migration.legacy.data_types import StringType
from chatbot2k.scripting.migration.legacy.expressions import BinaryOperationExpression
from chatbot2k.scripting.migration.legacy.expressions import BinaryOperator
from chatbot2k.scripting.migration.legacy.expressions import BoolLiteralExpression
from chatbot2k.scripting.migration.legacy.expressions import BuiltinCallExpression
from chatbot2k.scripting.migration.legacy.expressions import CallOperationExpression
from chatbot2k.scripting.migration.legacy.expressions import Expression
from chatbot2k.scripting.migration.legacy.expressions import FoldExpression
from chatbot2k.scripting.migration.legacy.expressions import JoinExpression
from chatbot2k.scripting.migration.legacy.expressions import ListComprehensionExpression
from chatbot2k.scripting.migration.legacy.expressions import ListLiteralExpression
from chatbot2k.scripting.migration.legacy.expressions import ListOfEmptyListsLiteralExpression
from chatbot2k.scripting.migration.legacy.expressions import NumberLiteralExpression
from chatbot2k.scripting.migration.legacy.expressions import ParameterIdentifierExpression
from chatbot2k.scripting.migration.legacy.expressions import SortExpression
from chatbot2k.scripting.migration.legacy.expressions import SplitExpression
from chatbot2k.scripting.migration.legacy.expressions import StoreIdentifierExpression
from chatbot2k.scripting.migration.legacy.expressions import StringLiteralExpression
from chatbot2k.scripting.migration.legacy.expressions import SubscriptOperationExpression
from chatbot2k.scripting.migration.legacy.expressions import TernaryOperationExpression
from chatbot2k.scripting.migration.legacy.expressions import UnaryOperationExpression
from chatbot2k.scripting.migration.legacy.expressions import UnaryOperator
from chatbot2k.scripting.migration.legacy.expressions import VariableIdentifierExpression
from chatbot2k.scripting.migration.model import ReviewNote
from chatbot2k.scripting.migration.types import BOOL
from chatbot2k.scripting.migration.types import ELEMENT
from chatbot2k.scripting.migration.types import FLOAT
from chatbot2k.scripting.migration.types import INT
from chatbot2k.scripting.migration.types import OLD_STRINGS
from chatbot2k.scripting.migration.types import STRING
from chatbot2k.scripting.migration.types import UNIT
from chatbot2k.scripting.migration.types import element_of
from chatbot2k.scripting.migration.types import is_number
from chatbot2k.scripting.migration.types import join
from chatbot2k.scripting.migration.types import list_of
from chatbot2k.scripting.migration.types import old_type

type Slot = str  # "store:<name>", "param:<name>" or "var:<n>" (variables and lambda parameters, by definition order).

# The function that converts the old placeholder for code that can't be converted: it doesn't exist, so a converted
# script that still contains it doesn't compile and is disabled with that error (§9.1 step 3).
NOT_CONVERTED: Final = "not_converted"


@final
@dataclass(frozen=True, slots=True)
class Expr:
    code: str
    type: str
    atomic: bool = False  # Needs no parentheses as an operand.
    number: Optional[float] = None  # The value of a number literal.
    text: Optional[str] = None  # The value of a string literal.
    empty_list: bool = False  # `[]`: fits every list type.


def paren(expression: Expr) -> str:
    return expression.code if expression.atomic else f"({expression.code})"


def _escape(text: str) -> str:
    escapes: Final = {
        "\\": "\\\\",
        '"': '\\"',
        "{": "{{",
        "}": "}}",
        "\n": "\\n",
        "\t": "\\t",
        "\r": "\\r",
        "\0": "\\0",
    }
    return "".join(escapes.get(char, char) for char in text)


def string_literal(text: str) -> Expr:
    return Expr(f'"{_escape(text)}"', STRING, atomic=True, text=text)


def int_literal(value: int) -> Expr:
    return Expr(str(value), INT, atomic=value >= 0, number=float(value))


def _float_code(value: float) -> str:
    text: Final = repr(value)
    plain: Final = format(Decimal(text), "f") if "e" in text or "E" in text else text
    return plain if "." in plain else f"{plain}.0"


def number_literal(value: float) -> Expr:
    if value.is_integer():
        return int_literal(int(value))
    return Expr(_float_code(value), FLOAT, atomic=True, number=value)


# --- Event fields (§5.3; the old fields of #340) ---

# The old event fields and the type of their empty value (the old engine returned all of them as text).
_EVENT_FIELD_TYPES: Final[Mapping[str, str]] = {
    **dict.fromkeys(("kind", "user", "user_login", "user_id", "message", "message_raw"), STRING),
    **dict.fromkeys(("train_type", "stream_type"), STRING),
    **dict.fromkeys(("is_anonymous", "is_gift", "is_shared_train"), BOOL),
    **dict.fromkeys(
        (
            "timestamp",
            "amount",
            "tier",
            "months",
            "streak_months",
            "duration_months",
            "gift_count",
            "cumulative_gift_count",
            "bits",
            "viewers",
            "level",
            "points",
            "progress",
            "goal",
            "all_time_high_level",
            "all_time_high_points",
            "started_at",
            "expires_at",
            "ended_at",
            "cooldown_ends_at",
        ),
        INT,
    ),
}
_AMOUNT_FIELDS: Final[Mapping[TriggerKind, str]] = {
    TriggerKind.RESUB_MESSAGE: "months",
    TriggerKind.GIFT_SUBS: "gift_count",
    TriggerKind.CHEER: "bits",
    TriggerKind.RAID: "viewers",
}
_USER_FIELDS: Final = {"user": "name", "user_login": "login", "user_id": "id"}


def event_field_default(field_name: str) -> Expr:
    """The empty value the old engine gave a field the event's kind doesn't have."""
    match _EVENT_FIELD_TYPES[field_name]:
        case "Bool":
            return Expr("false", BOOL, atomic=True)
        case "Int":
            return int_literal(0)
        case _:
            return string_literal("")


def is_event_field(field_name: str) -> bool:
    return field_name in _EVENT_FIELD_TYPES


def event_field(kind: TriggerKind, field_name: str, event: str) -> Optional[Expr]:
    """The field of an event of this kind, read from the payload `event`; `None` if the kind doesn't have it."""
    if kind.event_kind is None:
        return None
    payload: Final = kind.payload
    if payload is None:
        return None
    fields: Final = {item.name: item.type for item in BUILTIN_RECORDS[payload[1]].fields}
    if field_name == "kind":
        return string_literal(kind.value)
    if field_name == "timestamp":
        return Expr(f"{event}.time.unix()", INT, atomic=True)
    if field_name in _USER_FIELDS and "user" in fields:
        attribute = _USER_FIELDS[field_name]
        if isinstance(fields["user"], OptionType):
            return Expr(f'{event}.user?.{attribute} ?? ""', STRING)
        return Expr(f"{event}.user.{attribute}", STRING, atomic=True)
    if field_name == "is_anonymous" and isinstance(fields.get("user"), OptionType):
        return Expr(f"{event}.user.is_none()", BOOL, atomic=True)
    if field_name == "amount" and kind in _AMOUNT_FIELDS:
        return Expr(f"{event}.{_AMOUNT_FIELDS[kind]}", INT, atomic=True)
    found: Final = fields.get(field_name)
    if found is None or field_name not in _EVENT_FIELD_TYPES:
        return None
    return _field_value(f"{event}.{field_name}", found)


def _field_value(code: str, type_: Type) -> Optional[Expr]:
    match type_:
        case PrimitiveType(name="Timestamp"):
            return Expr(f"{code}.unix()", INT, atomic=True)
        case PrimitiveType(name=name):
            return Expr(code, name, atomic=True)
        case OptionType(inner=PrimitiveType(name="Int")):
            return Expr(f"{code} ?? 0", INT)
        case EnumType(name=name):
            return Expr(code, name, atomic=True)
        case _:
            return None


# --- The converter ---


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Context:
    """What the expressions of a script need to know besides themselves."""

    kinds: tuple[TriggerKind, ...]  # The converted script's trigger kinds.
    trigger: str  # The name of `main`'s trigger parameter.
    event: str  # The name of an event payload.
    redemption: str  # The name of the redemption payload.
    trigger_kind: str  # The name of the variable that replaces `trigger()`.
    renames: Mapping[str, str]  # New names of old names that are invalid now.
    script_names: Mapping[str, str]  # The new names of the other scripts, by their old names.
    fresh: Callable[[str], str]  # A new name that no other name of the script has.

    @property
    def single_event(self) -> Optional[TriggerKind]:
        """The script's only trigger kind, if it is an event kind."""
        return self.kinds[0] if len(self.kinds) == 1 and self.kinds[0].event_kind is not None else None


@dataclass(slots=True)
class Uses:
    """What the converted expressions need from `main`'s trigger parameter (the statement converter adds it)."""

    redemption: bool = False  # `let Trigger::Reward(redemption) = trigger;`
    event: bool = False  # `let Trigger::Follow(event) = trigger;` (one event kind)
    trigger_kind: bool = False  # `trigger()`
    event_fields: dict[str, str] = field(default_factory=dict[str, str])  # Field → variable (several kinds).


class ExpressionConverter:
    def __init__(self, context: Context, types: dict[Slot, str], previous: Optional["ExpressionConverter"]) -> None:
        self.context: Final = context
        self.types: Final = types  # The types of the slots, kept from pass to pass.
        self.changed = False  # Whether a slot's type changed in this pass.
        self.notes: Final[list[ReviewNote]] = []
        self.line: Optional[int] = None  # The old line of the statement being converted.
        self.uses: Final = Uses()
        self.reads: Final[set[Slot]] = set()
        self.assigned: Final[set[Slot]] = set()  # Variables and parameters assigned after their definition.
        self.slot_names: Final[dict[Slot, str]] = {}  # The old name of each slot.
        self._scopes: list[dict[str, Slot]] = [{}]
        self._counter = 0
        # The previous pass knows which slots are read and assigned at all (needed when a name is written).
        self._previous_reads: Final = previous.reads if previous is not None else None
        self._previous_assigned: Final = previous.assigned if previous is not None else set[Slot]()

    # --- Notes, slots and names ---

    def note(self, message: str) -> None:
        note: Final = ReviewNote(message, self.line)
        if note not in self.notes:
            self.notes.append(note)

    def not_converted(self, what: str, type_: str, why: str) -> Expr:
        self.note(f"Not converted: {why}. The script has to be rewritten here.")
        return Expr(f"{NOT_CONVERTED}({string_literal(what).code})", type_, atomic=True)

    def push(self) -> None:
        self._scopes.append({})

    def pop(self) -> None:
        self._scopes.pop()

    def define(self, name: str) -> Slot:
        self._counter += 1
        slot: Final = f"var:{self._counter}"
        self._scopes[-1][name] = slot
        self.slot_names[slot] = name
        return slot

    def lookup(self, name: str) -> Slot:
        for scope in reversed(self._scopes):
            if name in scope:
                return scope[name]
        raise AssertionError(f"the old parser accepted an undefined variable `{name}`")

    def name_of(self, slot: Slot) -> str:
        old: Final = slot.split(":", 1)[1] if not slot.startswith("var:") else self.slot_names[slot]
        new: Final = self.context.renames.get(old, old)
        unused: Final = (
            not slot.startswith("store:") and self._previous_reads is not None and slot not in self._previous_reads
        )
        return f"_{new}" if unused else new

    def is_mutable(self, slot: Slot) -> bool:
        return slot in self._previous_assigned

    def type_of(self, slot: Slot, fallback: str) -> str:
        return self.types.get(slot, fallback)

    def widen(self, slot: Slot, type_: str, fallback: str) -> str:
        """Lets the slot hold values of `type_`; returns its type."""
        old: Final = self.types.get(slot)
        new: Final = type_ if old is None else join(old, type_, fallback)
        if new != old:
            self.types[slot] = new
            self.changed = True
        return new

    def set_type(self, slot: Slot, type_: str) -> None:
        if self.types.get(slot) != type_:
            self.types[slot] = type_
            self.changed = True

    # --- Coercions ---

    def coerce(self, value: Expr, target: str) -> Expr:  # noqa: PLR0911 (one case per conversion)
        """`value` as a value of `target` (the old type an operation needs, or a variable's type)."""
        if value.type == target:
            return value
        if value.empty_list and element_of(target) is not None:
            return Expr("[]", target, atomic=True, empty_list=True)
        if value.type == INT and target == FLOAT:
            if value.number is not None:
                return Expr(_float_code(value.number), FLOAT, atomic=value.number >= 0, number=value.number)
            self.note("Whole and decimal numbers are mixed here: converted with `as<Float>`.")
            return Expr(f"as<Float>({value.code})", FLOAT, atomic=True)
        if value.type == FLOAT and target == INT:
            self.note("A decimal number is used where a whole number is needed: converted with `as<Int>` (truncates).")
            return Expr(f"as<Int>({value.code})", INT, atomic=True)
        if value.type == BOOL and target == INT:
            return Expr(f"as<Int>({value.code})", INT, atomic=True)
        if target == STRING:
            return self.to_string(value)
        value_element: Final = element_of(value.type)
        target_element: Final = element_of(target)
        if value_element is not None and target_element is not None:
            item = self.coerce(Expr("item", value_element, atomic=True), target_element)
            return Expr(f"{paren(value)}.map(|item| {item.code})", target, atomic=True)
        if value.type == STRING and target in OLD_STRINGS:
            return self.enum_from_string(value, target)
        return self.not_converted(value.code, target, f"a `{value.type}` can't be turned into a `{target}`")

    def to_string(self, value: Expr) -> Expr:
        """The text the old engine had for the value."""
        if value.type == STRING:
            return value
        if value.number is not None:
            # A number literal: the old engine wrote whole numbers without `.0`.
            return string_literal(str(int(value.number)) if value.number.is_integer() else str(value.number))
        piece: Final = self.piece(value)
        if value.type in OLD_STRINGS:
            return Expr(piece, STRING)
        return Expr(f'"{{{piece}}}"', STRING, atomic=True)

    def piece(self, value: Expr) -> str:  # noqa: PLR0911 (one case per type)
        """The code of an interpolation (without its braces) that writes the value as the old engine did."""
        match value.type:
            case "String" | "Int" | "Bool":
                return value.code
            case "Float":
                self.note("A decimal number becomes text: the new language always writes a `.` (`3.0`, not `3`).")
                return value.code
            case enum if enum in OLD_STRINGS:
                self.note(f"A `{enum}` is turned back into the old text: consider using the enum itself.")
                arms: Final = ", ".join(f'{enum}::{variant} => "{text}"' for variant, text in OLD_STRINGS[enum].items())
                return f"match {value.code} {{ {arms} }}"
            case "":
                return self.not_converted(value.code, STRING, "the call has no result in the new language").code
            case _:
                pass
        element: Final = element_of(value.type)
        if element is not None:
            if element == STRING:
                return f'"[" + {paren(value)}.join(", ") + "]"'
            item: Final = self.piece(Expr("item", element, atomic=True))
            return f'"[" + {paren(value)}.map(|item| "{{{item}}}").join(", ") + "]"'
        self.note(f"A `{value.type}` is written as text with its debug form (`{{x:?}}`): check the text.")
        return f"{value.code}:?"

    def enum_from_string(self, value: Expr, enum: str, *, optional: bool = False) -> Expr:
        """An old outcome or language string as the enum; computed strings are parsed."""
        if value.text is not None:
            for variant, text in OLD_STRINGS[enum].items():
                if text == value.text.strip().lower():
                    return Expr(f"{enum}::{variant}", enum, atomic=True)
        self.note(f"A computed text is used as a `{enum}`: it's parsed with `parse<{enum}>` now.")
        if optional:
            return Expr(f"parse<{enum}>({value.code})", f"{enum}?", atomic=True)
        return Expr(f"parse<{enum}>({value.code}).unwrap()", enum, atomic=True)

    def number_type(self, *values: Expr) -> str:
        return FLOAT if any(value.type == FLOAT for value in values) else INT

    # --- Expressions ---

    def convert(self, expression: Expression) -> Expr:  # noqa: C901, PLR0911, PLR0912 (one case per expression)
        match expression:
            case StringLiteralExpression(value=value):
                return string_literal(value)
            case NumberLiteralExpression(value=value):
                return number_literal(value)
            case BoolLiteralExpression(value=value):
                return Expr("true" if value else "false", BOOL, atomic=True)
            case StoreIdentifierExpression(store_name=name, data_type=data_type):
                slot = f"store:{name}"
                self.reads.add(slot)
                return Expr(self.name_of(slot), self.type_of(slot, old_type(data_type)), atomic=True)
            case ParameterIdentifierExpression(parameter_name=name):
                slot = f"param:{name}"
                self.reads.add(slot)
                return Expr(self.name_of(slot), STRING, atomic=True)
            case VariableIdentifierExpression(variable_name=name, data_type=data_type):
                slot = self.lookup(name)
                self.reads.add(slot)
                return Expr(self.name_of(slot), self.type_of(slot, old_type(data_type)), atomic=True)
            case UnaryOperationExpression(operator=operator, operand=operand):
                return self._unary(operator, operand)
            case BinaryOperationExpression():
                return self._binary(expression)
            case TernaryOperationExpression(condition=condition, true_expression=then, false_expression=otherwise):
                converted_condition = self.coerce(self.convert(condition), BOOL)
                first, second = self.convert(then), self.convert(otherwise)
                type_ = join(first.type, second.type, old_type(expression.get_data_type()))
                first, second = self.coerce(first, type_), self.coerce(second, type_)
                return Expr(f"if {converted_condition.code} {{ {first.code} }} else {{ {second.code} }}", type_)
            case CallOperationExpression() | BuiltinCallExpression():
                return self.call(expression)
            case ListOfEmptyListsLiteralExpression():
                return Expr("[]", list_of(STRING), atomic=True, empty_list=True)
            case ListLiteralExpression(elements=elements, element_type=element_type):
                return self._list(elements, old_type(element_type))
            case SubscriptOperationExpression(operand=operand, index=index):
                target = self.convert(operand)
                position = self.coerce(self.convert(index), INT)
                element = element_of(target.type)
                if element is None:
                    target = self.coerce(target, STRING)
                    return Expr(f"{paren(target)}.char_at({position.code}).unwrap()", STRING, atomic=True)
                return Expr(f"{paren(target)}[{position.code}]", element, atomic=True)
            case ListComprehensionExpression():
                return self._comprehension(expression)
            case FoldExpression():
                return self._fold(expression)
            case SplitExpression(string_expression=text, delimiter_expression=delimiter):
                converted = self.coerce(self.convert(text), STRING)
                if delimiter is None:
                    return Expr(f"{paren(converted)}.split()", list_of(STRING), atomic=True)
                separator = self.coerce(self.convert(delimiter), STRING)
                return Expr(f"{paren(converted)}.split({separator.code})", list_of(STRING), atomic=True)
            case JoinExpression(list_expression=items, delimiter_expression=delimiter):
                converted = self.coerce(self.convert(items), list_of(STRING))
                if delimiter is None:
                    return Expr(f"{paren(converted)}.join()", STRING, atomic=True)
                separator = self.coerce(self.convert(delimiter), STRING)
                return Expr(f"{paren(converted)}.join({separator.code})", STRING, atomic=True)
            case SortExpression():
                return self._sort(expression)

    def _list(self, elements: Sequence[Expression], fallback_element: str) -> Expr:
        converted: Final = [self.convert(element) for element in elements]
        if not converted:
            return Expr("[]", list_of(fallback_element), atomic=True, empty_list=True)
        element_type = converted[0].type
        for item in converted[1:]:
            element_type = join(element_type, item.type, fallback_element)
        items: Final = ", ".join(self.coerce(item, element_type).code for item in converted)
        return Expr(f"[{items}]", list_of(element_type), atomic=True)

    def _unary(self, operator: UnaryOperator, operand: Expression) -> Expr:  # noqa: PLR0911 (one case per operator)
        value: Final = self.convert(operand)
        match operator:
            case UnaryOperator.PLUS:
                return value
            case UnaryOperator.NEGATE:
                return Expr(f"-{paren(value)}", value.type, number=None if value.number is None else -value.number)
            case UnaryOperator.NOT:
                return Expr(f"not {paren(self.coerce(value, BOOL))}", BOOL)
            case UnaryOperator.TO_STRING:
                return self.to_string(value)
            case UnaryOperator.TO_NUMBER:
                if is_number(value.type):
                    return value
                if value.type == BOOL:
                    return Expr(f"as<Int>({value.code})", INT, atomic=True)
                self.note(
                    "`$` became `parse<Int>(…).unwrap()`, which fails the run on text that isn't a whole number (`$` "
                    + "also took decimals): consider a typed command parameter, `parse<Float>`, or `?? default`."
                )
                text = self.coerce(value, STRING)
                return Expr(f"parse<Int>({text.code}).unwrap()", INT, atomic=True)
            case UnaryOperator.TO_BOOL:
                if value.type == BOOL:
                    return value
                if is_number(value.type):
                    zero = "0" if value.type == INT else "0.0"
                    return Expr(f"{paren(value)} != {zero}", BOOL)
                text = self.coerce(value, STRING)
                return Expr(f"parse<Bool>({text.code}).unwrap()", BOOL, atomic=True)
            case UnaryOperator.EVALUATE:
                return self.not_converted("!code", STRING, "`!code` (run-time code evaluation) was dropped")

    def _binary(self, expression: BinaryOperationExpression) -> Expr:  # noqa: PLR0911 (one case per operator)
        operator: Final = expression.operator
        if operator == BinaryOperator.ADD and isinstance(expression.get_data_type(), StringType):
            return self._concatenation(expression)
        left: Final = self.convert(expression.left)
        right: Final = self.convert(expression.right)
        match operator:
            case BinaryOperator.AND | BinaryOperator.OR:
                return Expr(f"{paren(left)} {operator.value} {paren(right)}", BOOL)
            case BinaryOperator.EQUALS | BinaryOperator.NOT_EQUALS:
                return self._equality(operator.value, left, right, old_type(expression.left.get_data_type()))
            case BinaryOperator.RANGE_INCLUSIVE | BinaryOperator.RANGE_EXCLUSIVE:
                return self._range(operator, left, right)
            case BinaryOperator.DIVIDE:
                self.note("`/` divides decimal numbers here, as before: check whether whole numbers were meant.")
                first, second = self.coerce(left, FLOAT), self.coerce(right, FLOAT)
                return Expr(f"{paren(first)} / {paren(second)}", FLOAT)
            case _:
                pass
        if isinstance(expression.left.get_data_type(), ListType):
            type_ = join(left.type, right.type, old_type(expression.left.get_data_type()))
            first, second = self.coerce(left, type_), self.coerce(right, type_)
            return Expr(f"{paren(first)} {operator.value} {paren(second)}", type_)
        if isinstance(expression.left.get_data_type(), StringType):
            first, second = self.coerce(left, STRING), self.coerce(right, STRING)
            return Expr(f"{paren(first)} {operator.value} {paren(second)}", BOOL)
        number: Final = self.number_type(self.coerce_number(left), self.coerce_number(right))
        first, second = self.coerce(self.coerce_number(left), number), self.coerce(self.coerce_number(right), number)
        comparison: Final = operator in {
            BinaryOperator.LESS_THAN,
            BinaryOperator.LESS_THAN_OR_EQUAL,
            BinaryOperator.GREATER_THAN,
            BinaryOperator.GREATER_THAN_OR_EQUAL,
        }
        return Expr(f"{paren(first)} {operator.value} {paren(second)}", BOOL if comparison else number)

    def coerce_number(self, value: Expr) -> Expr:
        """An old number whose new type is something else (it can't be: numbers stay numbers) stays as it is."""
        return value if is_number(value.type) else self.coerce(value, INT)

    def _equality(self, operator: str, left: Expr, right: Expr, old: str) -> Expr:
        for enum_side, other in ((left, right), (right, left)):
            if enum_side.type in OLD_STRINGS and other.text is not None:
                variants = [name for name, text in OLD_STRINGS[enum_side.type].items() if text == other.text]
                if variants:
                    return Expr(f"{paren(enum_side)} {operator} {enum_side.type}::{variants[0]}", BOOL)
        if left.type == right.type:
            return Expr(f"{paren(left)} {operator} {paren(right)}", BOOL)
        if is_number(left.type) and is_number(right.type):
            number = self.number_type(left, right)
            first, second = self.coerce(left, number), self.coerce(right, number)
            return Expr(f"{paren(first)} {operator} {paren(second)}", BOOL)
        target: Final = STRING if old == STRING else old
        first, second = self.coerce(left, target), self.coerce(right, target)
        return Expr(f"{paren(first)} {operator} {paren(second)}", BOOL)

    def _range(self, operator: BinaryOperator, left: Expr, right: Expr) -> Expr:
        low: Final = self.coerce(left, INT)
        high: Final = self.coerce(right, INT)
        inclusive: Final = operator == BinaryOperator.RANGE_INCLUSIVE
        if low.number is not None and high.number is not None and low.number > high.number:
            # The old ranges counted down; the new ones are empty then (§4.6).
            start = int(high.number) if inclusive else int(high.number) + 1
            return Expr(f"({start}..={int(low.number)}).rev()", list_of(INT), atomic=True)
        if low.number is None or high.number is None:
            self.note(
                f"The range `{low.code}{operator.value}{high.code}` is empty now if its start is greater than its end "
                + "(old ranges counted down): check that this can't happen."
            )
        return Expr(f"({paren(low)}{operator.value}{paren(high)}).to_list()", list_of(INT), atomic=True)

    def _concatenation(self, expression: BinaryOperationExpression) -> Expr:
        """`'a' + #n + 'b'` becomes `"a{n}b"`; a chain of plain strings stays a `+` chain."""
        operands: Final[list[Expression]] = []

        def flatten(node: Expression) -> None:
            if (
                isinstance(node, BinaryOperationExpression)
                and node.operator == BinaryOperator.ADD
                and isinstance(node.get_data_type(), StringType)
            ):
                flatten(node.left)
                flatten(node.right)
            elif isinstance(node, UnaryOperationExpression) and node.operator == UnaryOperator.TO_STRING:
                operands.append(node.operand)  # `#n` inside a chain is just `{n}`.
            else:
                operands.append(node)

        flatten(expression)
        parts: Final = [self.convert(operand) for operand in operands]
        if all(part.type == STRING and part.text is None for part in parts):
            return Expr(" + ".join(paren(part) for part in parts), STRING)
        pieces: Final[list[str]] = []
        for part in parts:
            if part.text is not None:
                pieces.append(_escape(part.text))
            elif part.number is not None:
                pieces.append(_escape(self.to_string(part).text or ""))
            else:
                pieces.append(f"{{{self.piece(part)}}}")
        return Expr(f'"{"".join(pieces)}"', STRING, atomic=True)

    def _iterable(self, expression: Expression) -> Expr:
        value: Final = self.convert(expression)
        if element_of(value.type) is not None:
            return value
        text: Final = self.coerce(value, STRING)
        return Expr(f"{paren(text)}.chars()", list_of(STRING), atomic=True)

    def _lambda_parameter(self, name: str, type_: str) -> tuple[Slot, str]:
        slot: Final = self.define(name)
        self.set_type(slot, type_)
        return slot, self.name_of(slot)

    def _comprehension(self, expression: ListComprehensionExpression) -> Expr:
        items: Final = self._iterable(expression.iterable)
        element: Final = element_of(items.type) or STRING
        self.push()
        _, parameter = self._lambda_parameter(expression.element_variable_name, element)
        condition: Final = (
            None if expression.condition is None else self.coerce(self.convert(expression.condition), BOOL)
        )
        result: Final = self.convert(expression.expression)
        self.pop()
        code = paren(items)
        if condition is not None:
            code += f".filter(|{parameter}| {condition.code})"
        identity: Final = result.code == parameter.removeprefix("_") and condition is not None
        if not identity:
            code += f".map(|{parameter}| {result.code})"
        return Expr(code, list_of(result.type), atomic=True)

    def _fold(self, expression: FoldExpression) -> Expr:
        items: Final = self._iterable(expression.iterable)
        element: Final = element_of(items.type) or STRING
        start: Final = self.convert(expression.start)
        fallback: Final = old_type(expression.start.get_data_type())
        self.push()
        accumulator_slot: Final = self.define(expression.accumulator_variable_name)
        accumulator_type: Final = self.widen(accumulator_slot, start.type, fallback)
        accumulator: Final = self.name_of(accumulator_slot)
        _, parameter = self._lambda_parameter(expression.element_variable_name, element)
        result: Final = self.convert(expression.expression)
        self.widen(accumulator_slot, result.type, fallback)
        self.pop()
        initial: Final = self.coerce(start, accumulator_type)
        body: Final = self.coerce(result, accumulator_type)
        return Expr(
            f"{paren(items)}.fold({initial.code}, |{accumulator}, {parameter}| {body.code})",
            accumulator_type,
            atomic=True,
        )

    def _sort(self, expression: SortExpression) -> Expr:
        items: Final = self.convert(expression.list_expression)
        element: Final = element_of(items.type) or INT
        if expression.comparison_expression is None or expression.lhs_variable_name is None:
            return Expr(f"{paren(items)}.sort()", items.type, atomic=True)
        self.push()
        _, first = self._lambda_parameter(expression.lhs_variable_name, element)
        _, second = self._lambda_parameter(expression.rhs_variable_name or "_", element)
        less: Final = self.coerce(self.convert(expression.comparison_expression), BOOL)
        self.pop()
        return Expr(f"{paren(items)}.sort_by(|{first}, {second}| {less.code})", items.type, atomic=True)

    # --- Calls ---

    def call(self, expression: CallOperationExpression | BuiltinCallExpression) -> Expr:
        name: Final = builtin_name(expression)
        if name is not None:
            return self.builtin(name, expression.arguments)
        if not isinstance(expression, CallOperationExpression):
            raise AssertionError("every typed call is a call of a built-in function")
        if isinstance(expression.callee, StringLiteralExpression):
            return self.script_call(expression.callee.value, expression.arguments)
        if not expression.arguments:
            self.note(
                "A script is called by a computed name: converted to `scripts.call(name)`, which only reaches scripts "
                + "with the 'called by scripts' trigger and returns a `RunResult` instead of the script's output."
            )
            callee = self.coerce(self.convert(expression.callee), STRING)
            return Expr(f"scripts.call({callee.code})", "RunResult", atomic=True)
        return self.not_converted("dynamic call", STRING, "a call through a computed name with arguments")

    def script_call(self, old_name: str, arguments: Sequence[Expression]) -> Expr:
        # The old engine called `'!x'()` as the script `x` (`converter.called_name`).
        new_name: Final = self.context.script_names.get(old_name.removeprefix("!").lower())
        converted: Final = [self.coerce(self.convert(argument), STRING) for argument in arguments]
        if new_name is None:
            return self.not_converted(old_name, STRING, f"there is no script '{old_name}' to call")
        self.note(
            f"The call of '{old_name}' became `scripts.{new_name}(…)`: it returns a `RunResult` now, not the script's "
            + f"output, and '{old_name}' gets the 'called by scripts' trigger. If its permission is above the "
            + "caller's, the call is rejected for users below it."
        )
        return Expr(
            f"scripts.{new_name}({', '.join(argument.code for argument in converted)})", "RunResult", atomic=True
        )

    def _arguments(self, arguments: Sequence[Expression], *types: str) -> Optional[list[Expr]]:
        """The arguments converted to these types; `None` if there are more or (beyond the optional ones) fewer."""
        if len(arguments) > len(types):
            return None
        return [self.coerce(self.convert(argument), type_) for argument, type_ in zip(arguments, types, strict=False)]

    def builtin(self, name: str, arguments: Sequence[Expression]) -> Expr:  # noqa: C901, PLR0911, PLR0912
        """A call of an old built-in function (bare, flat, namespaced or quoted, §6.6)."""
        handler: Final = _SIMPLE.get(name)
        if handler is not None:
            receiver_type, method, result = handler
            converted = self._arguments(arguments, receiver_type)
            if converted is None or len(converted) != 1:
                return self._wrong_arguments(name)
            return Expr(f"{paren(converted[0])}.{method}()", result, atomic=True)
        match name:
            case "type" | "read_file":
                return self.not_converted(f"{name}(…)", STRING, f"`{name}` was dropped")
            case "length":
                if len(arguments) != 1:
                    return self._wrong_arguments(name)
                value = self.convert(arguments[0])
                if element_of(value.type) is None:
                    value = self.coerce(value, STRING)
                return Expr(f"{paren(value)}.length()", INT, atomic=True)
            case "replace":
                converted = self._arguments(arguments, STRING, STRING, STRING)
                if converted is None or len(converted) != 3:
                    return self._wrong_arguments(name)
                text, old, new = converted
                return Expr(f"{paren(text)}.replace({old.code}, {new.code})", STRING, atomic=True)
            case "substring":
                converted = self._arguments(arguments, STRING, INT, INT)
                if converted is None or len(converted) < 2:
                    return self._wrong_arguments(name)
                bounds = ", ".join(argument.code for argument in converted[1:])
                return Expr(f"{paren(converted[0])}.substring({bounds})", STRING, atomic=True)
            case "contains":
                if len(arguments) != 2:
                    return self._wrong_arguments(name)
                haystack = self.convert(arguments[0])
                element = element_of(haystack.type)
                if element is None:
                    haystack = self.coerce(haystack, STRING)
                needle = self.coerce(self.convert(arguments[1]), element or STRING)
                return Expr(f"{paren(haystack)}.contains({needle.code})", BOOL, atomic=True)
            case "starts_with" | "ends_with":
                converted = self._arguments(arguments, STRING, STRING)
                if converted is None or len(converted) != 2:
                    return self._wrong_arguments(name)
                return Expr(f"{paren(converted[0])}.{name}({converted[1].code})", BOOL, atomic=True)
            case "abs":
                if len(arguments) != 1:
                    return self._wrong_arguments(name)
                value = self.coerce_number(self.convert(arguments[0]))
                return Expr(f"{paren(value)}.abs()", value.type, atomic=True)
            case "round" | "floor" | "ceil":
                return self._rounding(name, arguments)
            case "sqrt":
                converted = self._arguments(arguments, FLOAT)
                if converted is None or len(converted) != 1:
                    return self._wrong_arguments(name)
                return Expr(f"{paren(converted[0])}.sqrt()", FLOAT, atomic=True)
            case "pow":
                return self._pow(arguments)
            case "min" | "max":
                return self._min_max(name, arguments)
            case "random":
                converted = self._arguments(arguments, FLOAT, FLOAT)
                if converted is None or len(converted) != 2:
                    return self._wrong_arguments(name)
                return Expr(f"random.float({converted[0].code}, {converted[1].code})", FLOAT, atomic=True)
            case "timestamp":
                return Expr("time.now().unix()", INT, atomic=True)
            case "date":
                converted = self._arguments(arguments, STRING)
                if converted is None or len(converted) != 1:
                    return self._wrong_arguments(name)
                return Expr(f"time.now().format({converted[0].code})", STRING, atomic=True)
            case "trigger":
                return self._trigger_kind()
            case "chat_send":
                converted = self._arguments(arguments, STRING)
                if converted is None or len(converted) != 1:
                    return self._wrong_arguments(name)
                return Expr(f"chat.send({converted[0].code})", UNIT, atomic=True)
            case "discord_send":
                converted = self._arguments(arguments, STRING, STRING)
                if converted is None or len(converted) != 2:
                    return self._wrong_arguments(name)
                return Expr(f"discord.send({converted[0].code}, {converted[1].code})", "DiscordResult", atomic=True)
            case "tts_say":
                return self._tts_say(arguments)
            case "text_check" | "text_clean" | "text_language" | "moderator_review":
                converted = self._arguments(arguments, STRING)
                if converted is None or len(converted) != 1:
                    return self._wrong_arguments(name)
                function, result = _TEXT_FUNCTIONS[name]
                return Expr(f"{function}({converted[0].code})", result, atomic=True)
            case "redeem_fulfill" | "redeem_refund":
                return self.not_converted(name, UNIT, "a redemption decision inside an expression")
            case other if other.startswith("redeem_"):
                return self._redemption(other)
            case "event_type" | "event_user" | "event_user_login":
                return self.event_value({"event_type": "kind", "event_user": "user"}.get(name, "user_login"))
            case "event_field":
                if len(arguments) != 1 or not isinstance(arguments[0], StringLiteralExpression):
                    return self.not_converted("event_field(…)", STRING, "`event_field` with a computed field name")
                field_name = arguments[0].value
                if not is_event_field(field_name):
                    return self.not_converted(field_name, STRING, f"events have no field '{field_name}'")
                return self.event_value(field_name)
            case "overlay_show":
                return self._overlay_show(arguments)
            case "overlay_hide":
                return self._overlay_hide(arguments)
            case "overlay_wait":
                return self._overlay_wait(arguments)
            case "overlay_persist":
                if len(arguments) != 1:
                    return self._wrong_arguments(name)
                element = self._element(arguments[0])
                return Expr(f"overlay.persist({element.code})", BOOL, atomic=True)
            case "overlay_connected":
                return Expr("overlay.connected()", BOOL, atomic=True)
            case "sound_play":
                if len(arguments) != 1:
                    return self._wrong_arguments(name)
                asset = self.name_argument(self.convert(arguments[0]), "Asset")
                return Expr(f"sound.play({asset.code})", UNIT, atomic=True)
            case "lane_busy":
                converted = self._arguments(arguments, STRING)
                if converted is None or len(converted) != 1:
                    return self._wrong_arguments(name)
                return Expr(f"lane.busy({converted[0].code})", BOOL, atomic=True)
            case _:
                return self.not_converted(name, STRING, f"the built-in function '{name}' has no new form")

    def _wrong_arguments(self, name: str) -> Expr:
        return self.not_converted(f"{name}(…)", STRING, f"'{name}' is called with arguments that don't fit")

    def _rounding(self, name: str, arguments: Sequence[Expression]) -> Expr:
        if len(arguments) != 1:
            return self._wrong_arguments(name)
        argument: Final = arguments[0]
        if name == "floor" and isinstance(argument, BinaryOperationExpression):
            # `floor(a / b)` with whole numbers is the new `a / b` (it rounds down); `floor(random(a, b))` with whole
            # numbers is `random.int(a, b - 1)`.
            if argument.operator == BinaryOperator.DIVIDE:
                left, right = self.convert(argument.left), self.convert(argument.right)
                if left.type == INT and right.type == INT:
                    return Expr(f"{paren(left)} / {paren(right)}", INT)
        if name == "floor" and builtin_name_of(argument) == "random":
            calls: Final = (
                argument.arguments if isinstance(argument, BuiltinCallExpression | CallOperationExpression) else []
            )
            if len(calls) == 2:
                low, high = self.convert(calls[0]), self.convert(calls[1])
                if low.type == INT and high.type == INT:
                    below = str(int(high.number) - 1) if high.number is not None else f"{paren(high)} - 1"
                    return Expr(f"random.int({low.code}, {below})", INT, atomic=True)
        value: Final = self.coerce_number(self.convert(argument))
        if value.type == INT:
            return value
        return Expr(f"{paren(value)}.{name}()", INT, atomic=True)

    def _pow(self, arguments: Sequence[Expression]) -> Expr:
        if len(arguments) != 2:
            return self._wrong_arguments("pow")
        base: Final = self.coerce_number(self.convert(arguments[0]))
        exponent: Final = self.coerce_number(self.convert(arguments[1]))
        if base.type == INT and exponent.number is not None and exponent.number >= 0:
            return Expr(f"{paren(base)}.pow({exponent.code})", INT, atomic=True)
        first, second = self.coerce(base, FLOAT), self.coerce(exponent, FLOAT)
        return Expr(f"{paren(first)}.pow({second.code})", FLOAT, atomic=True)

    def _min_max(self, name: str, arguments: Sequence[Expression]) -> Expr:
        values: Final = [self.convert(argument) for argument in arguments]
        if not values:
            return self._wrong_arguments(name)
        if len(values) == 1 and element_of(values[0].type) is not None:
            element = element_of(values[0].type) or INT
            return Expr(f"{paren(values[0])}.{name}().unwrap()", element, atomic=True)
        numbers: Final = [self.coerce_number(value) for value in values]
        type_: Final = self.number_type(*numbers)
        converted: Final = [self.coerce(number, type_) for number in numbers]
        code = paren(converted[0])
        for other in converted[1:]:
            code += f".{name}({other.code})"
        return Expr(code, type_, atomic=len(converted) > 1 or converted[0].atomic)

    def _tts_say(self, arguments: Sequence[Expression]) -> Expr:
        if not 1 <= len(arguments) <= 2:
            return self._wrong_arguments("tts_say")
        text: Final = self.coerce(self.convert(arguments[0]), STRING)
        if len(arguments) == 1:
            return Expr(f"tts.say({text.code})", "TtsResult", atomic=True)
        language = self.convert(arguments[1])
        if language.type != "Language":
            language = self.enum_from_string(self.coerce(language, STRING), "Language", optional=True)
        return Expr(f"tts.say({text.code}, {language.code})", "TtsResult", atomic=True)

    def name_argument(self, value: Expr, type_name: str, *, optional: bool = False) -> Expr:
        """A name of a template, layer or asset: a literal stays a literal (§4.2); computed names are parsed."""
        if value.text is not None:
            return value
        text: Final = self.coerce(value, STRING)
        if optional:
            return Expr(f"parse<{type_name}>({text.code})", f"{type_name}?", atomic=True)
        return Expr(f"parse<{type_name}>({text.code}).unwrap()", type_name, atomic=True)

    def _animation(self, value: Expr, exit: bool) -> Optional[Expr]:
        """An old animation name as an `Animation`; `None` for the template's own."""
        if value.text is None:
            self.note("A computed animation name can't be converted: the template's animation is used now.")
            return None
        key: Final = value.text.strip().lower()
        if not key:
            return None
        found: Final = _ANIMATIONS.get(key)
        if found is None:
            self.note(f"There is no animation '{value.text}': the template's animation is used now.")
            return None
        side: Final = found.removeprefix("slide-")
        if side != found:
            direction = "SlideOut" if exit else "SlideIn"
            return Expr(f"Animation::{direction}(Side::{side.capitalize()})", "Animation", atomic=True)
        return Expr(f"Animation::{found.capitalize()}", "Animation", atomic=True)

    def _overlay_show(self, arguments: Sequence[Expression]) -> Expr:
        if not 1 <= len(arguments) <= 4:
            return self._wrong_arguments("overlay_show")
        template: Final = self.name_argument(self.convert(arguments[0]), "Template")
        parts: Final = [template.code]
        text: Final = None if len(arguments) < 2 else self.coerce(self.convert(arguments[1]), STRING)
        animation: Final = None if len(arguments) < 3 else self._animation(self.convert(arguments[2]), exit=False)
        layer_value: Final = None if len(arguments) < 4 else self.convert(arguments[3])
        layer: Final = (
            None
            if layer_value is None or (layer_value.text is not None and not layer_value.text.strip())
            else self.name_argument(layer_value, "Layer", optional=True)
        )
        if text is not None and (text.text != "" or animation is not None or layer is not None):
            parts.append(text.code)
        if animation is not None or layer is not None:
            if text is None or text.text == "":
                parts[1:] = ['""']
            parts.append("none" if animation is None else animation.code)
        if layer is not None:
            parts.append(layer.code)
        return Expr(f"overlay.show({', '.join(parts)})", ELEMENT, atomic=True)

    def _element(self, argument: Expression) -> Expr:
        value: Final = self.convert(argument)
        if value.type == ELEMENT:
            return value
        return self.not_converted(value.code, ELEMENT, "the overlay handle doesn't come from `overlay_show` here")

    def _overlay_hide(self, arguments: Sequence[Expression]) -> Expr:
        if not 1 <= len(arguments) <= 2:
            return self._wrong_arguments("overlay_hide")
        element: Final = self._element(arguments[0])
        animation: Final = None if len(arguments) < 2 else self._animation(self.convert(arguments[1]), exit=True)
        suffix: Final = "" if animation is None else f", {animation.code}"
        return Expr(f"overlay.hide({element.code}{suffix})", BOOL, atomic=True)

    def _overlay_wait(self, arguments: Sequence[Expression]) -> Expr:
        if not 1 <= len(arguments) <= 2:
            return self._wrong_arguments("overlay_wait")
        element: Final = self._element(arguments[0])
        if len(arguments) == 1:
            return Expr(f"overlay.wait({element.code})", BOOL, atomic=True)
        milliseconds: Final = self.coerce_number(self.convert(arguments[1]))
        if milliseconds.number is not None:
            duration = f"{round(milliseconds.number)}ms"
        elif milliseconds.type == INT:
            duration = f"1ms * {paren(milliseconds)}"
        else:
            duration = f"1ms * {paren(milliseconds)}.round()"
        return Expr(f"overlay.wait({element.code}, {duration})", BOOL, atomic=True)

    # --- The trigger's data ---

    def _redemption(self, name: str) -> Expr:
        field_name: Final = _REDEMPTION_FIELDS.get(name)
        if field_name is None or TriggerKind.REWARD not in self.context.kinds:
            return self.not_converted(name, STRING, f"'{name}' outside of a reward script")
        self.uses.redemption = True
        return Expr(f"{self.context.redemption}.{field_name}", INT if name == "redeem_cost" else STRING, atomic=True)

    def _trigger_kind(self) -> Expr:
        self.uses.trigger_kind = True
        return Expr(self.context.trigger_kind, STRING, atomic=True)

    def event_value(self, field_name: str) -> Expr:
        """An old event field: read from the payload (one event kind) or from a variable that a `match` fills."""
        kind: Final = self.context.single_event
        if kind is not None:
            value = event_field(kind, field_name, self.context.event)
            if value is None:
                self.note(f"'{kind.value}' events have no field '{field_name}': its old empty value is used.")
                return event_field_default(field_name)
            if field_name != "kind":
                self.uses.event = True
            return value
        if not any(kind.event_kind is not None for kind in self.context.kinds):
            return self.not_converted(field_name, STRING, f"the event field '{field_name}' outside of an event script")
        variable: Final = self.uses.event_fields.get(field_name) or self.context.fresh(f"event_{field_name}")
        self.uses.event_fields[field_name] = variable
        return Expr(variable, self.event_field_type(field_name), atomic=True)

    def event_field_type(self, field_name: str) -> str:
        """The type of the variable that holds an event field for several kinds."""
        old: Final = _EVENT_FIELD_TYPES[field_name]
        type_: Optional[str] = None
        for kind in self.context.kinds:
            value = event_field(kind, field_name, self.context.event)
            found = old if value is None else value.type
            type_ = found if type_ is None else join(type_, found, old)
        return type_ or old


def builtin_name(expression: CallOperationExpression | BuiltinCallExpression) -> Optional[str]:
    """The old name of the built-in function a call calls (bare, flat, namespaced or quoted); `None` for scripts."""
    if isinstance(expression, BuiltinCallExpression):
        return expression.function_name
    callee: Final = expression.callee
    if isinstance(callee, StringLiteralExpression) and callee.value in BUILTIN_FUNCTIONS:
        return callee.value
    return None


def builtin_name_of(expression: Expression) -> Optional[str]:
    if isinstance(expression, CallOperationExpression | BuiltinCallExpression):
        return builtin_name(expression)
    return None


# Built-ins that become a method without arguments: receiver type, method, result.
_SIMPLE: Final[Mapping[str, tuple[str, str, str]]] = {
    "upper": (STRING, "upper", STRING),
    "lower": (STRING, "lower", STRING),
    "trim": (STRING, "trim", STRING),
}
_TEXT_FUNCTIONS: Final[Mapping[str, tuple[str, str]]] = {
    "text_check": ("text.check", "CheckResult"),
    "text_clean": ("text.clean", STRING),
    "text_language": ("text.language", "Language"),
    "moderator_review": ("text.review", "ReviewResult"),
}
_REDEMPTION_FIELDS: Final[Mapping[str, str]] = {
    "redeem_user": "user.name",
    "redeem_user_login": "user.login",
    "redeem_input": "input",
    "redeem_input_raw": "input_raw",
    "redeem_reward": "reward",
    "redeem_cost": "cost",
}
# The old animation names (`chatbot2k.stage.animations`) and their presets.
_ANIMATIONS: Final[Mapping[str, str]] = {
    "none": "instant",
    **dict.fromkeys(("fade", "fade-in", "fade-out"), "fade"),
    **dict.fromkeys(("pop", "pop-in", "pop-out"), "pop"),
    "shake": "shake",
    **dict.fromkeys(("slide-in", "slide-out", "slide-in-left", "slide-out-left"), "slide-left"),
    **dict.fromkeys(("slide-in-right", "slide-out-right"), "slide-right"),
    **dict.fromkeys(("slide-in-top", "slide-out-top"), "slide-top"),
    **dict.fromkeys(("slide-in-bottom", "slide-out-bottom"), "slide-bottom"),
}
