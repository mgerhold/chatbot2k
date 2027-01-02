"""End-to-end tests for bugs in the alert editor found after the redesign (#695)."""

import re
from typing import Final

from playwright.sync_api import FloatRect
from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.alerts.service import OperationRequest
from chatbot2k.alerts.service import load_document
from e2e.alert_editor import BROADCASTER as _BROADCASTER
from e2e.alert_editor import FollowAlert as _Alert
from e2e.alert_editor import idle as _idle
from e2e.alert_editor import settle as _settle
from e2e.alert_editor import show_panel
from e2e.helpers import E2EData
from e2e.helpers import expect_htmx_settled


def _expect_editor_intact(page: Page) -> None:
    expect(page.locator("#alert-editor")).to_have_count(1)
    expect(page.locator("[data-alert-preview]")).to_have_count(1)
    expect(page.get_by_test_id("alert-canvas")).to_be_visible()
    expect(page.get_by_test_id("alert-timeline")).to_be_visible()


def _cheer_alert(alert: _Alert) -> tuple[str, str]:
    """A copy of the follow alert for cheers (which have fields to compare): its ID and its "Otherwise"."""
    cheers: Final = alert.service.execute(
        _BROADCASTER, OperationRequest(op="duplicate_alert", alert=alert.id, args={"name": "Cheers", "event": "cheer"})
    ).created
    assert cheers is not None
    row: Final = alert.database.get_stage_alert(cheers)
    assert row is not None
    return cheers, load_document(row.draft_json).otherwise.id


def test_adding_a_condition_in_a_copied_variant_keeps_the_editor(page: Page, data: E2EData) -> None:
    cheers, otherwise = _cheer_alert(_Alert(data.database))
    page.goto(f"/admin/alerts/{cheers}?variant={otherwise}")
    expect_htmx_settled(page)
    page.wait_for_function("() => window.alertEditorPreview !== undefined")
    _idle(page)
    tree: Final = page.get_by_test_id("alert-tree")
    tree.get_by_test_id("alert-tree-alert").get_by_test_id("alert-tree-add").click()
    page.get_by_test_id("alert-copy-variant").click()
    expect(page.get_by_test_id("alert-status")).to_contain_text("Added")
    expect_htmx_settled(page)
    _idle(page)
    # Renaming the copy and clicking "Add condition" right away: the name's change and the new condition are two
    # requests at the same time.
    show_panel(page, "inspector")
    page.locator("#alert-variant-label").fill("Big cheers")
    page.get_by_test_id("alert-add-condition").click()
    expect(page.get_by_test_id("alert-condition")).to_have_count(1)
    expect(page.locator("#alert-variant-label")).to_have_value("Big cheers")
    expect_htmx_settled(page)
    _idle(page)
    _expect_editor_intact(page)


def test_switching_between_text_elements_of_two_variants_keeps_the_editor(page: Page, data: E2EData) -> None:
    alert: Final = _Alert(data.database)
    copy: Final = alert.service.execute(
        _BROADCASTER,
        OperationRequest(
            op="add_variant", alert=alert.id, base_revision=alert.revision(), args={"copy_from": alert.variant}
        ),
    ).created
    assert copy is not None
    page.goto(f"/admin/alerts/{alert.id}?variant={alert.variant}&element={alert.title}")
    expect_htmx_settled(page)
    page.wait_for_function("() => window.alertEditorPreview !== undefined")
    _idle(page)
    text: Final = page.get_by_label("Text", exact=True)
    # Editing the text and clicking the other variant's text right away: the edit and the selection are two requests
    # at the same time.
    text.fill("{user} is new here!")
    show_panel(page, "structure")
    page.locator(
        f'[data-testid="alert-tree-element"][data-variant="{copy}"][data-tree-row="{alert.title}"]'
    ).get_by_test_id("alert-tree-select").click()
    expect(page).to_have_url(re.compile(rf"variant={copy}"))
    expect_htmx_settled(page)
    _idle(page)
    _expect_editor_intact(page)
    expect(page.get_by_label("Text", exact=True)).to_have_value("{user} follows!")
    # The edit went to the first variant.
    assert alert.element(alert.title).node.text == "{user} is new here!"  # pyright: ignore[reportAttributeAccessIssue]


def test_an_edit_keeps_the_selection_and_the_focus(page: Page, data: E2EData) -> None:
    alert: Final = _Alert(data.database)
    (sound,) = alert.document().otherwise.audio
    page.goto(f"/admin/alerts/{alert.id}?variant={alert.variant}&element={sound.id}")
    expect_htmx_settled(page)
    page.wait_for_function("() => window.alertEditorPreview !== undefined")
    _idle(page)
    # A sound's volume, then its timing: the sound stays selected, and the focus stays in the next field.
    volume: Final = page.locator(f"#alert-sound-{sound.id}-volume")
    volume.fill("50")
    volume.press("Tab")
    expect(page.get_by_test_id("alert-status")).to_contain_text("Changed")
    expect(page.get_by_test_id("alert-audio-item")).to_be_visible()
    expect(volume).to_have_value("50")
    start_mode: Final = page.locator(f"#alert-audio-{sound.id}-start-mode")
    expect(start_mode).to_be_focused()
    expect_htmx_settled(page)
    start_mode.select_option("after")
    expect(page.locator(f"#alert-audio-{sound.id}-start-after")).to_be_visible()
    expect(page.get_by_test_id("alert-audio-item")).to_be_visible()
    expect(start_mode).to_be_focused()
    _idle(page)

    # An element's timing.
    show_panel(page, "structure")
    page.locator(
        f'[data-testid="alert-tree-element"][data-variant="{alert.variant}"][data-tree-row="{alert.title}"]'
    ).get_by_test_id("alert-tree-select").click()
    expect(page.get_by_test_id("alert-element-card")).to_be_visible()
    expect_htmx_settled(page)
    element_mode: Final = page.locator("#alert-element-start-mode")
    element_mode.focus()
    element_mode.select_option("after")
    expect(page.locator("#alert-element-start-after")).to_be_visible()
    expect(page.get_by_test_id("alert-element-card")).to_be_visible()
    expect(element_mode).to_be_focused()
    _idle(page)

    # The alert's settings.
    show_panel(page, "structure")
    page.get_by_test_id("alert-tree-alert").get_by_test_id("alert-tree-select").click()
    expect(page.get_by_test_id("alert-settings-card")).to_be_visible()
    expect_htmx_settled(page)
    name: Final = page.locator("#alert-settings-name")
    name.fill("New follows")
    name.press("Tab")
    expect(page.get_by_test_id("alert-name")).to_have_text("New follows")
    expect(page.get_by_test_id("alert-settings-card")).to_be_visible()
    _expect_editor_intact(page)


def _center_x(page: Page, element: str) -> float:
    bounds: Final = page.evaluate("(id) => window.alertEditorPreview.bounds(id)", element)
    return bounds["x"] + bounds["width"] / 2


def test_centered_text_stays_centered_while_its_length_changes(page: Page, data: E2EData) -> None:
    alert: Final = _Alert(data.database)
    page.goto(f"/admin/alerts/{alert.id}?variant={alert.variant}&element={alert.title}")
    _settle(page, alert)
    before: Final = _center_x(page, alert.title)
    # Centering the text keeps it where it is: its anchor moves to its center, and its position with it.
    align: Final = page.get_by_test_id("alert-element-props").get_by_label("Alignment")
    align.focus()
    align.select_option("center")
    expect(page.get_by_test_id("alert-status")).to_contain_text("Changed")
    _settle(page, alert)
    node: Final = alert.element(alert.title).node
    assert (node.align, node.anchor_x) == ("center", 0.5)  # pyright: ignore[reportAttributeAccessIssue]
    assert abs(_center_x(page, alert.title) - before) <= 1.5
    # A longer text grows to both sides.
    text: Final = page.get_by_label("Text", exact=True)
    text.fill("{user} follows the channel now!")
    text.press("Tab")
    expect(page.get_by_test_id("alert-status")).to_contain_text("Changed")
    _settle(page, alert)
    assert abs(_center_x(page, alert.title) - before) <= 1.5


def _rows(boxes: list[FloatRect | None]) -> int:
    """How many rows the boxes take (boxes whose vertical middles are within 8 px share a row)."""
    middles: Final = sorted(box["y"] + box["height"] / 2 for box in boxes if box is not None)
    rows = 1
    for previous, current in zip(middles, middles[1:], strict=False):
        if current - previous > 8:
            rows += 1
    return rows


def test_the_timing_and_the_conditions_have_room_in_the_inspector(page: Page, data: E2EData) -> None:
    alert: Final = _Alert(data.database)
    cheers, otherwise = _cheer_alert(alert)
    row: Final = alert.database.get_stage_alert(cheers)
    assert row is not None
    title: Final = load_document(row.draft_json).otherwise.scene.elements[1].id
    # An element's timing: the select of the item it starts after is as wide as the inspector.
    page.goto(f"/admin/alerts/{cheers}?variant={otherwise}&element={title}")
    expect_htmx_settled(page)
    mode: Final = page.locator("#alert-element-start-mode")
    mode.focus()
    mode.select_option("after")
    after: Final = page.locator("#alert-element-start-after")
    expect(after).to_be_visible()
    form_box: Final = page.get_by_test_id("alert-start").bounding_box()
    after_box: Final = after.bounding_box()
    assert form_box is not None and after_box is not None
    assert after_box["width"] >= form_box["width"] * 0.9

    # A condition takes one row: its field, operator, value and remove button; adding one, too.
    show_panel(page, "structure")
    page.get_by_test_id("alert-tree-variant").filter(has_text="Otherwise").get_by_test_id("alert-tree-select").click()
    expect(page.get_by_test_id("alert-variant-card")).to_be_visible()
    expect_htmx_settled(page)
    show_panel(page, "structure")
    tree: Final = page.get_by_test_id("alert-tree")
    tree.get_by_test_id("alert-tree-alert").get_by_test_id("alert-tree-add").click()
    page.get_by_test_id("alert-add-variant").click()
    expect(page.get_by_test_id("alert-status")).to_contain_text("Added")
    expect_htmx_settled(page)
    show_panel(page, "inspector")
    page.get_by_test_id("alert-add-condition").click()
    condition: Final = page.get_by_test_id("alert-condition")
    expect(condition).to_have_count(1)
    parts: Final = condition.locator("span, select, input:not([type=hidden]), button")
    assert _rows([parts.nth(index).bounding_box() for index in range(parts.count())]) == 1
    adding: Final = page.get_by_test_id("alert-add-condition")
    field: Final = page.locator("#alert-condition-add-field")
    assert _rows([adding.bounding_box(), field.bounding_box()]) == 1
