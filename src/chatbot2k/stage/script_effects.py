"""What the overlay functions of scripts do (#347): `'overlay_show'`, `'overlay_hide'`, `'overlay_wait'`,
`'overlay_persist'`, `'overlay_connected'` and `'sound_play'`.

The built-in functions check their arguments (template, animation, layer, asset) and then call a `StageEffects`, the
part of a run's `Effects` for the overlay:

- `LiveStageEffects` really shows the elements on the overlay and plays the sounds. It remembers the elements of its
  run and lets the non-persistent ones leave when the run ends (`end_run`).
- `PreviewStageEffects` only records what would happen (test runs in the admin interface), and doesn't wait. On a
  virtual clock (`chatbot2k.script_runs.virtual_time`, #349), `overlay.wait` advances it instead, and every element
  it records carries the message the overlay would get (`OverlayShowEffect.element`), so the run can be played back.
- `RecordingStageEffects` executes them with another `StageEffects` and records what happened (test runs on stream).
- `UnavailableStageEffects` raises (e.g. for the initial values of stores).

An asset that doesn't exist isn't an error (#348): the overlay skips it, and the run gets a warning (`warn`).
"""

import asyncio
import logging
import time
from abc import ABC
from abc import abstractmethod
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from random import Random
from typing import TYPE_CHECKING
from typing import Final
from typing import Optional
from typing import final
from typing import override

from chatbot2k.mixer import SoundKind
from chatbot2k.models.soundboard_event import SoundboardEvent
from chatbot2k.script_runs.errors import ExecutionError
from chatbot2k.script_runs.virtual_time import advance
from chatbot2k.script_runs.virtual_time import virtual_now_ms
from chatbot2k.stage.animations import Animation
from chatbot2k.stage.animations import AnimationPhase
from chatbot2k.stage.animations import parse_animation
from chatbot2k.stage.assets import Asset
from chatbot2k.stage.assets import AssetKind
from chatbot2k.stage.assets import asset_resolver
from chatbot2k.stage.elements import ElementShow
from chatbot2k.stage.elements import find_element
from chatbot2k.stage.elements import forget_element
from chatbot2k.stage.elements import hide_element
from chatbot2k.stage.elements import persist_element
from chatbot2k.stage.elements import resolve_layer
from chatbot2k.stage.elements import show_element
from chatbot2k.stage.scenes import SceneTiming
from chatbot2k.stage.templates import Node
from chatbot2k.stage.templates import SoundCue
from chatbot2k.stage.templates import StageTemplate
from chatbot2k.stage.templates import fill_template
from chatbot2k.stage.templates import require_template

if TYPE_CHECKING:
    from chatbot2k.app_state import AppState

logger: Final = logging.getLogger(__name__)


@final
@dataclass(frozen=True)
class ElementRequest:
    """An element a script wants to show, with its arguments checked."""

    template: StageTemplate
    # The template's tree with the text filled in.
    root: Node
    text: str
    enter: Animation
    exit: Animation
    layer_id: Optional[int]
    # As the script named it (`None`: the default layer), for test runs.
    layer_name: Optional[str] = None
    # The template's sound cues that can play, their URLs filled in (#577).
    sounds: tuple[SoundCue, ...] = ()
    # The texts by slot name, in the script's order (`overlay.show_texts`; empty for `overlay.show`).
    texts: tuple[tuple[str, str], ...] = ()

    @property
    def shown_text(self) -> str:
        """The text it shows, for the Stage page: the text, or the slots' texts."""
        return slots_text(self.texts) if self.texts else self.text

    @property
    def entered_ms(self) -> int:
        """How long the element takes to enter: its enter animation and its nodes' enter motions (#577)."""
        return max(self.enter.duration_ms, self.template.intro_ms)


@final
@dataclass(frozen=True)
class SceneRequest:
    """A scene a script plays (`overlay.play`, #683): its element (the template's tree with the nodes' lifetimes, and
    the sound cues of the template and the scene), when the overlay hides and removes it, and the timing."""

    element: ElementRequest
    hide_at_ms: int
    remove_at_ms: int
    timing: SceneTiming


def slots_text(texts: Iterable[tuple[str, str]]) -> str:
    """The texts of `overlay.show_texts` in one line, for the Stage page and the test runs' timelines."""
    return " · ".join(f"{slot}: {text}" for slot, text in texts)


def element_request(  # noqa: PLR0913
    app_state: "AppState",
    template_name: str,
    text: str,
    enter: Optional[Animation],
    layer_name: Optional[str],
    texts: Optional[Mapping[str, str]] = None,
    *,
    templates: Optional[Mapping[str, StageTemplate]] = None,
) -> tuple[ElementRequest, list[str]]:
    """The element a script asks for (`enter`, `layer_name`: `None` for the template's animation and the default
    layer; `texts`: the texts by slot name, for `overlay.show_texts`), with the warnings about its template (e.g. a
    missing asset or an unknown slot). `templates`: templates that exist only for this run, in front of the stored and
    built-in ones (an alert's preview). Raises `TemplateError` for an unknown template and `ElementError` for an
    unknown layer."""
    own: Final = None if templates is None else templates.get(template_name)
    template: Final = own or require_template(template_name, app_state.database)
    filled: Final = fill_template(template, text, asset_resolver(app_state.database), texts)
    request: Final = ElementRequest(
        template=template,
        root=filled.root,
        text=text,
        enter=enter or parse_animation(template.enter, AnimationPhase.ENTER),
        exit=parse_animation(template.exit, AnimationPhase.EXIT),
        layer_id=resolve_layer(app_state, layer_name),
        layer_name=layer_name,
        sounds=filled.sounds,
        texts=tuple((texts or {}).items()),
    )
    return request, list(filled.warnings)


def sound_asset_problem(asset_id: str, asset: Optional[Asset]) -> Optional[str]:
    """Why the asset a script refers to (by its ID, #704) can't play as a sound (`None`: it can)."""
    if asset is None:
        return f"the asset '{asset_id}' doesn't exist, so no sound plays."
    if asset.kind != AssetKind.SOUND:
        return f"the asset '{asset.name}' is a {asset.kind.value}, not a sound, so no sound plays."
    return None


class StageEffects(ABC):
    @abstractmethod
    def is_overlay_connected(self) -> bool:
        """Whether an overlay (not counting the Stage page's preview) is connected."""

    @abstractmethod
    async def show(self, request: ElementRequest) -> str:
        """Shows an element and returns its handle at once (without waiting for its enter animation)."""

    @abstractmethod
    async def hide(self, handle: str, exit: Optional[Animation]) -> bool:
        """Lets the element leave (`None`: with its template's exit animation). Returns at once. `False` if there is
        no such element (any more)."""

    @abstractmethod
    async def wait(self, handle: str, duration_ms: Optional[int]) -> bool:
        """Waits until the element has entered and then shown for `duration_ms` (default: its template's duration).
        `False` if there is no such element (any more)."""

    @abstractmethod
    async def persist(self, handle: str) -> bool:
        """Keeps the element after the run has ended. `False` if there is no such element (any more)."""

    @abstractmethod
    async def play_sound(self, asset: Asset) -> None:
        """Plays a sound on the overlay (in the mixer channel of the overlay's sounds). Returns at once."""

    async def play(self, scene: SceneRequest) -> None:
        """Plays a scene (#683): sends its element, which the overlay hides and removes by itself, and returns once it
        has ended."""
        raise ExecutionError(_UNAVAILABLE)

    async def play_clip(self, name: str, url: str, volume: float) -> None:
        """Plays a soundboard clip on the overlay (on the soundboard's layer, also while the soundboard is off).
        Returns at once."""
        raise ExecutionError(_UNAVAILABLE)

    @abstractmethod
    async def warn(self, message: str) -> None:
        """Something the run should know about, which isn't an error (e.g. a missing asset, #348)."""

    @property
    def warnings(self) -> list[str]:
        """The run's warnings so far (for the event log)."""
        return []

    async def end_run(self) -> None:
        """The run has ended: its elements that aren't persistent leave."""
        return None


_UNAVAILABLE: Final = "The overlay is not available here."


@final
class UnavailableStageEffects(StageEffects):
    @override
    def is_overlay_connected(self) -> bool:
        return False

    @override
    async def show(self, request: ElementRequest) -> str:
        raise ExecutionError(_UNAVAILABLE)

    @override
    async def hide(self, handle: str, exit: Optional[Animation]) -> bool:
        raise ExecutionError(_UNAVAILABLE)

    @override
    async def wait(self, handle: str, duration_ms: Optional[int]) -> bool:
        raise ExecutionError(_UNAVAILABLE)

    @override
    async def persist(self, handle: str) -> bool:
        raise ExecutionError(_UNAVAILABLE)

    @override
    async def play_sound(self, asset: Asset) -> None:
        raise ExecutionError(_UNAVAILABLE)

    @override
    async def warn(self, message: str) -> None:
        return None


@final
class LiveStageEffects(StageEffects):
    """Shows the elements on the overlay for real. One per script run."""

    def __init__(self, app_state: "AppState", *, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        self._app_state: Final = app_state
        self._sleep: Final = sleep
        # The elements this run showed, in order.
        self._handles: Final[list[str]] = []
        self._warnings: Final[list[str]] = []

    @override
    def is_overlay_connected(self) -> bool:
        return self._app_state.stage.overlay_count(self._app_state.overlay_event_queues) > 0

    @override
    async def show(self, request: ElementRequest) -> str:
        shown: Final = await show_element(
            self._app_state,
            template=request.template,
            root=request.root,
            text=request.shown_text,
            enter=request.enter,
            exit=request.exit,
            layer_id=request.layer_id,
            sounds=request.sounds,
        )
        self._handles.append(shown.element.id)
        return shown.element.id

    @override
    async def hide(self, handle: str, exit: Optional[Animation]) -> bool:
        return await hide_element(self._app_state, handle, exit)

    @override
    async def play(self, scene: SceneRequest) -> None:
        request: Final = scene.element
        shown: Final = await show_element(
            self._app_state,
            template=request.template,
            root=request.root,
            text=request.shown_text,
            enter=request.enter,
            exit=request.exit,
            layer_id=request.layer_id,
            sounds=request.sounds,
            hide_at_ms=scene.hide_at_ms,
            remove_at_ms=scene.remove_at_ms,
            scene=scene.timing,
        )
        handle: Final = shown.element.id
        # Until it has ended, the run's end (e.g. its lane cleared) hides it.
        self._handles.append(handle)
        await self._sleep(scene.remove_at_ms / 1000.0)
        self._handles.remove(handle)
        forget_element(self._app_state, handle)

    @override
    async def wait(self, handle: str, duration_ms: Optional[int]) -> bool:
        shown: Final = find_element(self._app_state, handle)
        if shown is None:
            return False
        remaining: Final = shown.remaining_seconds(duration_ms=duration_ms)
        if remaining > 0:
            await self._sleep(remaining)
        return True

    @override
    async def persist(self, handle: str) -> bool:
        return persist_element(self._app_state, handle)

    @override
    async def play_sound(self, asset: Asset) -> None:
        # Not through the soundboard: turning the soundboard off doesn't silence scripts' sounds.
        await self._app_state.publish_overlay_event(
            SoundboardEvent(clip_url=asset.url, volume=1.0, sound_kind=SoundKind.OVERLAY)
        )

    @override
    async def play_clip(self, name: str, url: str, volume: float) -> None:
        await self._app_state.play_clip_on_overlay(url, volume)

    @override
    async def warn(self, message: str) -> None:
        logger.warning(f"Script run: {message}")
        self._warnings.append(message)

    @property
    @override
    def warnings(self) -> list[str]:
        return list(self._warnings)

    @override
    async def end_run(self) -> None:
        for handle in self._handles:
            shown = find_element(self._app_state, handle)
            if shown is not None and not shown.is_persistent:
                await hide_element(self._app_state, handle)
        self._handles.clear()


@final
@dataclass(frozen=True)
class OverlayShowEffect:
    handle: str
    template: str
    text: str
    enter: Animation
    layer_name: Optional[str]
    # The texts by slot name (`overlay.show_texts`; empty for `overlay.show`).
    texts: tuple[tuple[str, str], ...] = ()
    # What the overlay would get (previews only), and when its nodes' exit motions end after a hide (#349). For playing
    # a preview back; not compared.
    element: Optional[ElementShow] = field(default=None, compare=False)
    outro_ms: int = field(default=0, compare=False)

    @property
    def shown_text(self) -> str:
        return slots_text(self.texts) if self.texts else self.text


@final
@dataclass(frozen=True)
class OverlayHideEffect:
    handle: str
    # `None`: with the template's exit animation.
    exit: Optional[Animation]
    # Whether the element existed.
    found: bool
    # Whether it leaves because the script has ended.
    at_end: bool = False


@final
@dataclass(frozen=True)
class OverlayWaitEffect:
    handle: str
    # How long the script would wait (0 if the element doesn't exist).
    seconds: float


@final
@dataclass(frozen=True)
class OverlayPersistEffect:
    handle: str
    found: bool


@final
@dataclass(frozen=True)
class SoundEffect:
    # The asset's name (or the clip's), for timelines.
    asset: str
    url: str
    volume: float = 1.0


@final
@dataclass(frozen=True)
class StageWarningEffect:
    """A warning of the run (#348), e.g. an asset that doesn't exist."""

    message: str


type StageEffect = (
    OverlayShowEffect | OverlayHideEffect | OverlayWaitEffect | OverlayPersistEffect | SoundEffect | StageWarningEffect
)


@final
class PreviewStageEffects(StageEffects):
    """Records what would happen on the overlay (into `record`), without showing anything or waiting. The elements'
    seeds come from `seed` (`None`: a new one each time), so a preview with the same seed looks the same."""

    def __init__(
        self, record: Callable[[StageEffect], None], *, is_overlay_connected: bool = True, seed: Optional[int] = None
    ) -> None:
        self._record: Final = record
        self._is_overlay_connected: Final = is_overlay_connected
        self._seeds: Final = Random(seed)  # noqa: S311 (not for security)
        # The elements that would show, by handle, with when they showed (virtual time, ms).
        self._elements: Final[dict[str, tuple[ElementRequest, int]]] = {}
        self._persistent: Final[set[str]] = set()
        self._warnings: Final[list[str]] = []
        self._shown_count = 0

    @override
    def is_overlay_connected(self) -> bool:
        return self._is_overlay_connected

    @override
    async def show(self, request: ElementRequest) -> str:
        self._shown_count += 1
        handle: Final = f"preview-{self._shown_count}"
        self._elements[handle] = (request, virtual_now_ms())
        element: Final = ElementShow(
            id=handle,
            template=request.template.name,
            layer_id=request.layer_id,
            root=request.root,
            enter=request.enter,
            exit=request.exit,
            text=request.shown_text,
            sounds=list(request.sounds),
            seed=self._seeds.getrandbits(32),
        )
        self._record(
            OverlayShowEffect(
                handle=handle,
                template=request.template.name,
                text=request.text,
                enter=request.enter,
                layer_name=request.layer_name,
                texts=request.texts,
                element=element,
                outro_ms=request.template.outro_ms,
            )
        )
        return handle

    @override
    async def hide(self, handle: str, exit: Optional[Animation]) -> bool:
        found: Final = self._elements.pop(handle, None) is not None
        self._record(OverlayHideEffect(handle=handle, exit=exit, found=found))
        return found

    @override
    async def play(self, scene: SceneRequest) -> None:
        """Records the scene's element (with its timing) and advances the virtual clock until the scene has ended."""
        request: Final = scene.element
        self._shown_count += 1
        handle: Final = f"preview-{self._shown_count}"
        element: Final = ElementShow(
            id=handle,
            template=request.template.name,
            layer_id=request.layer_id,
            root=request.root,
            enter=request.enter,
            exit=request.exit,
            text=request.shown_text,
            sounds=list(request.sounds),
            seed=self._seeds.getrandbits(32),
            hide_at_ms=scene.hide_at_ms,
            remove_at_ms=scene.remove_at_ms,
            scene=scene.timing,
        )
        self._record(
            OverlayShowEffect(
                handle=handle,
                template=request.template.name,
                text=request.text,
                enter=request.enter,
                layer_name=request.layer_name,
                texts=request.texts,
                element=element,
                outro_ms=request.template.outro_ms,
            )
        )
        self._record(OverlayWaitEffect(handle=handle, seconds=scene.remove_at_ms / 1000.0))
        advance(scene.remove_at_ms)

    @override
    async def wait(self, handle: str, duration_ms: Optional[int]) -> bool:
        shown: Final = self._elements.get(handle)
        if shown is None:
            self._record(OverlayWaitEffect(handle=handle, seconds=0.0))
            return False
        request, shown_at = shown
        shown_for: Final = request.template.duration_ms if duration_ms is None else duration_ms
        # What's left of it (on a virtual clock: since it showed; without one, the clock stays at 0).
        remaining_ms: Final = max(0, shown_at + request.entered_ms + shown_for - virtual_now_ms())
        self._record(OverlayWaitEffect(handle=handle, seconds=remaining_ms / 1000.0))
        advance(remaining_ms)
        return True

    @override
    async def persist(self, handle: str) -> bool:
        found: Final = handle in self._elements
        if found:
            self._persistent.add(handle)
        self._record(OverlayPersistEffect(handle=handle, found=found))
        return found

    @override
    async def play_sound(self, asset: Asset) -> None:
        self._record(SoundEffect(asset=asset.name, url=asset.url))

    @override
    async def play_clip(self, name: str, url: str, volume: float) -> None:
        self._record(SoundEffect(asset=name, url=url, volume=volume))

    @override
    async def warn(self, message: str) -> None:
        self._warnings.append(message)
        self._record(StageWarningEffect(message=message))

    @property
    @override
    def warnings(self) -> list[str]:
        return list(self._warnings)

    @override
    async def end_run(self) -> None:
        for handle in list(self._elements):
            if handle not in self._persistent:
                del self._elements[handle]
                self._record(OverlayHideEffect(handle=handle, exit=None, found=True, at_end=True))


@final
class RecordingStageEffects(StageEffects):
    """Executes the overlay's effects with `stage` (e.g. `LiveStageEffects`) and records what happened (`record`)."""

    def __init__(self, stage: StageEffects, record: Callable[[StageEffect], None]) -> None:
        self._stage: Final = stage
        self._record: Final = record

    @override
    def is_overlay_connected(self) -> bool:
        return self._stage.is_overlay_connected()

    @override
    async def show(self, request: ElementRequest) -> str:
        handle: Final = await self._stage.show(request)
        self._record(
            OverlayShowEffect(
                handle=handle,
                template=request.template.name,
                text=request.text,
                enter=request.enter,
                layer_name=request.layer_name,
                texts=request.texts,
            )
        )
        return handle

    @override
    async def hide(self, handle: str, exit: Optional[Animation]) -> bool:
        found: Final = await self._stage.hide(handle, exit)
        self._record(OverlayHideEffect(handle=handle, exit=exit, found=found))
        return found

    @override
    async def play(self, scene: SceneRequest) -> None:
        request: Final = scene.element
        self._record(
            OverlayShowEffect(
                handle="scene",
                template=request.template.name,
                text=request.text,
                enter=request.enter,
                layer_name=request.layer_name,
                texts=request.texts,
            )
        )
        started: Final = time.monotonic()
        await self._stage.play(scene)
        self._record(OverlayWaitEffect(handle="scene", seconds=time.monotonic() - started))

    @override
    async def wait(self, handle: str, duration_ms: Optional[int]) -> bool:
        started: Final = time.monotonic()
        found: Final = await self._stage.wait(handle, duration_ms)
        self._record(OverlayWaitEffect(handle=handle, seconds=time.monotonic() - started))
        return found

    @override
    async def persist(self, handle: str) -> bool:
        found: Final = await self._stage.persist(handle)
        self._record(OverlayPersistEffect(handle=handle, found=found))
        return found

    @override
    async def play_sound(self, asset: Asset) -> None:
        await self._stage.play_sound(asset)
        self._record(SoundEffect(asset=asset.name, url=asset.url))

    @override
    async def play_clip(self, name: str, url: str, volume: float) -> None:
        await self._stage.play_clip(name, url, volume)
        self._record(SoundEffect(asset=name, url=url, volume=volume))

    @override
    async def warn(self, message: str) -> None:
        await self._stage.warn(message)
        self._record(StageWarningEffect(message=message))

    @property
    @override
    def warnings(self) -> list[str]:
        return self._stage.warnings

    @override
    async def end_run(self) -> None:
        await self._stage.end_run()
