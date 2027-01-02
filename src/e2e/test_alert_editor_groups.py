"""End-to-end tests for groups in the alert editor's structure tree and canvas (#699): dropping a row onto a group
puts it inside, dropping it between other rows takes it out, Alt+→/Alt+← do the same by keyboard, elements stay
where they are on the overlay, and the canvas's quick actions group and ungroup."""

from typing import Any
from typing import Final

import pytest
from playwright.sync_api import Locator
from playwright.sync_api import Page
from playwright.sync_api import expect

from e2e.alert_editor import FollowAlert
from e2e.alert_editor import open_editor
from e2e.alert_editor import settle
from e2e.alert_editor import show_panel
from e2e.helpers import E2EData
from e2e.helpers import Viewport
from e2e.helpers import assert_accessible


class _GroupedAlert(FollowAlert):
    """The follow alert with a group ("Box") at 200, 100, turned by 90° and half as big, holding a rect ("Dot")."""

    def __init__(self, data: E2EData) -> None:
        super().__init__(data.database)
        self.group: Final[str] = self.run(
            "add_element", kind="group", props={"x": 200, "y": 100, "rotation": 90, "scale": 0.5}
        ).created
        self.run("rename_element", element=self.group, name="Box")
        self.dot: Final[str] = self.run(
            "add_element",
            kind="rect",
            parent=self.group,
            props={"x": 0, "y": 0, "width": 40, "height": 40, "fill": "#ffffff"},
        ).created
        self.run("rename_element", element=self.dot, name="Dot")

    def children(self) -> list[str]:
        group: Final = next(element for element in self.document().otherwise.scene.elements if element.id == self.group)
        return [child.id for child in group.children]

    def top_level(self) -> list[str]:
        return [element.id for element in self.document().otherwise.scene.elements]


def _row(page: Page, element: str) -> Locator:
    return page.locator(f'[data-testid="alert-tree-element"][data-tree-row="{element}"]')


def _bounds(page: Page, element: str) -> Any:  # noqa: ANN401
    return page.evaluate("(id) => window.alertEditorPreview.bounds(id)", element)


def _expect_same_place(before: Any, after: Any) -> None:  # noqa: ANN401
    for key in ("x", "y", "width", "height"):
        assert abs(before[key] - after[key]) <= 1.5, (before, after)


def _drag_over(page: Page, source: str, target: str, fraction: float) -> str:
    """Drags the row of `source` over the row of `target` (at `fraction` of its height) and returns the drop mark."""
    return page.evaluate(
        """([source, target, fraction]) => {
            const row = (id) => document.querySelector(`[data-testid="alert-tree-element"][data-tree-row="${id}"]`);
            const transfer = new DataTransfer();
            const from = row(source);
            const to = row(target);
            from.dispatchEvent(new DragEvent("dragstart", { dataTransfer: transfer, bubbles: true }));
            const rect = to.getBoundingClientRect();
            to.dispatchEvent(new DragEvent("dragover", {
                dataTransfer: transfer, bubbles: true, cancelable: true,
                clientX: rect.left + 40, clientY: rect.top + rect.height * fraction,
            }));
            const mark = [...to.classList].find((name) => name.startsWith("is-drop-")) || "";
            from.dispatchEvent(new DragEvent("dragend", { dataTransfer: transfer, bubbles: true }));
            return mark;
        }""",
        [source, target, fraction],
    )


def test_dropping_a_row_onto_a_group_puts_it_inside(page: Page, data: E2EData, viewport: Viewport) -> None:
    if viewport.is_mobile:
        pytest.skip("Rows are dragged with a mouse; the keyboard test covers phones.")
    alert: Final = _GroupedAlert(data)
    open_editor(page, alert)
    expect(page.get_by_test_id("alert-tree-group-help")).to_contain_text("Drag a row onto a group")
    # The middle of a group's row highlights the row; its top edge and other rows show a line.
    assert _drag_over(page, alert.card, alert.group, 0.5) == "is-drop-into"
    assert _drag_over(page, alert.card, alert.group, 0.1) == "is-drop-above"
    assert _drag_over(page, alert.card, alert.title, 0.9) == "is-drop-below"
    # Not into itself.
    assert _drag_over(page, alert.group, alert.dot, 0.5) == ""

    before: Final = _bounds(page, alert.card)
    _row(page, alert.card).drag_to(_row(page, alert.group), target_position={"x": 60, "y": 14})
    expect(page.get_by_test_id("alert-status")).to_contain_text("in 'Box'")
    settle(page, alert)
    # In front of the group's other element, indented, and where it was on the overlay.
    assert alert.children() == [alert.dot, alert.card]
    expect(_row(page, alert.card)).to_have_attribute("data-parent", alert.group)
    card_row: Final = _row(page, alert.card).bounding_box()
    group_row: Final = _row(page, alert.group).bounding_box()
    assert card_row is not None and group_row is not None
    indent: Final = page.evaluate(
        "(id) => getComputedStyle(document.querySelector(`[data-tree-row='${id}']`)).getPropertyValue('--depth')",
        alert.card,
    )
    assert indent.strip() == "3"
    _expect_same_place(before, _bounds(page, alert.card))
    node: Final = next(
        child for child in alert.document().otherwise.scene.elements[-1].children if child.id == alert.card
    ).node
    assert (round(node.rotation), node.scale) == (-90, 2.0)

    # Dropped above an element of the top level, it leaves the group, and still doesn't move.
    _row(page, alert.card).drag_to(_row(page, alert.title), target_position={"x": 60, "y": 2})
    expect(page.get_by_test_id("alert-status")).to_contain_text("in the top level")
    settle(page, alert)
    assert alert.children() == [alert.dot]
    assert alert.top_level() == [alert.title, alert.card, alert.group]
    _expect_same_place(before, _bounds(page, alert.card))
    assert_accessible(page)


def test_alt_arrows_move_into_the_group_above_and_out(page: Page, data: E2EData) -> None:
    alert: Final = _GroupedAlert(data)
    open_editor(page, alert)
    show_panel(page, "structure")
    # The tree lists the group (drawn last) first, then its dot, then the title and the card.
    title: Final = _row(page, alert.title).get_by_test_id("alert-tree-select")
    before: Final = _bounds(page, alert.title)
    title.focus()
    title.press("Alt+ArrowRight")
    expect(page.get_by_test_id("alert-status")).to_contain_text("in 'Box'")
    settle(page, alert)
    # Behind the dot: the rows keep their order.
    assert alert.children() == [alert.title, alert.dot]
    _expect_same_place(before, _bounds(page, alert.title))

    show_panel(page, "structure")
    title_again: Final = _row(page, alert.title).get_by_test_id("alert-tree-select")
    title_again.focus()
    title_again.press("Alt+ArrowLeft")
    expect(page.get_by_test_id("alert-status")).to_contain_text("in the top level")
    settle(page, alert)
    # Just behind the group.
    assert alert.top_level() == [alert.card, alert.title, alert.group]
    _expect_same_place(before, _bounds(page, alert.title))


def _right_click(page: Page, element: str) -> Locator:
    page.get_by_test_id("alert-canvas").scroll_into_view_if_needed()
    x, y = page.evaluate(
        """(id) => {
            const preview = window.alertEditorPreview;
            const bounds = preview.bounds(id);
            const canvas = preview.stage.app.canvas.getBoundingClientRect();
            const scale = canvas.width / 1920;
            return [canvas.left + (bounds.x + bounds.width / 2) * scale,
                    canvas.top + (bounds.y + bounds.height / 2) * scale];
        }""",
        element,
    )
    page.mouse.click(x, y, button="right")
    menu: Final = page.get_by_test_id("alert-canvas-menu")
    expect(menu).to_be_visible()
    return menu


def test_the_canvas_groups_and_ungroups(page: Page, data: E2EData, viewport: Viewport) -> None:
    if viewport.is_mobile:
        pytest.skip("Covered on large screens (the menu opens with a long press there).")
    alert: Final = FollowAlert(data.database)
    open_editor(page, alert)
    menu: Final = _right_click(page, alert.title)
    menu.get_by_test_id("alert-action-group-with").click()
    dialog: Final = page.get_by_role("dialog", name="Group with…")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("group", name="Group “Text” with")).to_be_visible()
    assert_accessible(page)
    dialog.get_by_label("Rect").check()
    dialog.get_by_label("Name of the group").fill("Card")
    dialog.get_by_test_id("alert-group-submit").click()
    expect(page.get_by_test_id("alert-status")).to_contain_text("as 'Card'")
    settle(page, alert)
    (group,) = alert.document().otherwise.scene.elements
    assert (group.name, [child.id for child in group.children]) == ("Card", [alert.card, alert.title])

    # "Ungroup" on an element of a group takes the group apart.
    menu_again: Final = _right_click(page, alert.title)
    menu_again.get_by_test_id("alert-action-ungroup").click()
    expect(page.get_by_test_id("alert-status")).to_contain_text("Ungrouped 'Card'")
    settle(page, alert)
    assert [element.id for element in alert.document().otherwise.scene.elements] == [alert.card, alert.title]
    # With no group, there's nothing to ungroup.
    expect(_right_click(page, alert.title).get_by_test_id("alert-action-ungroup")).to_be_disabled()
