"""Tests for the alert document and its operations (#580, #349): every edit operation as a pure function, nested
groups, variants with conditions and the explicit "Otherwise", placeholders per event kind, asset checks, and the
JSON schemas the UI, an assistant and MCP share."""

import json
from collections.abc import Set as AbstractSet
from typing import Final
from typing import Optional
from typing import override

import pytest
from pydantic import ValidationError

from chatbot2k.alerts.document import MAX_VARIANTS
from chatbot2k.alerts.document import AfterStart
from chatbot2k.alerts.document import AlertDocument
from chatbot2k.alerts.document import AlertElement
from chatbot2k.alerts.document import AlertSpeech
from chatbot2k.alerts.document import AtStart
from chatbot2k.alerts.document import FixedHold
from chatbot2k.alerts.document import UntilLastHold
from chatbot2k.alerts.document import condition_text
from chatbot2k.alerts.document import walk_elements
from chatbot2k.alerts.operations import OPERATIONS
from chatbot2k.alerts.operations import Edit
from chatbot2k.alerts.operations import EditContext
from chatbot2k.alerts.operations import OperationError
from chatbot2k.alerts.operations import OperationKind
from chatbot2k.alerts.operations import apply_edit
from chatbot2k.alerts.operations import new_document
from chatbot2k.alerts.placeholders import FIELD_DESCRIPTIONS
from chatbot2k.alerts.placeholders import PlaceholderError
from chatbot2k.alerts.placeholders import check_text
from chatbot2k.alerts.placeholders import condition_fields
from chatbot2k.alerts.placeholders import event_record
from chatbot2k.alerts.placeholders import parse_text
from chatbot2k.alerts.placeholders import placeholders
from chatbot2k.alerts.placeholders import used_placeholders
from chatbot2k.stage.assets import Asset
from chatbot2k.stage.assets import AssetKind
from chatbot2k.stage.assets import AssetResolver
from chatbot2k.stage.templates import GroupNode
from chatbot2k.stage.templates import TextNode
from chatbot2k.twitch_events.models import TwitchEventKind


def _context(assets: Optional[AssetResolver] = None, layers: Optional[AbstractSet[str]] = None) -> EditContext:
    counter = iter(range(1, 1_000_000))

    def new_id(prefix: str, taken: AbstractSet[str]) -> str:
        while True:
            candidate = f"{prefix}_{next(counter)}"
            if candidate not in taken:
                return candidate

    return EditContext(new_id=new_id, assets=assets, layers=layers)


class _Assets(AssetResolver):
    def __init__(self, **kinds: AssetKind) -> None:
        # Their IDs are their names (the operations only pass the references through).
        self._assets: Final = {
            name: Asset(id=name, name=name, kind=kind, url=f"/assets/{name}") for name, kind in kinds.items()
        }

    @override
    def find(self, asset_id: str) -> Optional[Asset]:
        return self._assets.get(asset_id)

    @override
    def find_by_name(self, name: str) -> Optional[Asset]:
        return self._assets.get(name)

    @override
    def all(self) -> list[Asset]:
        return list(self._assets.values())


class _Editor:
    """Applies operations one after the other, like the service but without storage."""

    def __init__(self, event: str = "cheer", context: Optional[EditContext] = None) -> None:
        self.context: Final = context or _context()
        self.document = new_document("al_0", "Cheers", TwitchEventKind(event), self.context)
        self.last: Optional[Edit] = None

    def __call__(self, op: str, **args: object) -> Edit:
        self.last = apply_edit(self.document, op, args, self.context)
        self.document = self.last.document
        return self.last

    @property
    def otherwise(self) -> str:
        return self.document.otherwise.id

    def elements(self, variant: Optional[str] = None) -> list[AlertElement]:
        return self.document.variant(variant or self.otherwise).scene.elements


# --- Placeholders and condition fields ---


def test_the_placeholders_come_from_the_payload_records() -> None:
    assert {event: [item.name for item in placeholders(event)] for event in TwitchEventKind} == {
        TwitchEventKind.FOLLOW: ["user"],
        TwitchEventKind.SUBSCRIBE: ["user", "tier"],
        TwitchEventKind.RESUB_MESSAGE: ["user", "tier", "message", "months", "streak_months", "duration_months"],
        TwitchEventKind.GIFT_SUBS: ["user", "tier", "gift_count", "cumulative_gift_count"],
        TwitchEventKind.CHEER: ["user", "bits", "message"],
        TwitchEventKind.RAID: ["user", "viewers"],
        TwitchEventKind.HYPE_TRAIN_BEGIN: [
            "level",
            "points",
            "progress",
            "goal",
            "all_time_high_level",
            "all_time_high_points",
            "train_type",
        ],
        TwitchEventKind.HYPE_TRAIN_PROGRESS: ["level", "points", "progress", "goal", "train_type"],
        TwitchEventKind.HYPE_TRAIN_END: ["level", "points", "train_type"],
        TwitchEventKind.STREAM_ONLINE: ["stream_type"],
        TwitchEventKind.STREAM_OFFLINE: [],
    }
    assert [item.kind.value for item in placeholders(TwitchEventKind.GIFT_SUBS)] == [
        "optional_user",
        "number",
        "number",
        "optional_number",
    ]


def test_every_payload_field_is_described() -> None:
    for event in TwitchEventKind:
        for field in event_record(event).fields:
            if field.name not in {"time", "message_raw", "started_at", "expires_at", "ended_at", "cooldown_ends_at"}:
                if field.name != "recipients":
                    assert field.name in FIELD_DESCRIPTIONS, field.name


def test_condition_fields() -> None:
    assert [(item.name, item.kind.value) for item in condition_fields(TwitchEventKind.SUBSCRIBE)] == [
        ("tier", "number"),
        ("is_gift", "flag"),
    ]
    train: Final = {item.name: item for item in condition_fields(TwitchEventKind.HYPE_TRAIN_END)}
    assert train["train_type"].choices == ("Regular", "GoldenKappa", "Treasure")
    assert train["train_type"].operators == ("==", "!=")
    assert "streak_months" not in {item.name for item in condition_fields(TwitchEventKind.RESUB_MESSAGE)}


def test_texts_with_placeholders() -> None:
    assert used_placeholders("{user} cheered {bits} {{bits}}") == {"user", "bits"}
    check_text("{user}: {message}", TwitchEventKind.CHEER)
    with pytest.raises(PlaceholderError, match="no placeholder"):
        check_text("{viewers}", TwitchEventKind.CHEER)
    with pytest.raises(PlaceholderError, match="single '}'"):
        parse_text("oops }")
    with pytest.raises(PlaceholderError, match="isn't a placeholder"):
        parse_text("{not a name}")
    assert [type(part).__name__ for part in parse_text("{user}!")] == ["PlaceholderRef", "TextLiteral"]


# --- The alert and its variants ---


def test_alert_settings() -> None:
    editor: Final = _Editor(context=_context(layers={"alerts"}))
    assert editor("rename_alert", name="Bits").summary == "Renamed the alert to 'Bits'"
    editor("set_lane", lane="big-alerts", run_mode="drop_if_busy")
    assert editor.document.lane.name == "big-alerts"
    assert editor.document.lane.run_mode.value == "drop_if_busy"
    with pytest.raises(OperationError, match="lane"):
        editor("set_lane", lane="Big Alerts", run_mode="queue")
    assert editor("set_layer", layer="alerts").warnings == ()
    assert "no layer 'nope'" in editor("set_layer", layer="nope").warnings[0]
    editor("set_layer", layer=None)
    assert editor.document.layer is None
    editor("set_anonymous_name", text="Someone")
    assert editor.document.anonymous_name == "Someone"


def test_variants_with_conditions_and_otherwise() -> None:
    editor: Final = _Editor()
    big: Final = editor("add_variant", label="1000+ bits").created
    medium: Final = editor("add_variant", label="100+ bits").created
    assert big is not None
    assert medium is not None
    assert [variant.label for variant in editor.document.variants] == ["1000+ bits", "100+ bits", "Otherwise"]
    assert editor.last is not None
    assert any("no conditions" in warning for warning in editor.last.warnings)
    editor("set_conditions", variant=big, when=[{"field": "bits", "op": ">=", "value": 1000}])
    edit: Final = editor(
        "set_conditions",
        variant=medium,
        when=[{"field": "bits", "op": ">=", "value": 100}, {"field": "is_anonymous", "value": False}],
    )
    assert edit.summary == "Set the conditions of '100+ bits' to: bits >= 100, not is anonymous"
    assert edit.warnings == ()
    assert edit.changed == (f"variants/{medium}/when",)
    with pytest.raises(OperationError, match="can't have conditions"):
        editor("set_conditions", variant=editor.otherwise, when=[{"field": "bits", "op": ">", "value": 1}])
    with pytest.raises(OperationError, match="no condition field 'viewers'"):
        editor("set_conditions", variant=big, when=[{"field": "viewers", "op": ">", "value": 1}])
    with pytest.raises(OperationError, match="whole number"):
        editor("set_conditions", variant=big, when=[{"field": "bits", "op": ">", "value": True}])
    with pytest.raises(OperationError, match="can't be compared"):
        editor("set_conditions", variant=big, when=[{"field": "has_message", "op": ">", "value": True}])
    editor("move_variant", variant=medium, position=0)
    assert [variant.id for variant in editor.document.variants][:2] == [medium, big]
    with pytest.raises(OperationError, match="stays last"):
        editor("move_variant", variant=medium, position=2)
    with pytest.raises(OperationError, match="stays last"):
        editor("move_variant", variant=editor.otherwise, position=0)
    with pytest.raises(OperationError, match="stays last"):
        editor("add_variant", position=3)
    editor("rename_variant", variant=big, label="Huge")
    editor("set_plays", variant=big, plays=False)
    assert not editor.document.variant(big).plays
    with pytest.raises(OperationError, match="can't be removed"):
        editor("remove_variant", variant=editor.otherwise)
    editor("remove_variant", variant=big)
    assert [variant.label for variant in editor.document.variants] == ["100+ bits", "Otherwise"]
    with pytest.raises(OperationError, match="no variant"):
        editor("rename_variant", variant=big, label="Gone")


def test_choice_and_flag_conditions() -> None:
    editor: Final = _Editor("hype_train_begin")
    variant: Final = editor("add_variant", label="Golden").created
    editor(
        "set_conditions",
        variant=variant,
        when=[{"field": "train_type", "value": "GoldenKappa"}, {"field": "is_shared_train", "op": "!=", "value": True}],
    )
    assert [condition_text(condition) for condition in editor.document.variant(variant or "").when] == [
        "train_type == GoldenKappa",
        "not is shared train",
    ]
    with pytest.raises(OperationError, match="one of Regular"):
        editor("set_conditions", variant=variant, when=[{"field": "train_type", "value": "Golden"}])


def test_at_most_8_variants() -> None:
    editor: Final = _Editor()
    for _ in range(MAX_VARIANTS - 1):
        editor("add_variant")
    with pytest.raises(OperationError, match="at most 8"):
        editor("add_variant")


def test_a_copied_variant_keeps_its_element_ids() -> None:
    editor: Final = _Editor()
    title: Final = editor("add_element", variant=editor.otherwise, kind="text", props={"text": "{user}"}).created
    editor("add_sound", variant=editor.otherwise, asset="chime")
    copy: Final = editor("add_variant", copy_from=editor.otherwise).created
    assert copy is not None
    variant: Final = editor.document.variant(copy)
    assert variant.label == "Otherwise (copy)"
    assert [element.id for element in variant.scene.elements] == [title]
    assert variant.audio == editor.document.otherwise.audio
    # Changing the copy leaves the original alone.
    editor("set_text", variant=copy, element=title, text="Big {user}")
    node: Final = editor.elements()[0].node
    assert isinstance(node, TextNode)
    assert node.text == "{user}"


# --- Elements and nested groups ---


def test_adding_elements_of_every_kind() -> None:
    editor: Final = _Editor()
    variant: Final = editor.otherwise
    for kind, props in (
        ("text", {"text": "{user} cheered {bits} bits!", "font_size": 46}),
        ("rect", {"width": 920, "height": 180, "fill": "#16112b"}),
        ("image", {"asset": "logo"}),
        ("gif", {"asset": "sparkle"}),
        ("video", {"asset": "intro", "volume": 0.5}),
        ("group", {}),
    ):
        edit = editor("add_element", variant=variant, kind=kind, props=props)
        assert edit.created is not None
        assert edit.changed == (f"variants/{variant}/scene/elements/{edit.created}",)
    assert [element.kind for element in editor.elements()] == ["text", "rect", "image", "gif", "video", "group"]
    assert editor.elements()[1].name == "Rect"
    with pytest.raises(OperationError, match="asset"):
        editor("add_element", variant=variant, kind="image")
    with pytest.raises(OperationError, match="can't be set as props: slot"):
        editor("add_element", variant=variant, kind="text", props={"slot": "title"})
    with pytest.raises(OperationError, match="no placeholder"):
        editor("add_element", variant=variant, kind="text", props={"text": "{viewers}"})
    with pytest.raises(OperationError, match="Extra inputs"):
        editor("add_element", variant=variant, kind="rect", props={"colour": "red"})


def test_nested_groups() -> None:
    editor: Final = _Editor()
    variant: Final = editor.otherwise
    card: Final = editor("add_element", variant=variant, kind="rect", props={"x": 10, "y": 20}).created
    title: Final = editor("add_element", variant=variant, kind="text", props={"x": 30, "y": 40}).created
    sparkle: Final = editor("add_element", variant=variant, kind="rect").created
    assert card is not None and title is not None and sparkle is not None
    outer: Final = editor("group_elements", variant=variant, elements=[title, card], name="Card").created
    assert outer is not None
    assert [element.id for element in editor.elements()] == [outer, sparkle]
    assert [child.id for child in editor.elements()[0].children] == [card, title]
    inner: Final = editor("group_elements", variant=variant, elements=[title], name="Text").created
    assert inner is not None
    # An element added into the inner group.
    badge: Final = editor("add_element", variant=variant, kind="rect", parent=inner, position=0).created
    tree: Final = [
        (element.id, [child.id for child in element.children]) for element in walk_elements(editor.elements())
    ]
    assert tree[:3] == [(outer, [card, inner]), (card, []), (inner, [badge, title])]
    with pytest.raises(OperationError, match="same group"):
        editor("group_elements", variant=variant, elements=[title, sparkle])
    with pytest.raises(OperationError, match="isn't a group"):
        editor("add_element", variant=variant, kind="rect", parent=card)
    with pytest.raises(OperationError, match="into itself"):
        editor("reorder_element", variant=variant, element=outer, parent=inner, position=0)
    # Moving a group moves its children with it on screen; ungrouping keeps them where they are.
    editor("move_element", variant=variant, element=outer, x=100, y=200)
    editor("ungroup_element", variant=variant, element=outer)
    assert [element.id for element in editor.elements()] == [card, inner, sparkle]
    assert (editor.elements()[0].node.x, editor.elements()[0].node.y) == (110, 220)
    assert editor.last is not None and editor.last.warnings == ()
    with pytest.raises(OperationError, match="isn't a group"):
        editor("ungroup_element", variant=variant, element=card)
    # Reparenting and z order.
    editor("reorder_element", variant=variant, element=sparkle, parent=inner, position=1)
    assert [child.id for child in editor.elements()[1].children] == [badge, sparkle, title]
    editor("reorder_element", variant=variant, element=card, position=1)
    assert [element.id for element in editor.elements()] == [inner, card]
    with pytest.raises(OperationError, match="between 0 and 1"):
        editor("reorder_element", variant=variant, element=card, position=5)
    # Removing a group removes its children.
    editor("remove_element", variant=variant, element=inner)
    assert [element.id for element in walk_elements(editor.elements())] == [card]


def test_an_element_put_into_another_group_stays_where_it_is_on_the_overlay() -> None:
    editor: Final = _Editor()
    variant: Final = editor.otherwise
    group: Final = editor(
        "add_element", variant=variant, kind="group", props={"x": 100, "y": 50, "rotation": 90, "scale": 2}
    ).created
    badge: Final = editor(
        "add_element", variant=variant, kind="rect", props={"x": 100, "y": 250, "rotation": 30, "scale": 4}
    ).created
    assert group is not None and badge is not None
    # Into the group (at 100, 50, turned by 90° clockwise, twice as big): 100, 250 is 200 px below the group, which is
    # 100 px along the group's own x axis.
    edit: Final = editor("reorder_element", variant=variant, element=badge, parent=group, position=0)
    assert edit.summary == "Put 'Rect' at position 1 in 'Group'"
    node = editor.elements()[0].children[0].node
    assert (node.x, node.y, node.rotation, node.scale) == (100.0, 0.0, -60.0, 2.0)
    # And out again: where it was.
    editor("reorder_element", variant=variant, element=badge, parent=None, position=1)
    node = editor.elements()[1].node
    assert (node.x, node.y, node.rotation, node.scale) == (100.0, 250.0, 30.0, 4.0)
    # In the same group, nothing changes but the order.
    editor("reorder_element", variant=variant, element=badge, parent=None, position=0)
    assert editor.elements()[0].node == node


def test_duplicating_an_element_copies_it_with_new_ids_in_front_of_it() -> None:
    editor: Final = _Editor()
    variant: Final = editor.otherwise
    card: Final = editor("add_element", variant=variant, kind="rect", props={"x": 10, "y": 20}).created
    title: Final = editor("add_element", variant=variant, kind="text", props={"x": 30, "y": 40}).created
    other: Final = editor("add_element", variant=variant, kind="rect").created
    assert card is not None and title is not None and other is not None
    group: Final = editor("group_elements", variant=variant, elements=[card, title], name="Card").created
    assert group is not None
    editor("set_start", variant=variant, item=title, start={"mode": "after", "item": card, "edge": "entered"})
    editor(
        "add_tween",
        variant=variant,
        element=title,
        tween={"property": "scale", "to": 1.2, "at_ms": 0, "duration_ms": 200},
    )
    edit: Final = editor("duplicate_element", variant=variant, element=group)
    copy_id: Final = edit.created
    assert copy_id is not None and edit.summary == "Duplicated 'Card' in 'Otherwise'"
    # Just in front of the original, moved a little.
    assert [element.id for element in editor.elements()] == [group, copy_id, other]
    copy: Final = editor.elements()[1]
    original: Final = editor.elements()[0]
    assert copy.name == "Card copy"
    assert (copy.node.x - original.node.x, copy.node.y - original.node.y) == (20, 20)
    # Its children are copies with new IDs; a start after a copied item follows the copy.
    copied_card, copied_title = copy.children
    assert {copied_card.id, copied_title.id}.isdisjoint({card, title, group})
    assert copied_title.start == AfterStart(item=copied_card.id, edge="entered")
    assert copied_title.motion.tweens[0].id != original.children[1].motion.tweens[0].id
    assert len(editor.document.ids()) == len(list(walk_elements(editor.elements()))) + 4


def test_ungrouping_a_transformed_group_warns() -> None:
    editor: Final = _Editor()
    variant: Final = editor.otherwise
    group: Final = editor("add_element", variant=variant, kind="group", props={"rotation": 10}).created
    edit: Final = editor("ungroup_element", variant=variant, element=group)
    assert "lose that" in edit.warnings[0]


def test_groups_nest_at_most_5_deep_and_scenes_have_at_most_30_elements() -> None:
    editor: Final = _Editor()
    variant: Final = editor.otherwise
    parent: Optional[str] = None
    for _ in range(5):
        parent = editor("add_element", variant=variant, kind="group", parent=parent).created
    with pytest.raises(OperationError, match="nested at most 5"):
        editor("add_element", variant=variant, kind="group", parent=parent)
    for _ in range(25):
        editor("add_element", variant=variant, kind="rect")
    with pytest.raises(OperationError, match="at most 30"):
        editor("add_element", variant=variant, kind="rect", parent=parent)


def test_element_properties() -> None:
    editor: Final = _Editor(
        context=_context(_Assets(bungee=AssetKind.FONT, logo=AssetKind.IMAGE, beep=AssetKind.SOUND))
    )
    variant: Final = editor.otherwise
    text: Final = editor("add_element", variant=variant, kind="text", props={"text": "Hi"}).created
    image: Final = editor("add_element", variant=variant, kind="image", props={"asset": "logo"}).created
    assert text is not None and image is not None
    assert editor("rename_element", variant=variant, element=text, name="Title").summary == "Renamed 'Text' to 'Title'"
    assert editor("move_element", variant=variant, element=text, x=860, y=190.5).summary == (
        "Moved 'Title' to 860, 190.5"
    )
    editor("set_element_props", variant=variant, element=text, props={"fill": "#ff0000", "shadow": True})
    node = editor.elements()[0].node
    assert isinstance(node, TextNode)
    assert (node.fill, node.shadow, node.x, node.text) == ("#ff0000", True, 860, "Hi")
    with pytest.raises(OperationError, match="fill"):
        editor("set_element_props", variant=variant, element=text, props={"fill": "red"})
    with pytest.raises(OperationError, match="can't be set as props: motion"):
        editor("set_element_props", variant=variant, element=text, props={"motion": None})
    editor("set_text", variant=variant, element=text, text="{user}: {message}")
    with pytest.raises(OperationError, match="isn't a text"):
        editor("set_text", variant=variant, element=image, text="x")
    assert editor("set_font", variant=variant, element=text, font="bungee", size=60, weight="800").warnings == ()
    node = editor.elements()[0].node
    assert isinstance(node, TextNode)
    assert (node.font, node.font_size, node.font_weight) == ("bungee", 60, "800")
    assert "no asset 'fancy'" in editor("set_font", variant=variant, element=text, font="fancy").warnings[0]
    with pytest.raises(OperationError, match="is a sound, not a font"):
        editor("set_font", variant=variant, element=text, font="beep")
    editor("set_font", variant=variant, element=text, font="mono")
    with pytest.raises(OperationError, match="is a font, not a image"):
        editor("set_asset", variant=variant, element=image, asset="bungee")
    assert "no asset 'other'" in editor("set_asset", variant=variant, element=image, asset="other").warnings[0]
    with pytest.raises(OperationError, match="has no asset"):
        editor("set_asset", variant=variant, element=text, asset="logo")
    editor("set_anchor", variant=variant, x=100, y=50)
    assert (editor.document.otherwise.scene.anchor.x, editor.document.otherwise.scene.anchor.y) == (100, 50)
    with pytest.raises(OperationError, match="no element"):
        editor("move_element", variant=variant, element="el_404", x=0, y=0)


def test_motions_and_tweens() -> None:
    editor: Final = _Editor()
    variant: Final = editor.otherwise
    title: Final = editor("add_element", variant=variant, kind="text").created
    assert title is not None
    edit = editor(
        "set_motion",
        variant=variant,
        element=title,
        phase="enter",
        clip={"preset": "slide-left", "at_ms": 150, "duration_ms": 500, "easing": "cubicOut"},
    )
    assert edit.summary == "Set the enter motion of 'Text' to slide-left"
    editor("set_motion", variant=variant, element=title, phase="exit", clip={"preset": "fade"})
    motion = editor.elements()[0].motion
    assert motion.enter is not None and motion.enter.at_ms == 150
    assert motion.exit is not None and motion.exit.preset.value == "fade"
    editor("set_motion", variant=variant, element=title, phase="exit", clip=None)
    assert editor.elements()[0].motion.exit is None
    with pytest.raises(OperationError, match="preset"):
        editor("set_motion", variant=variant, element=title, phase="enter", clip={"preset": "explode"})
    tween = {"property": "scale", "to": 1.15, "at_ms": 1200, "duration_ms": 250, "easing": "backOut", "yoyo": True}
    tween_id: Final = editor("add_tween", variant=variant, element=title, tween=tween).created
    assert tween_id is not None
    editor("update_tween", variant=variant, element=title, tween_id=tween_id, tween={**tween, "to": 2})
    assert editor.elements()[0].motion.tweens[0].tween.to == 2
    with pytest.raises(OperationError, match="out of range"):
        editor("update_tween", variant=variant, element=title, tween_id=tween_id, tween={"property": "alpha", "to": 2})
    with pytest.raises(OperationError, match="no tween"):
        editor("remove_tween", variant=variant, element=title, tween_id="tw_404")
    editor("remove_tween", variant=variant, element=title, tween_id=tween_id)
    assert editor.elements()[0].motion.tweens == []


# --- Sounds, TTS, chat, hold ---


def test_sounds() -> None:
    editor: Final = _Editor(context=_context(_Assets(fanfare=AssetKind.SOUND, logo=AssetKind.IMAGE)))
    variant: Final = editor.otherwise
    edit = editor("add_sound", variant=variant, asset="fanfare", volume=0.8)
    sound: Final = edit.created
    assert sound is not None and edit.warnings == ()
    assert editor.document.otherwise.audio[0].name == "fanfare"
    assert editor.document.otherwise.audio[0].start == AtStart()
    assert (
        "no asset 'chime'"
        in editor("update_sound", variant=variant, sound=sound, asset="chime", name="Chime").warnings[0]
    )
    assert editor.document.otherwise.audio[0].name == "Chime"
    with pytest.raises(OperationError, match="is a image, not a sound"):
        editor("add_sound", variant=variant, asset="logo")
    with pytest.raises(OperationError, match="volume"):
        editor("add_sound", variant=variant, asset="fanfare", volume=2)
    # A new sound starts after the last audio item ends.
    second: Final = editor("add_sound", variant=variant, asset="fanfare").created
    assert editor.document.otherwise.audio[1].start == AfterStart(item=sound)
    editor("remove_audio", variant=variant, sound=sound, starts={second: 2100})
    assert [item.id for item in editor.document.otherwise.audio] == [second]
    # What started after the removed sound starts at its current time.
    assert editor.document.otherwise.audio[0].start == AtStart(at_ms=2100)
    with pytest.raises(OperationError, match="no sound or TTS"):
        editor("remove_audio", variant=variant, sound=sound)


def test_tts_chat_and_hold() -> None:
    editor: Final = _Editor()
    variant: Final = editor.otherwise
    speech: Final = editor(
        "add_speech", variant=variant, text="{user} says: {message}", only_with_message=True, language="de"
    ).created
    item = editor.document.otherwise.audio[0]
    assert isinstance(item, AlertSpeech) and item.language == "de" and item.id == speech
    editor("update_speech", variant=variant, sound=speech, text="{message}", name="Read it")
    item = editor.document.otherwise.audio[0]
    assert isinstance(item, AlertSpeech) and (item.text, item.name, item.only_with_message) == (
        "{message}",
        "Read it",
        False,
    )
    with pytest.raises(OperationError, match="isn't a sound"):
        editor("update_sound", variant=variant, sound=speech, asset="chime")
    assert editor("set_hold", variant=variant, hold={"mode": "until_last", "min_ms": 4000}).summary == (
        "Set the hold of 'Otherwise' to until the last timed item ends, at least 4000 ms"
    )
    assert isinstance(editor.document.otherwise.hold, UntilLastHold)
    editor("set_hold", variant=variant, hold={"mode": "fixed", "ms": 3000})
    assert editor.document.otherwise.hold == FixedHold(ms=3000)
    with pytest.raises(OperationError, match="mode"):
        editor("set_hold", variant=variant, hold={"mode": "forever"})
    editor("set_chat_message", variant=variant, text="Thanks for the {bits} bits, {user}!")
    assert editor.document.otherwise.chat == "Thanks for the {bits} bits, {user}!"
    editor("set_chat_message", variant=variant, text=None)
    assert editor.document.otherwise.chat is None
    raid: Final = _Editor("raid")
    with pytest.raises(OperationError, match="needs an event with a message"):
        raid("add_speech", variant=raid.otherwise, text="{user} raids", only_with_message=True)


# --- Timing (#683) ---


def test_start_rules_follow_items_with_an_end() -> None:
    editor: Final = _Editor()
    variant: Final = editor.otherwise
    title: Final = editor("add_element", variant=variant, kind="text", props={"text": "{user}"}).created
    gif: Final = editor("add_element", variant=variant, kind="gif", props={"asset": "party"}).created
    sound: Final = editor("add_sound", variant=variant, asset="chime").created
    assert title is not None and gif is not None and sound is not None
    edit = editor("set_start", variant=variant, item=title, start={"mode": "after", "item": sound, "offset_ms": -300})
    assert edit.summary == "'Text' starts after 'chime' ends, -0.3 s"
    # A GIF that loops forever has no end: it can't be followed, but it can be followed once it has entered.
    with pytest.raises(OperationError, match="has no end"):
        editor("set_start", variant=variant, item=sound, start={"mode": "after", "item": gif})
    editor("set_start", variant=variant, item=sound, start={"mode": "after", "item": gif, "edge": "entered"})
    with pytest.raises(OperationError, match="only elements enter"):
        editor("set_start", variant=variant, item=gif, start={"mode": "after", "item": sound, "edge": "entered"})
    with pytest.raises(OperationError, match="go in a circle"):
        editor("set_start", variant=variant, item=gif, start={"mode": "after", "item": title, "edge": "entered"})
    with pytest.raises(OperationError, match="itself"):
        editor("set_start", variant=variant, item=title, start={"mode": "after", "item": title, "edge": "entered"})
    with pytest.raises(OperationError, match="no item"):
        editor("set_start", variant=variant, item="el_404", start={"mode": "at", "at_ms": 0})


def test_repeat_counts_give_gifs_and_videos_their_own_lifetime() -> None:
    editor: Final = _Editor()
    variant: Final = editor.otherwise
    gif: Final = editor("add_element", variant=variant, kind="gif", props={"asset": "party"}).created
    title: Final = editor("add_element", variant=variant, kind="text", props={"text": "Hi"}).created
    assert gif is not None and title is not None
    assert editor("set_repeat", variant=variant, element=gif, repeat=3).summary == "'Gif' plays 3×"
    assert editor.elements()[0].has_end
    editor("set_start", variant=variant, item=title, start={"mode": "after", "item": gif})
    # Without its own lifetime the GIF has no end, so what follows it must change first.
    with pytest.raises(OperationError, match="Change their start first"):
        editor("set_repeat", variant=variant, element=gif, repeat=3, keep_last_frame=True)
    with pytest.raises(OperationError, match="Change their start first"):
        editor("set_repeat", variant=variant, element=gif, repeat=None)
    editor("set_start", variant=variant, item=title, start={"mode": "at", "at_ms": 0})
    editor("set_repeat", variant=variant, element=gif, repeat=2, keep_last_frame=True)
    assert not editor.elements()[0].has_end
    with pytest.raises(OperationError, match="only GIFs and videos repeat"):
        editor("set_repeat", variant=variant, element=title, repeat=2)
    with pytest.raises(OperationError, match="keep its last frame"):
        editor("set_repeat", variant=variant, element=gif, repeat=None, keep_last_frame=True)


def test_removing_an_element_detaches_what_started_after_it() -> None:
    editor: Final = _Editor()
    variant: Final = editor.otherwise
    group: Final = editor("add_element", variant=variant, kind="group").created
    gif: Final = editor("add_element", variant=variant, kind="gif", parent=group, props={"asset": "party"}).created
    sound: Final = editor("add_sound", variant=variant, asset="chime").created
    assert gif is not None and sound is not None
    editor("set_start", variant=variant, item=sound, start={"mode": "after", "item": gif, "edge": "entered"})
    editor("remove_element", variant=variant, element=group, starts={sound: 650})
    assert editor.elements() == []
    assert editor.document.otherwise.audio[0].start == AtStart(at_ms=650)


# --- The document ---


def test_documents_round_trip_as_json() -> None:
    editor: Final = _Editor()
    group: Final = editor("add_element", variant=editor.otherwise, kind="group").created
    editor("add_element", variant=editor.otherwise, kind="text", parent=group, props={"text": "{user}"})
    loaded: Final = AlertDocument.model_validate_json(editor.document.model_dump_json())
    assert loaded == editor.document
    data: Final = json.loads(editor.document.model_dump_json())
    assert data["schema_version"] == 2
    assert data["trigger"] == {"type": "event", "event": "cheer"}


def test_invalid_documents_are_refused() -> None:
    document: Final = _Editor().document.model_dump(mode="json")
    with pytest.raises(ValidationError, match="used twice"):
        AlertDocument.model_validate({**document, "variants": document["variants"] * 2})
    with pytest.raises(ValidationError, match="Only groups have children"):
        AlertElement.model_validate(
            {
                "id": "el_1",
                "name": "x",
                "node": {"type": "rect", "width": 1, "height": 1},
                "children": [{"id": "el_2", "name": "y", "node": {"type": "group"}}],
            }
        )
    with pytest.raises(ValidationError, match="children are elements"):
        AlertElement(id="el_1", name="x", node=GroupNode(children=[GroupNode()]))


# --- The registry ---


def test_every_edit_operation_has_an_apply_function_and_the_others_dont() -> None:
    for operation in OPERATIONS.values():
        assert (operation.apply is not None) == (operation.kind == OperationKind.EDIT), operation.name
        assert operation.description


def test_the_input_schemas_are_complete_json_schemas() -> None:
    set_text: Final = OPERATIONS["set_text"].input_schema()
    assert set_text["required"] == ["alert", "base_revision", "variant", "element", "text"]
    assert set_text["additionalProperties"] is False
    assert set(set_text["properties"]) == {"alert", "base_revision", "variant", "element", "text"}
    create: Final = OPERATIONS["create_alert"].input_schema()
    assert "alert" not in create["properties"]
    assert "base_revision" not in create["properties"]
    assert "follow" in json.dumps(create)
    hold: Final = OPERATIONS["set_hold"].tool_definition()
    assert hold["name"] == "set_hold"
    assert "$defs" in hold["input_schema"]
    for operation in OPERATIONS.values():
        json.dumps(operation.tool_definition())


def test_an_operation_that_isnt_an_edit_cant_be_applied_to_a_document() -> None:
    with pytest.raises(OperationError, match="doesn't change a draft"):
        apply_edit(_Editor().document, "publish", {}, _context())
