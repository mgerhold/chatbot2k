"""The alert editor's forms (#349, A7): what the htmx forms of `/admin/alerts/{id}` send, turned into operations.

Every form of the editor posts one operation (`/admin/alerts/{id}/operations/{op}`) with the draft's revision it was
rendered from (`base_revision`) and the selected variant and element. `operation_args` turns the form's fields into
the operation's arguments, which the operation's own model then checks (`alerts.operations`). The element's style
fields are described once (`PROP_FIELDS`): the template renders the properties form from them, and
`element_props` reads them back, sending only what changed, so the history says what was changed.
"""

import json
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from typing import Final
from typing import Literal
from typing import Optional
from typing import cast
from typing import final

from chatbot2k.alerts.document import AlertDocument
from chatbot2k.alerts.document import AlertElement
from chatbot2k.alerts.document import Variant
from chatbot2k.alerts.document import walk_elements
from chatbot2k.alerts.operations import OperationError
from chatbot2k.alerts.placeholders import ConditionKind
from chatbot2k.alerts.placeholders import find_condition_field
from chatbot2k.stage.assets import AssetKind

type FormValues = Mapping[str, Sequence[str]]
type PropInput = Literal["number", "color", "optional_color", "text", "textarea", "checkbox", "select", "asset", "font"]

_MEDIA_KINDS: Final[Mapping[str, AssetKind]] = {
    "image": AssetKind.IMAGE,
    "gif": AssetKind.GIF,
    "video": AssetKind.VIDEO,
}
# The kinds of elements the editor adds, with their labels.
ELEMENT_KINDS: Final = (
    ("text", "Text"),
    ("rect", "Box"),
    ("image", "Image"),
    ("gif", "Animated image"),
    ("video", "Video"),
    ("group", "Group"),
)
ALL_KINDS: Final = frozenset(kind for kind, _ in ELEMENT_KINDS)
_SIZED: Final = frozenset({"image", "gif", "video"})


@final
@dataclass(frozen=True, kw_only=True)
class PropField:
    """A style field of an element (a field of its template node). `optional`: a number field that may be empty
    (`None`); `choices`: (value, label) of a select."""

    name: str
    label: str
    input: PropInput
    kinds: frozenset[str]
    step: Optional[str] = None
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    optional: bool = False
    choices: tuple[tuple[str, str], ...] = ()
    help: Optional[str] = None


PROP_FIELDS: Final = (
    PropField(name="text", label="Text", input="textarea", kinds=frozenset({"text"})),
    PropField(name="asset", label="Asset", input="asset", kinds=_SIZED),
    PropField(name="font", label="Font", input="font", kinds=frozenset({"text"})),
    PropField(
        name="font_size", label="Size", input="number", kinds=frozenset({"text"}), step="1", minimum=4, maximum=500
    ),
    PropField(
        name="font_weight",
        label="Weight",
        input="select",
        kinds=frozenset({"text"}),
        choices=(("400", "Regular"), ("500", "Medium"), ("600", "Semibold"), ("700", "Bold"), ("800", "Extra bold")),
    ),
    PropField(
        name="align",
        label="Alignment",
        input="select",
        kinds=frozenset({"text"}),
        choices=(("left", "Left"), ("center", "Center"), ("right", "Right")),
    ),
    PropField(
        name="max_width",
        label="Wrap width",
        input="number",
        kinds=frozenset({"text"}),
        step="1",
        minimum=1,
        optional=True,
        help="Empty: no wrapping. With “Shrink to fit”: the box's width.",
    ),
    PropField(
        name="fit",
        label="Fit",
        input="select",
        kinds=frozenset({"text"}),
        choices=(("none", "Fixed size"), ("shrink", "Shrink to fit the box")),
        help="Shrink to fit: a long text gets smaller, down to the smallest size, then it's cut off with “…”.",
    ),
    PropField(
        name="max_height",
        label="Box height",
        input="number",
        kinds=frozenset({"text"}),
        step="1",
        minimum=1,
        optional=True,
        help="Only with “Shrink to fit”.",
    ),
    PropField(
        name="min_font_size",
        label="Smallest size",
        input="number",
        kinds=frozenset({"text"}),
        step="1",
        minimum=4,
        maximum=500,
        help="Only with “Shrink to fit”.",
    ),
    PropField(name="width", label="Width", input="number", kinds=frozenset({"rect"}), step="1", minimum=1),
    PropField(name="height", label="Height", input="number", kinds=frozenset({"rect"}), step="1", minimum=1),
    PropField(
        name="width",
        label="Width",
        input="number",
        kinds=_SIZED,
        step="1",
        minimum=1,
        optional=True,
        help="Empty: the file's own size.",
    ),
    PropField(
        name="height",
        label="Height",
        input="number",
        kinds=_SIZED,
        step="1",
        minimum=1,
        optional=True,
        help="Empty: the file's own size.",
    ),
    PropField(name="radius", label="Corner radius", input="number", kinds=frozenset({"rect"}), step="1", minimum=0),
    PropField(name="fill", label="Color", input="color", kinds=frozenset({"text", "rect"})),
    PropField(
        name="fill_alpha",
        label="Fill opacity",
        input="number",
        kinds=frozenset({"rect"}),
        step="0.05",
        minimum=0,
        maximum=1,
    ),
    PropField(name="stroke", label="Outline", input="optional_color", kinds=frozenset({"text", "rect"})),
    PropField(
        name="stroke_width",
        label="Outline width",
        input="number",
        kinds=frozenset({"text", "rect"}),
        step="1",
        minimum=0,
    ),
    PropField(name="shadow", label="Shadow", input="checkbox", kinds=frozenset({"text"})),
    PropField(name="x", label="X", input="number", kinds=ALL_KINDS, step="1"),
    PropField(name="y", label="Y", input="number", kinds=ALL_KINDS, step="1"),
    PropField(
        name="anchor_x",
        label="Anchor X",
        input="number",
        kinds=frozenset({"text", *_SIZED}),
        step="0.05",
        minimum=0,
        maximum=1,
        help="0: left edge, 0.5: center, 1: right edge.",
    ),
    PropField(
        name="anchor_y",
        label="Anchor Y",
        input="number",
        kinds=frozenset({"text", *_SIZED}),
        step="0.05",
        minimum=0,
        maximum=1,
        help="0: top edge, 0.5: center, 1: bottom edge.",
    ),
    PropField(name="scale", label="Scale", input="number", kinds=ALL_KINDS, step="0.05", minimum=0.05, maximum=20),
    PropField(
        name="rotation", label="Rotation (°)", input="number", kinds=ALL_KINDS, step="1", minimum=-360, maximum=360
    ),
    PropField(name="alpha", label="Opacity", input="number", kinds=ALL_KINDS, step="0.05", minimum=0, maximum=1),
    PropField(
        name="speed", label="Speed", input="number", kinds=frozenset({"gif"}), step="0.1", minimum=0.1, maximum=10
    ),
    PropField(name="loop", label="Loop", input="checkbox", kinds=frozenset({"gif", "video"})),
    PropField(
        name="volume", label="Volume", input="number", kinds=frozenset({"video"}), step="0.05", minimum=0, maximum=1
    ),
)


def prop_fields(kind: str) -> list[PropField]:
    return [field for field in PROP_FIELDS if kind in field.kinds]


def media_kind(element_kind: str) -> Optional[AssetKind]:
    return _MEDIA_KINDS.get(element_kind)


# --- Reading form values ---


def _value(form: FormValues, name: str, default: str = "") -> str:
    values: Final = form.get(name)
    return values[-1].strip() if values else default


def _optional(form: FormValues, name: str) -> Optional[str]:
    return _value(form, name) or None


def _checked(form: FormValues, name: str) -> bool:
    return any(value for value in form.get(name, []))


def _number(form: FormValues, name: str, label: str) -> float:
    text: Final = _value(form, name)
    try:
        return float(text)
    except ValueError:
        raise OperationError(f"{label}: enter a number.") from None


def _integer(form: FormValues, name: str, label: str) -> int:
    text: Final = _value(form, name)
    try:
        return int(text)
    except ValueError:
        raise OperationError(f"{label}: enter a whole number.") from None


def _ms(form: FormValues, name: str, label: str) -> int:
    """A time entered in seconds, as milliseconds."""
    return round(_number(form, name, label) * 1000)


def _percent(form: FormValues, name: str, label: str) -> float:
    return _number(form, name, label) / 100


# --- The selection ---


def selected_variant(document: AlertDocument, variant_id: Optional[str]) -> Variant:
    """The selected variant: the one named, or the first."""
    return next((variant for variant in document.variants if variant.id == variant_id), document.variants[0])


def selected_element(variant: Variant, element_id: Optional[str]) -> Optional[AlertElement]:
    return next((element for element in walk_elements(variant.scene.elements) if element.id == element_id), None)


@final
@dataclass(frozen=True, kw_only=True)
class _Place:
    parent: Optional[str]
    index: int
    siblings: int


def _places(elements: list[AlertElement], parent: Optional[str] = None) -> dict[str, _Place]:
    found: Final[dict[str, _Place]] = {}
    for index, element in enumerate(elements):
        found[element.id] = _Place(parent=parent, index=index, siblings=len(elements))
        found.update(_places(element.children, element.id))
    return found


def _children(variant: Variant, parent: Optional[str]) -> list[AlertElement]:
    if parent is None:
        return variant.scene.elements
    group: Final = selected_element(variant, parent)
    return [] if group is None else group.children


# --- Form fields → operation arguments ---


def _variant_id(form: FormValues) -> str:
    return _value(form, "variant")


def _element_id(form: FormValues) -> str:
    return _value(form, "element")


def _conditions(form: FormValues, document: AlertDocument) -> dict[str, Any]:
    """The conditions form: one row per condition (`field`, `op`, `value`), a row's remove button (`remove`: its
    index) and the field of a new condition (`add_field`, with the add button `add`)."""
    fields: Final = form.get("field", [])
    operators: Final = form.get("op", [])
    values: Final = form.get("value", [])
    removed: Final = _value(form, "remove")
    when: Final[list[dict[str, object]]] = []
    for index, name in enumerate(fields):
        if removed == str(index):
            continue
        op = operators[index] if index < len(operators) else "=="
        text = values[index].strip() if index < len(values) else ""
        when.append({"field": name, "op": op, "value": _condition_value(document, name, text)})
    if _checked(form, "add"):
        name = _value(form, "add_field")
        field = find_condition_field(document.event, name)
        if field is None:
            raise OperationError("Choose a field for the new condition.")
        match field.kind:
            case ConditionKind.NUMBER:
                default: object = 1
                op = ">="
            case ConditionKind.FLAG:
                default, op = True, "=="
            case ConditionKind.CHOICE:
                default, op = field.choices[0] if field.choices else "", "=="
        when.append({"field": name, "op": op, "value": default})
    return {"variant": _variant_id(form), "when": when}


def _condition_value(document: AlertDocument, name: str, text: str) -> object:
    field: Final = find_condition_field(document.event, name)
    if field is None:
        return text
    match field.kind:
        case ConditionKind.NUMBER:
            try:
                return int(text)
            except ValueError:
                raise OperationError(f"'{name}': enter a whole number.") from None
        case ConditionKind.FLAG:
            return text == "true"
        case ConditionKind.CHOICE:
            return text


def element_props(form: FormValues, element: AlertElement) -> dict[str, Any]:
    """The style fields of the properties form that differ from the element's node. Only the fields the form has are
    read: each is listed in `present` (an unchecked checkbox sends nothing)."""
    current: Final = element.node.model_dump()
    present: Final = set(form.get("present", []))
    props: Final[dict[str, Any]] = {}
    for field in prop_fields(element.kind):
        if field.name not in present:
            continue
        value: object
        match field.input:
            case "number":
                if field.optional and not _value(form, field.name):
                    value = None
                else:
                    value = _number(form, field.name, field.label)
            case "checkbox":
                value = _checked(form, field.name)
            case "optional_color":
                value = _value(form, field.name).lower() if _checked(form, f"{field.name}_on") else None
            case "color":
                value = _value(form, field.name).lower()
            case "textarea":
                # Line breaks as the browser sends them (`\r\n`) become `\n`; spaces at the ends stay.
                values = form.get(field.name)
                value = (values[-1] if values else "").replace("\r\n", "\n")
            case _:
                value = _value(form, field.name)
        old = current.get(field.name)
        if isinstance(old, str) and field.input in ("color", "optional_color"):
            old = old.lower()
        if value != old:
            props[field.name] = value
    if props.get("fit") == "shrink":
        _complete_box(props, current)
    _anchor_to_alignment(props, current)
    return props


# The horizontal anchor of a text for its alignment (#695): a centered text grows to both sides as its length changes,
# so it stays centered on its position.
ALIGNMENT_ANCHORS: Final = {"left": 0.0, "center": 0.5, "right": 1.0}


def _anchor_to_alignment(props: dict[str, Any], current: Mapping[str, Any]) -> None:
    """A text whose alignment changes gets the matching horizontal anchor, unless the form changes the anchor, too.
    (The editor's canvas moves its position along, so that it stays where it was, see `alert-editor.js`.)"""
    align: Final = props.get("align")
    if align not in ALIGNMENT_ANCHORS or "anchor_x" in props:
        return
    anchor: Final = ALIGNMENT_ANCHORS[align]
    if current.get("anchor_x") != anchor:
        props["anchor_x"] = anchor


# The box a text gets when it's switched to "Shrink to fit" without one (#622), so that the switch alone is valid.
_DEFAULT_BOX_WIDTH: Final = 600.0
_DEFAULT_BOX_HEIGHT: Final = 200.0


def _complete_box(props: dict[str, Any], current: Mapping[str, Any]) -> None:
    """Fills in what a text switched to "Shrink to fit" still lacks: a box, and a smallest size not above its size."""
    merged: Final = {**current, **props}
    if merged.get("max_width") is None:
        props["max_width"] = _DEFAULT_BOX_WIDTH
    if merged.get("max_height") is None:
        props["max_height"] = _DEFAULT_BOX_HEIGHT
    font_size: Final = merged.get("font_size")
    min_font_size: Final = merged.get("min_font_size")
    if isinstance(font_size, float | int) and isinstance(min_font_size, float | int) and min_font_size > font_size:
        props["min_font_size"] = font_size


def _default_props(kind: str, form: FormValues, assets: Mapping[AssetKind, list[str]]) -> dict[str, Any]:
    asset_kind: Final = media_kind(kind)
    if asset_kind is None:
        return {}
    choices: Final = assets.get(asset_kind, [])
    if not choices:
        raise OperationError(f"There is no {asset_kind.value} asset yet: upload one on the Assets page first.")
    return {"asset": choices[0]}


def _reorder(form: FormValues, document: AlertDocument) -> dict[str, Any]:
    """Up and down in the element's group (`direction`), to a `position` in `parent` (dragged in the tree), or into
    another group (`parent`; empty: the top level)."""
    variant: Final = selected_variant(document, _variant_id(form))
    element_id: Final = _element_id(form)
    place: Final = _places(variant.scene.elements).get(element_id)
    if place is None:
        raise OperationError(f"Variant '{variant.label}' has no element '{element_id}'.")
    if _value(form, "position"):
        # Dragged in the structure tree (#678): to a position among its group's elements (in drawing order).
        return {
            "variant": variant.id,
            "element": element_id,
            "parent": _optional(form, "parent"),
            "position": _integer(form, "position", "Position"),
        }
    direction: Final = _value(form, "direction")
    if direction:
        position = place.index + (-1 if direction == "up" else 1)
        return {"variant": variant.id, "element": element_id, "parent": place.parent, "position": max(0, position)}
    parent: Final = _optional(form, "parent")
    others: Final = [child for child in _children(variant, parent) if child.id != element_id]
    return {"variant": variant.id, "element": element_id, "parent": parent, "position": len(others)}


def _motion(form: FormValues) -> dict[str, Any]:
    preset: Final = _value(form, "preset")
    clip: Final = (
        None
        if not preset
        else {
            "preset": preset,
            "at_ms": _ms(form, "at", "Start"),
            "duration_ms": _ms(form, "duration", "Duration"),
            "easing": _optional(form, "easing"),
        }
    )
    return {"variant": _variant_id(form), "element": _element_id(form), "phase": _value(form, "phase"), "clip": clip}


def _tween(form: FormValues) -> dict[str, Any]:
    return {
        "property": _value(form, "property"),
        "to": _number(form, "to", "To"),
        "at_ms": _ms(form, "at", "Start"),
        "duration_ms": _ms(form, "duration", "Duration"),
        "easing": _value(form, "easing", "linear"),
        "yoyo": _checked(form, "yoyo"),
    }


def _sound(form: FormValues) -> dict[str, Any]:
    return {
        "variant": _variant_id(form),
        "asset": _value(form, "asset"),
        "name": _optional(form, "name"),
        "volume": _percent(form, "volume", "Volume"),
    }


def _speech(form: FormValues) -> dict[str, Any]:
    return {
        "variant": _variant_id(form),
        "text": _value(form, "text"),
        "name": _optional(form, "name"),
        "only_with_message": _checked(form, "only_with_message"),
        "language": _optional(form, "language"),
        "volume": _percent(form, "volume", "Volume") if _value(form, "volume") else 1.0,
    }


def _start(form: FormValues) -> dict[str, Any]:
    """`mode` "at" with `at` (seconds), or "after" with `after` ("<item>:end" or "<item>:entered") and `offset`
    (seconds)."""
    if _value(form, "mode") == "after":
        item, _, edge = _value(form, "after").partition(":")
        if not item:
            raise OperationError("Choose the item it starts after.")
        start: dict[str, object] = {
            "mode": "after",
            "item": item,
            "edge": edge or "end",
            "offset_ms": _ms(form, "offset", "Offset") if _value(form, "offset") else 0,
        }
    else:
        start = {"mode": "at", "at_ms": _ms(form, "at", "Start")}
    return {"variant": _variant_id(form), "item": _value(form, "item"), "start": start}


def _repeat(form: FormValues) -> dict[str, Any]:
    """`plays` "forever" or "count" (with `repeat`), and `lifetime` "own" or "keep_last_frame"."""
    counted: Final = _value(form, "plays") == "count"
    return {
        "variant": _variant_id(form),
        "element": _element_id(form),
        "repeat": (_integer(form, "repeat", "Times") if _value(form, "repeat") else 1) if counted else None,
        "keep_last_frame": counted and _value(form, "lifetime") == "keep_last_frame",
    }


def _starts(form: FormValues) -> dict[str, int]:
    """The items' current start times (ms) that a removal keeps for what followed the removed item, as the editor's
    preview shows them (a JSON object in `starts`; missing or broken: none)."""
    try:
        parsed: Final[object] = json.loads(_value(form, "starts") or "{}")
    except ValueError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    entries: Final = cast(dict[object, object], parsed)
    return {
        str(key): round(value)
        for key, value in entries.items()
        if isinstance(value, int | float) and not isinstance(value, bool)
    }


def _hold(form: FormValues) -> dict[str, Any]:
    if _value(form, "mode") == "until_last":
        hold: dict[str, object] = {"mode": "until_last", "min_ms": _ms(form, "min_seconds", "At least")}
    else:
        hold = {"mode": "fixed", "ms": _ms(form, "seconds", "Duration")}
    return {"variant": _variant_id(form), "hold": hold}


type _Parser = Callable[[FormValues, AlertDocument, Mapping[AssetKind, list[str]]], dict[str, Any]]

_PARSERS: Final[Mapping[str, _Parser]] = {
    "rename_alert": lambda form, document, assets: {"name": _value(form, "name")},
    "set_lane": lambda form, document, assets: {"lane": _value(form, "lane"), "run_mode": _value(form, "run_mode")},
    "set_layer": lambda form, document, assets: {"layer": _optional(form, "layer")},
    "set_anonymous_name": lambda form, document, assets: {"text": _value(form, "text")},
    "add_variant": lambda form, document, assets: {"copy_from": _optional(form, "copy_from")},
    "remove_variant": lambda form, document, assets: {"variant": _variant_id(form)},
    "move_variant": lambda form, document, assets: {
        "variant": _variant_id(form),
        "position": _integer(form, "position", "Position"),
    },
    "rename_variant": lambda form, document, assets: {"variant": _variant_id(form), "label": _value(form, "label")},
    "set_plays": lambda form, document, assets: {"variant": _variant_id(form), "plays": _checked(form, "plays")},
    "set_conditions": lambda form, document, assets: _conditions(form, document),
    "add_element": lambda form, document, assets: {
        "variant": _variant_id(form),
        "kind": _value(form, "kind"),
        "props": _default_props(_value(form, "kind"), form, assets),
    },
    "remove_element": lambda form, document, assets: {
        "variant": _variant_id(form),
        "element": _element_id(form),
        "starts": _starts(form),
    },
    "duplicate_element": lambda form, document, assets: {
        "variant": _variant_id(form),
        "element": _element_id(form),
    },
    "rename_element": lambda form, document, assets: {
        "variant": _variant_id(form),
        "element": _element_id(form),
        "name": _value(form, "name"),
    },
    "reorder_element": lambda form, document, assets: _reorder(form, document),
    # The canvas (A8): an element dragged to a new place (relative to its group or the anchor).
    "move_element": lambda form, document, assets: {
        "variant": _variant_id(form),
        "element": _element_id(form),
        "x": _number(form, "x", "X"),
        "y": _number(form, "y", "Y"),
    },
    # The canvas's "Group with…" (#699): the selected element and the ones checked.
    "group_elements": lambda form, document, assets: {
        "variant": _variant_id(form),
        "elements": list(dict.fromkeys(value.strip() for value in form.get("elements", []) if value.strip())),
        "name": _optional(form, "name"),
    },
    "ungroup_element": lambda form, document, assets: {"variant": _variant_id(form), "element": _element_id(form)},
    "set_anchor": lambda form, document, assets: {
        "variant": _variant_id(form),
        "x": _number(form, "x", "X"),
        "y": _number(form, "y", "Y"),
    },
    "set_motion": lambda form, document, assets: _motion(form),
    "add_tween": lambda form, document, assets: {
        "variant": _variant_id(form),
        "element": _element_id(form),
        "tween": _tween(form),
    },
    "update_tween": lambda form, document, assets: {
        "variant": _variant_id(form),
        "element": _element_id(form),
        "tween_id": _value(form, "tween"),
        "tween": _tween(form),
    },
    "remove_tween": lambda form, document, assets: {
        "variant": _variant_id(form),
        "element": _element_id(form),
        "tween_id": _value(form, "tween"),
    },
    "add_sound": lambda form, document, assets: _sound(form),
    "update_sound": lambda form, document, assets: {**_sound(form), "sound": _value(form, "sound")},
    "add_speech": lambda form, document, assets: _speech(form),
    "update_speech": lambda form, document, assets: {**_speech(form), "sound": _value(form, "sound")},
    "remove_audio": lambda form, document, assets: {
        "variant": _variant_id(form),
        "sound": _value(form, "sound"),
        "starts": _starts(form),
    },
    "set_start": lambda form, document, assets: _start(form),
    "reorder_audio": lambda form, document, assets: {
        "variant": _variant_id(form),
        "sound": _value(form, "sound"),
        "position": _integer(form, "position", "Position"),
    },
    "set_repeat": lambda form, document, assets: _repeat(form),
    "set_chat_message": lambda form, document, assets: {
        "variant": _variant_id(form),
        "text": _optional(form, "text"),
    },
    "set_hold": lambda form, document, assets: _hold(form),
    "set_enabled": lambda form, document, assets: {"enabled": _value(form, "enabled") == "true"},
    "undo": lambda form, document, assets: {},
    "redo": lambda form, document, assets: {},
    "discard_draft": lambda form, document, assets: {},
    "publish": lambda form, document, assets: {},
}

# The operations the editor's forms send (and `set_element_props`, see `element_props`; `delete_alert` has its own
# route).
FORM_OPERATIONS: Final = frozenset({*_PARSERS, "set_element_props"})


def operation_args(
    op: str, form: FormValues, document: AlertDocument, assets: Mapping[AssetKind, list[str]]
) -> Optional[dict[str, Any]]:
    """The arguments of the operation `op` from its form; `None`: nothing to do (a properties form without changes).
    Raises `OperationError` for values that aren't numbers, and `KeyError` for an operation without a form."""
    if op == "set_element_props":
        variant = selected_variant(document, _variant_id(form))
        element = selected_element(variant, _element_id(form))
        if element is None:
            raise OperationError(f"Variant '{variant.label}' has no element '{_element_id(form)}'.")
        props = element_props(form, element)
        return {"variant": variant.id, "element": element.id, "props": props} if props else None
    return _PARSERS[op](form, document, assets)
