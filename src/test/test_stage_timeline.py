"""Tests for the timeline of templates (#577): node motions (enter/exit presets, tweens), nested groups, sound cues,
text slots, intro and outro, and what the overlay gets (seed, sounds, replay at rest)."""

import asyncio
import json
from typing import Final
from uuid import uuid4

import pytest
from pydantic import ValidationError

from chatbot2k.app_state import AppState
from chatbot2k.models.overlay_event import OverlayEvent
from chatbot2k.stage.animations import NO_ANIMATION
from chatbot2k.stage.animations import Animation
from chatbot2k.stage.animations import AnimationPreset
from chatbot2k.stage.assets import Asset
from chatbot2k.stage.assets import AssetKind
from chatbot2k.stage.assets import StaticAssets
from chatbot2k.stage.elements import ElementShowEvent
from chatbot2k.stage.elements import load_persistent_elements
from chatbot2k.stage.script_effects import ElementRequest
from chatbot2k.stage.script_effects import LiveStageEffects
from chatbot2k.stage.script_effects import OverlayWaitEffect
from chatbot2k.stage.script_effects import PreviewStageEffects
from chatbot2k.stage.script_effects import StageEffect
from chatbot2k.stage.templates import BUILTIN_TEMPLATES
from chatbot2k.stage.templates import MAX_SOUNDS
from chatbot2k.stage.templates import MAX_TWEENS
from chatbot2k.stage.templates import GroupNode
from chatbot2k.stage.templates import MotionClip
from chatbot2k.stage.templates import NodeMotion
from chatbot2k.stage.templates import RectNode
from chatbot2k.stage.templates import SoundCue
from chatbot2k.stage.templates import StageTemplate
from chatbot2k.stage.templates import TemplateError
from chatbot2k.stage.templates import TextNode
from chatbot2k.stage.templates import TweenClip
from chatbot2k.stage.templates import fill_template
from chatbot2k.stage.templates import slot_names
from test.mock_app_state import _app_state  # type: ignore[reportPrivateUsage]

_ASSETS: Final = StaticAssets(
    (
        Asset(id="as_fanfare", name="fanfare", kind=AssetKind.SOUND, url="/static/soundboard/stage-assets/fanfare.wav"),
        Asset(id="as_sparkle", name="sparkle", kind=AssetKind.GIF, url="/static/soundboard/stage-assets/sparkle.gif"),
    )
)


def _card() -> StageTemplate:
    """A template like the ones the alert editor makes: a group that pops in, with a title that slides in later and
    pulses, a sound, and the element-level animations off."""
    return StageTemplate(
        name="card",
        duration_ms=4_000,
        enter="none",
        exit="none",
        root=GroupNode(
            x=960,
            y=190,
            motion=NodeMotion(
                enter=MotionClip(preset=AnimationPreset.POP, at_ms=0, duration_ms=450),
                exit=MotionClip(preset=AnimationPreset.FADE, at_ms=200, duration_ms=400),
            ),
            children=[
                RectNode(x=-460, y=-90, width=920, height=180),
                TextNode(
                    text="{text}",
                    slot="title",
                    motion=NodeMotion(
                        enter=MotionClip(
                            preset=AnimationPreset.SLIDE_LEFT, at_ms=150, duration_ms=500, easing="cubicOut"
                        ),
                        exit=MotionClip(preset=AnimationPreset.FADE, at_ms=0, duration_ms=300),
                        tweens=[
                            TweenClip(
                                property="scale", to=1.15, at_ms=1200, duration_ms=250, easing="backOut", yoyo=True
                            )
                        ],
                    ),
                ),
            ],
        ),
        sounds=[SoundCue(asset="as_fanfare", at_ms=0, volume=0.8), SoundCue(asset="as_sparkle", at_ms=100)],
    )


def test_intro_and_outro_come_from_the_nodes_motions() -> None:
    template: Final = _card()
    # The title's slide ends at 150 + 500 ms; tweens don't count.
    assert template.intro_ms == 650
    # The group's fade ends 200 + 400 ms after the hide.
    assert template.outro_ms == 600


def test_the_builtin_templates_have_no_timeline() -> None:
    for template in BUILTIN_TEMPLATES:
        assert template.sounds == []
        assert template.intro_ms == 0
        assert template.outro_ms == 0
        assert "motion" not in template.model_dump(exclude_defaults=True)["root"]


def test_a_template_is_plain_json_and_reads_back() -> None:
    template: Final = _card()
    data: Final = json.loads(template.model_dump_json())
    assert data["root"]["motion"]["enter"] == {"preset": "pop", "at_ms": 0, "duration_ms": 450, "easing": None}
    assert data["root"]["children"][1]["slot"] == "title"
    assert data["root"]["children"][1]["motion"]["tweens"][0]["yoyo"] is True
    assert data["sounds"][0] == {"asset": "as_fanfare", "src": None, "at_ms": 0, "volume": 0.8, "kind": "overlay"}
    assert StageTemplate.model_validate(data) == template


def test_yoyo_tweens_take_twice_as_long() -> None:
    assert TweenClip(property="x", to=10, at_ms=100, duration_ms=300).end_ms == 400
    assert TweenClip(property="x", to=10, at_ms=100, duration_ms=300, yoyo=True).end_ms == 700


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"property": "alpha", "to": 1.5}, "out of range"),
        ({"property": "scale", "to": 0}, "out of range"),
        ({"property": "rotation", "to": 720}, "out of range"),
        ({"property": "x", "to": 20_000}, "out of range"),
        ({"property": "colour", "to": 1}, "property"),
        ({"property": "x", "to": 1, "easing": "bounce"}, "easing"),
        ({"property": "x", "to": 1, "at_ms": -1}, "at_ms"),
        ({"property": "x", "to": 1, "duration_ms": 20_000}, "duration_ms"),
    ],
)
def test_invalid_tweens_are_refused(data: dict[str, object], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        TweenClip.model_validate(data)


def test_invalid_motions_and_cues_are_refused() -> None:
    with pytest.raises(ValidationError):
        MotionClip.model_validate({"preset": "spin"})
    with pytest.raises(ValidationError):
        MotionClip.model_validate({"preset": "fade", "at_ms": 70_000})
    with pytest.raises(ValidationError):
        NodeMotion.model_validate({"tweens": [{"property": "x", "to": 1}] * (MAX_TWEENS + 1)})
    with pytest.raises(ValidationError):
        SoundCue.model_validate({"asset": "fanfare", "volume": 2})
    with pytest.raises(ValidationError):
        TextNode.model_validate({"text": "x", "slot": "Not A Slot"})
    with pytest.raises(ValidationError):
        StageTemplate.model_validate(
            {"name": "x", "root": {"type": "group"}, "sounds": [{"asset": "fanfare"}] * (MAX_SOUNDS + 1)}
        )
    with pytest.raises(ValidationError):
        RectNode.model_validate({"width": 1, "height": 1, "motion": {"unknown": True}})


def test_groups_nest_with_their_own_motions() -> None:
    inner: Final = GroupNode(
        motion=NodeMotion(enter=MotionClip(preset=AnimationPreset.FADE, at_ms=900, duration_ms=300)),
        children=[RectNode(width=1, height=1, motion=NodeMotion(exit=MotionClip(preset=AnimationPreset.POP)))],
    )
    template: Final = StageTemplate(name="nested", root=GroupNode(children=[GroupNode(children=[inner])]))
    assert template.intro_ms == 1200
    assert template.outro_ms == 400


def test_filling_a_template_fills_in_the_sounds_and_skips_missing_ones() -> None:
    filled: Final = fill_template(_card(), "Hello", _ASSETS)
    assert filled.sounds == (
        SoundCue(asset="as_fanfare", src="/static/soundboard/stage-assets/fanfare.wav", at_ms=0, volume=0.8),
    )
    assert filled.warnings == ("The asset 'sparkle' is a gif, not a sound, so no sound plays.",)
    assert isinstance(filled.root, GroupNode)
    title: Final = filled.root.children[1]
    assert isinstance(title, TextNode)
    assert title.text == "Hello"
    # The motions go to the overlay with the tree.
    assert title.motion is not None
    assert title.motion.enter == MotionClip(
        preset=AnimationPreset.SLIDE_LEFT, at_ms=150, duration_ms=500, easing="cubicOut"
    )


def _slotted() -> StageTemplate:
    return StageTemplate(
        name="slotted",
        root=GroupNode(
            children=[
                TextNode(text="Title: {text}", slot="title"),
                GroupNode(children=[TextNode(text="", slot="message"), TextNode(text="", slot="title")]),
                TextNode(text="Thanks{text}!"),
            ]
        ),
    )


def _texts(node: GroupNode) -> list[str]:
    found: Final[list[str]] = []
    for child in node.children:
        if isinstance(child, GroupNode):
            found.extend(_texts(child))
        elif isinstance(child, TextNode):
            found.append(child.text)
    return found


def test_slot_names_are_in_tree_order() -> None:
    assert slot_names(_slotted().root) == ["title", "message"]
    assert slot_names(_card().root) == ["title"]


def test_show_texts_fills_slots_by_name() -> None:
    filled: Final = fill_template(_slotted(), "", _ASSETS, {"title": "A {text} cheered", "nope": "x"})
    assert isinstance(filled.root, GroupNode)
    # The slot's text replaces the whole text in one step (a viewer's `{text}` stays literal); a slot without a text
    # stays empty; `{text}` outside the slots gets the (empty) single text.
    assert _texts(filled.root) == ["A {text} cheered", "", "A {text} cheered", "Thanks!"]
    assert filled.warnings == ("The template has no text slot 'nope': its text doesn't show.",)


def test_show_without_slots_fills_every_text_node() -> None:
    filled: Final = fill_template(_slotted(), "Hi", _ASSETS)
    assert isinstance(filled.root, GroupNode)
    assert _texts(filled.root) == ["Title: Hi", "", "", "ThanksHi!"]
    assert filled.warnings == ()


def test_slot_texts_have_the_length_limit() -> None:
    with pytest.raises(TemplateError):
        fill_template(_slotted(), "", _ASSETS, {"title": "x" * 501})


def test_the_stage_page_shows_the_slots_texts() -> None:
    app_state: Final = _app_state()
    request: Final = ElementRequest(
        template=_slotted(),
        root=fill_template(_slotted(), "", _ASSETS, {"title": "A", "message": "B"}).root,
        text="",
        enter=NO_ANIMATION,
        exit=NO_ANIMATION,
        layer_id=None,
        texts=(("title", "A"), ("message", "B")),
    )
    handle: Final = asyncio.run(LiveStageEffects(app_state).show(request))
    assert app_state.stage.elements[handle].element.text == "title: A · message: B"


def _request(template: StageTemplate, enter: Animation = NO_ANIMATION) -> ElementRequest:
    filled: Final = fill_template(template, "Hi", _ASSETS)
    return ElementRequest(
        template=template,
        root=filled.root,
        text="Hi",
        enter=enter,
        exit=NO_ANIMATION,
        layer_id=None,
        sounds=filled.sounds,
    )


def _connect_queue(app_state: AppState) -> asyncio.Queue[OverlayEvent]:
    queue: Final = asyncio.Queue[OverlayEvent]()
    app_state.overlay_event_queues[uuid4()] = queue
    return queue


@pytest.mark.asyncio
async def test_the_overlay_gets_the_sounds_and_a_new_seed_for_every_element() -> None:
    app_state: Final = _app_state()
    queue: Final = _connect_queue(app_state)
    stage: Final = LiveStageEffects(app_state)
    await stage.show(_request(_card()))
    await stage.show(_request(_card()))
    shown: Final = [event.element_show for event in _drain(queue) if isinstance(event, ElementShowEvent)]
    assert len(shown) == 2
    assert [cue.asset for cue in shown[0].sounds] == ["as_fanfare"]
    assert shown[0].sounds[0].src == "/static/soundboard/stage-assets/fanfare.wav"
    assert shown[0].seed is not None and shown[1].seed is not None
    assert 0 <= shown[0].seed < 2**32
    assert shown[0].seed != shown[1].seed
    assert not shown[0].at_rest


def _drain(queue: asyncio.Queue[OverlayEvent]) -> list[OverlayEvent]:
    events: Final[list[OverlayEvent]] = []
    while not queue.empty():
        events.append(queue.get_nowait())
    return events


@pytest.mark.asyncio
async def test_waits_count_the_intro_of_the_nodes() -> None:
    app_state: Final = _app_state()
    slept: Final[list[float]] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    stage: Final = LiveStageEffects(app_state, sleep=sleep)
    handle: Final = await stage.show(_request(_card()))
    assert await stage.wait(handle, 0)
    # The intro (650 ms) is longer than the element's own enter animation (none).
    assert 0.6 < slept[0] <= 0.65
    slept.clear()
    # A longer enter animation of the element wins.
    other: Final = await stage.show(_request(_card(), Animation(preset=AnimationPreset.FADE, duration_ms=1000)))
    assert await stage.wait(other, 0)
    assert 0.95 < slept[0] <= 1.0

    recorded: Final[list[StageEffect]] = []
    preview: Final = PreviewStageEffects(recorded.append)
    preview_handle: Final = await preview.show(_request(_card()))
    assert await preview.wait(preview_handle, None)
    wait: Final = recorded[-1]
    assert isinstance(wait, OverlayWaitEffect)
    assert wait.seconds == pytest.approx(4.65)


@pytest.mark.asyncio
async def test_a_persistent_element_is_replayed_at_rest() -> None:
    app_state: Final = _app_state()
    stage: Final = LiveStageEffects(app_state)
    handle: Final = await stage.show(_request(_card()))
    assert await stage.persist(handle)
    persistent: Final = load_persistent_elements(app_state.database)
    assert [element.id for element in persistent] == [handle]
    assert persistent[0].at_rest
    assert persistent[0].enter == NO_ANIMATION
    # It keeps its sounds and seed (the overlay doesn't play them at rest).
    assert [cue.asset for cue in persistent[0].sounds] == ["as_fanfare"]
    assert persistent[0].seed is not None
