"""The alert document (#349, decisions of 2026-12-27): what an alert made with the alert editor is, as plain JSON.

- An alert reacts to **one Twitch event kind** (`trigger`; rewards and commands may come later).
- It has an ordered list of **variants**, each a complete alert body: its own scene, audio (sounds and TTS), hold and
  optional chat message. Variants are checked top to bottom and the first whose conditions all hold plays.
  Conditions are fixed comparisons on the event's fields (`alerts.placeholders`), combined with AND. The **last
  variant is the explicit "Otherwise"** and has no conditions. A variant can be "no alert" (`plays` off).
- The **scene** is a tree of elements around an anchor point: groups (which can be nested and are animated together)
  and the template nodes of `stage.templates` (text, rect, image, GIF, video), so an element is the same thing in a
  template and in an alert. Each element has an enter and an exit motion and tweens (intro / hold / outro, #577).
- **Timing (#683, decided 2027-01-01):** every element and audio item has a start rule: at a time after the show, or
  after another item ends or (for elements) has entered, with an offset that may be negative. Items with an end are
  the sounds and TTS items, and GIFs and videos that play a number of times with their own lifetime (the entrance at
  their start, the exit ending exactly at their end); the others stay until the outro. Only items with an end can be
  followed ("after X ends"). The hold lasts "until the last timed item ends, at least N" or a fixed time, after the
  intro (the last entrance of the elements that stay until the outro). The generated script computes all of this at
  run time (`codegen`), so lengths that depend on the run (TTS) and the assets are exact.
- Texts are written with placeholders (`{user}`); a text that uses a placeholder its event doesn't have is invalid.
- IDs (`al_…`, `va_…`, `el_…`, `sn_…` for audio items, `tw_…`) are stable and short, so operations, undo and an
  assistant refer to things by ID, not by index. Alert and variant IDs are unique in the document; element, tween and
  audio IDs are unique in their variant, and a copy of a variant keeps them, so the same element has the same ID in
  each variant.

A document is only ever valid: the models check everything that depends on the event kind, too, so an operation that
would produce an invalid document is refused. Code generation (A5) turns the published document into a v3 event
script and one stored template per variant.
"""

from collections.abc import Iterator
from typing import Annotated
from typing import Final
from typing import Literal
from typing import Optional
from typing import final

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import model_validator

from chatbot2k.alerts.placeholders import ConditionKind
from chatbot2k.alerts.placeholders import ConditionOperator
from chatbot2k.alerts.placeholders import check_text
from chatbot2k.alerts.placeholders import find_condition_field
from chatbot2k.alerts.placeholders import has_message
from chatbot2k.lanes import MAX_LANE_NAME_LENGTH
from chatbot2k.lanes import RunMode
from chatbot2k.stage.templates import MAX_LOOPS
from chatbot2k.stage.templates import MAX_TEXT_LENGTH
from chatbot2k.stage.templates import MAX_TWEENS
from chatbot2k.stage.templates import Coordinate
from chatbot2k.stage.templates import GifNode
from chatbot2k.stage.templates import GroupNode
from chatbot2k.stage.templates import MotionClip
from chatbot2k.stage.templates import Node
from chatbot2k.stage.templates import TextNode
from chatbot2k.stage.templates import TimelineMs
from chatbot2k.stage.templates import TweenClip
from chatbot2k.stage.templates import VideoNode
from chatbot2k.twitch_events.models import TwitchEventKind

# 2: the timing model of #683 (start rules, repeat counts, audio items, the hold "until the last timed item ends").
SCHEMA_VERSION: Final = 2

MAX_VARIANTS: Final = 8
MAX_CONDITIONS: Final = 8
# Elements per scene, groups included, and how deep groups may be nested.
MAX_ELEMENTS: Final = 30
MAX_GROUP_DEPTH: Final = 5
# Audio items (sounds and TTS) per variant.
MAX_AUDIO: Final = 8
# How far an "after" rule may shift an item (either way).
MAX_OFFSET_MS: Final = 60_000
MAX_NAME_LENGTH: Final = 60
# A Twitch chat message.
MAX_CHAT_LENGTH: Final = 500

DEFAULT_LANE: Final = "alerts"
DEFAULT_ANONYMOUS_NAME: Final = "Anonymous"
DEFAULT_HOLD_MS: Final = 4_000
OTHERWISE_LABEL: Final = "Otherwise"

ID_PATTERN: Final = r"^(al|va|el|sn|tw)_[a-z0-9]{1,16}$"
type AlertId = Annotated[str, Field(pattern=r"^al_[a-z0-9]{1,16}$")]
type VariantId = Annotated[str, Field(pattern=r"^va_[a-z0-9]{1,16}$")]
type ElementId = Annotated[str, Field(pattern=r"^el_[a-z0-9]{1,16}$")]
type SoundId = Annotated[str, Field(pattern=r"^sn_[a-z0-9]{1,16}$")]
# An element or an audio item: what a start rule can follow.
type ItemId = Annotated[str, Field(pattern=r"^(el|sn)_[a-z0-9]{1,16}$")]
type TweenId = Annotated[str, Field(pattern=r"^tw_[a-z0-9]{1,16}$")]
type DisplayName = Annotated[str, Field(min_length=1, max_length=MAX_NAME_LENGTH)]
type LaneName = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]*$", max_length=MAX_LANE_NAME_LENGTH)]

# `id` and `loops` come from the element (its ID and repeat count).
_LOCKED_NODE_FIELDS: Final = ("motion", "src", "font_src", "slot", "id", "loops")
_REPEATABLE: Final = (GifNode, VideoNode)


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


@final
class EventTrigger(_Model):
    """What the alert reacts to: one Twitch event kind."""

    type: Literal["event"] = "event"
    event: TwitchEventKind


@final
class LaneSettings(_Model):
    """The lane the generated script runs in (#342); all alerts share the lane `alerts` in queue mode by default."""

    name: LaneName = DEFAULT_LANE
    run_mode: RunMode = RunMode.QUEUE


@final
class Condition(_Model):
    """A comparison of one of the event's condition fields (`alerts.placeholders.condition_fields`)."""

    field: str = Field(min_length=1, max_length=40)
    op: ConditionOperator = "=="
    value: bool | int | str


@final
class AlertTween(_Model):
    id: TweenId
    tween: TweenClip


@final
class AtStart(_Model):
    """Starts `at_ms` after the show."""

    mode: Literal["at"] = "at"
    at_ms: TimelineMs = 0


@final
class AfterStart(_Model):
    """Starts when another item of the variant ends (`edge` "end"; only items with an end) or has entered (`edge`
    "entered": an element's start plus its entrance), shifted by `offset_ms` (negative: earlier, e.g. to overlap). A
    start before the show is at the show."""

    mode: Literal["after"] = "after"
    item: ItemId
    edge: Literal["end", "entered"] = "end"
    offset_ms: int = Field(default=0, ge=-MAX_OFFSET_MS, le=MAX_OFFSET_MS)


type StartRule = Annotated[AtStart | AfterStart, Field(discriminator="mode")]


@final
class ElementMotion(_Model):
    """An element's motions (#577): `enter` from its start, `exit` in the outro (or, for an element with its own
    lifetime, ending at its end), `tweens` from its start."""

    enter: Optional[MotionClip] = None
    exit: Optional[MotionClip] = None
    tweens: list[AlertTween] = Field(default_factory=list[AlertTween], max_length=MAX_TWEENS)


@final
class AlertElement(_Model):
    """An element of a scene. `node` holds its look (a template node; its `x`/`y` are relative to its parent group or
    the scene's anchor). A group's `node` is a `GroupNode` without children: its children are in `children`, so each
    has an ID and a name. The node's `motion` stays empty (the element's `motion` has IDs for its tweens), and so do
    the fields the server fills in (`src`, `font_src`) and the text slot (code generation assigns it)."""

    id: ElementId
    name: DisplayName
    node: Node
    children: list["AlertElement"] = Field(default_factory=list["AlertElement"], max_length=MAX_ELEMENTS)
    motion: ElementMotion = Field(default_factory=ElementMotion)
    start: StartRule = Field(default_factory=AtStart)
    # GIFs and videos: how often they play (`None`: forever). With a repeat count the element has its own lifetime
    # (it ends when it has played), unless `keep_last_frame`: then its last frame stays until the outro.
    repeat: Optional[int] = Field(default=None, ge=1, le=MAX_LOOPS)
    keep_last_frame: bool = False

    @property
    def kind(self) -> str:
        return self.node.type

    @property
    def is_group(self) -> bool:
        return isinstance(self.node, GroupNode)

    @property
    def has_end(self) -> bool:
        """Whether it has its own lifetime (a GIF or video that plays a number of times): it can be followed."""
        return self.repeat is not None and not self.keep_last_frame

    @model_validator(mode="after")
    def _check(self) -> "AlertElement":
        if isinstance(self.node, GroupNode):
            if self.node.children:
                raise ValueError("A group's children are elements of their own (`children`), not nodes.")
        elif self.children:
            raise ValueError(f"Only groups have children, not a {self.node.type}.")
        for name in _LOCKED_NODE_FIELDS:
            if getattr(self.node, name, None) is not None:
                raise ValueError(f"An element's node can't set '{name}'.")
        if self.repeat is not None and not isinstance(self.node, _REPEATABLE):
            raise ValueError(f"Only GIFs and videos have a repeat count, not a {self.node.type}.")
        if self.keep_last_frame and self.repeat is None:
            raise ValueError("Only a GIF or video that plays a number of times can keep its last frame.")
        return self


@final
class Point(_Model):
    x: Coordinate
    y: Coordinate


@final
class Scene(_Model):
    """The elements of a variant, positioned relative to `anchor` (the point pop and shake animations work around).
    Earlier elements are drawn below later ones."""

    anchor: Point = Point(x=960, y=190)
    elements: list[AlertElement] = Field(default_factory=list[AlertElement], max_length=MAX_ELEMENTS)

    @model_validator(mode="after")
    def _check(self) -> "Scene":
        count: Final = sum(1 for _ in walk_elements(self.elements))
        if count > MAX_ELEMENTS:
            raise ValueError(f"A scene can have at most {MAX_ELEMENTS} elements (groups included), not {count}.")
        if _depth(self.elements) > MAX_GROUP_DEPTH:
            raise ValueError(f"Groups can be nested at most {MAX_GROUP_DEPTH} deep.")
        return self


@final
class AlertSound(_Model):
    """A sound, played by the overlay through the layer's mixer channel (#577). It ends when the asset has played."""

    kind: Literal["sound"] = "sound"
    id: SoundId
    name: DisplayName
    asset: str = Field(min_length=1, max_length=200)
    start: StartRule = Field(default_factory=AtStart)
    volume: float = Field(default=1.0, ge=0.0, le=1.0)


@final
class AlertSpeech(_Model):
    """A text read out (TTS) in the TTS channel of the mixer (`only_with_message`: only if the user wrote a message).
    The script prepares it before the alert plays, so its length is known (#683); it ends when it has been read."""

    kind: Literal["speech"] = "speech"
    id: SoundId
    name: DisplayName
    text: str = Field(min_length=1, max_length=MAX_TEXT_LENGTH)
    only_with_message: bool = False
    # `None`: the TTS default.
    language: Optional[Literal["en", "de"]] = None
    start: StartRule = Field(default_factory=AtStart)
    volume: float = Field(default=1.0, ge=0.0, le=1.0)


type AlertAudio = Annotated[AlertSound | AlertSpeech, Field(discriminator="kind")]
# Anything with a start rule.
type TimedItem = AlertElement | AlertSound | AlertSpeech


@final
class FixedHold(_Model):
    mode: Literal["fixed"] = "fixed"
    ms: TimelineMs = DEFAULT_HOLD_MS


@final
class UntilLastHold(_Model):
    """Holds until the last item with an end has ended, but at least `min_ms` after the intro."""

    mode: Literal["until_last"] = "until_last"
    min_ms: TimelineMs = DEFAULT_HOLD_MS


type Hold = Annotated[FixedHold | UntilLastHold, Field(discriminator="mode")]


@final
class Variant(_Model):
    id: VariantId
    label: DisplayName
    when: list[Condition] = Field(default_factory=list[Condition], max_length=MAX_CONDITIONS)
    # "No alert": nothing shows, plays or is sent when this variant matches.
    plays: bool = True
    scene: Scene = Field(default_factory=Scene)
    audio: list[AlertAudio] = Field(default_factory=list[AlertAudio], max_length=MAX_AUDIO)
    # Sent when the alert starts.
    chat: Optional[str] = Field(default=None, min_length=1, max_length=MAX_CHAT_LENGTH)
    hold: Hold = Field(default_factory=UntilLastHold)

    def items(self) -> dict[str, TimedItem]:
        """Every element (nested ones too) and audio item, by ID."""
        found: Final[dict[str, TimedItem]] = {element.id: element for element in walk_elements(self.scene.elements)}
        found.update((item.id, item) for item in self.audio)
        return found

    def speech_items(self) -> list[AlertSpeech]:
        return [item for item in self.audio if isinstance(item, AlertSpeech)]


@final
class AlertDocument(_Model):
    schema_version: Literal[2] = SCHEMA_VERSION
    id: AlertId
    name: DisplayName
    trigger: EventTrigger
    lane: LaneSettings = Field(default_factory=LaneSettings)
    # The layer the scene shows on; `None`: the layer the overlay's sounds are routed to.
    layer: Optional[str] = Field(default=None, min_length=1, max_length=50)
    # The name `{user}` stands for when the user is anonymous (gifts and cheers).
    anonymous_name: DisplayName = DEFAULT_ANONYMOUS_NAME
    variants: list[Variant] = Field(min_length=1, max_length=MAX_VARIANTS)

    @property
    def event(self) -> TwitchEventKind:
        return self.trigger.event

    @property
    def otherwise(self) -> Variant:
        return self.variants[-1]

    @model_validator(mode="after")
    def _check(self) -> "AlertDocument":
        _check_unique_ids(self)
        if self.otherwise.when:
            raise ValueError(f"The last variant is the '{OTHERWISE_LABEL}' variant and can't have conditions.")
        for variant in self.variants:
            _check_variant(variant, self.event)
        return self

    def variant(self, variant_id: str) -> Variant:
        """Raises `KeyError` if there is no such variant."""
        found: Final = next((variant for variant in self.variants if variant.id == variant_id), None)
        if found is None:
            raise KeyError(f"The alert has no variant '{variant_id}'.")
        return found

    def ids(self) -> set[str]:
        return set(_all_ids(self))


def walk_elements(elements: list[AlertElement]) -> Iterator[AlertElement]:
    """The elements and all their descendants, depth first, in drawing order."""
    for element in elements:
        yield element
        yield from walk_elements(element.children)


def _depth(elements: list[AlertElement]) -> int:
    return max((1 + _depth(element.children) for element in elements if element.is_group), default=0)


def _variant_ids(variant: Variant) -> Iterator[str]:
    """The IDs of a variant's elements, tweens and sounds."""
    for element in walk_elements(variant.scene.elements):
        yield element.id
        yield from (tween.id for tween in element.motion.tweens)
    yield from (item.id for item in variant.audio)


def _all_ids(document: AlertDocument) -> Iterator[str]:
    yield document.id
    for variant in document.variants:
        yield variant.id
        yield from _variant_ids(variant)


def _check_unique(ids: Iterator[str]) -> None:
    seen: Final[set[str]] = set()
    for id_ in ids:
        if id_ in seen:
            raise ValueError(f"The ID '{id_}' is used twice.")
        seen.add(id_)


def _check_unique_ids(document: AlertDocument) -> None:
    """The alert's and the variants' IDs are unique in the document; the IDs of elements, tweens and sounds are unique
    in their variant (a copy of a variant keeps them, so the same element has the same ID in each variant)."""
    _check_unique(iter([document.id, *(variant.id for variant in document.variants)]))
    for variant in document.variants:
        _check_unique(_variant_ids(variant))


def _check_variant(variant: Variant, event: TwitchEventKind) -> None:
    where: Final = f"Variant '{variant.label}'"
    for condition in variant.when:
        problem = condition_problem(condition, event)
        if problem is not None:
            raise ValueError(f"{where}: {problem}")
    for text in variant_texts(variant):
        try:
            check_text(text, event)
        except ValueError as error:
            raise ValueError(f"{where}: {error}") from None
    for speech in variant.speech_items():
        if speech.only_with_message and not has_message(event):
            raise ValueError(f"{where}: TTS 'only with a message' needs an event with a message.")
    timing: Final = timing_problem(variant)
    if timing is not None:
        raise ValueError(f"{where}: {timing}")


def has_end(item: TimedItem) -> bool:
    """Whether an item has an end that others can follow: audio items, and elements with their own lifetime."""
    return item.has_end if isinstance(item, AlertElement) else True


def timing_problem(variant: Variant) -> Optional[str]:
    """Why the start rules of a variant can't be computed (an unknown or endless item, itself, a cycle); `None` if
    they can."""
    items: Final = variant.items()
    for item in items.values():
        rule = item.start
        if not isinstance(rule, AfterStart):
            continue
        target = items.get(rule.item)
        if target is None:
            return f"'{item.name}' starts after '{rule.item}', which isn't in the variant."
        if target is item:
            return f"'{item.name}' can't start after itself."
        if rule.edge == "end" and not has_end(target):
            return (
                f"'{item.name}' starts after '{target.name}' ends, but '{target.name}' has no end "
                + "(it stays until the outro)."
            )
        if rule.edge == "entered" and not isinstance(target, AlertElement):
            return f"'{item.name}' starts after '{target.name}' has entered, but only elements enter."
    try:
        timing_order(variant)
    except ValueError as error:
        return str(error)
    return None


def timing_order(variant: Variant) -> list[TimedItem]:
    """The variant's items in an order in which each comes after the item its start follows: elements in drawing
    order, then the audio items, with each moved after what it follows. Raises `ValueError` for a cycle."""
    items: Final = variant.items()
    order: Final[list[TimedItem]] = []
    state: Final[dict[str, int]] = {}  # 1: being placed, 2: placed

    def place(item: TimedItem, chain: tuple[str, ...]) -> None:
        if state.get(item.id) == 2:
            return
        if state.get(item.id) == 1:
            names = " → ".join(f"'{items[id_].name}'" for id_ in (*chain, item.id))
            raise ValueError(f"The start rules go in a circle: {names}.")
        state[item.id] = 1
        rule = item.start
        if isinstance(rule, AfterStart) and rule.item in items:
            place(items[rule.item], (*chain, item.id))
        state[item.id] = 2
        order.append(item)

    for item in items.values():
        place(item, ())
    return order


def variant_texts(variant: Variant) -> Iterator[str]:
    """Every text of a variant that can contain placeholders."""
    for element in walk_elements(variant.scene.elements):
        if isinstance(element.node, TextNode):
            yield element.node.text
    for speech in variant.speech_items():
        yield speech.text
    if variant.chat is not None:
        yield variant.chat


def condition_problem(condition: Condition, event: TwitchEventKind) -> Optional[str]:
    """Why a condition can't be used with an event kind; `None` if it can."""
    field: Final = find_condition_field(event, condition.field)
    if field is None:
        return f"the event '{event.value}' has no condition field '{condition.field}'."
    if condition.op not in field.operators:
        return f"'{condition.field}' can't be compared with '{condition.op}' (only {', '.join(field.operators)})."
    value: Final = condition.value
    match field.kind:
        case ConditionKind.NUMBER:
            if isinstance(value, bool) or not isinstance(value, int):
                return f"'{condition.field}' is compared with a whole number."
        case ConditionKind.FLAG:
            if not isinstance(value, bool):
                return f"'{condition.field}' is compared with true or false."
        case ConditionKind.CHOICE:
            if not isinstance(value, str) or value not in field.choices:
                return f"'{condition.field}' is one of {', '.join(field.choices)}."
    return None


def condition_text(condition: Condition) -> str:
    """A condition as people read it ("bits >= 100", "is anonymous")."""
    if isinstance(condition.value, bool):
        negated: Final = (condition.op == "!=") == (condition.value is True)
        return ("not " if negated else "") + condition.field.replace("_", " ")
    return f"{condition.field} {condition.op} {condition.value}"
