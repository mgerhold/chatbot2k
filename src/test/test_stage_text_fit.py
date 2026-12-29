"""Tests for texts that shrink to fit their box (#622): the template model's validation, and that the fit settings get
through the alert document (A4), the generated templates (A5), the stored templates and the editor's form (A7)."""

from typing import Final

import pytest
from pydantic import ValidationError

from chatbot2k.alerts.codegen import generate
from chatbot2k.alerts.codegen import template_names
from chatbot2k.alerts.document import AlertDocument
from chatbot2k.alerts.document import AlertElement
from chatbot2k.alerts.document import EventTrigger
from chatbot2k.alerts.document import Scene
from chatbot2k.alerts.document import Variant
from chatbot2k.alerts.web import element_props
from chatbot2k.alerts.web import prop_fields
from chatbot2k.stage.assets import StaticAssets
from chatbot2k.stage.templates import TEXT_PLACEHOLDER
from chatbot2k.stage.templates import GroupNode
from chatbot2k.stage.templates import StageTemplate
from chatbot2k.stage.templates import TextNode
from chatbot2k.stage.templates import fill_template
from chatbot2k.twitch_events.models import TwitchEventKind

_FITTED: Final = TextNode(
    text=TEXT_PLACEHOLDER, font_size=72, fit="shrink", max_width=800, max_height=200, min_font_size=24
)


def _props(**values: str) -> dict[str, list[str]]:
    """The properties form with these fields (`present` lists them), as the browser sends it."""
    return {**{name: [value] for name, value in values.items()}, "present": list(values)}


def test_a_text_has_a_fixed_size_by_default() -> None:
    node: Final = TextNode(text="Hi")
    assert (node.fit, node.max_height, node.min_font_size) == ("none", None, 12)
    # Without fitting, the box isn't needed, and the smallest size isn't checked.
    assert TextNode(text="Hi", font_size=8).min_font_size == 12
    assert TextNode(text="Hi", max_height=100).fit == "none"


def test_a_text_that_shrinks_needs_a_box() -> None:
    assert _FITTED.fit == "shrink"
    with pytest.raises(ValidationError, match="needs a box"):
        TextNode(text="Hi", fit="shrink", max_width=800)
    with pytest.raises(ValidationError, match="needs a box"):
        TextNode(text="Hi", fit="shrink", max_height=200)
    with pytest.raises(ValidationError, match="needs a box"):
        TextNode(text="Hi", fit="shrink")


def test_the_smallest_size_is_at_most_the_size() -> None:
    assert (
        TextNode(text="Hi", fit="shrink", max_width=10, max_height=10, font_size=30, min_font_size=30).fit == "shrink"
    )
    with pytest.raises(ValidationError, match=r"smallest font size \(31\) can't be larger than the font size \(30\)"):
        TextNode(text="Hi", fit="shrink", max_width=10, max_height=10, font_size=30, min_font_size=31)
    with pytest.raises(ValidationError):
        TextNode(text="Hi", min_font_size=3)
    with pytest.raises(ValidationError):
        TextNode(text="Hi", fit="grow", max_width=10, max_height=10)  # pyright: ignore[reportArgumentType]
    with pytest.raises(ValidationError):
        TextNode(text="Hi", max_height=0)


def test_filling_and_storing_a_template_keep_the_fit() -> None:
    template: Final = StageTemplate(name="meme", root=GroupNode(children=[_FITTED]))
    filled: Final = fill_template(template, "A rather long text", StaticAssets(()))
    root: Final = filled.root
    assert isinstance(root, GroupNode)
    assert root.children[0] == _FITTED.model_copy(update={"text": "A rather long text"})
    assert StageTemplate.model_validate_json(template.model_dump_json()) == template


def _document(node: TextNode) -> AlertDocument:
    return AlertDocument(
        id="al_x",
        name="Follows",
        trigger=EventTrigger(event=TwitchEventKind.FOLLOW),
        variants=[
            Variant(id="va_z", label="Otherwise", scene=Scene(elements=[AlertElement(id="el_t", name="T", node=node)]))
        ],
    )


def test_the_alert_document_and_its_generated_template_carry_the_fit() -> None:
    node: Final = _FITTED.model_copy(update={"text": "{user} follows!"})
    document: Final = _document(node)
    assert AlertDocument.model_validate_json(document.model_dump_json()) == document
    generated: Final = generate(document, template_names(document, set()))
    root: Final = generated.templates[0].root
    assert isinstance(root, GroupNode)
    text: Final = root.children[0]
    assert isinstance(text, TextNode)
    assert (text.fit, text.max_width, text.max_height, text.min_font_size, text.font_size) == (
        "shrink",
        800,
        200,
        24,
        72,
    )


def test_the_properties_form_has_the_fit_fields() -> None:
    names: Final = [field.name for field in prop_fields("text")]
    assert {"fit", "max_width", "max_height", "min_font_size"} <= set(names)
    assert "fit" not in [field.name for field in prop_fields("rect")]
    fit: Final = next(field for field in prop_fields("text") if field.name == "fit")
    assert [value for value, _ in fit.choices] == ["none", "shrink"]


def test_switching_to_shrink_in_the_form_gives_the_text_a_box() -> None:
    element: Final = AlertElement(id="el_t", name="T", node=TextNode(text="Hi", font_size=10))
    # Without a box: a default one, and the smallest size goes down to the size.
    assert element_props(_props(fit="shrink", max_width="", max_height="", min_font_size="12"), element) == {
        "fit": "shrink",
        "max_width": 600,
        "max_height": 200,
        "min_font_size": 10,
    }
    # What the form sends is kept.
    assert element_props(_props(fit="shrink", max_width="500", max_height="90", min_font_size="8"), element) == {
        "fit": "shrink",
        "max_width": 500,
        "max_height": 90,
        "min_font_size": 8,
    }
    # Only the switch fills anything in.
    fitted: Final = AlertElement(id="el_t", name="T", node=_FITTED)
    assert element_props(_props(fit="shrink", max_height=""), fitted) == {"max_height": None}
    assert element_props(_props(fit="none"), fitted) == {"fit": "none"}
