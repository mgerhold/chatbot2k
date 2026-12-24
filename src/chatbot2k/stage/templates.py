"""Templates (#347): scene descriptions of what an element on the overlay looks like, referred to by name.

A template is a tree of nodes (`Node`): groups, shapes, text, images, GIFs and videos, with positions and styles, plus
the animations it enters and leaves with by default and how long it is meant to show (`duration_ms`, what
`'overlay_wait'` waits for). It's plain JSON (the pydantic models below), so the template editor (#349) and elements
created directly by scripts (#350) can use the same model.

v1 ships the built-in templates in `BUILTIN_TEMPLATES`. Images, GIFs, videos and fonts are assets, referred to by name
(`chatbot2k.stage.assets`). An asset that doesn't exist (any more) isn't an error (#348): that node shows nothing (a
text without its font uses the default font), the rest of the element shows, and the script run gets a warning.

Coordinates are pixels of the 1920x1080 canvas. A node's `x`/`y` are relative to its parent; the root's position is
the element's anchor point: the pop and shake animations scale and shake around it. Text nodes may contain the
placeholder `{text}` (the text a script passes); the server fills it in before it sends the element to the overlay, so
the overlay never interprets a viewer's text.
"""

from dataclasses import dataclass
from typing import Annotated
from typing import Final
from typing import Literal
from typing import Optional
from typing import final

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field

from chatbot2k.stage.assets import AssetKind
from chatbot2k.stage.assets import AssetResolver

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


class _NodeBase(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    x: Coordinate = 0.0
    y: Coordinate = 0.0
    alpha: float = Field(default=1.0, ge=0.0, le=1.0)
    # Degrees, clockwise.
    rotation: float = Field(default=0.0, ge=-360.0, le=360.0)
    scale: float = Field(default=1.0, gt=0.0, le=20.0)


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
    # "sans" or "mono" (the fonts of the admin interface), or the name of a font asset (#348). For a font asset, the
    # server fills in `font_src` (its URL) before it sends the element.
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


class _MediaNode(_NodeBase):
    # The asset's name (`AssetResolver`). The server fills in `src` (its URL) before it sends the element.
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


@final
class VideoNode(_MediaNode):
    """A video (e.g. a WebM with transparency). Its sound plays on the element's layer, in the mixer channel of the
    overlay's sounds."""

    type: Literal["video"] = "video"
    loop: bool = False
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


@final
class TemplateError(ValueError):
    """A template that doesn't exist or can't be used, with a message for the script's author."""


@final
@dataclass(frozen=True)
class FilledTemplate:
    """A template's tree as the overlay gets it, and what's missing from it."""

    root: Node
    # One per asset that doesn't exist (or isn't of the right kind), for the script run (#348).
    warnings: tuple[str, ...] = ()


def _fill(node: Node, text: str, assets: AssetResolver, warnings: list[str]) -> Node:
    match node:
        case GroupNode():
            return node.model_copy(
                update={"children": [_fill(child, text, assets, warnings) for child in node.children]}
            )
        case TextNode():
            filled = node.model_copy(update={"text": node.text.replace(TEXT_PLACEHOLDER, text)})
            if node.font in BUILTIN_FONTS:
                return filled
            font = assets.find(node.font)
            if font is None or font.kind != AssetKind.FONT:
                what = "doesn't exist" if font is None else f"is a {font.kind.value}, not a font"
                warnings.append(f"The font '{node.font}' {what}: the text uses the default font.")
                return filled.model_copy(update={"font": BUILTIN_FONTS[0]})
            return filled.model_copy(update={"font_src": font.url})
        case ImageNode() | GifNode() | VideoNode():
            asset = assets.find(node.asset)
            if asset is None or asset.kind != _ASSET_KINDS[node.type]:
                what = "doesn't exist" if asset is None else f"is a {asset.kind.value}, not a {node.type}"
                warnings.append(f"The asset '{node.asset}' {what}: the overlay skips it.")
                # Shows nothing.
                return GroupNode(x=node.x, y=node.y)
            return node.model_copy(update={"src": asset.url})
        case RectNode():
            return node


def fill_template(template: StageTemplate, text: str, assets: AssetResolver) -> FilledTemplate:
    """The template's tree as the overlay gets it: `{text}` filled in, the assets' URLs in `src` (and `font_src`).
    Raises a `TemplateError` only for a text that is too long: missing assets are skipped, with a warning."""
    if len(text) > MAX_TEXT_LENGTH:
        raise TemplateError(f"The text for a template can have at most {MAX_TEXT_LENGTH} characters.")
    warnings: Final[list[str]] = []
    root: Final = _fill(template.root, text, assets, warnings)
    return FilledTemplate(root=root, warnings=tuple(dict.fromkeys(warnings)))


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
                GifNode(asset="sparkle", x=-400, y=0, width=112, height=112, anchor_y=0.5),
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


def find_template(name: str) -> Optional[StageTemplate]:
    """The template with this name (case and surrounding spaces don't matter)."""
    return _BY_NAME.get(name.strip().lower())


def template_names() -> list[str]:
    return sorted(_BY_NAME)


def require_template(name: str) -> StageTemplate:
    template: Final = find_template(name)
    if template is None:
        raise TemplateError(f"There is no template '{name}'. Use one of: {', '.join(template_names())}.")
    return template
