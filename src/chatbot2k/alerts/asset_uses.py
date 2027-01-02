"""Which alerts use an asset, and taking a deleted asset out of them (#703).

An alert uses an asset in an image, GIF or video element (`node.asset`), in a text element's font (`node.font`) and in
a sound (`AlertSound.asset`), always by its ID (#704). When the asset is deleted, the confirmation lists the alerts
and their variants that use it (`document_asset_uses`), and confirming takes it out of them (`without_asset`):

- Its image, GIF and video elements and its sounds are removed. Items that started after a removed item keep their
  current start time (an "at" start rule, as when an element is removed in the editor), estimated from the start rules
  and the assets' lengths (`estimated_starts`; a TTS item counts as 0 s, since its length is only known at run time).
- A text that used it as its font keeps its place and gets the default font.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.alerts.document import AfterStart
from chatbot2k.alerts.document import AlertDocument
from chatbot2k.alerts.document import AlertElement
from chatbot2k.alerts.document import AlertSound
from chatbot2k.alerts.document import AlertSpeech
from chatbot2k.alerts.document import TimedItem
from chatbot2k.alerts.document import Variant
from chatbot2k.alerts.document import timing_order
from chatbot2k.alerts.document import walk_elements
from chatbot2k.alerts.operations import replace_variant
from chatbot2k.alerts.operations import validated
from chatbot2k.alerts.operations import without_items
from chatbot2k.stage.templates import BUILTIN_FONTS
from chatbot2k.stage.templates import GifNode
from chatbot2k.stage.templates import ImageNode
from chatbot2k.stage.templates import TextNode
from chatbot2k.stage.templates import VideoNode

# An asset's length in milliseconds by its ID (`None`: unknown, or not an asset with a length).
type AssetLength = Callable[[str], Optional[int]]

_DEFAULT_FONT: Final = BUILTIN_FONTS[0]


@final
@dataclass(frozen=True)
class AssetUse:
    """An item of a variant that uses the asset: `kind` is the element's kind ("image", "gif", "video", "text") or
    "sound"; `is_font`: a text that uses it as its font (it stays, with the default font)."""

    variant: str
    item: str
    kind: str
    is_font: bool = False


@final
@dataclass(frozen=True)
class AlertAssetUses:
    """An alert that uses the asset (in its draft or its published version), with the items that use it."""

    alert: str
    name: str
    uses: tuple[AssetUse, ...]

    @property
    def variants(self) -> list[str]:
        """The labels of the variants that use it, in order."""
        return list(dict.fromkeys(use.variant for use in self.uses))


def _uses_in(variant: Variant, asset_id: str) -> list[AssetUse]:
    found: Final[list[AssetUse]] = []
    for element in walk_elements(variant.scene.elements):
        node = element.node
        if isinstance(node, ImageNode | GifNode | VideoNode) and node.asset == asset_id:
            found.append(AssetUse(variant=variant.label, item=element.name, kind=node.type))
        elif isinstance(node, TextNode) and node.font == asset_id:
            found.append(AssetUse(variant=variant.label, item=element.name, kind=node.type, is_font=True))
    found.extend(
        AssetUse(variant=variant.label, item=item.name, kind=item.kind)
        for item in variant.audio
        if isinstance(item, AlertSound) and item.asset == asset_id
    )
    return found


def document_asset_uses(document: AlertDocument, asset_id: str) -> list[AssetUse]:
    """The items of the document's variants (in order) that use the asset."""
    return [use for variant in document.variants for use in _uses_in(variant, asset_id)]


def _length(item: TimedItem, asset_length: AssetLength) -> int:
    """How long an item with an end lasts (0 if unknown)."""
    match item:
        case AlertSound(asset=asset):
            return asset_length(asset) or 0
        case AlertSpeech():
            return 0
        case AlertElement(node=GifNode(asset=asset) | VideoNode(asset=asset), repeat=int(repeat)):
            return (asset_length(asset) or 0) * repeat
        case _:
            return 0


def estimated_starts(variant: Variant, asset_length: AssetLength) -> dict[str, int]:
    """When each item of the variant starts (ms after the show), computed from the start rules as the generated
    script does, with the assets' lengths (`asset_length`) and TTS items as 0 s."""
    items: Final = variant.items()
    starts: Final[dict[str, int]] = {}
    for item in timing_order(variant):
        rule = item.start
        if not isinstance(rule, AfterStart):
            starts[item.id] = rule.at_ms
            continue
        target = items[rule.item]
        base = starts[target.id]
        if rule.edge == "end":
            base += _length(target, asset_length)
        elif isinstance(target, AlertElement) and target.motion.enter is not None:
            base += target.motion.enter.end_ms
        starts[item.id] = max(0, base + rule.offset_ms)
    return starts


def _variant_without_asset(variant: Variant, asset_id: str, asset_length: AssetLength) -> Variant:
    removed: Final = {
        element.id
        for element in walk_elements(variant.scene.elements)
        if isinstance(element.node, ImageNode | GifNode | VideoNode) and element.node.asset == asset_id
    } | {item.id for item in variant.audio if isinstance(item, AlertSound) and item.asset == asset_id}
    result: Variant = variant
    if removed:
        result = without_items(variant, removed, estimated_starts(variant, asset_length))

    def refont(elements: list[AlertElement]) -> list[AlertElement]:
        changed: Final[list[AlertElement]] = []
        for element in elements:
            node = element.node
            if isinstance(node, TextNode) and node.font == asset_id:
                node = node.model_copy(update={"font": _DEFAULT_FONT})
            changed.append(element.model_copy(update={"node": node, "children": refont(element.children)}))
        return changed

    scene: Final = result.scene.model_copy(update={"elements": refont(result.scene.elements)})
    return result.model_copy(update={"scene": scene})


def without_asset(document: AlertDocument, asset_id: str, asset_length: AssetLength) -> Optional[AlertDocument]:
    """The document with the asset taken out (see the module's docstring); `None` if it doesn't use it."""
    if not document_asset_uses(document, asset_id):
        return None
    result = document
    for variant in document.variants:
        if _uses_in(variant, asset_id):
            result = replace_variant(result, _variant_without_asset(variant, asset_id, asset_length))
    return validated(result)
