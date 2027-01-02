"""The operations on alerts (#349): every change to an alert, and every read, goes through one of them.

The UI, a later LLM assistant and an MCP endpoint (#551) share them, so they are schema-first and know nothing about
who calls them:

- each has a **name**, a **description** (for tools and the history list), an **argument model** (pydantic, so its
  JSON schema is generated: `Operation.input_schema`, what tool calling and MCP need) and a **named permission**;
- an operation on an existing alert carries the alert's ID and the **revision** it was made from (`base_revision`);
  the service refuses it if the draft has moved on since (two tabs, or the assistant and a person);
- the operations that change a draft have a **pure apply function**: document and arguments in, a new document, a
  summary, the changed paths and warnings out. It never touches the database, the overlay or a script. The service
  (`alerts.service`) runs the history ones (undo, redo, …), publishing, enabling, deleting, converting (with
  `alerts.publish`), the queries, the preview (with `alerts.preview`; asynchronous: `AlertService.preview`) and the
  test on stream (with `alerts.test_on_stream`; asynchronous: `AlertService.test_on_stream`).

Named permissions (#505): `alerts.view`, `alerts.edit`, `alerts.preview`, `alerts.publish`, `alerts.test_on_stream`
and `alerts.convert`, in the permission system's registry (`chatbot2k.roles.permissions`). Without a grant only the
broadcaster holds them; the caller puts the permissions the user holds into the `Actor` (`permits`).
"""

import math
import secrets
from collections.abc import Callable
from collections.abc import Iterator
from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from enum import StrEnum
from typing import Any
from typing import Final
from typing import Literal
from typing import Optional
from typing import final

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import ValidationError

from chatbot2k.alerts.document import MAX_AUDIO
from chatbot2k.alerts.document import MAX_VARIANTS
from chatbot2k.alerts.document import OTHERWISE_LABEL
from chatbot2k.alerts.document import AfterStart
from chatbot2k.alerts.document import AlertAudio
from chatbot2k.alerts.document import AlertDocument
from chatbot2k.alerts.document import AlertElement
from chatbot2k.alerts.document import AlertSound
from chatbot2k.alerts.document import AlertSpeech
from chatbot2k.alerts.document import AlertTween
from chatbot2k.alerts.document import AtStart
from chatbot2k.alerts.document import Condition
from chatbot2k.alerts.document import DisplayName
from chatbot2k.alerts.document import ElementId
from chatbot2k.alerts.document import EventTrigger
from chatbot2k.alerts.document import Hold
from chatbot2k.alerts.document import ItemId
from chatbot2k.alerts.document import LaneName
from chatbot2k.alerts.document import LaneSettings
from chatbot2k.alerts.document import Point
from chatbot2k.alerts.document import SoundId
from chatbot2k.alerts.document import StartRule
from chatbot2k.alerts.document import TweenId
from chatbot2k.alerts.document import UntilLastHold
from chatbot2k.alerts.document import Variant
from chatbot2k.alerts.document import VariantId
from chatbot2k.alerts.document import condition_problem
from chatbot2k.alerts.document import condition_text
from chatbot2k.alerts.document import has_end
from chatbot2k.alerts.document import walk_elements
from chatbot2k.alerts.placeholders import TextLiteral
from chatbot2k.alerts.placeholders import has_message
from chatbot2k.alerts.placeholders import parse_text
from chatbot2k.alerts.placeholders import placeholders
from chatbot2k.lanes import RunMode
from chatbot2k.stage.assets import AssetKind
from chatbot2k.stage.assets import AssetResolver
from chatbot2k.stage.assets import asset_fits
from chatbot2k.stage.templates import BUILTIN_FONTS
from chatbot2k.stage.templates import MAX_LOOPS
from chatbot2k.stage.templates import MAX_TEXT_LENGTH
from chatbot2k.stage.templates import Coordinate
from chatbot2k.stage.templates import GifNode
from chatbot2k.stage.templates import GroupNode
from chatbot2k.stage.templates import ImageNode
from chatbot2k.stage.templates import MotionClip
from chatbot2k.stage.templates import Node
from chatbot2k.stage.templates import RectNode
from chatbot2k.stage.templates import TextNode
from chatbot2k.stage.templates import TweenClip
from chatbot2k.stage.templates import VideoNode
from chatbot2k.twitch_events.models import TwitchEventKind

# --- Permissions and who runs an operation ---


@final
class AlertPermission(StrEnum):
    VIEW = "alerts.view"  # Read alerts, their history, placeholders and condition fields.
    EDIT = "alerts.edit"  # Change drafts (no effect on stream), create and copy alerts, undo and redo.
    PREVIEW = "alerts.preview"  # Run a preview (nothing leaves the page; A6).
    PUBLISH = "alerts.publish"  # Publish a draft, enable or disable an alert, delete an alert.
    TEST_ON_STREAM = "alerts.test_on_stream"  # Play an alert on the real overlay with a fake event (A9).
    CONVERT = "alerts.convert"  # Convert an alert to a script for good.


@final
class Author(StrEnum):
    """Through what an operation came, for the history."""

    UI = "ui"
    ASSISTANT = "assistant"
    MCP = "mcp"


@final
@dataclass(frozen=True, kw_only=True)
class Actor:
    """Who runs an operation: the logged-in user (the assistant and MCP act as the user who started them, #505)."""

    user_id: str
    is_broadcaster: bool
    author: Author = Author.UI
    # The named permissions the user holds (`chatbot2k.roles.web.WebAccess.permissions`); an MCP token will carry a
    # subset of its creator's (decision 17).
    permissions: AbstractSet[str] = frozenset()


def permits(permission: AlertPermission, actor: Actor) -> bool:
    """Whether `actor` holds `permission`: the broadcaster holds all of them (#505)."""
    return actor.is_broadcaster or permission.value in actor.permissions


# --- Results and errors ---


class OperationError(ValueError):
    """An operation that can't be applied, with messages for the person (or the assistant) who sent it."""

    def __init__(self, *messages: str) -> None:
        super().__init__(" ".join(messages))
        self.messages: Final = messages


@final
@dataclass(frozen=True, kw_only=True)
class Edit:
    """What applying an operation to a draft gives: the new document, a summary for the history ("Moved 'Title' to
    860, 190"), the changed parts (`variants/va_big/scene/elements/el_title`), warnings, and the ID of what it
    created."""

    document: AlertDocument
    summary: str
    changed: tuple[str, ...]
    warnings: tuple[str, ...] = ()
    created: Optional[str] = None


def random_id(prefix: str, taken: AbstractSet[str]) -> str:
    """A new short ID (`el_3f9a2c`) that isn't in `taken`."""
    while True:
        candidate = f"{prefix}_{secrets.token_hex(3)}"
        if candidate not in taken:
            return candidate


@final
@dataclass(frozen=True, kw_only=True)
class EditContext:
    """What an apply function may look at besides the document. `assets` and `layers` (the names of the stage layers)
    are only used for warnings and for refusing an asset of the wrong kind; `None`: not checked."""

    new_id: Callable[[str, AbstractSet[str]], str] = random_id
    assets: Optional[AssetResolver] = None
    layers: Optional[AbstractSet[str]] = None


# --- The operation registry ---


@final
class OperationKind(StrEnum):
    CREATE = "create"  # Makes a new alert (`duplicate_alert` reads `alert`); no `base_revision`.
    EDIT = "edit"  # Changes the draft of `alert` (an apply function).
    HISTORY = "history"  # Moves through the draft's history (undo, redo, restore, discard).
    STATE = "state"  # Publishes, enables, deletes or converts `alert` (its script and templates).
    QUERY = "query"  # Reads; changes nothing.
    PREVIEW = "preview"  # Runs the alert's generated script as a preview; changes nothing (`AlertService.preview`).
    # Plays the alert's generated script on the real overlay for a fake event; changes nothing stored
    # (`AlertService.test_on_stream`).
    TEST_ON_STREAM = "test_on_stream"


class Arguments(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


type ApplyFunction[A: Arguments] = Callable[[AlertDocument, A, EditContext], Edit]


@final
@dataclass(frozen=True, kw_only=True)
class Operation[A: Arguments]:
    name: str
    description: str
    permission: AlertPermission
    kind: OperationKind
    arguments: type[A]
    apply: Optional[ApplyFunction[A]] = None
    # Whether it needs `alert` (the alert's ID) and `base_revision`.
    takes_alert: bool = True
    takes_revision: bool = True
    # For queries that may name an alert or not.
    alert_optional: bool = False

    def parse(self, args: Mapping[str, object]) -> A:
        """The arguments, validated. Raises `OperationError`."""
        try:
            return self.arguments.model_validate(dict(args))
        except ValidationError as error:
            raise OperationError(*validation_messages(error)) from None

    def input_schema(self) -> dict[str, Any]:
        """The JSON schema of the whole request, for tool calling and MCP: the arguments' properties, plus `alert`
        and `base_revision` where the operation takes them."""
        schema: Final = self.arguments.model_json_schema()
        properties: Final[dict[str, Any]] = {}
        required: Final[list[str]] = []
        if self.takes_alert:
            properties["alert"] = {"type": "string", "description": "The alert's ID (al_…)."}
            if not self.alert_optional:
                required.append("alert")
        if self.takes_revision:
            properties["base_revision"] = {
                "type": "integer",
                "description": "The draft revision this operation was made from (the alert's current revision).",
            }
            required.append("base_revision")
        properties.update(schema.get("properties", {}))
        required.extend(schema.get("required", []))
        result: Final[dict[str, Any]] = {"type": "object", "properties": properties, "required": required}
        if "$defs" in schema:
            result["$defs"] = schema["$defs"]
        result["additionalProperties"] = False
        return result

    def tool_definition(self) -> dict[str, Any]:
        return {"name": self.name, "description": self.description, "input_schema": self.input_schema()}


def validation_messages(error: ValidationError) -> tuple[str, ...]:
    """Short messages for a pydantic error, with where it happened."""
    messages: Final[list[str]] = []
    for detail in error.errors():
        location = ".".join(str(part) for part in detail["loc"])
        message = str(detail["msg"]).removeprefix("Value error, ")
        messages.append(f"{location}: {message}" if location else message)
    return tuple(dict.fromkeys(messages))


def validated(document: AlertDocument) -> AlertDocument:
    """The document checked as a whole (`model_copy` doesn't validate). Raises `OperationError`."""
    try:
        return AlertDocument.model_validate(document.model_dump(mode="json"))
    except ValidationError as error:
        raise OperationError(*validation_messages(error)) from None


# --- Helpers for changing a (frozen) document ---


def _variant(document: AlertDocument, variant_id: str) -> Variant:
    try:
        return document.variant(variant_id)
    except KeyError as error:
        raise OperationError(str(error.args[0])) from None


def _replace_variant(document: AlertDocument, variant: Variant) -> AlertDocument:
    variants: Final = [variant if other.id == variant.id else other for other in document.variants]
    return document.model_copy(update={"variants": variants})


def _variant_path(variant: Variant) -> str:
    return f"variants/{variant.id}"


def _element_path(variant: Variant, element_id: str) -> str:
    return f"variants/{variant.id}/scene/elements/{element_id}"


@final
@dataclass(frozen=True)
class _Found:
    element: AlertElement
    # The group it's in (`None`: the scene's top level), and its index there.
    parent: Optional[str]
    index: int


def _find(elements: list[AlertElement], element_id: str, parent: Optional[str] = None) -> Optional[_Found]:
    for index, element in enumerate(elements):
        if element.id == element_id:
            return _Found(element, parent, index)
        found = _find(element.children, element_id, element.id)
        if found is not None:
            return found
    return None


def _element(variant: Variant, element_id: str) -> _Found:
    found: Final = _find(variant.scene.elements, element_id)
    if found is None:
        raise OperationError(f"Variant '{variant.label}' has no element '{element_id}'.")
    return found


def _map_elements(
    elements: list[AlertElement], element_id: str, change: Callable[[AlertElement], AlertElement]
) -> list[AlertElement]:
    result: Final[list[AlertElement]] = []
    for element in elements:
        if element.id == element_id:
            result.append(change(element))
        elif element.children:
            result.append(element.model_copy(update={"children": _map_elements(element.children, element_id, change)}))
        else:
            result.append(element)
    return result


def _children_of(elements: list[AlertElement], parent: Optional[str]) -> list[AlertElement]:
    if parent is None:
        return elements
    found: Final = _find(elements, parent)
    if found is None:
        raise AssertionError("the parent exists")
    return found.element.children


def _set_children(
    elements: list[AlertElement], parent: Optional[str], children: list[AlertElement]
) -> list[AlertElement]:
    if parent is None:
        return children
    return _map_elements(elements, parent, lambda group: group.model_copy(update={"children": children}))


def _remove(elements: list[AlertElement], element_id: str) -> list[AlertElement]:
    result: Final[list[AlertElement]] = []
    for element in elements:
        if element.id == element_id:
            continue
        if element.children:
            element = element.model_copy(update={"children": _remove(element.children, element_id)})
        result.append(element)
    return result


def _insert(
    elements: list[AlertElement], parent: Optional[str], position: Optional[int], new: list[AlertElement]
) -> list[AlertElement]:
    siblings: Final = list(_children_of(elements, parent))
    index: Final = len(siblings) if position is None else position
    if not 0 <= index <= len(siblings):
        raise OperationError(f"The position must be between 0 and {len(siblings)}.")
    siblings[index:index] = new
    return _set_children(elements, parent, siblings)


@final
@dataclass(frozen=True)
class _Transform:
    """Where a group's children are drawn: their x/y are scaled by `scale`, turned by `rotation` (degrees,
    clockwise) and moved by `x`/`y` (like the overlay's renderer does, frontend/overlay/elements.js)."""

    x: float = 0.0
    y: float = 0.0
    rotation: float = 0.0
    scale: float = 1.0

    def then(self, x: float, y: float, rotation: float, scale: float) -> "_Transform":
        """This transform followed by a child's: where the child's children are drawn."""
        point: Final = self.apply(x, y)
        return _Transform(point[0], point[1], self.rotation + rotation, self.scale * scale)

    def apply(self, x: float, y: float) -> tuple[float, float]:
        angle: Final = math.radians(self.rotation)
        cos: Final = math.cos(angle)
        sin: Final = math.sin(angle)
        return (
            self.x + self.scale * (x * cos - y * sin),
            self.y + self.scale * (x * sin + y * cos),
        )

    def invert(self, x: float, y: float) -> tuple[float, float]:
        angle: Final = math.radians(-self.rotation)
        cos: Final = math.cos(angle)
        sin: Final = math.sin(angle)
        dx: Final = (x - self.x) / self.scale
        dy: Final = (y - self.y) / self.scale
        return (dx * cos - dy * sin, dx * sin + dy * cos)


def _transform_of(elements: list[AlertElement], parent: Optional[str]) -> _Transform:
    """Where the children of `parent` (a group; `None`: the top level) are drawn, relative to the scene's anchor."""
    if parent is None:
        return _Transform()
    found: Final = _find(elements, parent)
    if found is None:
        raise AssertionError("the parent exists")
    node: Final = found.element.node
    return _transform_of(elements, found.parent).then(node.x, node.y, node.rotation, node.scale)


def _normalized_degrees(degrees: float) -> float:
    """The same angle between -180 (exclusive) and 180."""
    result: Final = math.fmod(degrees, 360.0)
    if result > 180.0:
        return result - 360.0
    if result <= -180.0:
        return result + 360.0
    return result


def _kept_in_place(element: AlertElement, old: _Transform, new: _Transform) -> AlertElement:
    """The element moved from a group drawn with `old` to one drawn with `new`, where it stays on the overlay (#699):
    its position, rotation and scale are converted."""
    node: Final = element.node
    world: Final = old.then(node.x, node.y, node.rotation, node.scale)
    x, y = new.invert(world.x, world.y)
    rotation: Final = _normalized_degrees(world.rotation - new.rotation)
    scale: Final = world.scale / new.scale
    changed: Final = {
        "x": round(x, 2),
        "y": round(y, 2),
        "rotation": round(rotation, 4),
        "scale": round(scale, 6),
    }
    return element.model_copy(update={"node": node.model_copy(update=changed)})


def _with_elements(document: AlertDocument, variant: Variant, elements: list[AlertElement]) -> AlertDocument:
    scene: Final = variant.scene.model_copy(update={"elements": elements})
    return _replace_variant(document, variant.model_copy(update={"scene": scene}))


def _check_group(variant: Variant, parent: Optional[str]) -> None:
    if parent is None:
        return
    if not _element(variant, parent).element.is_group:
        raise OperationError(f"'{parent}' isn't a group.")


def _asset_check(context: EditContext, asset: str, kind: AssetKind) -> tuple[str, ...]:
    """Refuses an asset (its ID, #704) of another kind; a missing one is only a warning (#348)."""
    if context.assets is None:
        return ()
    found: Final = context.assets.find(asset)
    if found is None:
        return (f"There is no asset '{asset}': it won't show or play.",)
    if not asset_fits(found, kind):
        raise OperationError(f"The asset '{found.name}' is a {found.kind.value}, not a {kind.value}.")
    return ()


def _asset_label(context: EditContext, asset: str) -> str:
    """An asset's name for summaries (its ID if it isn't known)."""
    found: Final = None if context.assets is None else context.assets.find(asset)
    return asset if found is None else found.name


_MEDIA_KINDS: Final[Mapping[str, AssetKind]] = {
    "image": AssetKind.IMAGE,
    "gif": AssetKind.GIF,
    "video": AssetKind.VIDEO,
}


def _node_asset_checks(context: EditContext, node: Node) -> tuple[str, ...]:
    if isinstance(node, ImageNode | GifNode | VideoNode):
        return _asset_check(context, node.asset, _MEDIA_KINDS[node.type])
    if isinstance(node, TextNode) and node.font not in BUILTIN_FONTS:
        return _asset_check(context, node.font, AssetKind.FONT)
    return ()


def document_warnings(document: AlertDocument) -> tuple[str, ...]:
    """What's allowed but probably not meant: a variant without conditions above others (the ones below it never
    play)."""
    warnings: Final[list[str]] = []
    for variant in document.variants[:-1]:
        if not variant.when:
            warnings.append(f"Variant '{variant.label}' has no conditions, so the variants below it never play.")
    return tuple(warnings)


def _detached[T: AlertElement | AlertSound | AlertSpeech](
    item: T, removed: AbstractSet[str], starts: Mapping[str, int]
) -> T:
    """An item that started after a removed item starts at its current time instead (`starts`: the times the editor
    shows, from the preview's scene; 0 if it doesn't know it). Decided on #683."""
    rule: Final = item.start
    if not isinstance(rule, AfterStart) or rule.item not in removed:
        return item
    at: Final = max(0, min(starts.get(item.id, 0), MAX_START_MS))
    return item.model_copy(update={"start": AtStart(at_ms=at)})


def _without_items(variant: Variant, removed: AbstractSet[str], starts: Mapping[str, int]) -> Variant:
    """The variant with the items in `removed` taken out (elements with their children) and what followed them
    detached (`_detached`)."""

    def keep(elements: list[AlertElement]) -> list[AlertElement]:
        return [
            _detached(element, removed, starts).model_copy(update={"children": keep(element.children)})
            for element in elements
            if element.id not in removed
        ]

    audio: Final = [_detached(item, removed, starts) for item in variant.audio if item.id not in removed]
    scene: Final = variant.scene.model_copy(update={"elements": keep(variant.scene.elements)})
    return variant.model_copy(update={"scene": scene, "audio": audio})


def dependents(variant: Variant, item_id: str) -> list[str]:
    """The names of the items that start after the item (or one of a group's children), for the confirmation."""
    items: Final = variant.items()
    removed: Final = {item_id}
    found: Final = items.get(item_id)
    if isinstance(found, AlertElement):
        removed.update(element.id for element in walk_elements(found.children))
    return [
        item.name
        for item in items.values()
        if item.id not in removed and isinstance(item.start, AfterStart) and item.start.item in removed
    ]


def _edit(
    document: AlertDocument,
    summary: str,
    changed: tuple[str, ...],
    warnings: tuple[str, ...] = (),
    created: Optional[str] = None,
) -> Edit:
    checked: Final = validated(document)
    return Edit(
        document=checked,
        summary=summary,
        changed=changed,
        warnings=tuple(dict.fromkeys((*warnings, *document_warnings(checked)))),
        created=created,
    )


# --- Copies with new IDs ---


def _fresh_ids(variant: Variant, taken: set[str], new_id: Callable[[str, AbstractSet[str]], str]) -> Variant:
    """A copy of a variant with a new variant ID. Elements, sounds and tweens keep their IDs: the same element in
    several variants has the same ID (IDs of elements, sounds and tweens are unique per variant)."""
    variant_id: Final = new_id("va", taken)
    taken.add(variant_id)
    return variant.model_copy(update={"id": variant_id})


# --- Argument models ---


class _VariantArguments(Arguments):
    variant: VariantId


class _ElementArguments(_VariantArguments):
    element: ElementId


@final
class CreateAlertArguments(Arguments):
    name: DisplayName
    event: TwitchEventKind


@final
class DuplicateAlertArguments(Arguments):
    """Copies `alert` as a new alert. With another `event`, conditions and placeholders that don't fit are dropped."""

    name: DisplayName
    event: Optional[TwitchEventKind] = None


@final
class RenameAlertArguments(Arguments):
    name: DisplayName


@final
class SetLaneArguments(Arguments):
    lane: LaneName
    run_mode: RunMode


@final
class SetLayerArguments(Arguments):
    """`None`: the layer the overlay's sounds are routed to."""

    layer: Optional[str] = Field(default=None, min_length=1, max_length=50)


@final
class SetAnonymousNameArguments(Arguments):
    text: DisplayName


@final
class AddVariantArguments(Arguments):
    """A new variant (a copy of `copy_from`, or empty) at `position` (default: just above "Otherwise"). The
    "Otherwise" variant stays last."""

    copy_from: Optional[VariantId] = None
    label: Optional[DisplayName] = None
    position: Optional[int] = Field(default=None, ge=0)


@final
class RemoveVariantArguments(_VariantArguments):
    pass


@final
class MoveVariantArguments(_VariantArguments):
    position: int = Field(ge=0)


@final
class RenameVariantArguments(_VariantArguments):
    label: DisplayName


@final
class SetConditionsArguments(_VariantArguments):
    when: list[Condition]


@final
class SetPlaysArguments(_VariantArguments):
    plays: bool


type ElementKind = Literal["group", "text", "rect", "image", "gif", "video"]


@final
class AddElementArguments(_VariantArguments):
    """A new element in `parent` (a group; `None`: the top level) at `position` (default: on top). `props`: the
    node's fields (`text` for a text, `asset` for an image, GIF or video, `width`/`height`, colors, …)."""

    kind: ElementKind
    name: Optional[DisplayName] = None
    parent: Optional[ElementId] = None
    position: Optional[int] = Field(default=None, ge=0)
    props: dict[str, Any] = Field(default_factory=dict[str, Any])


# The latest start a rule can get when its item is detached (`TimelineMs`).
MAX_START_MS: Final = 60_000


@final
class DuplicateElementArguments(_ElementArguments):
    """Copies an element (a group with its children) with new IDs, just in front of it and moved by a few pixels."""


@final
class RemoveElementArguments(_ElementArguments):
    """Removes an element (a group with its children). Items that start after it start at their current time instead
    (`starts`: the items' current start times in ms, as the editor shows them)."""

    starts: dict[str, int] = Field(default_factory=dict[str, int])


@final
class RenameElementArguments(_ElementArguments):
    name: DisplayName


@final
class MoveElementArguments(_ElementArguments):
    """Moves an element to `x`/`y` (relative to its group or the scene's anchor)."""

    x: Coordinate
    y: Coordinate


@final
class ReorderElementArguments(_ElementArguments):
    """Puts an element at `position` in `parent` (a group; `None`: the top level). Later elements draw on top. In
    another group, it stays where it is on the overlay (its position, rotation and scale are converted)."""

    parent: Optional[ElementId] = None
    position: int = Field(ge=0)


@final
class GroupElementsArguments(_VariantArguments):
    """Puts elements that are in the same group (or all at the top level) into a new group, where the first of them
    was."""

    elements: list[ElementId] = Field(min_length=1)
    name: Optional[DisplayName] = None


@final
class UngroupElementArguments(_ElementArguments):
    """Replaces a group by its children (their positions keep where they are on screen)."""


@final
class SetElementPropsArguments(_ElementArguments):
    """Changes some of the node's fields (size, colors, stroke, shadow, alignment, wrap width, anchor, opacity,
    rotation, scale, …); the others stay."""

    props: dict[str, Any] = Field(min_length=1)


@final
class SetTextArguments(_ElementArguments):
    text: str = Field(max_length=2_000)


@final
class SetFontArguments(_ElementArguments):
    """`font`: "sans", "mono" or a font asset's ID (#704)."""

    font: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,39}$")
    size: Optional[float] = Field(default=None, ge=4.0, le=500.0)
    weight: Optional[Literal["400", "500", "600", "700", "800"]] = None


@final
class SetAssetArguments(_ElementArguments):
    # The asset's ID (#704).
    asset: str = Field(min_length=1, max_length=200)


@final
class SetAnchorArguments(_VariantArguments):
    x: Coordinate
    y: Coordinate


@final
class SetMotionArguments(_ElementArguments):
    """The enter motion (from the show) or the exit motion (from the hide); `clip` `None` removes it."""

    phase: Literal["enter", "exit"]
    clip: Optional[MotionClip] = None


@final
class AddTweenArguments(_ElementArguments):
    tween: TweenClip


@final
class UpdateTweenArguments(_ElementArguments):
    tween_id: TweenId
    tween: TweenClip


@final
class RemoveTweenArguments(_ElementArguments):
    tween_id: TweenId


@final
class AddSoundArguments(_VariantArguments):
    """A new sound (`asset`: its ID, #704); `start` `None`: after the last audio item ends (at the show without one)."""

    asset: str = Field(min_length=1, max_length=200)
    name: Optional[DisplayName] = None
    start: Optional[StartRule] = None
    volume: float = Field(default=1.0, ge=0.0, le=1.0)


@final
class UpdateSoundArguments(_VariantArguments):
    sound: SoundId
    asset: str = Field(min_length=1, max_length=200)
    name: Optional[DisplayName] = None
    volume: float = Field(default=1.0, ge=0.0, le=1.0)


@final
class AddSpeechArguments(_VariantArguments):
    """A new text read out (TTS); `start` `None`: after the last audio item ends (at the show without one)."""

    text: str = Field(min_length=1, max_length=MAX_TEXT_LENGTH)
    name: Optional[DisplayName] = None
    only_with_message: bool = False
    language: Optional[Literal["en", "de"]] = None
    start: Optional[StartRule] = None
    volume: float = Field(default=1.0, ge=0.0, le=1.0)


@final
class UpdateSpeechArguments(_VariantArguments):
    sound: SoundId
    text: str = Field(min_length=1, max_length=MAX_TEXT_LENGTH)
    name: Optional[DisplayName] = None
    only_with_message: bool = False
    language: Optional[Literal["en", "de"]] = None
    volume: float = Field(default=1.0, ge=0.0, le=1.0)


@final
class RemoveAudioArguments(_VariantArguments):
    """Removes a sound or TTS item; items that start after it start at their current time instead (`starts`, as for
    `remove_element`)."""

    sound: SoundId
    starts: dict[str, int] = Field(default_factory=dict[str, int])


@final
class ReorderAudioArguments(_VariantArguments):
    """Puts a sound or TTS item at `position` in the variant's audio list."""

    sound: SoundId
    position: int = Field(ge=0)


@final
class SetStartArguments(_VariantArguments):
    """When an element or audio item starts: at a time after the show, or after another item ends or has entered."""

    item: ItemId
    start: StartRule


@final
class SetRepeatArguments(_ElementArguments):
    """How often a GIF or video plays (`None`: forever). With a count it has its own lifetime, unless
    `keep_last_frame`: then its last frame stays until the outro."""

    repeat: Optional[int] = Field(default=None, ge=1, le=MAX_LOOPS)
    keep_last_frame: bool = False


@final
class SetChatMessageArguments(_VariantArguments):
    text: Optional[str] = Field(default=None, min_length=1, max_length=500)


@final
class SetHoldArguments(_VariantArguments):
    hold: Hold


@final
class NoArguments(Arguments):
    pass


@final
class SetEnabledArguments(Arguments):
    """Whether the published alert plays (its generated script is switched on) or not."""

    enabled: bool


@final
class RestoreRevisionArguments(Arguments):
    revision: int = Field(ge=1)


@final
class GetAlertArguments(Arguments):
    """`revision`: a stored revision instead of the draft."""

    revision: Optional[int] = Field(default=None, ge=1)


@final
class EventArguments(Arguments):
    event: TwitchEventKind


# The largest seed of a preview (the overlay's seeds are 32-bit).
MAX_SEED: Final = 2**32 - 1


@final
class PreviewArguments(Arguments):
    """`event`: the fake event's fields, as the fake event form sends them (`chatbot2k.fake_events.FAKE_EVENT_FIELDS`;
    missing ones are empty, unchecked or the default choice); `seed`: the seed of the elements' random effects (`None`:
    a new one, which the result names); `source`: the draft or the published version."""

    event: dict[str, str] = Field(default_factory=dict[str, str])
    seed: Optional[int] = Field(default=None, ge=0, le=MAX_SEED)
    source: Literal["draft", "published"] = "draft"


@final
class StreamTestArguments(Arguments):
    """`event`: the fake event's fields, as for `preview`; `source`: the draft (the default) or the published
    version."""

    event: dict[str, str] = Field(default_factory=dict[str, str])
    source: Literal["draft", "published"] = "draft"


# --- New documents and copies to other events ---


# A new Sub alert's first variant (#696): each gifted sub also comes as a Sub event for its recipient, so without it a
# gift of N subs plays the Sub alert N times. It plays nothing; the "Gift subs" event thanks the gifter once.
GIFTED_LABEL: Final = "Gifted"


def new_document(alert_id: str, name: str, event: TwitchEventKind, context: EditContext) -> AlertDocument:
    """A new alert: one empty "Otherwise" variant, lane `alerts` in queue mode, a hold until the last timed item
    ends (at least 4 s). A Sub alert starts with a variant "Gifted" (`is_gift == true`) above it that plays nothing."""
    variant_id: Final = context.new_id("va", {alert_id})
    variants: Final = [Variant(id=variant_id, label=OTHERWISE_LABEL)]
    if event is TwitchEventKind.SUBSCRIBE:
        gifted = Variant(
            id=context.new_id("va", {alert_id, variant_id}),
            label=GIFTED_LABEL,
            when=[Condition(field="is_gift", op="==", value=True)],
            plays=False,
        )
        variants.insert(0, gifted)
    return validated(
        AlertDocument(
            id=alert_id,
            name=name,
            trigger=EventTrigger(event=event),
            variants=variants,
        )
    )


def _without_unknown_placeholders(text: str, known: AbstractSet[str]) -> str:
    """The text with the placeholders that aren't in `known` removed (literal braces stay escaped)."""
    pieces: Final[list[str]] = []
    for part in parse_text(text):
        if isinstance(part, TextLiteral):
            pieces.append(part.text.replace("{", "{{").replace("}", "}}"))
        elif part.name in known:
            pieces.append(f"{{{part.name}}}")
    return "".join(pieces)


def _retarget_variant(
    variant: Variant, event: TwitchEventKind, known: AbstractSet[str], warnings: list[str]
) -> Variant:
    when: Final = [condition for condition in variant.when if condition_problem(condition, event) is None]
    if len(when) != len(variant.when):
        warnings.append(f"Variant '{variant.label}': conditions that '{event.value}' doesn't have were dropped.")

    def fix(text: str, where: str) -> str:
        fixed: Final = _without_unknown_placeholders(text, known)
        if fixed != text:
            warnings.append(
                f"Variant '{variant.label}': placeholders that '{event.value}' doesn't have were removed {where}."
            )
        return fixed

    def fix_element(element: AlertElement) -> AlertElement:
        children: Final = [fix_element(child) for child in element.children]
        node = element.node
        if isinstance(node, TextNode):
            node = node.model_copy(update={"text": fix(node.text, f"from '{element.name}'")})
        return element.model_copy(update={"node": node, "children": children})

    audio: Final[list[AlertAudio]] = []
    emptied: Final[set[str]] = set()
    for item in variant.audio:
        if isinstance(item, AlertSpeech):
            text = fix(item.text, f"from '{item.name}'")
            if not text:
                emptied.add(item.id)
                warnings.append(f"Variant '{variant.label}': '{item.name}' had only such placeholders and was removed.")
                continue
            item = item.model_copy(update={"text": text})
            if item.only_with_message and not has_message(event):
                item = item.model_copy(update={"only_with_message": False})
                warnings.append(f"Variant '{variant.label}': TTS 'only with a message' was switched off.")
        audio.append(item)
    chat: Final = None if variant.chat is None else (fix(variant.chat, "from the chat message") or None)
    elements: Final = [fix_element(element) for element in variant.scene.elements]
    fixed: Final = variant.model_copy(
        update={
            "when": when,
            "audio": audio,
            "chat": chat,
            "scene": variant.scene.model_copy(update={"elements": elements}),
        }
    )
    return _without_items(fixed, emptied, {}) if emptied else fixed


def retarget(document: AlertDocument, event: TwitchEventKind) -> tuple[AlertDocument, tuple[str, ...]]:
    """A copy of the document for another event kind: conditions the event doesn't have are dropped, placeholders it
    doesn't have are removed from the texts, and TTS "only with a message" is switched off without a message."""
    known: Final = {placeholder.name for placeholder in placeholders(event)}
    warnings: Final[list[str]] = []
    variants: Final = [_retarget_variant(variant, event, known, warnings) for variant in document.variants]
    copy: Final = document.model_copy(update={"trigger": EventTrigger(event=event), "variants": variants})
    return copy, tuple(warnings)


def duplicate_document(
    document: AlertDocument, alert_id: str, name: str, event: Optional[TwitchEventKind], context: EditContext
) -> tuple[AlertDocument, tuple[str, ...]]:
    """A copy of an alert under a new ID and name (new variant IDs), optionally for another event kind."""
    taken: Final = {*document.ids(), alert_id}
    variants: Final = [_fresh_ids(variant, taken, context.new_id) for variant in document.variants]
    copy: Final = document.model_copy(update={"id": alert_id, "name": name, "variants": variants})
    if event is None or event == document.event:
        return validated(copy), ()
    retargeted, warnings = retarget(copy, event)
    return validated(retargeted), warnings


# --- Apply functions: the alert ---


def _rename_alert(document: AlertDocument, args: RenameAlertArguments, context: EditContext) -> Edit:
    del context
    return _edit(document.model_copy(update={"name": args.name}), f"Renamed the alert to '{args.name}'", ("name",))


def _set_lane(document: AlertDocument, args: SetLaneArguments, context: EditContext) -> Edit:
    del context
    lane: Final = LaneSettings(name=args.lane, run_mode=args.run_mode)
    summary: Final = f"Set the lane to '{args.lane}' ({args.run_mode.label.lower()})"
    return _edit(document.model_copy(update={"lane": lane}), summary, ("lane",))


def _set_layer(document: AlertDocument, args: SetLayerArguments, context: EditContext) -> Edit:
    warnings: Final = (
        (f"There is no layer '{args.layer}': the alert shows on the default layer until it exists.",)
        if args.layer is not None and context.layers is not None and args.layer not in context.layers
        else ()
    )
    summary: Final = "Set the layer to the default" if args.layer is None else f"Set the layer to '{args.layer}'"
    return _edit(document.model_copy(update={"layer": args.layer}), summary, ("layer",), warnings)


def _set_anonymous_name(document: AlertDocument, args: SetAnonymousNameArguments, context: EditContext) -> Edit:
    del context
    summary: Final = f"Set the name for anonymous users to '{args.text}'"
    return _edit(document.model_copy(update={"anonymous_name": args.text}), summary, ("anonymous_name",))


# --- Apply functions: variants ---


def _add_variant(document: AlertDocument, args: AddVariantArguments, context: EditContext) -> Edit:
    if len(document.variants) >= MAX_VARIANTS:
        raise OperationError(f"An alert can have at most {MAX_VARIANTS} variants.")
    last: Final = len(document.variants) - 1
    position: Final = last if args.position is None else args.position
    if position > last:
        raise OperationError(f"The '{OTHERWISE_LABEL}' variant stays last: the position must be at most {last}.")
    taken: Final = document.ids()
    if args.copy_from is None:
        variant = Variant(id=context.new_id("va", taken), label=args.label or f"Variant {len(document.variants) + 1}")
    else:
        source = _variant(document, args.copy_from)
        variant = _fresh_ids(source, taken, context.new_id)
        variant = variant.model_copy(update={"label": args.label or f"{source.label} (copy)"})
    variants: Final = list(document.variants)
    variants.insert(position, variant)
    summary: Final = f"Added the variant '{variant.label}'"
    return _edit(document.model_copy(update={"variants": variants}), summary, ("variants",), created=variant.id)


def _remove_variant(document: AlertDocument, args: RemoveVariantArguments, context: EditContext) -> Edit:
    del context
    variant: Final = _variant(document, args.variant)
    if variant.id == document.otherwise.id:
        raise OperationError(f"The '{OTHERWISE_LABEL}' variant can't be removed.")
    variants: Final = [other for other in document.variants if other.id != variant.id]
    return _edit(
        document.model_copy(update={"variants": variants}), f"Removed the variant '{variant.label}'", ("variants",)
    )


def _move_variant(document: AlertDocument, args: MoveVariantArguments, context: EditContext) -> Edit:
    del context
    variant: Final = _variant(document, args.variant)
    last: Final = len(document.variants) - 1
    if variant.id == document.otherwise.id:
        raise OperationError(f"The '{OTHERWISE_LABEL}' variant stays last.")
    if args.position >= last:
        raise OperationError(f"The '{OTHERWISE_LABEL}' variant stays last: the position must be less than {last}.")
    variants: Final = [other for other in document.variants if other.id != variant.id]
    variants.insert(args.position, variant)
    summary: Final = f"Moved the variant '{variant.label}' to position {args.position + 1}"
    return _edit(document.model_copy(update={"variants": variants}), summary, ("variants",))


def _rename_variant(document: AlertDocument, args: RenameVariantArguments, context: EditContext) -> Edit:
    del context
    variant: Final = _variant(document, args.variant)
    changed: Final = variant.model_copy(update={"label": args.label})
    summary: Final = f"Renamed the variant '{variant.label}' to '{args.label}'"
    return _edit(_replace_variant(document, changed), summary, (_variant_path(variant),))


def _set_conditions(document: AlertDocument, args: SetConditionsArguments, context: EditContext) -> Edit:
    del context
    variant: Final = _variant(document, args.variant)
    if variant.id == document.otherwise.id and args.when:
        raise OperationError(f"The '{OTHERWISE_LABEL}' variant can't have conditions.")
    problems: Final = [
        problem for problem in (condition_problem(condition, document.event) for condition in args.when) if problem
    ]
    if problems:
        raise OperationError(*(problem[0].upper() + problem[1:] for problem in problems))
    texts: Final = ", ".join(condition_text(condition) for condition in args.when) or "none"
    summary: Final = f"Set the conditions of '{variant.label}' to: {texts}"
    changed: Final = variant.model_copy(update={"when": list(args.when)})
    return _edit(_replace_variant(document, changed), summary, (f"{_variant_path(variant)}/when",))


def _set_plays(document: AlertDocument, args: SetPlaysArguments, context: EditContext) -> Edit:
    del context
    variant: Final = _variant(document, args.variant)
    summary: Final = f"'{variant.label}' {'plays' if args.plays else 'plays no alert'}"
    changed: Final = variant.model_copy(update={"plays": args.plays})
    return _edit(_replace_variant(document, changed), summary, (f"{_variant_path(variant)}/plays",))


# --- Apply functions: elements ---

_NODE_TYPES: Final[Mapping[str, type[Node]]] = {
    "group": GroupNode,
    "text": TextNode,
    "rect": RectNode,
    "image": ImageNode,
    "gif": GifNode,
    "video": VideoNode,
}
_DEFAULT_PROPS: Final[Mapping[str, Mapping[str, object]]] = {
    # Centered (#696), on its horizontal center, so it stays centered as its length changes (#695).
    "text": {"text": "Text", "align": "center", "anchor_x": 0.5},
    "rect": {"width": 200, "height": 100},
}
_LOCKED_PROPS: Final = frozenset({"type", "children", "motion", "src", "font_src", "slot"})


def _check_props(props: Mapping[str, object]) -> None:
    locked: Final = sorted(_LOCKED_PROPS & props.keys())
    if locked:
        raise OperationError(f"These can't be set as props: {', '.join(locked)}.")


def _make_node(kind: str, props: Mapping[str, object]) -> Node:
    try:
        return _NODE_TYPES[kind].model_validate({**_DEFAULT_PROPS.get(kind, {}), **props})
    except ValidationError as error:
        raise OperationError(*validation_messages(error)) from None


def _add_element(document: AlertDocument, args: AddElementArguments, context: EditContext) -> Edit:
    variant: Final = _variant(document, args.variant)
    _check_group(variant, args.parent)
    _check_props(args.props)
    node: Final = _make_node(args.kind, args.props)
    warnings: Final = _node_asset_checks(context, node)
    element_id: Final = context.new_id("el", document.ids())
    element: Final = AlertElement(id=element_id, name=args.name or args.kind.capitalize(), node=node)
    elements: Final = _insert(variant.scene.elements, args.parent, args.position, [element])
    summary: Final = f"Added the {args.kind} '{element.name}' to '{variant.label}'"
    return _edit(
        _with_elements(document, variant, elements),
        summary,
        (_element_path(variant, element_id),),
        warnings,
        created=element_id,
    )


def _remove_element(document: AlertDocument, args: RemoveElementArguments, context: EditContext) -> Edit:
    del context
    variant: Final = _variant(document, args.variant)
    found: Final = _element(variant, args.element)
    removed: Final = {element.id for element in walk_elements([found.element])}
    summary: Final = f"Removed '{found.element.name}' from '{variant.label}'"
    return _edit(
        _replace_variant(document, _without_items(variant, removed, args.starts)),
        summary,
        (_element_path(variant, args.element),),
    )


# How far a copy is moved from the original, so both can be seen (and grabbed) on the canvas.
DUPLICATE_OFFSET: Final = 20.0


def _copy_name(name: str) -> str:
    suffix: Final = " copy"
    return name[: 60 - len(suffix)] + suffix


def _duplicate_element(document: AlertDocument, args: DuplicateElementArguments, context: EditContext) -> Edit:
    variant: Final = _variant(document, args.variant)
    found: Final = _element(variant, args.element)
    taken: Final = document.ids()

    def fresh(prefix: str) -> str:
        new: Final = context.new_id(prefix, taken)
        taken.add(new)
        return new

    copies: Final = {element.id: fresh("el") for element in walk_elements([found.element])}

    def copy(element: AlertElement) -> AlertElement:
        start = element.start
        # A start after another copied item follows that item's copy.
        if isinstance(start, AfterStart) and start.item in copies:
            start = start.model_copy(update={"item": copies[start.item]})
        tweens: Final = [tween.model_copy(update={"id": fresh("tw")}) for tween in element.motion.tweens]
        return element.model_copy(
            update={
                "id": copies[element.id],
                "start": start,
                "motion": element.motion.model_copy(update={"tweens": tweens}),
                "children": [copy(child) for child in element.children],
            }
        )

    original: Final = found.element
    node: Final = original.node.model_copy(
        update={"x": original.node.x + DUPLICATE_OFFSET, "y": original.node.y + DUPLICATE_OFFSET}
    )
    duplicate: Final = copy(original).model_copy(update={"name": _copy_name(original.name), "node": node})
    elements: Final = _insert(variant.scene.elements, found.parent, found.index + 1, [duplicate])
    return _edit(
        _with_elements(document, variant, elements),
        f"Duplicated '{original.name}' in '{variant.label}'",
        (_element_path(variant, duplicate.id),),
        created=duplicate.id,
    )


def _change_element(
    document: AlertDocument,
    variant: Variant,
    element_id: str,
    change: Callable[[AlertElement], AlertElement],
) -> AlertDocument:
    return _with_elements(document, variant, _map_elements(variant.scene.elements, element_id, change))


def _change_node(
    document: AlertDocument, variant: Variant, element: AlertElement, props: Mapping[str, object]
) -> AlertDocument:
    _check_props(props)
    current: Final = element.node.model_dump(exclude=set(_LOCKED_PROPS), exclude_none=True)
    node: Final = _make_node(element.kind, {**current, **props})
    return _change_element(document, variant, element.id, lambda current: current.model_copy(update={"node": node}))


def _rename_element(document: AlertDocument, args: RenameElementArguments, context: EditContext) -> Edit:
    del context
    variant: Final = _variant(document, args.variant)
    element: Final = _element(variant, args.element).element
    changed: Final = _change_element(
        document, variant, element.id, lambda current: current.model_copy(update={"name": args.name})
    )
    return _edit(changed, f"Renamed '{element.name}' to '{args.name}'", (_element_path(variant, element.id),))


def _move_element(document: AlertDocument, args: MoveElementArguments, context: EditContext) -> Edit:
    del context
    variant: Final = _variant(document, args.variant)
    element: Final = _element(variant, args.element).element
    summary: Final = f"Moved '{element.name}' to {args.x:g}, {args.y:g}"
    return _edit(
        _change_node(document, variant, element, {"x": args.x, "y": args.y}),
        summary,
        (_element_path(variant, element.id),),
    )


def _reorder_element(document: AlertDocument, args: ReorderElementArguments, context: EditContext) -> Edit:
    del context
    variant: Final = _variant(document, args.variant)
    element: Final = _element(variant, args.element).element
    _check_group(variant, args.parent)
    if args.parent is not None and any(inner.id == args.parent for inner in walk_elements([element])):
        raise OperationError(f"'{element.name}' can't be put into itself or into one of its own groups.")
    found: Final = _element(variant, args.element)
    # Into another group: it stays where it is on the overlay (#699).
    moved: Final = (
        element
        if found.parent == args.parent
        else _kept_in_place(
            element,
            _transform_of(variant.scene.elements, found.parent),
            _transform_of(variant.scene.elements, args.parent),
        )
    )
    without: Final = _remove(variant.scene.elements, element.id)
    elements: Final = _insert(without, args.parent, args.position, [moved])
    where: Final = "the top level" if args.parent is None else f"'{_element(variant, args.parent).element.name}'"
    summary: Final = f"Put '{element.name}' at position {args.position + 1} in {where}"
    return _edit(_with_elements(document, variant, elements), summary, (f"{_variant_path(variant)}/scene",))


def _group_elements(document: AlertDocument, args: GroupElementsArguments, context: EditContext) -> Edit:
    variant: Final = _variant(document, args.variant)
    if len(set(args.elements)) != len(args.elements):
        raise OperationError("Each element can be grouped only once.")
    found: Final = [_element(variant, element_id) for element_id in args.elements]
    parents: Final = {item.parent for item in found}
    if len(parents) != 1:
        raise OperationError("Only elements in the same group (or all at the top level) can be grouped.")
    parent: Final = parents.pop()
    members: Final = sorted(found, key=lambda item: item.index)
    group_id: Final = context.new_id("el", document.ids())
    group: Final = AlertElement(
        id=group_id, name=args.name or "Group", node=GroupNode(), children=[item.element for item in members]
    )
    siblings: Final = [
        element for element in _children_of(variant.scene.elements, parent) if element.id not in args.elements
    ]
    siblings.insert(members[0].index, group)
    elements: Final = _set_children(variant.scene.elements, parent, siblings)
    summary: Final = f"Grouped {', '.join(repr(item.element.name) for item in members)} as '{group.name}'"
    return _edit(
        _with_elements(document, variant, elements), summary, (f"{_variant_path(variant)}/scene",), created=group_id
    )


def _ungroup_element(document: AlertDocument, args: UngroupElementArguments, context: EditContext) -> Edit:
    del context
    variant: Final = _variant(document, args.variant)
    found: Final = _element(variant, args.element)
    group: Final = found.element
    if not isinstance(group.node, GroupNode):
        raise OperationError(f"'{group.name}' isn't a group.")
    node: Final = group.node
    warnings: Final = (
        (f"The group '{group.name}' was rotated, scaled, faded or animated: its children lose that.",)
        if node.rotation != 0 or node.scale != 1 or node.alpha != 1 or group.motion != type(group.motion)()
        else ()
    )
    children: Final = [
        child.model_copy(
            update={"node": child.node.model_copy(update={"x": child.node.x + node.x, "y": child.node.y + node.y})}
        )
        for child in group.children
    ]
    siblings: Final = list(_children_of(variant.scene.elements, found.parent))
    siblings[found.index : found.index + 1] = children
    elements: Final = _set_children(variant.scene.elements, found.parent, siblings)
    return _edit(
        _with_elements(document, variant, elements),
        f"Ungrouped '{group.name}'",
        (f"{_variant_path(variant)}/scene",),
        warnings,
    )


def _set_element_props(document: AlertDocument, args: SetElementPropsArguments, context: EditContext) -> Edit:
    variant: Final = _variant(document, args.variant)
    element: Final = _element(variant, args.element).element
    changed: Final = _change_node(document, variant, element, args.props)
    node: Final = _element(changed.variant(variant.id), element.id).element.node
    warnings: Final = _node_asset_checks(context, node) if {"asset", "font"} & args.props.keys() else ()
    summary: Final = f"Changed {', '.join(sorted(args.props))} of '{element.name}'"
    return _edit(changed, summary, (_element_path(variant, element.id),), warnings)


def _set_text(document: AlertDocument, args: SetTextArguments, context: EditContext) -> Edit:
    del context
    variant: Final = _variant(document, args.variant)
    element: Final = _element(variant, args.element).element
    if not isinstance(element.node, TextNode):
        raise OperationError(f"'{element.name}' isn't a text.")
    return _edit(
        _change_node(document, variant, element, {"text": args.text}),
        f"Set the text of '{element.name}'",
        (_element_path(variant, element.id),),
    )


def _set_font(document: AlertDocument, args: SetFontArguments, context: EditContext) -> Edit:
    variant: Final = _variant(document, args.variant)
    element: Final = _element(variant, args.element).element
    if not isinstance(element.node, TextNode):
        raise OperationError(f"'{element.name}' isn't a text.")
    warnings: Final = () if args.font in BUILTIN_FONTS else _asset_check(context, args.font, AssetKind.FONT)
    props: Final[dict[str, object]] = {"font": args.font}
    if args.size is not None:
        props["font_size"] = args.size
    if args.weight is not None:
        props["font_weight"] = args.weight
    font: Final = args.font if args.font in BUILTIN_FONTS else _asset_label(context, args.font)
    return _edit(
        _change_node(document, variant, element, props),
        f"Set the font of '{element.name}' to '{font}'",
        (_element_path(variant, element.id),),
        warnings,
    )


def _set_asset(document: AlertDocument, args: SetAssetArguments, context: EditContext) -> Edit:
    variant: Final = _variant(document, args.variant)
    element: Final = _element(variant, args.element).element
    kind: Final = _MEDIA_KINDS.get(element.kind)
    if kind is None:
        raise OperationError(f"'{element.name}' is a {element.kind}, which has no asset.")
    warnings: Final = _asset_check(context, args.asset, kind)
    return _edit(
        _change_node(document, variant, element, {"asset": args.asset}),
        f"Set the asset of '{element.name}' to '{_asset_label(context, args.asset)}'",
        (_element_path(variant, element.id),),
        warnings,
    )


def _set_anchor(document: AlertDocument, args: SetAnchorArguments, context: EditContext) -> Edit:
    del context
    variant: Final = _variant(document, args.variant)
    scene: Final = variant.scene.model_copy(update={"anchor": Point(x=args.x, y=args.y)})
    return _edit(
        _replace_variant(document, variant.model_copy(update={"scene": scene})),
        f"Moved the anchor of '{variant.label}' to {args.x:g}, {args.y:g}",
        (f"{_variant_path(variant)}/scene/anchor",),
    )


def _change_motion(
    document: AlertDocument, variant: Variant, element: AlertElement, update: Mapping[str, object]
) -> AlertDocument:
    motion: Final = element.motion.model_copy(update=dict(update))
    return _change_element(document, variant, element.id, lambda current: current.model_copy(update={"motion": motion}))


def _set_motion(document: AlertDocument, args: SetMotionArguments, context: EditContext) -> Edit:
    del context
    variant: Final = _variant(document, args.variant)
    element: Final = _element(variant, args.element).element
    what: Final = "enter" if args.phase == "enter" else "exit"
    summary: Final = (
        f"Removed the {what} motion of '{element.name}'"
        if args.clip is None
        else f"Set the {what} motion of '{element.name}' to {args.clip.preset.value}"
    )
    return _edit(
        _change_motion(document, variant, element, {args.phase: args.clip}),
        summary,
        (f"{_element_path(variant, element.id)}/motion",),
    )


def _tween(element: AlertElement, tween_id: str) -> AlertTween:
    found: Final = next((tween for tween in element.motion.tweens if tween.id == tween_id), None)
    if found is None:
        raise OperationError(f"'{element.name}' has no tween '{tween_id}'.")
    return found


def _add_tween(document: AlertDocument, args: AddTweenArguments, context: EditContext) -> Edit:
    variant: Final = _variant(document, args.variant)
    element: Final = _element(variant, args.element).element
    tween_id: Final = context.new_id("tw", document.ids())
    tweens: Final = [*element.motion.tweens, AlertTween(id=tween_id, tween=args.tween)]
    return _edit(
        _change_motion(document, variant, element, {"tweens": tweens}),
        f"Added a tween of {args.tween.property} to '{element.name}'",
        (f"{_element_path(variant, element.id)}/motion",),
        created=tween_id,
    )


def _update_tween(document: AlertDocument, args: UpdateTweenArguments, context: EditContext) -> Edit:
    del context
    variant: Final = _variant(document, args.variant)
    element: Final = _element(variant, args.element).element
    _tween(element, args.tween_id)
    tweens: Final = [
        AlertTween(id=tween.id, tween=args.tween) if tween.id == args.tween_id else tween
        for tween in element.motion.tweens
    ]
    return _edit(
        _change_motion(document, variant, element, {"tweens": tweens}),
        f"Changed a tween of '{element.name}'",
        (f"{_element_path(variant, element.id)}/motion",),
    )


def _remove_tween(document: AlertDocument, args: RemoveTweenArguments, context: EditContext) -> Edit:
    del context
    variant: Final = _variant(document, args.variant)
    element: Final = _element(variant, args.element).element
    tween: Final = _tween(element, args.tween_id)
    tweens: Final = [other for other in element.motion.tweens if other.id != tween.id]
    return _edit(
        _change_motion(document, variant, element, {"tweens": tweens}),
        f"Removed a tween of {tween.tween.property} from '{element.name}'",
        (f"{_element_path(variant, element.id)}/motion",),
    )


# --- Apply functions: sounds, TTS, chat, hold ---


def _audio(variant: Variant, sound_id: str) -> AlertAudio:
    found: Final = next((item for item in variant.audio if item.id == sound_id), None)
    if found is None:
        raise OperationError(f"Variant '{variant.label}' has no sound or TTS '{sound_id}'.")
    return found


def _with_audio(document: AlertDocument, variant: Variant, audio: list[AlertAudio]) -> AlertDocument:
    return _replace_variant(document, variant.model_copy(update={"audio": audio}))


def _new_audio_start(variant: Variant, start: Optional[StartRule]) -> StartRule:
    """A new audio item's start: as given, else after the last audio item ends (at the show without one)."""
    if start is not None:
        return start
    if variant.audio:
        return AfterStart(item=variant.audio[-1].id)
    return AtStart()


def _check_audio_room(variant: Variant) -> None:
    if len(variant.audio) >= MAX_AUDIO:
        raise OperationError(f"A variant can have at most {MAX_AUDIO} sounds and TTS items.")


def _add_sound(document: AlertDocument, args: AddSoundArguments, context: EditContext) -> Edit:
    variant: Final = _variant(document, args.variant)
    _check_audio_room(variant)
    warnings: Final = _asset_check(context, args.asset, AssetKind.SOUND)
    sound_id: Final = context.new_id("sn", document.ids())
    sound: Final = AlertSound(
        id=sound_id,
        name=args.name or _asset_label(context, args.asset),
        asset=args.asset,
        start=_new_audio_start(variant, args.start),
        volume=args.volume,
    )
    return _edit(
        _with_audio(document, variant, [*variant.audio, sound]),
        f"Added the sound '{_asset_label(context, args.asset)}' to '{variant.label}'",
        (f"{_variant_path(variant)}/audio",),
        warnings,
        created=sound_id,
    )


def _update_sound(document: AlertDocument, args: UpdateSoundArguments, context: EditContext) -> Edit:
    variant: Final = _variant(document, args.variant)
    current: Final = _audio(variant, args.sound)
    if not isinstance(current, AlertSound):
        raise OperationError(f"'{current.name}' isn't a sound.")
    warnings: Final = _asset_check(context, args.asset, AssetKind.SOUND)
    sound: Final = current.model_copy(
        update={"asset": args.asset, "volume": args.volume, "name": args.name or current.name}
    )
    audio: Final = [sound if other.id == args.sound else other for other in variant.audio]
    return _edit(
        _with_audio(document, variant, audio),
        f"Changed the sound '{sound.name}' of '{variant.label}'",
        (f"{_variant_path(variant)}/audio",),
        warnings,
    )


def _add_speech(document: AlertDocument, args: AddSpeechArguments, context: EditContext) -> Edit:
    variant: Final = _variant(document, args.variant)
    _check_audio_room(variant)
    sound_id: Final = context.new_id("sn", document.ids())
    speech: Final = AlertSpeech(
        id=sound_id,
        name=args.name or "TTS",
        text=args.text,
        only_with_message=args.only_with_message,
        language=args.language,
        start=_new_audio_start(variant, args.start),
        volume=args.volume,
    )
    return _edit(
        _with_audio(document, variant, [*variant.audio, speech]),
        f"Added the TTS '{speech.name}' to '{variant.label}'",
        (f"{_variant_path(variant)}/audio",),
        created=sound_id,
    )


def _update_speech(document: AlertDocument, args: UpdateSpeechArguments, context: EditContext) -> Edit:
    del context
    variant: Final = _variant(document, args.variant)
    current: Final = _audio(variant, args.sound)
    if not isinstance(current, AlertSpeech):
        raise OperationError(f"'{current.name}' isn't a TTS item.")
    speech: Final = current.model_copy(
        update={
            "text": args.text,
            "only_with_message": args.only_with_message,
            "language": args.language,
            "volume": args.volume,
            "name": args.name or current.name,
        }
    )
    audio: Final = [speech if other.id == args.sound else other for other in variant.audio]
    return _edit(
        _with_audio(document, variant, audio),
        f"Changed the TTS '{speech.name}' of '{variant.label}'",
        (f"{_variant_path(variant)}/audio",),
    )


def _remove_audio(document: AlertDocument, args: RemoveAudioArguments, context: EditContext) -> Edit:
    del context
    variant: Final = _variant(document, args.variant)
    item: Final = _audio(variant, args.sound)
    return _edit(
        _replace_variant(document, _without_items(variant, {item.id}, args.starts)),
        f"Removed '{item.name}' from '{variant.label}'",
        (f"{_variant_path(variant)}/audio",),
    )


def _reorder_audio(document: AlertDocument, args: ReorderAudioArguments, context: EditContext) -> Edit:
    del context
    variant: Final = _variant(document, args.variant)
    item: Final = _audio(variant, args.sound)
    others: Final = [other for other in variant.audio if other.id != item.id]
    if args.position > len(others):
        raise OperationError(f"The position must be between 0 and {len(others)}.")
    others.insert(args.position, item)
    return _edit(
        _with_audio(document, variant, others),
        f"Put '{item.name}' at position {args.position + 1} of the audio",
        (f"{_variant_path(variant)}/audio",),
    )


def start_text(rule: StartRule, variant: Variant) -> str:
    """A start rule as people read it ("at 0.4 s", "after 'Cheer sound' ends, -0.3 s")."""
    if isinstance(rule, AtStart):
        return f"at {rule.at_ms / 1000:g} s"
    target: Final = variant.items().get(rule.item)
    name: Final = f"'{target.name}'" if target is not None else rule.item
    edge: Final = "ends" if rule.edge == "end" else "has entered"
    offset: Final = "" if rule.offset_ms == 0 else f", {rule.offset_ms / 1000:+g} s"
    return f"after {name} {edge}{offset}"


def _set_start(document: AlertDocument, args: SetStartArguments, context: EditContext) -> Edit:
    del context
    variant: Final = _variant(document, args.variant)
    item: Final = variant.items().get(args.item)
    if item is None:
        raise OperationError(f"Variant '{variant.label}' has no item '{args.item}'.")
    changed: Final = item.model_copy(update={"start": args.start})
    if isinstance(changed, AlertElement):
        updated = _change_element(document, variant, changed.id, lambda _: changed)
    else:
        audio = [changed if other.id == changed.id else other for other in variant.audio]
        updated = _with_audio(document, variant, audio)
    summary: Final = f"'{item.name}' starts {start_text(args.start, variant)}"
    return _edit(updated, summary, (f"{_variant_path(variant)}/items/{item.id}/start",))


def _set_repeat(document: AlertDocument, args: SetRepeatArguments, context: EditContext) -> Edit:
    del context
    variant: Final = _variant(document, args.variant)
    element: Final = _element(variant, args.element).element
    if not isinstance(element.node, GifNode | VideoNode):
        raise OperationError(f"'{element.name}' is a {element.kind}: only GIFs and videos repeat.")
    if args.keep_last_frame and args.repeat is None:
        raise OperationError("Only a GIF or video that plays a number of times can keep its last frame.")
    changed: Final = element.model_copy(update={"repeat": args.repeat, "keep_last_frame": args.keep_last_frame})
    if not has_end(changed):
        followers = [
            item.name
            for item in variant.items().values()
            if isinstance(item.start, AfterStart) and item.start.item == element.id and item.start.edge == "end"
        ]
        if followers:
            raise OperationError(
                f"{', '.join(repr(name) for name in followers)} start(s) after '{element.name}' ends: without its "
                + "own lifetime it has no end. Change their start first."
            )
    how: Final = (
        "forever"
        if args.repeat is None
        else f"{args.repeat}×" + (", then keeps its last frame" if args.keep_last_frame else "")
    )
    return _edit(
        _change_element(document, variant, element.id, lambda _: changed),
        f"'{element.name}' plays {how}",
        (_element_path(variant, element.id),),
    )


def _set_chat_message(document: AlertDocument, args: SetChatMessageArguments, context: EditContext) -> Edit:
    del context
    variant: Final = _variant(document, args.variant)
    summary: Final = f"{'Removed' if args.text is None else 'Set'} the chat message of '{variant.label}'"
    return _edit(
        _replace_variant(document, variant.model_copy(update={"chat": args.text})),
        summary,
        (f"{_variant_path(variant)}/chat",),
    )


def _set_hold(document: AlertDocument, args: SetHoldArguments, context: EditContext) -> Edit:
    del context
    variant: Final = _variant(document, args.variant)
    hold: Final = args.hold
    what: Final = (
        f"until the last timed item ends, at least {hold.min_ms} ms"
        if isinstance(hold, UntilLastHold)
        else f"{hold.ms} ms"
    )
    return _edit(
        _replace_variant(document, variant.model_copy(update={"hold": hold})),
        f"Set the hold of '{variant.label}' to {what}",
        (f"{_variant_path(variant)}/hold",),
    )


# --- The registry ---


def _edit_operation[A: Arguments](
    name: str, description: str, arguments: type[A], apply: ApplyFunction[A]
) -> Operation[Any]:
    return Operation(
        name=name,
        description=description,
        permission=AlertPermission.EDIT,
        kind=OperationKind.EDIT,
        arguments=arguments,
        apply=apply,
    )


def _operations() -> Iterator[Operation[Any]]:
    yield Operation(
        name="create_alert",
        description="Creates an alert for a Twitch event kind, with one empty 'Otherwise' variant.",
        permission=AlertPermission.EDIT,
        kind=OperationKind.CREATE,
        arguments=CreateAlertArguments,
        takes_alert=False,
        takes_revision=False,
    )
    yield Operation(
        name="duplicate_alert",
        description=(
            "Copies an alert as a new alert, optionally for another event kind (conditions and placeholders that "
            + "don't fit are dropped, with warnings)."
        ),
        permission=AlertPermission.EDIT,
        kind=OperationKind.CREATE,
        arguments=DuplicateAlertArguments,
        takes_revision=False,
    )
    yield _edit_operation("rename_alert", "Renames an alert (names are unique).", RenameAlertArguments, _rename_alert)
    yield _edit_operation("set_lane", "Sets the lane and run mode of the alert's script.", SetLaneArguments, _set_lane)
    yield _edit_operation("set_layer", "Sets the stage layer the alert shows on.", SetLayerArguments, _set_layer)
    yield _edit_operation(
        "set_anonymous_name",
        "Sets what {user} says for anonymous gifts and cheers.",
        SetAnonymousNameArguments,
        _set_anonymous_name,
    )
    yield _edit_operation(
        "add_variant",
        "Adds a variant, empty or as a copy of another; the 'Otherwise' variant stays last.",
        AddVariantArguments,
        _add_variant,
    )
    yield _edit_operation(
        "remove_variant", "Removes a variant (not the 'Otherwise' one).", RemoveVariantArguments, _remove_variant
    )
    yield _edit_operation(
        "move_variant",
        "Moves a variant up or down (the first whose conditions all hold plays).",
        MoveVariantArguments,
        _move_variant,
    )
    yield _edit_operation("rename_variant", "Renames a variant.", RenameVariantArguments, _rename_variant)
    yield _edit_operation(
        "set_conditions",
        "Sets a variant's conditions (all must hold) on the event's condition fields.",
        SetConditionsArguments,
        _set_conditions,
    )
    yield _edit_operation(
        "set_plays", "Sets whether a variant plays an alert or nothing.", SetPlaysArguments, _set_plays
    )
    yield _edit_operation(
        "add_element", "Adds an element (or an empty group) to a variant's scene.", AddElementArguments, _add_element
    )
    yield _edit_operation(
        "remove_element",
        "Removes an element (a group with its children; items that start after it start at their current time).",
        RemoveElementArguments,
        _remove_element,
    )
    yield _edit_operation(
        "duplicate_element",
        "Copies an element (a group with its children) just in front of it.",
        DuplicateElementArguments,
        _duplicate_element,
    )
    yield _edit_operation("rename_element", "Renames an element.", RenameElementArguments, _rename_element)
    yield _edit_operation(
        "move_element", "Moves an element (relative to its group or the anchor).", MoveElementArguments, _move_element
    )
    yield _edit_operation(
        "reorder_element",
        "Moves an element to another position or group (later elements draw on top).",
        ReorderElementArguments,
        _reorder_element,
    )
    yield _edit_operation(
        "group_elements", "Puts elements of the same group into a new group.", GroupElementsArguments, _group_elements
    )
    yield _edit_operation(
        "ungroup_element", "Replaces a group by its children.", UngroupElementArguments, _ungroup_element
    )
    yield _edit_operation(
        "set_element_props", "Changes some of an element's style fields.", SetElementPropsArguments, _set_element_props
    )
    yield _edit_operation(
        "set_text", "Sets a text element's text (with the event's placeholders).", SetTextArguments, _set_text
    )
    yield _edit_operation("set_font", "Sets a text element's font, size and weight.", SetFontArguments, _set_font)
    yield _edit_operation(
        "set_asset", "Sets the asset of an image, GIF or video element.", SetAssetArguments, _set_asset
    )
    yield _edit_operation("set_anchor", "Moves a variant's anchor point.", SetAnchorArguments, _set_anchor)
    yield _edit_operation(
        "set_motion", "Sets or removes an element's enter or exit motion.", SetMotionArguments, _set_motion
    )
    yield _edit_operation("add_tween", "Adds a tween to an element.", AddTweenArguments, _add_tween)
    yield _edit_operation("update_tween", "Changes a tween of an element.", UpdateTweenArguments, _update_tween)
    yield _edit_operation("remove_tween", "Removes a tween of an element.", RemoveTweenArguments, _remove_tween)
    yield _edit_operation("add_sound", "Adds a sound to a variant.", AddSoundArguments, _add_sound)
    yield _edit_operation("update_sound", "Changes a sound of a variant.", UpdateSoundArguments, _update_sound)
    yield _edit_operation("add_speech", "Adds a text read out (TTS) to a variant.", AddSpeechArguments, _add_speech)
    yield _edit_operation("update_speech", "Changes a TTS item of a variant.", UpdateSpeechArguments, _update_speech)
    yield _edit_operation(
        "remove_audio",
        "Removes a sound or TTS item (items that start after it start at their current time).",
        RemoveAudioArguments,
        _remove_audio,
    )
    yield _edit_operation(
        "reorder_audio", "Moves a sound or TTS item in the variant's audio list.", ReorderAudioArguments, _reorder_audio
    )
    yield _edit_operation(
        "set_start",
        "Sets when an element or audio item starts: at a time, or after another item ends or has entered.",
        SetStartArguments,
        _set_start,
    )
    yield _edit_operation(
        "set_repeat",
        "Sets how often a GIF or video plays, and whether it keeps its last frame until the outro.",
        SetRepeatArguments,
        _set_repeat,
    )
    yield _edit_operation(
        "set_chat_message", "Sets or removes a variant's chat message.", SetChatMessageArguments, _set_chat_message
    )
    yield _edit_operation("set_hold", "Sets how long a variant holds.", SetHoldArguments, _set_hold)
    for name, description, arguments in (
        ("undo", "Undoes the last change of the draft.", NoArguments),
        ("redo", "Redoes the last undone change of the draft.", NoArguments),
        ("restore_revision", "Makes an earlier revision of the draft the draft again.", RestoreRevisionArguments),
        ("discard_draft", "Replaces the draft with the published version.", NoArguments),
    ):
        yield Operation(
            name=name,
            description=description,
            permission=AlertPermission.EDIT,
            kind=OperationKind.HISTORY,
            arguments=arguments,
        )
    yield Operation(
        name="publish",
        description=(
            "Publishes the draft: generates and checks its script and templates; the live alert plays it from the "
            + "next event on."
        ),
        permission=AlertPermission.PUBLISH,
        kind=OperationKind.STATE,
        arguments=NoArguments,
    )
    yield Operation(
        name="set_enabled",
        description="Enables or disables a published alert (switches its generated script on or off).",
        permission=AlertPermission.PUBLISH,
        kind=OperationKind.STATE,
        arguments=SetEnabledArguments,
    )
    yield Operation(
        name="delete_alert",
        description="Deletes an alert with its history, its generated script and its templates.",
        permission=AlertPermission.PUBLISH,
        kind=OperationKind.STATE,
        arguments=NoArguments,
    )
    yield Operation(
        name="convert_to_script",
        description=(
            "Turns the published version of an alert into an ordinary, editable script for good, and deletes the "
            + "alert with its history (unpublished changes are lost). Can't be undone."
        ),
        permission=AlertPermission.CONVERT,
        kind=OperationKind.STATE,
        arguments=NoArguments,
    )
    yield Operation(
        name="preview",
        description=(
            "Runs the script generated from the alert's draft (or its published version) for a fake event, as a "
            + "preview on a virtual clock: nothing shows on stream or goes to the chat. Returns the timed scene (what "
            + "the overlay, TTS and the chat would get, and when), the seed and the variant that played."
        ),
        permission=AlertPermission.PREVIEW,
        kind=OperationKind.PREVIEW,
        arguments=PreviewArguments,
        takes_revision=False,
    )
    yield Operation(
        name="test_on_stream",
        description=(
            "Plays the script generated from the alert's draft (or its published version) for a fake event on the "
            + "real overlay, with its sounds and TTS. Chat and Discord messages are only recorded, never sent; stored "
            + "values don't change, and nothing goes into the Event Log. Returns what played."
        ),
        permission=AlertPermission.TEST_ON_STREAM,
        kind=OperationKind.TEST_ON_STREAM,
        arguments=StreamTestArguments,
        takes_revision=False,
    )
    yield Operation(
        name="list_alerts",
        description="Lists the alerts with their event kinds and revisions.",
        permission=AlertPermission.VIEW,
        kind=OperationKind.QUERY,
        arguments=NoArguments,
        takes_alert=False,
        takes_revision=False,
    )
    yield Operation(
        name="get_alert",
        description="Gets an alert's draft (or a stored revision) with its revision numbers.",
        permission=AlertPermission.VIEW,
        kind=OperationKind.QUERY,
        arguments=GetAlertArguments,
        takes_revision=False,
    )
    yield Operation(
        name="list_revisions",
        description="Lists the stored revisions of an alert's draft, the newest first.",
        permission=AlertPermission.VIEW,
        kind=OperationKind.QUERY,
        arguments=NoArguments,
        takes_revision=False,
    )
    yield Operation(
        name="list_placeholders",
        description="Lists the placeholders an event kind's texts can use.",
        permission=AlertPermission.VIEW,
        kind=OperationKind.QUERY,
        arguments=EventArguments,
        takes_alert=False,
        takes_revision=False,
    )
    yield Operation(
        name="list_condition_fields",
        description="Lists the fields an event kind's conditions can compare, with their operators.",
        permission=AlertPermission.VIEW,
        kind=OperationKind.QUERY,
        arguments=EventArguments,
        takes_alert=False,
        takes_revision=False,
    )


OPERATIONS: Final[Mapping[str, Operation[Any]]] = {operation.name: operation for operation in _operations()}


def find_operation(name: str) -> Operation[Any]:
    """Raises `OperationError` for an unknown name."""
    operation: Final = OPERATIONS.get(name)
    if operation is None:
        raise OperationError(f"There is no operation '{name}'.")
    return operation


def apply_edit(document: AlertDocument, name: str, args: Mapping[str, object], context: EditContext) -> Edit:
    """Applies an edit operation to a document (no permission or revision check: the service does that)."""
    operation: Final = find_operation(name)
    if operation.apply is None:
        raise OperationError(f"'{name}' doesn't change a draft.")
    return operation.apply(document, operation.parse(args), context)
