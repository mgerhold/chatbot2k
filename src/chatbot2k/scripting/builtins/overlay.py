"""`overlay.*` (spec §6.3.5): through the stage effects of the run (`chatbot2k.stage.script_effects`), which show
elements for real, record them in preview runs (without waiting) and let the run's elements leave when it ends.

`overlay.show_texts` fills a template's text nodes by their `slot` name (#579).

Missing templates and layers aren't errors (§7.5, #348): a missing template shows nothing (the handle it returns
doesn't show), a missing layer shows the element on the default layer; both add a warning."""

from collections.abc import Mapping
from typing import Final
from typing import Optional

from chatbot2k.scripting.builtins.host import host_of
from chatbot2k.scripting.builtins.host import waiting
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.runtime.run import Native
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.values import Duration
from chatbot2k.scripting.runtime.values import EnumValue
from chatbot2k.scripting.runtime.values import duration_text
from chatbot2k.stage.animations import Animation
from chatbot2k.stage.animations import AnimationPreset
from chatbot2k.stage.elements import ElementError
from chatbot2k.stage.templates import MAX_DURATION_MS
from chatbot2k.stage.templates import TemplateError

# The handle of an element that doesn't show, because its template is missing.
MISSING_ELEMENT: Final = ""

_PRESETS: Final = {
    "Fade": AnimationPreset.FADE,
    "Pop": AnimationPreset.POP,
    "Shake": AnimationPreset.SHAKE,
    "Instant": AnimationPreset.NONE,
}
_SIDES: Final = {
    "Left": AnimationPreset.SLIDE_LEFT,
    "Right": AnimationPreset.SLIDE_RIGHT,
    "Top": AnimationPreset.SLIDE_TOP,
    "Bottom": AnimationPreset.SLIDE_BOTTOM,
}


def wrong_slide_message(*, enter: bool) -> str:
    if enter:
        return "`Animation::SlideOut` is an exit animation; `overlay.show` takes `Animation::SlideIn(…)`."
    return "`Animation::SlideIn` is an enter animation; `overlay.hide` takes `Animation::SlideOut(…)`."


def stage_animation(value: object, *, enter: bool) -> Optional[Animation]:
    """The overlay's animation for an `Animation?` (`None` for `none`). `SlideIn` only enters, `SlideOut` only
    leaves."""
    if not isinstance(value, EnumValue):
        return None
    variant: Final = value.variant.name
    if variant not in ("SlideIn", "SlideOut"):
        return Animation.of(_PRESETS[variant])
    if (variant == "SlideIn") != enter:
        raise ScriptFailure(wrong_slide_message(enter=enter))
    side: Final = value[0]
    if not isinstance(side, EnumValue):
        raise TypeError(f"expected a `Side`, got {side!r}")
    return Animation.of(_SIDES[side.variant.name])


async def _request_element(  # noqa: PLR0913
    run: Run,
    function: str,
    template: str,
    text: str,
    texts: Optional[Mapping[str, str]],
    animation: object,
    layer: object,
) -> str:
    host: Final = host_of(run)
    stage: Final = host.effects.stage
    enter: Final = stage_animation(animation, enter=True)
    layer_name: Optional[str] = layer if isinstance(layer, str) else None
    try:
        try:
            request, warnings = host.element_request(template, text, enter, layer_name, texts)
        except ElementError as error:  # A missing layer: the default one.
            await stage.warn(f"`{function}`: {error} The element shows on the default layer.")
            layer_name = None
            request, warnings = host.element_request(template, text, enter, layer_name, texts)
        for warning in warnings:
            await stage.warn(f"`{function}` with the template '{template}': {warning}")
        return await stage.show(request)
    except TemplateError as error:
        await stage.warn(f"`{function}`: {error} Nothing shows.")
        return MISSING_ELEMENT
    except ElementError as error:
        raise ScriptFailure(str(error)) from None


async def _show(run: Run, template: str, text: str, animation: object, layer: object) -> str:
    return await _request_element(run, "overlay.show", template, text, None, animation, layer)


async def _show_texts(run: Run, template: str, texts: dict[str, str], animation: object, layer: object) -> str:
    """Fills the template's text nodes by their `slot`; a slot name the template doesn't have is a warning, and a slot
    without a text stays empty."""
    return await _request_element(run, "overlay.show_texts", template, "", texts, animation, layer)


async def _hide(run: Run, element: str, animation: object) -> bool:
    return await host_of(run).effects.stage.hide(element, stage_animation(animation, enter=False))


async def _wait(run: Run, element: str, duration: object) -> bool:
    """Until the element has entered and shown for its template's duration (or `duration`; negative counts as 0)."""
    duration_ms: Final = max(duration.ms, 0) if isinstance(duration, Duration) else None
    if duration_ms is not None and duration_ms > MAX_DURATION_MS:
        raise ScriptFailure(
            f"`overlay.wait` can wait at most {duration_text(MAX_DURATION_MS)}, not {duration_text(duration_ms)}."
        )
    async with waiting(run):
        return await host_of(run).effects.stage.wait(element, duration_ms)


async def _persist(run: Run, element: str) -> bool:
    try:
        return await host_of(run).effects.stage.persist(element)
    except ElementError as error:
        raise ScriptFailure(str(error)) from None


def _connected(run: Run) -> bool:
    return host_of(run).effects.stage.is_overlay_connected()


FUNCTIONS: Final[dict[str, Native]] = {
    "overlay.show": _show,
    "overlay.show_texts": _show_texts,
    "overlay.hide": _hide,
    "overlay.wait": _wait,
    "overlay.persist": _persist,
    "overlay.connected": _connected,
}
