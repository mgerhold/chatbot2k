"""The placeholders and condition fields of each event kind (#349), taken from the v3 payload records (spec §5.3,
`scripting.catalogue.records`, built from the payloads of `scripting.triggers`).

An alert's texts (text elements, TTS, the chat message) are written with placeholders such as `{user}` or `{bits}`;
`{{` and `}}` are literal braces, as in v3 strings. Each placeholder is a field of the event's record, by its name, so
a renamed field changes the placeholder list instead of producing broken code (a unit test pins the lists):

- `User` fields give the user's display name; `User?` fields (anonymous gifts and cheers) give the alert's
  `anonymous_name` when there is no user.
- `Int` fields give the number, `Int?` fields the number or nothing, `String` fields the text, and enum fields the
  variant's name.
- Timestamps, lists and the raw message (`message_raw`, before links and noise are removed) aren't placeholders.

Conditions compare fields too (AND only, the first variant whose conditions all hold plays):

- `Int` fields: `==`, `!=`, `<`, `<=`, `>`, `>=` with a whole number (e.g. `bits >= 100`).
- `Bool` fields: `==` or `!=` with `true`/`false` (e.g. `is_gift == true`).
- enum fields: `==` or `!=` with a variant's name (e.g. `train_type == "GoldenKappa"`).
- `is_anonymous` (events with a `User?`) and `has_message` (events with a message): flags like `Bool` fields.

Optional numbers (`streak_months`, `cumulative_gift_count`) aren't condition fields: "Convert to script" covers them.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Final
from typing import Literal
from typing import final

from chatbot2k.scripting.catalogue.records import BUILTIN_RECORDS
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.checker.types import BOOL
from chatbot2k.scripting.checker.types import INT
from chatbot2k.scripting.checker.types import STRING
from chatbot2k.scripting.checker.types import USER
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.checker.types import OptionType
from chatbot2k.scripting.checker.types import RecordType
from chatbot2k.scripting.checker.types import Type
from chatbot2k.twitch_events.models import TwitchEventKind


@final
class PlaceholderKind(StrEnum):
    USER = "user"
    OPTIONAL_USER = "optional_user"
    NUMBER = "number"
    OPTIONAL_NUMBER = "optional_number"
    TEXT = "text"
    CHOICE = "choice"


@final
@dataclass(frozen=True, kw_only=True)
class Placeholder:
    """`{name}` in an alert's texts: the event record's field `name`."""

    name: str
    kind: PlaceholderKind
    description: str


@final
class ConditionKind(StrEnum):
    NUMBER = "number"
    FLAG = "flag"
    CHOICE = "choice"


type ConditionOperator = Literal["==", "!=", "<", "<=", ">", ">="]

NUMBER_OPERATORS: Final[tuple[ConditionOperator, ...]] = ("==", "!=", "<", "<=", ">", ">=")
EQUALITY_OPERATORS: Final[tuple[ConditionOperator, ...]] = ("==", "!=")

# The derived flags (not record fields).
IS_ANONYMOUS: Final = "is_anonymous"
HAS_MESSAGE: Final = "has_message"


@final
@dataclass(frozen=True, kw_only=True)
class ConditionField:
    """A field a variant's conditions can compare. `field`: the record's field it is about (`user` for
    `is_anonymous`, `message` for `has_message`); `choices`: the variant names of an enum field."""

    name: str
    kind: ConditionKind
    description: str
    field: str
    choices: tuple[str, ...] = ()

    @property
    def operators(self) -> tuple[ConditionOperator, ...]:
        return NUMBER_OPERATORS if self.kind == ConditionKind.NUMBER else EQUALITY_OPERATORS


# What each record field means, for the editor's lists and the assistant's tools. A field without a description fails
# a unit test, so a new payload field gets one.
FIELD_DESCRIPTIONS: Final[Mapping[str, str]] = {
    "user": (
        "The display name of the viewer the event is about: the subscriber (for a gifted sub: its recipient), the "
        + "gifter, the cheerer, the raiding broadcaster or the follower."
    ),
    "tier": "The sub's tier: 1, 2 or 3.",
    "is_gift": (
        "Whether the sub was gifted. Each gifted sub comes as a Sub event for its recipient; the gifter gets one "
        + "Gift subs event for the whole gift."
    ),
    "message": "The message the viewer wrote with it (links and noise removed; may be empty).",
    "months": "How many months the viewer has been subscribed in total (not necessarily in a row).",
    "streak_months": "How many months in a row the viewer has been subscribed (only if they share it).",
    "duration_months": "How many months the viewer paid for at once (e.g. 3 for a 3-month sub).",
    "gift_count": "How many subs were gifted this time, in this gift.",
    "cumulative_gift_count": (
        "How many subs the gifter has gifted in this channel in total, this gift included. Twitch only sends it when "
        + "the gift isn't anonymous."
    ),
    "bits": "How many bits were cheered this time.",
    "viewers": "How many viewers came along with the raid.",
    "level": "The hype train's current level.",
    "points": "The hype train's points so far, in total.",
    "progress": "The points in the current level so far.",
    "goal": "The points the current level needs to be completed.",
    "all_time_high_level": "The highest level a hype train of the channel has ever reached.",
    "all_time_high_points": "The most points a hype train of the channel has ever reached.",
    "train_type": "The kind of hype train (e.g. a regular or a golden Kappa train).",
    "is_shared_train": "Whether the hype train is shared with other channels.",
    "stream_type": "The kind of stream (e.g. live).",
}

_ANONYMOUS_DESCRIPTION: Final = "Whether the viewer is anonymous (e.g. an anonymous gift or cheer)."
_HAS_MESSAGE_DESCRIPTION: Final = "Whether the viewer wrote a message with it."
# Fields that are neither placeholders nor conditions (the raw message may contain links).
_SKIPPED_FIELDS: Final = frozenset({"message_raw"})


def event_record(event: TwitchEventKind) -> RecordType:
    """The v3 payload record of an event kind (`CheerEvent`, …)."""
    payload: Final = TriggerKind.for_event(event).payload
    if payload is None:
        raise AssertionError("every event kind has a record")
    return BUILTIN_RECORDS[payload[1]]


def _placeholder_kind(type_: Type) -> PlaceholderKind | None:
    match type_:
        case RecordType() if type_ is USER:
            return PlaceholderKind.USER
        case OptionType(inner=inner) if inner is USER:
            return PlaceholderKind.OPTIONAL_USER
        case OptionType(inner=inner) if inner == INT:
            return PlaceholderKind.OPTIONAL_NUMBER
        case EnumType():
            return PlaceholderKind.CHOICE
        case _ if type_ == INT:
            return PlaceholderKind.NUMBER
        case _ if type_ == STRING:
            return PlaceholderKind.TEXT
        case _:
            return None


def _build_placeholders(event: TwitchEventKind) -> tuple[Placeholder, ...]:
    placeholders: Final[list[Placeholder]] = []
    for field in event_record(event).fields:
        kind = _placeholder_kind(field.type)
        if kind is None or field.name in _SKIPPED_FIELDS:
            continue
        placeholders.append(Placeholder(name=field.name, kind=kind, description=FIELD_DESCRIPTIONS[field.name]))
    return tuple(placeholders)


def _condition_field(name: str, type_: Type) -> ConditionField | None:
    if type_ == INT:
        return ConditionField(name=name, kind=ConditionKind.NUMBER, description=FIELD_DESCRIPTIONS[name], field=name)
    if type_ == BOOL:
        return ConditionField(name=name, kind=ConditionKind.FLAG, description=FIELD_DESCRIPTIONS[name], field=name)
    if isinstance(type_, EnumType):
        choices: Final = tuple(variant.name for variant in type_.variants)
        description: Final = FIELD_DESCRIPTIONS[name]
        return ConditionField(
            name=name, kind=ConditionKind.CHOICE, description=description, field=name, choices=choices
        )
    if isinstance(type_, OptionType) and type_.inner is USER:
        return ConditionField(
            name=IS_ANONYMOUS, kind=ConditionKind.FLAG, description=_ANONYMOUS_DESCRIPTION, field=name
        )
    if type_ == STRING and name == "message":
        return ConditionField(
            name=HAS_MESSAGE, kind=ConditionKind.FLAG, description=_HAS_MESSAGE_DESCRIPTION, field=name
        )
    return None


def _build_condition_fields(event: TwitchEventKind) -> tuple[ConditionField, ...]:
    fields: Final = (
        _condition_field(field.name, field.type)
        for field in event_record(event).fields
        if field.name not in _SKIPPED_FIELDS
    )
    return tuple(field for field in fields if field is not None)


_PLACEHOLDERS: Final = {event: _build_placeholders(event) for event in TwitchEventKind}
_CONDITION_FIELDS: Final = {event: _build_condition_fields(event) for event in TwitchEventKind}


def placeholders(event: TwitchEventKind) -> tuple[Placeholder, ...]:
    """The placeholders of an event kind, in the order of its record's fields."""
    return _PLACEHOLDERS[event]


def condition_fields(event: TwitchEventKind) -> tuple[ConditionField, ...]:
    """The fields a variant's conditions can compare for an event kind."""
    return _CONDITION_FIELDS[event]


def find_condition_field(event: TwitchEventKind, name: str) -> ConditionField | None:
    return next((field for field in _CONDITION_FIELDS[event] if field.name == name), None)


def has_message(event: TwitchEventKind) -> bool:
    """Whether the event carries a user's message (for TTS "only with a message")."""
    return any(placeholder.name == "message" for placeholder in _PLACEHOLDERS[event])


# --- Texts with placeholders ---


@final
@dataclass(frozen=True)
class TextLiteral:
    """A piece of literal text (`{{`/`}}` already turned into single braces)."""

    text: str


@final
@dataclass(frozen=True)
class PlaceholderRef:
    name: str


type TextPart = TextLiteral | PlaceholderRef

_TOKEN: Final = re.compile(r"\{\{|\}\}|\{([^{}]*)\}|[{}]")


@final
class PlaceholderError(ValueError):
    """A text whose placeholders can't be used, with a message for the author."""


def parse_text(text: str) -> tuple[TextPart, ...]:
    """Splits a text into literal pieces and placeholders. Raises `PlaceholderError` for a single `{` or `}` that
    isn't part of a placeholder, or an empty or malformed placeholder name."""
    parts: Final[list[TextPart]] = []
    literal: Final[list[str]] = []
    position = 0
    for match in _TOKEN.finditer(text):
        literal.append(text[position : match.start()])
        position = match.end()
        piece = match.group(0)
        if piece == "{{":
            literal.append("{")
        elif piece == "}}":
            literal.append("}")
        elif piece in ("{", "}"):
            raise PlaceholderError(f"A single '{piece}' needs to be written '{piece}{piece}'.")
        else:
            name = match.group(1).strip()
            if re.fullmatch(r"[a-z_][a-z0-9_]*", name) is None:
                raise PlaceholderError(f"'{piece}' isn't a placeholder (write '{{{{' for a literal brace).")
            if "".join(literal):
                parts.append(TextLiteral("".join(literal)))
            literal.clear()
            parts.append(PlaceholderRef(name))
    literal.append(text[position:])
    rest: Final = "".join(literal)
    if rest:
        parts.append(TextLiteral(rest))
    return tuple(parts)


def check_text(text: str, event: TwitchEventKind) -> None:
    """Raises `PlaceholderError` if the text is malformed or uses a placeholder the event doesn't have."""
    known: Final = {placeholder.name for placeholder in _PLACEHOLDERS[event]}
    for part in parse_text(text):
        if isinstance(part, PlaceholderRef) and part.name not in known:
            names = ", ".join(f"{{{name}}}" for name in sorted(known)) or "none"
            raise PlaceholderError(f"The event '{event.value}' has no placeholder {{{part.name}}} (it has: {names}).")


def used_placeholders(text: str) -> frozenset[str]:
    """The placeholder names a (well-formed) text uses."""
    return frozenset(part.name for part in parse_text(text) if isinstance(part, PlaceholderRef))
