"""Helpers for the end-to-end tests of the alert editor (#639, #349 A8, #695): a follow alert with a card, a title,
their motions, a tween and a sound, and waiting for its preview."""

from typing import Any
from typing import Final

from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.alerts.document import AlertDocument
from chatbot2k.alerts.operations import Actor
from chatbot2k.alerts.operations import EditContext
from chatbot2k.alerts.service import AlertService
from chatbot2k.alerts.service import OperationRequest
from chatbot2k.alerts.service import load_document
from chatbot2k.database.engine import Database
from chatbot2k.stage.assets import asset_resolver
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from e2e.helpers import expect_htmx_settled

BROADCASTER: Final = Actor(user_id="1", is_broadcaster=True)


class FollowAlert:
    """A follow alert with a card (a box) and a title (a text), their motions, a tween and a sound cue."""

    def __init__(self, database: Database) -> None:
        database.store_configuration_setting(ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT, "5")
        self.database: Final = database
        # With the assets, as in the app, so a new sound is named after its asset (not its ID, #704).
        self.service: Final = AlertService(database, context=lambda: EditContext(assets=asset_resolver(database)))
        created: Final = self.service.execute(
            BROADCASTER, OperationRequest(op="create_alert", args={"name": "Follows", "event": "follow"})
        )
        assert created.alert is not None
        self.id: Final = created.alert
        self.variant: Final = self.document().otherwise.id
        self.card: Final[str] = self.run(
            "add_element",
            kind="rect",
            props={"x": -400, "y": -80, "width": 800, "height": 160, "fill": "#16112b", "stroke": "#8b5cf6"},
        ).created
        self.title: Final[str] = self.run(
            "add_element",
            kind="text",
            props={
                "text": "{user} follows!",
                "x": -360,
                "y": -30,
                "font_size": 48,
                "fill": "#ffffff",
                "align": "left",
                "anchor_x": 0,
            },
        ).created
        for element, phase, clip in (
            (self.card, "enter", {"preset": "pop", "at_ms": 0, "duration_ms": 450}),
            (self.title, "enter", {"preset": "fade", "at_ms": 150, "duration_ms": 500}),
            (self.card, "exit", {"preset": "fade", "at_ms": 0, "duration_ms": 400}),
            (self.title, "exit", {"preset": "fade", "at_ms": 100, "duration_ms": 200}),
        ):
            self.run("set_motion", element=element, phase=phase, clip=clip)
        self.run(
            "add_tween",
            element=self.title,
            tween={"property": "scale", "to": 1.2, "at_ms": 800, "duration_ms": 200, "easing": "linear"},
        )
        self.run("add_sound", asset="as_chime", volume=0.8)
        self.run("set_hold", hold={"mode": "fixed", "ms": 1000})

    def run(self, op: str, **args: object) -> Any:  # noqa: ANN401
        revision: Final = self.service.draft(self.id)[1]
        return self.service.execute(
            BROADCASTER,
            OperationRequest(op=op, alert=self.id, base_revision=revision, args={"variant": self.variant, **args}),
        )

    def document(self) -> AlertDocument:
        row: Final = self.database.get_stage_alert(self.id)
        assert row is not None
        return load_document(row.draft_json)

    def revision(self) -> int:
        return self.service.draft(self.id)[1]

    def element(self, element_id: str) -> Any:  # noqa: ANN401
        return next(element for element in self.document().otherwise.scene.elements if element.id == element_id)


def open_editor(page: Page, alert: FollowAlert, element: str | None = None) -> None:
    query: Final = f"?variant={alert.variant}" + (f"&element={element}" if element else "")
    page.goto(f"/admin/alerts/{alert.id}{query}")
    settle(page, alert)


def show_panel(page: Page, panel: str) -> None:
    """Shows the structure or the inspector (`panel`): in the tabs layout (phones, #698), opens its tab."""
    tab: Final = page.get_by_test_id(f"alert-tab-{panel}")
    if tab.is_visible():
        tab.click()
    expect(page.get_by_test_id(f"alert-panel-{panel}")).to_be_visible()


def settle(page: Page, alert: FollowAlert) -> None:
    """Waits until the preview shows the draft's current revision."""
    expect_htmx_settled(page)
    page.wait_for_function("() => window.alertEditorPreview !== undefined")
    card: Final = page.get_by_test_id("alert-preview-card")
    expect(card).to_have_attribute("data-scene-revision", str(alert.revision()))
    idle(page)
    expect(card).to_have_attribute("data-state", "ready")


def idle(page: Page) -> None:
    """Waits until the preview runs no request and no seek (at most 20 s)."""
    result: Final = page.evaluate(
        """() => {
            const preview = window.alertEditorPreview;
            const timeout = new Promise((resolve) => setTimeout(() => resolve(JSON.stringify({
                running: preview.running, timer: preview.refreshTimer, pending: preview.pendingOperation,
                seeking: Boolean(preview.seeking), stage: Boolean(preview.stage), state: preview.card.dataset.state,
            })), 20000));
            return Promise.race([preview.idle().then(() => "idle"), timeout]);
        }"""
    )
    assert result == "idle", result
