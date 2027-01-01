"""Elements on the overlay (#347): a template filled in with a text, shown on a layer.

A script shows an element with `'overlay_show'` and gets its handle (the element's ID) back at once. The element lives
until the script run ends (then it leaves with its exit animation), until the script hides it, or, if the script made
it persistent (`'overlay_persist'`), until a script or the Stage page removes it.

What the server keeps (decided in #345: persistent state only, no acknowledgments):

- the persistent elements, in the database (`StageElement`), sent to every overlay that connects (`stage_elements`),
  without their enter animation;
- for the elements shown since the bot started (in memory, `StageHub.elements`): when they were shown and how long
  their enter animation and their template's duration take, so `'overlay_wait'` can wait for the right time without
  asking the overlay.

An overlay that connects while a non-persistent element shows doesn't get it.

Messages (server -> overlay, see `chatbot2k.stage.protocol`): `element_show` (`ElementShowEvent`), `element_hide`
(`ElementHideEvent`), `stage_elements` (`StageElementsEvent`).
"""

import secrets
import time
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING
from typing import Final
from typing import Optional
from typing import final

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import ValidationError

from chatbot2k.mixer import SoundKind
from chatbot2k.stage.animations import NO_ANIMATION
from chatbot2k.stage.animations import Animation
from chatbot2k.stage.layers import load_stage_layers
from chatbot2k.stage.scenes import SceneTiming
from chatbot2k.stage.templates import Node
from chatbot2k.stage.templates import SoundCue
from chatbot2k.stage.templates import StageTemplate

if TYPE_CHECKING:
    from chatbot2k.app_state import AppState
    from chatbot2k.database.engine import Database

# How many elements may show at the same time (a loop in a script can't flood the overlay).
MAX_ELEMENTS: Final = 100
# How many elements may be persistent.
MAX_PERSISTENT_ELEMENTS: Final = 50


@final
class ElementError(ValueError):
    """An element that can't be shown, with a message for the script's author."""


@final
class ElementShow(BaseModel):
    """An element as the overlay gets it."""

    model_config = ConfigDict(frozen=True)

    id: str
    # The template it was made from (for the Stage page).
    template: str
    # The layer it shows on (`None` or a layer that doesn't exist (any more): above every layer). Its sound (videos)
    # plays on this layer, too.
    layer_id: Optional[int]
    root: Node
    enter: Animation
    # How it leaves if nothing else is asked for.
    exit: Animation
    # The text it shows, for the Stage page.
    text: str = ""
    # Its template's sound cues, their URLs filled in (#577).
    sounds: list[SoundCue] = []
    # The seed of its random effects (#577): a new one for every element shown, so effects differ between runs.
    seed: Optional[int] = None
    # Shown as it is after its intro: enter motions and tweens have ended, its sounds have played (a persistent element
    # replayed to an overlay that connects).
    at_rest: bool = False
    # A scene (`overlay.play`, #683): the overlay hides it by itself at `hide_at_ms` (from the show; its exit and the
    # nodes' exits play) and removes it at `remove_at_ms`, on its own clock. `scene`: the timing, for timelines.
    hide_at_ms: Optional[int] = None
    remove_at_ms: Optional[int] = None
    scene: Optional[SceneTiming] = None


@final
class ElementShowEvent(BaseModel):
    element_show: ElementShow


@final
class ElementHide(BaseModel):
    id: str
    exit: Animation


@final
class ElementHideEvent(BaseModel):
    """The element leaves with `exit` and is removed afterwards."""

    element_hide: ElementHide


@final
class StageElementsEvent(BaseModel):
    """The persistent elements, sent to an overlay that connects (after the layers)."""

    stage_elements: list[ElementShow]


@final
@dataclass
class ShownElement:
    element: ElementShow
    # `time.monotonic()` when it was sent.
    shown_at: float
    # How long it is meant to show once it has entered (its template's `duration_ms`).
    duration_ms: int
    is_persistent: bool = False
    # When the last enter motion of its nodes ends (its template's `intro_ms`, #577).
    intro_ms: int = 0

    @property
    def entered_ms(self) -> int:
        """How long it takes to enter: its enter animation and its nodes' enter motions run at the same time."""
        return max(self.element.enter.duration_ms, self.intro_ms)

    def remaining_seconds(self, *, duration_ms: Optional[int] = None, now: Optional[float] = None) -> float:
        """How long until it has entered and then shown for `duration_ms` (default: its template's)."""
        shown_for: Final = self.duration_ms if duration_ms is None else duration_ms
        ends_at: Final = self.shown_at + (self.entered_ms + shown_for) / 1000.0
        return max(0.0, ends_at - (time.monotonic() if now is None else now))


def new_element_id() -> str:
    return f"el-{uuid.uuid4().hex[:12]}"


def resolve_layer(app_state: "AppState", layer_name: Optional[str]) -> Optional[int]:
    """The layer an element goes to: the named one (case doesn't matter), or the layer the overlay's sounds are routed
    to on the Stage page (`None`: above every layer)."""
    state: Final = load_stage_layers(app_state.database)
    if layer_name is None:
        routed: Final = state.route(SoundKind.OVERLAY)
        return None if routed is None else routed.id
    wanted: Final = " ".join(layer_name.split()).casefold()
    for layer in state.layers:
        if layer.name.casefold() == wanted:
            return layer.id
    names: Final = ", ".join(f"'{layer.name}'" for layer in state.layers) or "none yet"
    raise ElementError(f"There is no layer '{layer_name}' (layers: {names}).")


async def show_element(
    app_state: "AppState",
    *,
    template: StageTemplate,
    root: Node,
    text: str,
    enter: Animation,
    exit: Animation,
    layer_id: Optional[int],
    sounds: tuple[SoundCue, ...] = (),
    hide_at_ms: Optional[int] = None,
    remove_at_ms: Optional[int] = None,
    scene: Optional[SceneTiming] = None,
) -> ShownElement:
    """Sends a new element to the overlays (if none is connected, nothing shows) and returns it. `hide_at_ms`,
    `remove_at_ms`, `scene`: a scene's element, which the overlay hides and removes by itself (#683)."""
    elements: Final = app_state.stage.elements
    if len(elements) >= MAX_ELEMENTS:
        raise ElementError(f"At most {MAX_ELEMENTS} elements can show on the overlay at the same time.")
    element: Final = ElementShow(
        id=new_element_id(),
        template=template.name,
        layer_id=layer_id,
        root=root,
        enter=enter,
        exit=exit,
        text=text,
        sounds=list(sounds),
        seed=secrets.randbits(32),
        hide_at_ms=hide_at_ms,
        remove_at_ms=remove_at_ms,
        scene=scene,
    )
    shown: Final = ShownElement(
        element=element, shown_at=time.monotonic(), duration_ms=template.duration_ms, intro_ms=template.intro_ms
    )
    elements[element.id] = shown
    await app_state.publish_overlay_event(ElementShowEvent(element_show=element))
    app_state.stage.changes.notify()
    return shown


def find_element(app_state: "AppState", element_id: str) -> Optional[ShownElement]:
    return app_state.stage.elements.get(element_id)


async def hide_element(app_state: "AppState", element_id: str, exit: Optional[Animation] = None) -> bool:
    """Lets an element leave (with `exit`, or the exit it was shown with) and forgets it, also if it was persistent.
    `False` if there is no such element (any more)."""
    shown: Final = app_state.stage.elements.pop(element_id, None)
    stored: Final = _stored_element(app_state.database, element_id)
    deleted: Final = app_state.database.delete_stage_element(element_id)
    if shown is None and not deleted:
        return False
    default_exit: Final = (
        shown.element.exit if shown is not None else stored.exit if stored is not None else NO_ANIMATION
    )
    await app_state.publish_overlay_event(
        ElementHideEvent(element_hide=ElementHide(id=element_id, exit=exit or default_exit))
    )
    app_state.stage.changes.notify()
    return True


def forget_element(app_state: "AppState", element_id: str) -> None:
    """Forgets an element that the overlay removed by itself (a scene that has ended, #683)."""
    if app_state.stage.elements.pop(element_id, None) is not None:
        app_state.stage.changes.notify()


def persist_element(app_state: "AppState", element_id: str) -> bool:
    """Keeps an element after its script has ended, also across restarts. `False` if it doesn't show (any more)."""
    shown: Final = app_state.stage.elements.get(element_id)
    if shown is None:
        return False
    if shown.is_persistent:
        return True
    if len(app_state.database.get_stage_elements()) >= MAX_PERSISTENT_ELEMENTS:
        raise ElementError(f"At most {MAX_PERSISTENT_ELEMENTS} elements can be persistent.")
    shown.is_persistent = True
    # Replayed to overlays that connect later: they show it at once, without the enter animation, the nodes' intro and
    # the sounds.
    replayed: Final = shown.element.model_copy(update={"enter": NO_ANIMATION, "at_rest": True})
    app_state.database.add_stage_element(element_id, replayed.model_dump_json())
    app_state.stage.changes.notify()
    return True


def _stored_element(database: "Database", element_id: str) -> Optional[ElementShow]:
    for element in load_persistent_elements(database):
        if element.id == element_id:
            return element
    return None


def load_persistent_elements(database: "Database") -> list[ElementShow]:
    """The persistent elements, oldest first. Rows that no longer fit the model (e.g. after an update) are skipped."""
    elements: Final[list[ElementShow]] = []
    for row in database.get_stage_elements():
        try:
            elements.append(ElementShow.model_validate_json(row.data))
        except ValidationError:
            continue
    return elements
