"""End-to-end tests for the alert editor's polish after the redesign (#696, #697): the timeline's lanes in the
structure tree's order (and dragged to reorder), the muted indicator, selecting without running the preview again,
the code dialog with hover help, and the placeholders' tooltips."""

import re
from typing import Final

from playwright.sync_api import Page
from playwright.sync_api import Request
from playwright.sync_api import expect

from chatbot2k.alerts.placeholders import FIELD_DESCRIPTIONS
from chatbot2k.alerts.service import OperationRequest
from e2e.alert_editor import BROADCASTER
from e2e.alert_editor import FollowAlert
from e2e.alert_editor import idle
from e2e.alert_editor import open_editor
from e2e.alert_editor import settle
from e2e.alert_editor import show_panel
from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.helpers import expect_htmx_settled


def _lane_names(page: Page) -> list[str]:
    return page.get_by_test_id("alert-timeline").locator("[data-lane][data-select]").all_inner_texts()


def _tree_names(page: Page, alert: FollowAlert) -> list[str]:
    rows: Final = page.locator(
        f'[data-testid="alert-tree-element"][data-variant="{alert.variant}"], '
        + f'[data-testid="alert-tree-audio"][data-variant="{alert.variant}"]'
    )
    return [name.strip() for name in rows.locator(".alert-tree-name").all_inner_texts()]


def test_the_timeline_follows_the_tree_and_its_lanes_reorder(page: Page, data: E2EData) -> None:
    alert: Final = FollowAlert(data.database)
    open_editor(page, alert)
    # The tree lists the elements front to back (the title is drawn last, so it's first), then the sound.
    assert _tree_names(page, alert) == ["Text", "Rect", "chime"]
    assert _lane_names(page) == _tree_names(page, alert)

    # Dragging the card's lane above the title's brings the card to the front; the tree follows.
    lanes: Final = page.get_by_test_id("alert-timeline").locator("[data-lane][data-select]")
    card: Final = lanes.filter(has_text="Rect")
    title: Final = lanes.filter(has_text="Text")
    card.scroll_into_view_if_needed()
    card_box = card.bounding_box()
    title_box = title.bounding_box()
    assert card_box is not None and title_box is not None
    page.mouse.move(card_box["x"] + 10, card_box["y"] + card_box["height"] / 2)
    page.mouse.down()
    for step in range(1, 7):
        page.mouse.move(card_box["x"] + 10, card_box["y"] + (title_box["y"] + 4 - card_box["y"]) * step / 6)
    page.mouse.up()
    expect(page.get_by_test_id("alert-status")).to_contain_text("Put ")
    settle(page, alert)
    assert [element.id for element in alert.document().otherwise.scene.elements] == [alert.title, alert.card]
    assert _tree_names(page, alert) == ["Rect", "Text", "chime"]
    assert _lane_names(page) == ["Rect", "Text", "chime"]

    # Alt+↓ on the card's name moves it back behind the title.
    page.get_by_test_id("alert-timeline").locator("[data-lane][data-select]").filter(has_text="Rect").focus()
    page.keyboard.press("Alt+ArrowDown")
    expect(page.get_by_test_id("alert-status")).to_contain_text("Put ")
    settle(page, alert)
    assert [element.id for element in alert.document().otherwise.scene.elements] == [alert.card, alert.title]
    assert _lane_names(page) == ["Text", "Rect", "chime"]


def test_the_sound_switch_shows_when_the_preview_is_muted(page: Page, data: E2EData) -> None:
    alert: Final = FollowAlert(data.database)
    open_editor(page, alert)
    # Nothing under the preview but its note and controls: the quick actions are in the right-click menu (#696).
    expect(page.get_by_test_id("alert-canvas-toolbar")).to_have_count(0)
    switch: Final = page.get_by_test_id("alert-sound-toggle")
    expect(switch).to_have_attribute("aria-pressed", "false")
    switch.click()
    expect(switch).to_have_attribute("aria-pressed", "true")
    expect(switch.locator(".btn-leading-icon use")).to_have_attribute("href", re.compile(r"#volume-off$"))
    switch.click()
    expect(switch).to_have_attribute("aria-pressed", "false")
    expect(switch.locator(".btn-leading-icon use")).to_have_attribute("href", re.compile(r"#volume$"))


def test_selecting_in_the_same_variant_doesnt_run_the_preview_again(page: Page, data: E2EData) -> None:
    alert: Final = FollowAlert(data.database)
    open_editor(page, alert)
    previews: Final[list[str]] = []
    editors: Final[list[str]] = []

    def count(request: Request) -> None:
        if request.url.endswith("/preview"):
            previews.append(request.url)
        elif f"/admin/alerts/{alert.id}?" in request.url:
            editors.append(request.url)

    page.on("request", count)
    # A row of the tree: selected at once, only the inspector is loaded.
    row: Final = page.locator(
        f'[data-testid="alert-tree-element"][data-variant="{alert.variant}"][data-tree-row="{alert.card}"]'
    ).get_by_test_id("alert-tree-select")
    row.scroll_into_view_if_needed()
    row.click()
    expect(page.get_by_test_id("alert-element-card")).to_contain_text("Rect")
    expect(page).to_have_url(re.compile(rf"element={alert.card}"))
    expect(page.locator(f'.alert-tree-row.is-selected[data-tree-row="{alert.card}"]')).to_have_count(1)
    # A lane's name on the timeline.
    page.get_by_test_id("alert-timeline").locator("[data-lane][data-select]").filter(has_text="Text").click()
    expect(page.get_by_test_id("alert-element-card")).to_contain_text("Text")
    expect(page.locator(f'.alert-tree-row.is-selected[data-tree-row="{alert.title}"]')).to_have_count(1)
    # The sound.
    (sound,) = alert.document().otherwise.audio
    page.get_by_test_id("alert-timeline").locator("[data-lane][data-select]").filter(has_text="chime").click()
    expect(page.get_by_test_id("alert-audio-item")).to_be_visible()
    idle(page)
    assert previews == []
    assert editors and all("part=inspector" in url for url in editors)
    assert page.evaluate("() => window.alertEditorPreview.state.selection") == sound.id
    # An edit from the inspector still works (and runs the preview).
    expect_htmx_settled(page)
    volume: Final = page.locator(f"#alert-sound-{sound.id}-volume")
    volume.fill("40")
    volume.press("Tab")
    expect(page.get_by_test_id("alert-status")).to_contain_text("Changed")
    settle(page, alert)
    assert previews


def test_the_code_dialog_has_hover_help(page: Page, data: E2EData) -> None:
    alert: Final = FollowAlert(data.database)
    open_editor(page, alert)
    page.get_by_test_id("alert-code-open").click()
    dialog: Final = page.get_by_role("dialog", name="Generated code")
    expect(dialog).to_be_visible()
    editor: Final = dialog.locator(".cm-content")
    expect(editor).to_contain_text("let Trigger::Follow(event) = trigger;")
    # Almost as wide as the window.
    box: Final = dialog.bounding_box()
    width: Final = page.viewport_size["width"] if page.viewport_size else 0
    assert box is not None and box["width"] >= width - 80
    # Hovering a name shows its type.
    token: Final = dialog.locator(".cm-line").filter(has_text="let Trigger::Follow(event)").get_by_text("event").first
    token.hover()
    expect(page.locator(".cm-tooltip-hover")).to_be_visible(timeout=10_000)
    assert_accessible(page)


def test_placeholders_and_condition_fields_explain_themselves(page: Page, data: E2EData) -> None:
    alert: Final = FollowAlert(data.database)
    open_editor(page, alert, alert.title)
    placeholder: Final = page.get_by_test_id("alert-element-props").locator("code", has_text="{user}")
    tooltip: Final = page.get_by_role("tooltip").filter(has_text="display name")
    expect(tooltip).to_be_hidden()
    placeholder.focus()
    expect(tooltip).to_be_visible()
    placeholder.blur()
    expect(tooltip).to_be_hidden()
    placeholder.hover()
    expect(tooltip).to_be_visible()
    placeholder.blur()
    page.mouse.move(0, 0)

    # A cheer alert's variant: the chosen field's meaning under "New condition on", and each condition's on its name.
    service: Final = alert.service
    cheers: Final = service.execute(
        BROADCASTER, OperationRequest(op="duplicate_alert", alert=alert.id, args={"name": "Cheers", "event": "cheer"})
    ).created
    assert cheers is not None
    row: Final = data.database.get_stage_alert(cheers)
    assert row is not None
    big: Final = service.execute(
        BROADCASTER,
        OperationRequest(op="add_variant", alert=cheers, base_revision=row.draft_revision, args={}),
    ).created
    page.goto(f"/admin/alerts/{cheers}?variant={big}")
    expect_htmx_settled(page)
    show_panel(page, "inspector")
    help_text: Final = page.get_by_test_id("alert-condition-add-help")
    page.locator("#alert-condition-add-field").select_option("bits")
    expect(help_text).to_have_text(FIELD_DESCRIPTIONS["bits"])
    page.get_by_test_id("alert-add-condition").click()
    condition: Final = page.get_by_test_id("alert-condition")
    expect(condition).to_have_count(1)
    condition.get_by_text("bits", exact=True).focus()
    expect(condition.get_by_role("tooltip")).to_be_visible()
    expect(condition.get_by_role("tooltip")).to_have_text(FIELD_DESCRIPTIONS["bits"])
