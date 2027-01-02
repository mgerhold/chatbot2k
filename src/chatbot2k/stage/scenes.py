"""Scenes (#683): one value that describes a whole run of an element, with every time already computed.

A script computes when each part of an element starts and ends (after a sound, after the speech, after a GIF has looped
three times, …) in plain code, and `overlay.play(scene)` sends all of it to the overlay in one message, which plays it
on its own clock, frame-accurately. The server doesn't ask the overlay anything: it knows how long the scene lasts and
waits for that.

A scene names a template and times it:

- **node items** time the template's node whose `id` is the item's `rule`: it shows from `start_ms` (its enter and
  tweens count from there, a GIF or video starts playing there) and, with an `end_ms`, its exit ends exactly then and
  it's gone afterwards ("its own lifetime"). Without an `end_ms`, it stays until the scene's outro. The template's
  nodes that no item names show from the start until the outro, as in `overlay.show`.
- **audio items** play a sound asset or a prepared speech (`tts.prepare`) at `start_ms`, through the mixer (sounds in
  the overlay's channel of the element's layer, speech in the TTS channel).
- At `outro_start_ms` the element is hidden: the exits of the nodes without an end play, then it's removed once
  everything is over (`remove_at_ms`: the last exit, node or audio).

Every item keeps its `rule` (the alert editor's rule IDs), and the element carries the timing (`SceneTiming`), so a
timeline can show each bar and edit the rule it came from.
"""

from collections.abc import Callable
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final
from typing import Literal
from typing import Optional
from typing import final

from pydantic import BaseModel
from pydantic import ConfigDict

from chatbot2k.stage.assets import Asset
from chatbot2k.stage.assets import AssetKind
from chatbot2k.stage.templates import MAX_SCENE_MS
from chatbot2k.stage.templates import GroupNode
from chatbot2k.stage.templates import Node
from chatbot2k.stage.templates import NodeMotion
from chatbot2k.stage.templates import SoundCue

# How many items a scene may have.
MAX_SCENE_ITEMS: Final = 100


@final
@dataclass(frozen=True)
class SpeechAudio:
    """One piece of a prepared speech: where the overlay loads it from, and how long it plays."""

    url: str
    duration_ms: int


@final
@dataclass(frozen=True)
class PreparedSpeech:
    """A text synthesized ahead of time (`tts.prepare`, #683), to be played as part of a scene. `ready` is `False` if
    it won't play (blocked by the moderation, TTS off, synthesis failed): it then has no pieces and no length."""

    id: str
    text: str
    ready: bool
    pieces: tuple[SpeechAudio, ...] = ()
    # The pause between two pieces (sentences), as TTS reads texts out.
    pause_ms: int = 0
    # Why it isn't ready (for the run's warnings and the preview).
    reason: str = ""

    @property
    def length_ms(self) -> int:
        if not self.pieces:
            return 0
        return sum(piece.duration_ms for piece in self.pieces) + self.pause_ms * (len(self.pieces) - 1)

    def offsets_ms(self) -> list[int]:
        """When each piece starts, from the start of the speech."""
        offsets: Final[list[int]] = []
        at = 0
        for piece in self.pieces:
            offsets.append(at)
            at += piece.duration_ms + self.pause_ms
        return offsets


@final
@dataclass(frozen=True)
class SceneItemSpec:
    """An item of a scene as the script built it (`overlay.node`, `overlay.sound`, `overlay.speech`)."""

    rule: str
    start_ms: int
    end_ms: Optional[int] = None
    # An audio item: a sound asset's ID (#704), or a prepared speech.
    sound: Optional[str] = None
    speech: Optional[PreparedSpeech] = None
    volume: float = 1.0

    @property
    def kind(self) -> Literal["node", "sound", "speech"]:
        if self.speech is not None:
            return "speech"
        return "node" if self.sound is None else "sound"


@final
class SceneTimingItem(BaseModel):
    """An item of a played scene, for timelines: which rule it came from, what it is and when it plays."""

    model_config = ConfigDict(frozen=True)

    rule: str
    kind: Literal["node", "sound", "speech"]
    start_ms: int
    # `None`: a node that stays until the outro, or an audio item that plays nothing.
    end_ms: Optional[int] = None
    # The asset's name (sounds; its ID if it doesn't exist) or the text (speech).
    label: str = ""


@final
class SceneTiming(BaseModel):
    """The timing of a played scene (`ElementShow.scene`)."""

    model_config = ConfigDict(frozen=True)

    items: list[SceneTimingItem]
    outro_start_ms: int
    end_ms: int


@final
@dataclass(frozen=True)
class ScenePlan:
    """What the overlay gets for a scene: the template's tree with the nodes' lifetimes, the sound cues (the
    template's and the scene's), when the element is hidden and removed, and the timing for timelines."""

    root: Node
    sounds: tuple[SoundCue, ...]
    hide_at_ms: int
    remove_at_ms: int
    timing: SceneTiming
    warnings: tuple[str, ...]


def _clamp(ms: int) -> int:
    return max(0, min(MAX_SCENE_MS, ms))


def node_ids(node: Node) -> list[str]:
    """The IDs of the nodes in the tree, in tree order."""
    own: Final = [] if node.id is None else [node.id]
    if isinstance(node, GroupNode):
        return own + [id_ for child in node.children for id_ in node_ids(child)]
    return own


def _timed(node: Node, lifetimes: dict[str, tuple[int, Optional[int]]]) -> Node:
    update: Final[dict[str, object]] = {}
    if node.id is not None and node.id in lifetimes:
        start, end = lifetimes[node.id]
        motion = node.motion or NodeMotion()
        update["motion"] = motion.model_copy(update={"start_ms": start, "end_ms": end})
    if isinstance(node, GroupNode):
        update["children"] = [_timed(child, lifetimes) for child in node.children]
    return node.model_copy(update=update) if update else node


def _outro_ms(node: Node) -> int:
    """When the exits of the nodes that stay until the outro end, from the hide."""
    motion: Final = node.motion
    own: Final = motion.exit.end_ms if motion is not None and motion.exit is not None and motion.end_ms is None else 0
    if isinstance(node, GroupNode):
        return max([own, *(_outro_ms(child) for child in node.children)])
    return own


def _node_ends(node: Node) -> list[int]:
    motion: Final = node.motion
    own: Final = [] if motion is None or motion.end_ms is None else [motion.end_ms]
    if isinstance(node, GroupNode):
        return own + [end for child in node.children for end in _node_ends(child)]
    return own


def plan_scene(  # noqa: PLR0913
    *,
    root: Node,
    template_sounds: Sequence[SoundCue],
    items: Sequence[SceneItemSpec],
    outro_start_ms: int,
    exit_ms: int,
    find_asset: Callable[[str], Optional[Asset]],
) -> ScenePlan:
    """Applies a scene's items to a filled-in template tree (`root`, with `template_sounds`). `exit_ms`: how long the
    element's own exit animation takes (from the hide); `find_asset` finds the sounds' assets."""
    warnings: Final[list[str]] = []
    if len(items) > MAX_SCENE_ITEMS:
        warnings.append(f"A scene can have at most {MAX_SCENE_ITEMS} items: the rest are left out.")
    known: Final = set(node_ids(root))
    lifetimes: Final[dict[str, tuple[int, Optional[int]]]] = {}
    cues: Final[list[SoundCue]] = list(template_sounds)
    timing: Final[list[SceneTimingItem]] = []
    audio_ends: Final[list[int]] = []
    for item in items[:MAX_SCENE_ITEMS]:
        start = _clamp(item.start_ms)
        match item.kind:
            case "node":
                end = None if item.end_ms is None else max(start, _clamp(item.end_ms))
                if item.rule not in known:
                    warnings.append(f"The template has no element with the ID '{item.rule}': its item is left out.")
                    continue
                lifetimes[item.rule] = (start, end)
                timing.append(SceneTimingItem(rule=item.rule, kind="node", start_ms=start, end_ms=end))
            case "sound":
                name = item.sound or ""
                asset = find_asset(name)
                if asset is None or asset.kind != AssetKind.SOUND:
                    what = "doesn't exist" if asset is None else f"is a {asset.kind.value}, not a sound"
                    warnings.append(f"The asset '{name if asset is None else asset.name}' {what}, so no sound plays.")
                    timing.append(SceneTimingItem(rule=item.rule, kind="sound", start_ms=start, label=name))
                    continue
                cues.append(SoundCue(asset=asset.id, src=asset.url, at_ms=start, volume=_volume(item.volume)))
                end = None if asset.length_ms is None else _clamp(start + asset.length_ms)
                if end is not None:
                    audio_ends.append(end)
                timing.append(
                    SceneTimingItem(rule=item.rule, kind="sound", start_ms=start, end_ms=end, label=asset.name)
                )
            case "speech":
                speech = item.speech
                if speech is None:
                    raise AssertionError("a speech item has a speech")
                end = None
                if speech.ready and speech.pieces:
                    for offset, piece in zip(speech.offsets_ms(), speech.pieces, strict=True):
                        cues.append(
                            SoundCue(
                                asset="speech",
                                src=piece.url,
                                at_ms=_clamp(start + offset),
                                volume=_volume(item.volume),
                                kind="tts",
                            )
                        )
                    end = _clamp(start + speech.length_ms)
                    audio_ends.append(end)
                timing.append(
                    SceneTimingItem(rule=item.rule, kind="speech", start_ms=start, end_ms=end, label=speech.text)
                )
    timed_root: Final = _timed(root, lifetimes)
    hide_at: Final = _clamp(outro_start_ms)
    remove_at: Final = _clamp(
        max([hide_at + max(_outro_ms(timed_root), exit_ms), *_node_ends(timed_root), *audio_ends])
    )
    return ScenePlan(
        root=timed_root,
        sounds=tuple(cues),
        hide_at_ms=hide_at,
        remove_at_ms=remove_at,
        timing=SceneTiming(items=timing, outro_start_ms=hide_at, end_ms=remove_at),
        warnings=tuple(dict.fromkeys(warnings)),
    )


def _volume(volume: float) -> float:
    return max(0.0, min(1.0, volume))
