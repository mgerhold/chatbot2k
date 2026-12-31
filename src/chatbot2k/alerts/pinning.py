"""Pinning a variant for the alert editor's canvas (#661, #349; design draft §6.1): test event values that make the
selected variant play, so it can always be edited on the canvas.

The variants' conditions are fixed comparisons on the event's fields, combined with AND, checked top to bottom; the
first variant that matches plays (decision 4 of 2026-12-27). So the selected variant plays for values that match all of
its conditions and, for every variant above it, miss at least one of that one's conditions. `pin_test_values` looks for
such values among a few candidates per field (the value in the form, and each threshold a condition compares with, one
above and one below it), keeping the form's values where it can. A variant below one without conditions, or whose
conditions contradict each other or those above it (e.g. "bits ≥ 100" under "bits ≥ 50"), can't be pinned: the result
says why.

The values are the fake event form's (`chatbot2k.fake_events.FAKE_EVENT_FIELDS`), as it sends them: numbers and choices
as text, a checked checkbox as "on".
"""

import itertools
import re
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.alerts.document import AlertDocument
from chatbot2k.alerts.document import Condition
from chatbot2k.alerts.document import Variant
from chatbot2k.alerts.placeholders import HAS_MESSAGE
from chatbot2k.alerts.placeholders import ConditionField
from chatbot2k.alerts.placeholders import ConditionKind
from chatbot2k.alerts.placeholders import find_condition_field
from chatbot2k.fake_events import FAKE_EVENT_FIELDS
from chatbot2k.fake_events import FakeEventField
from chatbot2k.fake_events import FieldInput
from chatbot2k.fake_events import fake_event_defaults

# The viewer's text for "has a message", if the form's is empty.
PINNED_MESSAGE: Final = "Hello!"
# How many combinations of candidates are tried at most (the forms have a handful of fields).
_MAX_TRIES: Final = 100_000

type Value = bool | int | str


@final
@dataclass(frozen=True, kw_only=True)
class PinResult:
    """`values`: the form's values that make the variant play (only the fields the conditions look at; `None`: there
    are none); `problem`: why there are none; `changed`: the form fields whose values changed."""

    values: Optional[dict[str, str]] = None
    problem: Optional[str] = None
    changed: tuple[str, ...] = ()


def _snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


@final
class _Field:
    """A condition field with the form field it's entered in, and how values convert between the two."""

    def __init__(self, condition_field: ConditionField, form_field: FakeEventField) -> None:
        self.condition_field: Final = condition_field
        self.form_field: Final = form_field

    @property
    def name(self) -> str:
        return self.condition_field.name

    def read(self, values: Mapping[str, str]) -> Value:
        """The field's value as the conditions compare it, from the form's values (or the form's default)."""
        text: Final = values.get(self.form_field.name, self.form_field.default)
        match self.condition_field.kind:
            case ConditionKind.FLAG if self.name == HAS_MESSAGE:
                return bool(text.strip())
            case ConditionKind.FLAG:
                return bool(text)
            case ConditionKind.NUMBER:
                try:
                    return int(text.strip())
                except ValueError:
                    return int(self.form_field.default or self.form_field.minimum)
            case ConditionKind.CHOICE:
                return next(
                    (choice for choice in self.condition_field.choices if _snake(choice) == text),
                    self.condition_field.choices[0],
                )

    def write(self, value: Value, values: Mapping[str, str]) -> str:
        """The form's text for `value` (a message is kept if it has one)."""
        match self.condition_field.kind:
            case ConditionKind.FLAG if self.name == HAS_MESSAGE:
                current: Final = values.get(self.form_field.name, self.form_field.default)
                if not value:
                    return ""
                return current if current.strip() else PINNED_MESSAGE
            case ConditionKind.FLAG:
                return "on" if value else ""
            case ConditionKind.CHOICE:
                return _snake(str(value))
            case _:
                return str(value)

    def candidates(self, current: Value, thresholds: Sequence[int]) -> list[Value]:
        """The values to try, the current one first."""
        match self.condition_field.kind:
            case ConditionKind.FLAG:
                return [current, not current]
            case ConditionKind.CHOICE:
                return [current, *(choice for choice in self.condition_field.choices if choice != current)]
            case ConditionKind.NUMBER:
                found: list[Value] = [current]
                for threshold in thresholds:
                    found.extend((threshold, threshold + 1, threshold - 1))
                allowed: Final = (
                    {int(choice) for choice, _ in self.form_field.choices}
                    if self.form_field.input is FieldInput.CHOICE
                    else None
                )
                return list(
                    dict.fromkeys(
                        value
                        for value in found
                        if isinstance(value, int)
                        and value >= self.form_field.minimum
                        and (allowed is None or value in allowed)
                    )
                )


def _holds(condition: Condition, value: Value) -> bool:
    expected: Final = condition.value
    match condition.op:
        case "==":
            return value == expected
        case "!=":
            return value != expected
        case _:
            if not isinstance(value, int) or not isinstance(expected, int):
                return False
            match condition.op:
                case "<":
                    return value < expected
                case "<=":
                    return value <= expected
                case ">":
                    return value > expected
                case _:
                    return value >= expected


def _matches(variant: Variant, values: Mapping[str, Value]) -> bool:
    return all(_holds(condition, values[condition.field]) for condition in variant.when)


def pin_test_values(document: AlertDocument, variant_id: str, values: Mapping[str, str]) -> PinResult:
    """Test event values (starting from the form's `values`) for which the variant `variant_id` plays."""
    variants: Final = document.variants
    index: Final = next((index for index, variant in enumerate(variants) if variant.id == variant_id), None)
    if index is None:
        return PinResult(problem="This variant doesn't exist (any more).")
    target: Final = variants[index]
    above: Final = variants[:index]
    catch_all: Final = next((variant for variant in above if not variant.when), None)
    if catch_all is not None:
        return PinResult(
            problem=f"“{target.label}” never plays: “{catch_all.label}” above it has no conditions and gets every "
            + "event."
        )
    form_fields: Final = {form_field.name: form_field for form_field in FAKE_EVENT_FIELDS[document.event]}
    fields: dict[str, _Field] = {}
    thresholds: dict[str, list[int]] = {}
    for variant in (target, *above):
        for condition in variant.when:
            condition_field = find_condition_field(document.event, condition.field)
            if condition_field is None:
                return PinResult(problem=f"The test event has no field for the condition on {condition.field}.")
            form_field = form_fields.get(
                condition_field.field if condition_field.name == HAS_MESSAGE else condition.field
            )
            if form_field is None:
                return PinResult(problem=f"The test event has no field for the condition on {condition.field}.")
            fields.setdefault(condition.field, _Field(condition_field, form_field))
            if isinstance(condition.value, int) and not isinstance(condition.value, bool):
                thresholds.setdefault(condition.field, []).append(condition.value)
    filled: Final = {**fake_event_defaults(document.event), **values}
    current: Final = {name: item.read(filled) for name, item in fields.items()}
    names: Final = list(fields)
    choices: Final = [fields[name].candidates(current[name], thresholds.get(name, [])) for name in names]
    for tries, combination in enumerate(itertools.product(*choices)):
        if tries >= _MAX_TRIES:
            break
        candidate = dict(zip(names, combination, strict=True))
        if _matches(target, candidate) and not any(_matches(variant, candidate) for variant in above):
            written = {fields[name].form_field.name: fields[name].write(candidate[name], filled) for name in names}
            changed = tuple(name for name, text in written.items() if text != filled.get(name, ""))
            return PinResult(values=written, changed=changed)
    return PinResult(
        problem=f"No test event makes “{target.label}” play: its conditions contradict each other or those of the "
        + "variants above it."
    )
