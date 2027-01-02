"""Templates (#347): scene descriptions of what an element on the overlay looks like, referred to by name.

A template is a tree of nodes (`Node`): groups, shapes, text, images, GIFs and videos, with positions and styles, plus
the animations it enters and leaves with by default and how long it is meant to show (`duration_ms`, what
`'overlay_wait'` waits for). It's plain JSON (the pydantic models below), so the template editor (#349) and elements
created directly by scripts (#350) can use the same model.

The built-in templates are in `BUILTIN_TEMPLATES`; the broadcaster's own ones are stored in the database (#578,
`chatbot2k.stage.stored_templates`), and `find_template` finds both. A stored template's name never shadows a built-in
one's. Images, GIFs, videos and fonts are assets, referred to by their IDs (#704, `chatbot2k.stage.assets`). An asset
that doesn't exist (any more) isn't an error (#348): that node shows nothing (a text without its font uses the default
font), the rest of the element shows, and the script run gets a warning.

Coordinates are pixels of the 1920x1080 canvas. A node's `x`/`y` are relative to its parent; the root's position is
the element's anchor point: the pop and shake animations scale and shake around it. Text nodes may contain the
placeholder `{text}` (the text a script passes); the server fills it in before it sends the element to the overlay, so
the overlay never interprets a viewer's text.

The timeline (#577, for the alert editor #349): an element plays in three phases, intro, hold and outro.

- Any node (a group, too) can have a `motion`: an `enter` preset whose `at_ms` counts from the moment the element
  shows, an `exit` preset whose `at_ms` counts from the moment it's hidden, and `tweens` of x, y, scale, rotation and
  alpha (`at_ms` from the show, optionally `yoyo`: there and back again). Motions compose like the tree: a group's
  motion moves, scales and fades its children with it, and the children's own motions play inside it. On one node,
  the presets act on top of the tweens (fade and pop multiply alpha and scale, slides and shakes add an offset).
- `sounds` are cues the overlay plays on the element's clock, through the mixer channel of the element's layer. A cue
  that is due after the element was removed doesn't play, and one that still plays when it's removed stops.
- `intro_ms` (the end of the last enter motion) and `outro_ms` (the end of the last exit motion, from the hide) are
  known from the template, so the server times waits without asking the overlay. The hold in between is timed by the
  server: it shows the element, waits, and hides it.
- A text node can have a `slot` name, so a script can fill several texts into one template (`overlay.show_texts`):
  the slot's text replaces the node's whole text, in one step, so a `{text}` in a viewer's text stays literal.
- A text node can shrink its text to fit a box (`fit="shrink"`, #622), e.g. a viewer's text of any length in a fixed
  area of an alert. The overlay does the fitting, since only it knows the font's measurements.

The element-level `enter`/`exit` animations stay as they are and animate the whole element around its anchor; the
built-in templates use only those.
"""

import builtins
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING
from typing import Annotated
from typing import Final
from typing import Literal
from typing import Optional
from typing import final

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import ValidationError
from pydantic import model_validator

from chatbot2k.stage.animations import MAX_ANIMATION_MS
from chatbot2k.stage.animations import AnimationPreset
from chatbot2k.stage.animations import EasingName
from chatbot2k.stage.assets import SPARKLE_ASSET_ID
from chatbot2k.stage.assets import AssetKind
from chatbot2k.stage.assets import AssetResolver
from chatbot2k.stage.assets import asset_fits

if TYPE_CHECKING:
    from chatbot2k.database.engine import Database
    from chatbot2k.database.tables import StoredTemplate

logger: Final = logging.getLogger(__name__)

TEXT_PLACEHOLDER: Final = "{text}"
# The fonts a text can have without a font asset.
BUILTIN_FONTS: Final = ("sans", "mono")
# The longest text a script can put into a template.
MAX_TEXT_LENGTH: Final = 500
# How long an element may be meant to show (`duration_ms`).
MAX_DURATION_MS: Final = 60_000

type Color = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]
type Coordinate = Annotated[float, Field(ge=-10_000, le=10_000)]
type Size = Annotated[float, Field(gt=0, le=10_000)]
# When something starts on an element's timeline, in ms (from the show, or for exits from the hide).
type TimelineMs = Annotated[int, Field(ge=0, le=MAX_DURATION_MS)]
# How long a scene (`overlay.play`, #683) may last, and the times in it (ms from the show).
MAX_SCENE_MS: Final = 300_000
type SceneMs = Annotated[int, Field(ge=0, le=MAX_SCENE_MS)]
# How often a GIF or video may repeat (`loops`).
MAX_LOOPS: Final = 1_000
type Name = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,39}$")]
# How many tweens a node may have, and how many sound cues a template.
MAX_TWEENS: Final = 20
MAX_SOUNDS: Final = 8

_MIN_SCALE: Final = 0.0
_MAX_SCALE: Final = 20.0


@final
class MotionClip(BaseModel):
    """An enter or exit preset of a node: it starts `at_ms` after the show (enter) or the hide (exit) and takes
    `duration_ms`. `easing`: the preset's own easing if `None`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    preset: AnimationPreset
    at_ms: TimelineMs = 0
    duration_ms: int = Field(default=400, ge=0, le=MAX_ANIMATION_MS)
    easing: Optional[EasingName] = None

    @property
    def end_ms(self) -> int:
        return self.at_ms + self.duration_ms


type TweenProperty = Literal["x", "y", "scale", "rotation", "alpha"]


@final
class TweenClip(BaseModel):
    """A property of a node going to `to`, from `at_ms` after the show, in `duration_ms`. A later tween of the same
    property takes over from wherever the property is when it starts. With `yoyo`, it comes back to where it started,
    in `duration_ms` again (so it takes twice as long)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    property: TweenProperty
    to: float
    at_ms: TimelineMs = 0
    duration_ms: int = Field(default=400, ge=0, le=MAX_ANIMATION_MS)
    easing: EasingName = "linear"
    yoyo: bool = False

    @model_validator(mode="after")
    def _check_target(self) -> "TweenClip":
        match self.property:
            case "x" | "y":
                valid = -10_000 <= self.to <= 10_000
            case "alpha":
                valid = 0.0 <= self.to <= 1.0
            case "rotation":
                valid = -360.0 <= self.to <= 360.0
            case "scale":
                valid = _MIN_SCALE < self.to <= _MAX_SCALE
        if not valid:
            raise ValueError(f"{self.to} is out of range for a tween of '{self.property}'.")
        return self

    # (`builtins.`: the field `property` shadows the decorator in the class body.)
    @builtins.property
    def end_ms(self) -> int:
        return self.at_ms + self.duration_ms * (2 if self.yoyo else 1)


@final
class NodeMotion(BaseModel):
    """A node's timeline. With a lifetime (#683, set by a scene: `overlay.play`), the node shows from `start_ms` (ms
    after the element shows; before it, it's hidden): its enter and tweens count from there, and a GIF or video starts
    playing there. With `end_ms`, its exit ends exactly at `end_ms` (from the show, whenever the element is hidden), and
    it's hidden from then on; without, its exit counts from the hide as usual."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    enter: Optional[MotionClip] = None
    exit: Optional[MotionClip] = None
    tweens: list[TweenClip] = Field(default_factory=list[TweenClip], max_length=MAX_TWEENS)
    start_ms: SceneMs = 0
    end_ms: Optional[SceneMs] = None

    @model_validator(mode="after")
    def _check_lifetime(self) -> "NodeMotion":
        if self.end_ms is not None and self.end_ms < self.start_ms:
            raise ValueError(f"A node can't end ({self.end_ms} ms) before it starts ({self.start_ms} ms).")
        return self


@final
class SoundCue(BaseModel):
    """A sound asset (its ID, #704) the overlay plays `at_ms` after the element shows (`volume`: linear gain before the
    layer and the mixer). The server fills in `src` (its URL) before it sends the element."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    asset: str = Field(min_length=1, max_length=200)
    src: Optional[str] = None
    at_ms: SceneMs = 0
    volume: float = Field(default=1.0, ge=0.0, le=1.0)
    # The mixer channel it plays in: the overlay's sounds, or TTS (the prepared speech of a scene, #683).
    kind: Literal["overlay", "tts"] = "overlay"


class _NodeBase(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    x: Coordinate = 0.0
    y: Coordinate = 0.0
    alpha: float = Field(default=1.0, ge=0.0, le=1.0)
    # Degrees, clockwise.
    rotation: float = Field(default=0.0, ge=-360.0, le=360.0)
    scale: float = Field(default=1.0, gt=_MIN_SCALE, le=_MAX_SCALE)
    # Its own timeline (#577); `None`: it shows as it is for as long as the element shows.
    motion: Optional[NodeMotion] = None
    # The name a scene times it by (`overlay.play`, #683; the alert editor uses the element's ID).
    id: Optional[Name] = None


@final
class RectNode(_NodeBase):
    """A rectangle (with rounded corners), its top left corner at x/y."""

    type: Literal["rect"] = "rect"
    width: Size
    height: Size
    radius: float = Field(default=0.0, ge=0.0, le=5_000.0)
    fill: Color = "#000000"
    fill_alpha: float = Field(default=1.0, ge=0.0, le=1.0)
    stroke: Optional[Color] = None
    stroke_width: float = Field(default=0.0, ge=0.0, le=100.0)


@final
class TextNode(_NodeBase):
    """A text. `anchor_x`/`anchor_y` (0 to 1) say which point of the text is at x/y (0.5/0.5: its center)."""

    type: Literal["text"] = "text"
    text: str = Field(max_length=2_000)
    # "sans" or "mono" (the fonts of the admin interface), or the ID of a font asset (#348, #704). For a font asset,
    # the server fills in `font_src` (its URL) before it sends the element.
    font: str = Field(default=BUILTIN_FONTS[0], pattern=r"^[a-z0-9][a-z0-9_-]{0,39}$")
    font_src: Optional[str] = None
    font_size: float = Field(default=48.0, ge=4.0, le=500.0)
    font_weight: Literal["400", "500", "600", "700", "800"] = "700"
    fill: Color = "#ffffff"
    stroke: Optional[Color] = None
    stroke_width: float = Field(default=0.0, ge=0.0, le=50.0)
    shadow: bool = False
    align: Literal["left", "center", "right"] = "left"
    # Wraps the text at this width (`None`: no wrapping).
    max_width: Optional[Size] = None
    anchor_x: float = Field(default=0.0, ge=0.0, le=1.0)
    anchor_y: float = Field(default=0.0, ge=0.0, le=1.0)
    # The name scripts fill this text in by (`overlay.show_texts`, #560); `None`: it gets the script's single text.
    slot: Optional[Name] = None
    # Fitting into a box (#622). "shrink": the text wraps at `max_width`, and its font size shrinks from `font_size`
    # down to `min_font_size` until it fits into `max_width` x `max_height`. If it doesn't fit even then, the lines that
    # don't fit are cut off, the last one shown ending with an ellipsis. "none": `font_size` as it is.
    fit: Literal["none", "shrink"] = "none"
    max_height: Optional[Size] = None
    min_font_size: float = Field(default=12.0, ge=4.0, le=500.0)

    @model_validator(mode="after")
    def _check_fit(self) -> "TextNode":
        if self.fit == "shrink":
            if self.max_width is None or self.max_height is None:
                raise ValueError("A text that shrinks to fit needs a box: set both max_width and max_height.")
            if self.min_font_size > self.font_size:
                smallest, size = f"{self.min_font_size:g}", f"{self.font_size:g}"
                raise ValueError(f"The smallest font size ({smallest}) can't be larger than the font size ({size}).")
        return self


class _MediaNode(_NodeBase):
    # The asset's ID (#704, `AssetResolver`). The server fills in `src` (its URL) before it sends the element.
    asset: str = Field(min_length=1, max_length=200)
    src: Optional[str] = None
    # Without a width or height, the media's own size (with only one of them: scaled proportionally).
    width: Optional[Size] = None
    height: Optional[Size] = None
    anchor_x: float = Field(default=0.0, ge=0.0, le=1.0)
    anchor_y: float = Field(default=0.0, ge=0.0, le=1.0)


@final
class ImageNode(_MediaNode):
    type: Literal["image"] = "image"


@final
class GifNode(_MediaNode):
    type: Literal["gif"] = "gif"
    # 1.0 plays at the GIF's own speed.
    speed: float = Field(default=1.0, gt=0.0, le=10.0)
    loop: bool = True
    # Plays this many times, then keeps its last frame (#683); `None`: as `loop` says.
    loops: Optional[int] = Field(default=None, ge=1, le=MAX_LOOPS)


@final
class VideoNode(_MediaNode):
    """A video (e.g. a WebM with transparency). Its sound plays on the element's layer, in the mixer channel of the
    overlay's sounds."""

    type: Literal["video"] = "video"
    loop: bool = False
    # Plays this many times, then keeps its last frame (#683); `None`: as `loop` says.
    loops: Optional[int] = Field(default=None, ge=1, le=MAX_LOOPS)
    # Linear gain of its sound (before the layer and the mixer).
    volume: float = Field(default=1.0, ge=0.0, le=1.0)


@final
class GroupNode(_NodeBase):
    type: Literal["group"] = "group"
    children: list["Node"] = Field(default_factory=list["Node"], max_length=100)


type Node = Annotated[
    GroupNode | RectNode | TextNode | ImageNode | GifNode | VideoNode,
    Field(discriminator="type"),
]
GroupNode.model_rebuild()

_ASSET_KINDS: Final[dict[str, AssetKind]] = {"image": AssetKind.IMAGE, "gif": AssetKind.GIF, "video": AssetKind.VIDEO}


@final
class StageTemplate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,39}$")
    description: str = ""
    # How long the element is meant to show once it has entered ('overlay_wait').
    duration_ms: int = Field(default=5_000, ge=0, le=MAX_DURATION_MS)
    # The animations it enters and leaves with unless the script names others.
    enter: str = "fade"
    exit: str = "fade"
    root: Node
    # Sounds on the element's timeline (#577).
    sounds: list[SoundCue] = Field(default_factory=list[SoundCue], max_length=MAX_SOUNDS)

    @property
    def intro_ms(self) -> int:
        """When the last enter motion of its nodes ends, from the show (0 without node motions). Tweens may go on."""
        return max((motion.enter.end_ms for motion in _motions(self.root) if motion.enter is not None), default=0)

    @property
    def outro_ms(self) -> int:
        """When the last exit motion of its nodes ends, from the hide (0 without node motions)."""
        return max((motion.exit.end_ms for motion in _motions(self.root) if motion.exit is not None), default=0)


def _motions(node: Node) -> list[NodeMotion]:
    own: Final = [] if node.motion is None else [node.motion]
    if isinstance(node, GroupNode):
        return own + [motion for child in node.children for motion in _motions(child)]
    return own


@final
class TemplateError(ValueError):
    """A template that doesn't exist or can't be used, with a message for the script's author."""


@final
@dataclass(frozen=True)
class FilledTemplate:
    """A template's tree as the overlay gets it, and what's missing from it."""

    root: Node
    # The template's sound cues that can play, their URLs in `src` (#577).
    sounds: tuple[SoundCue, ...] = ()
    # One per asset that doesn't exist (or isn't of the right kind), for the script run (#348).
    warnings: tuple[str, ...] = ()


def _fill(
    node: Node, text: str, slots: Optional[Mapping[str, str]], assets: AssetResolver, warnings: list[str]
) -> Node:
    match node:
        case GroupNode():
            return node.model_copy(
                update={"children": [_fill(child, text, slots, assets, warnings) for child in node.children]}
            )
        case TextNode():
            if slots is not None and node.slot is not None:
                # The slot's whole text, in one step: a `{text}` in a viewer's text stays literal.
                filled = node.model_copy(update={"text": slots.get(node.slot, "")})
            else:
                filled = node.model_copy(update={"text": node.text.replace(TEXT_PLACEHOLDER, text)})
            if node.font in BUILTIN_FONTS:
                return filled
            font = assets.find(node.font)
            if font is None or font.kind != AssetKind.FONT:
                what = "doesn't exist" if font is None else f"is a {font.kind.value}, not a font"
                label = node.font if font is None else font.name
                warnings.append(f"The font '{label}' {what}: the text uses the default font.")
                return filled.model_copy(update={"font": BUILTIN_FONTS[0]})
            return filled.model_copy(update={"font_src": font.url})
        case ImageNode() | GifNode() | VideoNode():
            asset = assets.find(node.asset)
            if asset is None or not asset_fits(asset, _ASSET_KINDS[node.type]):
                what = "doesn't exist" if asset is None else f"is a {asset.kind.value}, not a {node.type}"
                label = node.asset if asset is None else asset.name
                warnings.append(f"The asset '{label}' {what}: the overlay skips it.")
                # Shows nothing.
                return GroupNode(x=node.x, y=node.y)
            return node.model_copy(update={"src": asset.url})
        case RectNode():
            return node


def slot_names(node: Node) -> list[str]:
    """The slot names of the text nodes in the tree, in tree order, without repetitions."""
    match node:
        case GroupNode():
            return list(dict.fromkeys(name for child in node.children for name in slot_names(child)))
        case TextNode(slot=str() as slot):
            return [slot]
        case _:
            return []


def fill_template(
    template: StageTemplate, text: str, assets: AssetResolver, slots: Optional[Mapping[str, str]] = None
) -> FilledTemplate:
    """The template's tree as the overlay gets it: `{text}` filled in, the assets' URLs in `src` (and `font_src`).

    With `slots` (`overlay.show_texts`), a text node with a `slot` gets the slot's text as its whole text (empty if
    `slots` has none for it), and the other text nodes get `text` for `{text}`. A slot name the template doesn't have
    is a warning. Raises a `TemplateError` only for a text that is too long: missing assets are skipped, with a
    warning."""
    for value in [text, *(slots or {}).values()]:
        if len(value) > MAX_TEXT_LENGTH:
            raise TemplateError(f"The text for a template can have at most {MAX_TEXT_LENGTH} characters.")
    warnings: Final[list[str]] = []
    if slots is not None:
        known: Final = set(slot_names(template.root))
        warnings.extend(
            f"The template has no text slot '{name}': its text doesn't show." for name in slots if name not in known
        )
    root: Final = _fill(template.root, text, slots, assets, warnings)
    sounds: Final = tuple(_fill_sound(cue, assets, warnings) for cue in template.sounds)
    return FilledTemplate(
        root=root,
        sounds=tuple(cue for cue in sounds if cue is not None),
        warnings=tuple(dict.fromkeys(warnings)),
    )


def _fill_sound(cue: SoundCue, assets: AssetResolver, warnings: list[str]) -> Optional[SoundCue]:
    asset: Final = assets.find(cue.asset)
    if asset is None or asset.kind != AssetKind.SOUND:
        what: Final = "doesn't exist" if asset is None else f"is a {asset.kind.value}, not a sound"
        label: Final = cue.asset if asset is None else asset.name
        warnings.append(f"The asset '{label}' {what}, so no sound plays.")
        return None
    return cue.model_copy(update={"src": asset.url})


def _shadowed_text(text: str, **style: object) -> TextNode:
    return TextNode.model_validate({"text": text, "shadow": True, **style})


BUILTIN_TEMPLATES: Final[tuple[StageTemplate, ...]] = (
    StageTemplate(
        name="alert",
        description="A card at the top with a sparkle and the text. Pops in, fades out.",
        duration_ms=5_000,
        enter="pop",
        exit="fade",
        root=GroupNode(
            x=960,
            y=190,
            children=[
                RectNode(
                    x=-460,
                    y=-90,
                    width=920,
                    height=180,
                    radius=28,
                    fill="#16112b",
                    fill_alpha=0.92,
                    stroke="#8b5cf6",
                    stroke_width=4,
                ),
                GifNode(asset=SPARKLE_ASSET_ID, x=-400, y=0, width=112, height=112, anchor_y=0.5),
                _shadowed_text(
                    TEXT_PLACEHOLDER,
                    x=-260,
                    y=0,
                    font_size=46,
                    max_width=680,
                    anchor_y=0.5,
                ),
            ],
        ),
    ),
    StageTemplate(
        name="banner",
        description="A wide banner along the bottom edge. Slides in from the left and out again.",
        duration_ms=6_000,
        enter="slide-in-left",
        exit="slide-out-left",
        root=GroupNode(
            x=0,
            y=930,
            children=[
                RectNode(x=0, y=0, width=1400, height=110, radius=0, fill="#8b5cf6", fill_alpha=0.95),
                RectNode(x=0, y=0, width=24, height=110, fill="#facc15"),
                _shadowed_text(TEXT_PLACEHOLDER, x=64, y=55, font_size=44, max_width=1300, anchor_y=0.5),
            ],
        ),
    ),
    StageTemplate(
        name="toast",
        description="A small box in the top right corner. Slides in from the right.",
        duration_ms=4_000,
        enter="slide-in-right",
        exit="slide-out-right",
        root=GroupNode(
            x=1880,
            y=60,
            children=[
                RectNode(x=-560, y=0, width=560, height=120, radius=20, fill="#0f172a", fill_alpha=0.9),
                TextNode(
                    text=TEXT_PLACEHOLDER, x=-530, y=60, font_size=32, font_weight="600", max_width=500, anchor_y=0.5
                ),
            ],
        ),
    ),
    StageTemplate(
        name="big-text",
        description="Large text in the middle of the screen, with an outline. Pops in, fades out.",
        duration_ms=3_000,
        enter="pop",
        exit="fade",
        root=TextNode(
            text=TEXT_PLACEHOLDER,
            x=960,
            y=540,
            font_size=120,
            font_weight="800",
            stroke="#16112b",
            stroke_width=12,
            align="center",
            max_width=1700,
            anchor_x=0.5,
            anchor_y=0.5,
            shadow=True,
        ),
    ),
)


_BY_NAME: Final = {template.name: template for template in BUILTIN_TEMPLATES}


def is_builtin_template(name: str) -> bool:
    """Whether a built-in template has this name (case and surrounding spaces don't matter): stored templates may not
    shadow one."""
    return name.strip().lower() in _BY_NAME


def stored_template(row: "StoredTemplate") -> Optional[StageTemplate]:
    """The template of a row of stored templates (#578); `None` if its data isn't a valid template (any more)."""
    try:
        template: Final = StageTemplate.model_validate_json(row.data)
    except ValidationError:
        logger.warning("The stored template '%s' isn't a valid template; it's skipped.", row.name)
        return None
    return template if template.name == row.name else template.model_copy(update={"name": row.name})


def stored_templates(database: "Database") -> list[StageTemplate]:
    """The stored templates (#578) that are valid, by name. One that shadows a built-in (only possible if a later
    version adds a built-in of the same name) is left out: the built-in wins."""
    templates: Final = (stored_template(row) for row in database.get_stored_templates() if row.name not in _BY_NAME)
    return [template for template in templates if template is not None]


def find_template(name: str, database: Optional["Database"] = None) -> Optional[StageTemplate]:
    """The template with this name (case and surrounding spaces don't matter): a built-in one, or one stored in the
    database (#578; `None`: only the built-in ones)."""
    key: Final = name.strip().lower()
    builtin: Final = _BY_NAME.get(key)
    if builtin is not None or database is None or not key:
        return builtin
    row: Final = database.get_stored_template(key)
    return None if row is None else stored_template(row)


def template_names(database: Optional["Database"] = None) -> list[str]:
    """The names of the built-in templates and of the stored ones (#578; `database` `None`: only the built-in ones)."""
    stored: Final = [] if database is None else [template.name for template in stored_templates(database)]
    return sorted([*_BY_NAME, *stored])


def require_template(name: str, database: Optional["Database"] = None) -> StageTemplate:
    template: Final = find_template(name, database)
    if template is None:
        raise TemplateError(f"There is no template '{name}'. Use one of: {', '.join(template_names(database))}.")
    return template
