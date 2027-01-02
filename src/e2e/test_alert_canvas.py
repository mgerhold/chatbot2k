"""End-to-end tests for the alert editor's preview canvas and timeline (#639, #349 A8), on phones and desktops: the
test event's scene plays in the overlay's renderer on its manual clock; dragging an element on the canvas moves it
(`move_element`), dragging a bar on the timeline moves a motion, a tween or a sound in time (or changes its duration),
the playhead scrubs to frames that are the same however it got there, and the keyboard does all of it, too. Every edit
goes through the editor's operations (revision, undo)."""

import hashlib
import re
from typing import Any
from typing import Final

from playwright.sync_api import Locator
from playwright.sync_api import Page
from playwright.sync_api import Route
from playwright.sync_api import expect

from chatbot2k.alerts.document import AfterStart
from chatbot2k.alerts.document import AlertDocument
from chatbot2k.alerts.document import AtStart
from chatbot2k.alerts.operations import Actor
from chatbot2k.alerts.service import AlertService
from chatbot2k.alerts.service import OperationRequest
from chatbot2k.alerts.service import load_document
from chatbot2k.database.engine import Database
from chatbot2k.database.tables import MixerEffectChain
from chatbot2k.mixer import EchoSettings
from chatbot2k.mixer import LimiterSettings
from chatbot2k.mixer import SoundKind
from chatbot2k.mixer import effects_to_json
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.helpers import expect_htmx_settled

_BROADCASTER: Final = Actor(user_id="1", is_broadcaster=True)
# The card pops in (450 ms), the title fades in from 150 ms (500 ms): the intro is 650 ms. It holds 1 s.
_INTRO_MS: Final = 650
_HIDE_MS: Final = 1650


class _Alert:
    """A follow alert with a card (a box) and a title (a text), their motions, a tween and a sound cue."""

    def __init__(self, database: Database) -> None:
        database.store_configuration_setting(ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT, "5")
        self.database: Final = database
        self.service: Final = AlertService(database)
        created: Final = self.service.execute(
            _BROADCASTER, OperationRequest(op="create_alert", args={"name": "Follows", "event": "follow"})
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
            props={"text": "{user} follows!", "x": -360, "y": -30, "font_size": 48, "fill": "#ffffff"},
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
        self.run("add_sound", asset="chime", volume=0.8)
        self.run("set_hold", hold={"mode": "fixed", "ms": 1000})

    def run(self, op: str, **args: object) -> Any:  # noqa: ANN401
        revision: Final = self.service.draft(self.id)[1]
        return self.service.execute(
            _BROADCASTER,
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


def _open(page: Page, alert: _Alert, element: str | None = None) -> None:
    query: Final = f"?variant={alert.variant}" + (f"&element={element}" if element else "")
    page.goto(f"/admin/alerts/{alert.id}{query}")
    _settle(page, alert)


def _settle(page: Page, alert: _Alert) -> None:
    """Waits until the preview shows the draft's current revision."""
    expect_htmx_settled(page)
    page.wait_for_function("() => window.alertEditorPreview !== undefined")
    card: Final = page.get_by_test_id("alert-preview-card")
    expect(card).to_have_attribute("data-scene-revision", str(alert.revision()))
    _idle(page)
    expect(card).to_have_attribute("data-state", "ready")


def _idle(page: Page) -> None:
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


def _seek(page: Page, t: float) -> float:
    return page.evaluate("(t) => window.alertEditorPreview.seek(t)", t)


def _position(page: Page) -> float:
    return page.evaluate("() => window.alertEditorPreview.position")


def _frame(page: Page) -> str:
    data_url: Final[str] = page.evaluate("() => window.alertEditorPreview.frame()")
    assert data_url.startswith("data:image/png;base64,")
    return hashlib.sha256(data_url.encode()).hexdigest()


def _screen_point(page: Page, element: str) -> tuple[float, float, float]:
    """The center of an element on the screen, and the canvas's scale (screen pixels per overlay pixel)."""
    page.get_by_test_id("alert-canvas").scroll_into_view_if_needed()
    return tuple(
        page.evaluate(
            """(id) => {
                const preview = window.alertEditorPreview;
                const bounds = preview.bounds(id);
                const canvas = preview.stage.app.canvas.getBoundingClientRect();
                const scale = canvas.width / 1920;
                return [canvas.left + (bounds.x + bounds.width / 2) * scale,
                        canvas.top + (bounds.y + bounds.height / 2) * scale, scale];
            }""",
            element,
        )
    )


def _bar(page: Page, kind: str, row: str | None = None) -> Locator:
    timeline: Final = page.get_by_test_id("alert-timeline")
    scope: Final = timeline.locator(f'[data-element="{row}"]') if row else timeline
    return scope.locator(f'[data-testid="alert-timeline-bar"][data-kind="{kind}"]')


def _drag(page: Page, start: tuple[float, float], end: tuple[float, float]) -> None:
    page.mouse.move(*start)
    page.mouse.down()
    steps: Final = 8
    for step in range(1, steps + 1):
        page.mouse.move(start[0] + (end[0] - start[0]) * step / steps, start[1] + (end[1] - start[1]) * step / steps)
    page.mouse.up()


def _ms_per_pixel(page: Page, bar: Locator) -> float:
    bar.scroll_into_view_if_needed()
    width: Final = bar.evaluate("(node) => node.parentElement.getBoundingClientRect().width")
    span: Final = page.evaluate("() => window.alertEditorPreview.timelineScale")
    return span / width


def test_the_canvas_plays_the_test_event_and_scrubs_to_the_same_frames(page: Page, data: E2EData) -> None:
    alert: Final = _Alert(data.database)
    _open(page, alert)
    preview: Final = page.get_by_test_id("alert-preview-card")
    expect(preview.get_by_test_id("alert-canvas-note")).to_contain_text("Drag an element")
    # It starts after the intro, where every element has entered.
    assert _position(page) == _INTRO_MS
    expect(preview.get_by_test_id("alert-time")).to_have_text(f"0.65 s / {(_HIDE_MS + 400) / 1000:.2f} s")
    expect(preview.get_by_test_id("alert-preview-result")).to_contain_text("The variant Otherwise plays")
    assert_accessible(page)

    # Frames at fixed times are the same however the playhead got there.
    times: Final = (0, 100, 300, _INTRO_MS, 900, _HIDE_MS, 1800, 2050)
    forwards: Final[dict[int, str]] = {}
    for t in times:
        assert _seek(page, t) == t
        forwards[t] = _frame(page)
    for t in reversed(times):
        assert _seek(page, t) == t
        assert _frame(page) == forwards[t], t
    assert len({forwards[t] for t in (100, 300, _INTRO_MS, 900, 1800)}) == 5

    # The timeline: the phases (the hold says what decides it), a row per element and the sound cue.
    timeline: Final = page.get_by_test_id("alert-timeline")
    expect(timeline.locator(".alert-timeline-phase")).to_have_text(["intro", "hold 1.00 s", "outro"])
    expect(_bar(page, "enter", alert.card)).to_have_text("pop")
    expect(_bar(page, "tween", alert.title)).to_have_text("scale → 1.2")
    expect(_bar(page, "exit", alert.title)).to_have_text("fade")
    expect(_bar(page, "sound")).to_have_text("chime")

    # Clicking the ruler scrubs there (silently, without playing).
    ms_per_pixel: Final = _ms_per_pixel(page, _bar(page, "sound"))
    ruler: Final = timeline.locator("[data-ruler]")
    ruler.scroll_into_view_if_needed()
    box: Final = ruler.bounding_box()
    assert box is not None
    page.mouse.click(box["x"] + 300 / ms_per_pixel, box["y"] + box["height"] / 2)
    _idle(page)
    assert abs(_position(page) - 300) <= ms_per_pixel + 1
    assert page.evaluate("() => window.alertEditorPreview.playing") is None

    # Play plays from the playhead, with the sound cue scheduled mid-clip if it started earlier.
    _seek(page, 100)
    preview.get_by_test_id("alert-play").click()
    expect(preview.get_by_test_id("alert-play")).to_have_text("Pause")
    scheduled: Final = page.evaluate("() => window.alertEditorPreview.scheduled")
    assert [(cue["kind"], cue["at"], round(cue["offset"], 3), cue["volume"], cue["strip"]) for cue in scheduled] == [
        ("sound", 0, 0.1, 0.8, None)
    ]
    page.wait_for_function("() => window.alertEditorPreview.position > 300")
    preview.get_by_test_id("alert-play").click()
    expect(preview.get_by_test_id("alert-play")).to_have_text("Play")


def test_play_goes_through_the_mixer_graph(page: Page, data: E2EData) -> None:
    """Play plays the sounds through the overlay's mixer graph with the saved settings (#660): the sound cue enters at
    the strip of the element's layer (the one the overlay's sounds are routed to), with its effects, and the master's
    limiter runs."""
    layer: Final = data.database.add_stage_layer(name="Alerts")
    data.database.set_stage_sound_route(SoundKind.OVERLAY, layer.id)
    data.database.store_mixer_effect_chain(
        MixerEffectChain(
            channel=f"layer-{layer.id}", effects_json=effects_to_json([EchoSettings(id=1, is_bypassed=False)])
        )
    )
    data.database.store_mixer_effect_chain(
        MixerEffectChain(channel="master", effects_json=effects_to_json([LimiterSettings(id=1, is_bypassed=False)]))
    )
    alert: Final = _Alert(data.database)
    _open(page, alert)
    preview: Final = page.get_by_test_id("alert-preview-card")
    strip: Final = f"layer-{layer.id}"

    _seek(page, 0)
    preview.get_by_test_id("alert-play").click()
    expect(preview.get_by_test_id("alert-play")).to_have_text("Pause")
    scheduled: Final = page.evaluate("() => window.alertEditorPreview.scheduled")
    assert [(cue["kind"], cue["volume"], cue["strip"]) for cue in scheduled] == [("sound", 0.8, strip)]
    view: Final = "window.alertEditorPreview.mixer.view"
    assert page.evaluate(f"(key) => {view}.wiring(key)", strip) == [f"{strip}/1"]
    assert page.evaluate(f"() => {view}.output('{strip}')") == "master"
    assert page.evaluate(f"() => {view}.effects('master')") == [{"id": 1, "type": "limiter", "processes": True}]
    # The limiter runs (it reports its meters while the audio context runs).
    page.wait_for_function(f"() => {view}.activeLimiters().includes('master/1')")
    preview.get_by_test_id("alert-play").click()
    expect(preview.get_by_test_id("alert-play")).to_have_text("Play")


def test_dragging_an_element_on_the_canvas_moves_it(page: Page, data: E2EData) -> None:
    alert: Final = _Alert(data.database)
    _open(page, alert)
    x, y, scale = _screen_point(page, alert.title)
    _drag(page, (x, y), (x + 100 * scale, y + 40 * scale))
    expect(page.get_by_test_id("alert-status")).to_contain_text("Moved")
    _settle(page, alert)
    node: Final = alert.element(alert.title).node
    assert abs(node.x - (-360 + 100)) <= 2
    assert abs(node.y - (-30 + 40)) <= 2
    # The element that was dragged is selected, and the card stays where it was.
    expect(page).to_have_url(re.compile(rf"element={alert.title}"))
    assert (alert.element(alert.card).node.x, alert.element(alert.card).node.y) == (-400, -80)

    # A click without moving selects the element under it; undo takes the move back.
    x, y, _ = _screen_point(page, alert.card)
    page.mouse.click(x, y - 60 * scale)
    expect(page).to_have_url(re.compile(rf"element={alert.card}"))
    expect(page.get_by_test_id("alert-element-card")).to_contain_text("Box")
    page.get_by_test_id("alert-undo").click()
    expect(page.get_by_test_id("alert-status")).to_contain_text("Undid")
    _settle(page, alert)
    assert alert.element(alert.title).node.x == -360


def _bounds(page: Page, element: str) -> dict[str, float]:
    return page.evaluate("(id) => window.alertEditorPreview.bounds(id)", element)


def _hold(page: Page, pattern: str) -> list[Route]:
    """Holds the requests to `pattern` until the test lets them go (`route.continue_()`)."""
    held: Final[list[Route]] = []
    page.route(pattern, held.append)
    return held


def _release(page: Page, held: list[Route], pattern: str) -> None:
    for route in held:
        route.continue_()
    held.clear()
    page.unroute(pattern)


def test_a_dragged_element_stays_where_it_was_dropped(page: Page, data: E2EData) -> None:
    """#681: on release the element stays where it was dropped while the server stores the move and the preview runs
    again; only if the server refuses the move does it go back."""
    alert: Final = _Alert(data.database)
    _open(page, alert)
    before: Final = _bounds(page, alert.title)
    operation: Final = f"**/admin/alerts/{alert.id}/operations/move_element"
    preview: Final = f"**/admin/alerts/{alert.id}/preview"
    held_operations: Final = _hold(page, operation)
    held_previews: Final = _hold(page, preview)

    x, y, scale = _screen_point(page, alert.title)
    _drag(page, (x, y), (x + 100 * scale, y + 40 * scale))
    # Before the server answers: where it was dropped.
    page.wait_for_timeout(200)
    assert held_operations, "the move wasn't sent"
    moved: Final = _bounds(page, alert.title)
    assert abs(moved["x"] - (before["x"] + 100)) <= 3
    assert abs(moved["y"] - (before["y"] + 40)) <= 3

    # The server stored the move; the new preview hasn't come yet: still there.
    _release(page, held_operations, operation)
    expect(page.get_by_test_id("alert-status")).to_contain_text("Moved")
    page.wait_for_timeout(200)
    assert _bounds(page, alert.title) == moved
    _release(page, held_previews, preview)
    _settle(page, alert)
    after: Final = _bounds(page, alert.title)
    assert abs(after["x"] - moved["x"]) <= 3
    assert abs(after["y"] - moved["y"]) <= 3

    # Refused by the server (nothing is swapped): back where it was, and the note says so.
    page.route(operation, lambda route: route.fulfill(status=422, headers={"HX-Reswap": "none"}, body=""))
    x, y, scale = _screen_point(page, alert.title)
    _drag(page, (x, y), (x - 200 * scale, y))
    expect(page.get_by_test_id("alert-canvas-note")).to_contain_text("wasn't saved")
    _idle(page)
    back: Final = _bounds(page, alert.title)
    assert abs(back["x"] - after["x"]) <= 3
    assert abs(alert.element(alert.title).node.x - (-360 + 100)) <= 2


def test_a_dragged_bar_stays_where_it_was_dropped(page: Page, data: E2EData) -> None:
    """#681: a bar on the timeline stays where it was dropped until the server has the change."""
    alert: Final = _Alert(data.database)
    _open(page, alert)
    enter: Final = _bar(page, "enter", alert.title)
    ms_per_pixel: Final = _ms_per_pixel(page, enter)
    box: Final = enter.bounding_box()
    assert box is not None
    operation: Final = f"**/admin/alerts/{alert.id}/operations/set_motion"
    held: Final = _hold(page, operation)
    start: Final = (box["x"] + box["width"] / 3, box["y"] + box["height"] / 2)
    _drag(page, start, (start[0] + 200 / ms_per_pixel, start[1]))
    page.wait_for_timeout(200)
    assert held, "the move wasn't sent"
    dropped: Final = enter.bounding_box()
    assert dropped is not None
    assert abs(dropped["x"] - (box["x"] + 200 / ms_per_pixel)) <= 3
    _release(page, held, operation)
    expect(page.get_by_test_id("alert-status")).to_contain_text("enter")
    again: Final = enter.bounding_box()
    assert again is not None
    assert abs(again["x"] - dropped["x"]) <= 3
    _settle(page, alert)
    motion: Final = alert.element(alert.title).motion
    assert motion.enter is not None
    assert motion.enter.at_ms == 350


def test_dragging_bars_on_the_timeline_moves_motions_tweens_and_sounds(page: Page, data: E2EData) -> None:
    alert: Final = _Alert(data.database)
    _open(page, alert)

    # The title's enter motion, 200 ms later (in steps of 50 ms).
    enter: Final = _bar(page, "enter", alert.title)
    ms_per_pixel = _ms_per_pixel(page, enter)
    box = enter.bounding_box()
    assert box is not None
    start = (box["x"] + box["width"] / 3, box["y"] + box["height"] / 2)
    _drag(page, start, (start[0] + 200 / ms_per_pixel, start[1]))
    expect(page.get_by_test_id("alert-status")).to_contain_text("enter")
    _settle(page, alert)
    motion = alert.element(alert.title).motion
    assert motion.enter is not None
    assert (motion.enter.at_ms, motion.enter.duration_ms) == (350, 500)

    # The card's exit motion gets longer by its right edge.
    exit_bar: Final = _bar(page, "exit", alert.card)
    ms_per_pixel = _ms_per_pixel(page, exit_bar)
    box = exit_bar.bounding_box()
    assert box is not None
    start = (box["x"] + box["width"] - 2, box["y"] + box["height"] / 2)
    _drag(page, start, (start[0] + 300 / ms_per_pixel, start[1]))
    expect(page.get_by_test_id("alert-status")).to_contain_text("exit")
    _settle(page, alert)
    motion = alert.element(alert.card).motion
    assert motion.exit is not None
    assert (motion.exit.at_ms, motion.exit.duration_ms) == (0, 700)

    # The tween and the sound cue move, too.
    for bar, ms in ((_bar(page, "tween", alert.title), 400), (_bar(page, "sound"), 500)):
        ms_per_pixel = _ms_per_pixel(page, bar)
        box = bar.bounding_box()
        assert box is not None
        start = (box["x"] + min(10, box["width"] / 3), box["y"] + box["height"] / 2)
        revision = alert.revision()
        _drag(page, start, (start[0] + ms / ms_per_pixel, start[1]))
        page.wait_for_function(f"() => Number(document.getElementById('alert-editor').dataset.revision) > {revision}")
        _settle(page, alert)
    tween: Final = alert.element(alert.title).motion.tweens[0].tween
    assert (tween.at_ms, tween.duration_ms, tween.to) == (1200, 200, 1.2)
    sound: Final = alert.document().otherwise.audio[0]
    assert sound.start == AtStart(at_ms=500)
    assert sound.volume == 0.8


def test_the_canvas_and_the_timeline_work_with_the_keyboard(page: Page, data: E2EData) -> None:
    alert: Final = _Alert(data.database)
    _open(page, alert, element=alert.title)

    # The arrow keys move the selected element (Shift: by 10 px), sent once they rest.
    canvas: Final = page.get_by_test_id("alert-canvas")
    canvas.focus()
    for key in ("ArrowRight", "ArrowRight", "ArrowRight", "Shift+ArrowDown"):
        canvas.press(key)
    expect(page.get_by_test_id("alert-canvas-note")).to_contain_text("“Text” at -357, -20.")
    expect(page.get_by_test_id("alert-status")).to_contain_text("Moved")
    _settle(page, alert)
    node: Final = alert.element(alert.title).node
    assert (node.x, node.y) == (-357, -20)

    # The playhead is a slider.
    knob: Final = page.get_by_role("slider", name="Playhead")
    knob.focus()
    knob.press("Home")
    _idle(page)
    assert _position(page) == 0
    knob.press("ArrowRight")
    knob.press("Shift+ArrowRight")
    _idle(page)
    assert _position(page) == 550
    expect(knob).to_have_attribute("aria-valuetext", "0.55 s")
    knob.press("End")
    _idle(page)
    assert _position(page) == _HIDE_MS + 400

    # A bar's arrow keys move it by 50 ms; with Shift, they change its duration.
    enter: Final = _bar(page, "enter", alert.title)
    enter.focus()
    enter.press("ArrowRight")
    enter.press("ArrowRight")
    enter.press("Shift+ArrowLeft")
    expect(page.get_by_test_id("alert-status")).to_contain_text("enter")
    _settle(page, alert)
    motion: Final = alert.element(alert.title).motion
    assert motion.enter is not None
    assert (motion.enter.at_ms, motion.enter.duration_ms) == (250, 450)
    # The bar keeps the focus after the editor was swapped.
    expect(_bar(page, "enter", alert.title)).to_be_focused()

    # Enter on a bar selects its element; a row's name does, too.
    _bar(page, "exit", alert.card).press("Enter")
    expect(page).to_have_url(re.compile(rf"element={alert.card}"))
    _settle(page, alert)
    page.get_by_test_id("alert-timeline").get_by_role("button", name="Text", exact=True).click()
    expect(page).to_have_url(re.compile(rf"element={alert.title}"))


def test_another_variant_on_the_canvas_cant_be_edited_there(page: Page, data: E2EData) -> None:
    alert: Final = _Alert(data.database)
    big: Final = alert.service.execute(
        _BROADCASTER,
        OperationRequest(
            op="add_variant", alert=alert.id, base_revision=alert.revision(), args={"copy_from": alert.variant}
        ),
    ).created
    assert big is not None
    alert.service.execute(
        _BROADCASTER,
        OperationRequest(
            op="rename_variant", alert=alert.id, base_revision=alert.revision(), args={"variant": big, "label": "Big"}
        ),
    )
    page.goto(f"/admin/alerts/{alert.id}?variant={alert.variant}")
    # The copy has no conditions, so it plays for every event; "Otherwise" is selected, and no test event plays it.
    _settle(page, alert)
    note: Final = page.get_by_test_id("alert-canvas-note")
    expect(note).to_contain_text("“Otherwise” never plays: “Big” above it has no conditions")
    expect(page.get_by_test_id("alert-pin")).to_be_hidden()
    expect(page.get_by_test_id("alert-canvas")).not_to_have_attribute("data-editable", "")
    revision: Final = alert.revision()
    x, y, scale = _screen_point(page, alert.title)
    _drag(page, (x, y), (x + 100 * scale, y))
    page.wait_for_timeout(300)
    assert alert.revision() == revision


def test_selecting_a_variant_fills_in_a_test_event_that_plays_it(page: Page, data: E2EData) -> None:
    """Pinning (#661): the editor fills in test values for the selected variant; "Preview" runs the form's own values,
    and "Play …" pins the selected variant again."""
    alert: Final = _Alert(data.database)
    database: Final = data.database
    service: Final = alert.service
    cheers: Final = service.execute(
        _BROADCASTER, OperationRequest(op="duplicate_alert", alert=alert.id, args={"name": "Cheers", "event": "cheer"})
    ).created
    assert cheers is not None
    row = database.get_stage_alert(cheers)
    assert row is not None
    otherwise: Final = load_document(row.draft_json).otherwise.id

    def run(op: str, **args: object) -> Any:  # noqa: ANN401
        revision = service.draft(cheers)[1]
        return service.execute(_BROADCASTER, OperationRequest(op=op, alert=cheers, base_revision=revision, args=args))

    big: Final = run("add_variant", copy_from=otherwise).created
    run("rename_variant", variant=big, label="Big")
    run("set_conditions", variant=big, when=[{"field": "bits", "op": ">=", "value": 500}])

    page.goto(f"/admin/alerts/{cheers}?variant={big}")
    expect_htmx_settled(page)
    page.wait_for_function("() => window.alertEditorPreview !== undefined")
    card: Final = page.get_by_test_id("alert-preview-card")
    expect(card).to_have_attribute("data-state", "ready")
    bits: Final = page.get_by_test_id("alert-test-form").get_by_label("Bits")
    expect(bits).to_have_value("500")
    expect(page.get_by_test_id("alert-canvas-note")).to_contain_text("Drag an element")
    expect(page.get_by_test_id("alert-canvas")).to_have_attribute("data-editable", "")

    # The form's own values play "Otherwise": the note says so, and "Play “Big”" pins it again.
    bits.fill("50")
    page.get_by_test_id("alert-preview").click()
    expect(page.get_by_test_id("alert-canvas-note")).to_contain_text("The test event plays “Otherwise”, not “Big”")
    pin: Final = page.get_by_test_id("alert-pin")
    expect(pin).to_be_visible()
    expect(pin).to_contain_text("Play “Big”")
    assert_accessible(page)
    pin.click()
    expect(bits).to_have_value("500")
    expect(pin).to_be_hidden()
    expect(page.get_by_test_id("alert-canvas")).to_have_attribute("data-editable", "")

    # Selecting "Otherwise" fills in a value below the threshold.
    page.get_by_test_id("alert-tree-variant").filter(has_text="Otherwise").get_by_test_id("alert-tree-select").click()
    expect(bits).to_have_value("499")
    expect(page.get_by_test_id("alert-canvas")).to_have_attribute("data-editable", "")


def test_deleting_an_item_of_another_variant_keeps_the_start_of_what_follows_it(page: Page, data: E2EData) -> None:
    """#683, #678: 🗑 on an element of a variant that isn't on the canvas first shows that variant, so the title that
    starts after the card has entered keeps its current start time (0.45 s) when the card is deleted."""
    alert: Final = _Alert(data.database)
    alert.run("set_start", item=alert.title, start={"mode": "after", "item": alert.card, "edge": "entered"})
    # A copy above "Otherwise" (it plays every follow, so "Otherwise" can't be on the canvas).
    added: Final = alert.service.execute(
        _BROADCASTER,
        OperationRequest(
            op="add_variant", alert=alert.id, base_revision=alert.revision(), args={"copy_from": alert.variant}
        ),
    )
    copy: Final = added.created
    assert copy is not None
    page.goto(f"/admin/alerts/{alert.id}?variant={alert.variant}")
    expect_htmx_settled(page)
    page.wait_for_function("() => window.alertEditorPreview !== undefined")
    _idle(page)

    page.locator(
        f'[data-testid="alert-tree-remove"][data-remove-variant="{copy}"][data-remove-element="{alert.card}"]'
    ).click()
    confirm: Final = page.get_by_role("dialog", name="Delete “Rect”?")
    expect(confirm).to_be_visible(timeout=20_000)
    expect(confirm.get_by_test_id("alert-remove-body")).to_contain_text("“Text” starts after it")
    # The canvas shows the copy now.
    expect(page).to_have_url(re.compile(rf"variant={copy}"))
    assert page.evaluate("() => window.alertEditorPreview.data.variant.id") == copy
    confirm.get_by_test_id("alert-remove-confirm").click()
    expect(page.get_by_test_id("alert-status")).to_contain_text("Removed")
    _idle(page)
    (title,) = alert.document().variant(copy).scene.elements
    assert title.start == AtStart(at_ms=450)


def _handle(page: Page, name: str) -> tuple[float, float]:
    box: Final = page.get_by_test_id(f"alert-handle-{name}").bounding_box()
    assert box is not None
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def test_the_handles_scale_and_rotate_and_the_toolbar_centers(page: Page, data: E2EData) -> None:
    """#679: the corner handles scale the selected element, the round one rotates it (Shift: 15° steps), the
    toolbar's buttons center it and reset its rotation and size; every change is one operation."""
    alert: Final = _Alert(data.database)
    _open(page, alert, alert.card)
    page.get_by_test_id("alert-canvas").scroll_into_view_if_needed()
    expect(page.get_by_test_id("alert-handle-se")).to_be_visible()

    # Scaling: the bottom right corner away from the box's origin (its top left corner).
    x, y = _handle(page, "se")
    _drag(page, (x, y), (x + 60, y + 12))
    expect(page.get_by_test_id("alert-status")).to_contain_text("scale")
    _settle(page, alert)
    scale: Final = alert.element(alert.card).node.scale
    assert scale > 1.02

    # Rotating with Shift snaps to 15° steps.
    x, y = _handle(page, "rotate")
    page.keyboard.down("Shift")
    _drag(page, (x, y), (x - 120, y))
    page.keyboard.up("Shift")
    expect(page.get_by_test_id("alert-status")).to_contain_text("rotation")
    _settle(page, alert)
    rotation: Final = alert.element(alert.card).node.rotation
    assert rotation != 0 and rotation % 15 == 0

    # The toolbar: rotation 0°, original size, centered horizontally.
    toolbar: Final = page.get_by_test_id("alert-canvas-toolbar")
    toolbar.get_by_test_id("alert-reset-rotation-0").click()
    expect(page.get_by_test_id("alert-status")).to_contain_text("rotation")
    _settle(page, alert)
    assert alert.element(alert.card).node.rotation == 0
    toolbar.get_by_test_id("alert-reset-original-size").click()
    expect(page.get_by_test_id("alert-status")).to_contain_text("scale")
    _settle(page, alert)
    assert alert.element(alert.card).node.scale == 1
    expect(toolbar.get_by_test_id("alert-reset-original-size")).to_be_disabled()
    # Centered, the 800 px wide box starts 400 px left of the anchor: it's moved away first.
    alert.run("move_element", element=alert.card, x=-250, y=-80)
    _open(page, alert, alert.card)
    toolbar.get_by_test_id("alert-reset-center-h").click()
    expect(page.get_by_test_id("alert-status")).to_contain_text("Moved")
    _settle(page, alert)
    assert abs(alert.element(alert.card).node.x - (-400)) <= 1
    assert_accessible(page)


def test_dragging_snaps_to_the_center_and_the_quick_actions_work(page: Page, data: E2EData) -> None:
    """#679: a dragged element's center snaps to the overlay's center with a guide; right-click opens the quick
    actions (send to back, duplicate, delete with the tree's confirmation)."""
    alert: Final = _Alert(data.database)
    _open(page, alert, alert.title)
    bounds: Final = _bounds(page, alert.title)
    x, y, scale = _screen_point(page, alert.title)
    # Close to the center horizontally (5 overlay pixels off): it snaps, and the guide shows while dragging.
    off: Final = 960 - (bounds["x"] + bounds["width"] / 2) + 5
    page.mouse.move(x, y)
    page.mouse.down()
    for step in range(1, 9):
        page.mouse.move(x + off * scale * step / 8, y)
    expect(page.get_by_test_id("alert-guide-v")).to_be_visible()
    page.mouse.up()
    expect(page.get_by_test_id("alert-guide-v")).to_be_hidden()
    expect(page.get_by_test_id("alert-status")).to_contain_text("Moved")
    _settle(page, alert)
    after: Final = _bounds(page, alert.title)
    assert abs(after["x"] + after["width"] / 2 - 960) <= 1.5

    # Right-click: send the title to the back.
    x, y, _ = _screen_point(page, alert.title)
    page.mouse.click(x, y, button="right")
    menu: Final = page.get_by_test_id("alert-canvas-menu")
    expect(menu).to_be_visible()
    expect(menu).to_contain_text("Text")
    expect(menu.get_by_test_id("alert-action-front")).to_be_disabled()
    menu.get_by_test_id("alert-action-back").click()
    expect(page.get_by_test_id("alert-status")).to_contain_text("position 1")
    _settle(page, alert)
    assert [element.id for element in alert.document().otherwise.scene.elements] == [alert.title, alert.card]

    # Duplicate selects the copy; delete asks first.
    x, y, _ = _screen_point(page, alert.card)
    page.mouse.click(x, y - 60 * scale, button="right")
    menu.get_by_test_id("alert-action-duplicate").click()
    expect(page.get_by_test_id("alert-status")).to_contain_text("Duplicated")
    _settle(page, alert)
    elements = alert.document().otherwise.scene.elements
    assert len(elements) == 3 and elements[2].name == "Rect copy"
    copy: Final = elements[2].id
    expect(page).to_have_url(re.compile(rf"element={copy}"))
    x, y, _ = _screen_point(page, copy)
    page.mouse.click(x, y, button="right")
    menu.get_by_test_id("alert-action-delete").click()
    confirm: Final = page.get_by_role("dialog", name="Delete “Rect copy”?")
    expect(confirm).to_be_visible()
    confirm.get_by_test_id("alert-remove-confirm").click()
    expect(page.get_by_test_id("alert-status")).to_contain_text("Removed")
    _settle(page, alert)
    assert len(alert.document().otherwise.scene.elements) == 2


def test_the_timeline_shows_lifetimes_links_and_what_decides_the_hold(page: Page, data: E2EData) -> None:
    """#683: each element has a bar for the whole time it shows (striped per play for a GIF that plays a number of
    times), an arrow links an item to the one that starts after it, the hold says what decides it, and dragging an
    element's bar changes its start rule (the offset after the item it follows)."""
    alert: Final = _Alert(data.database)
    alert.run("set_start", item=alert.title, start={"mode": "after", "item": alert.card, "edge": "entered"})
    gif: Final[str] = alert.run("add_element", kind="gif", props={"asset": "sparkle", "x": 300, "y": -200}).created
    alert.run("set_repeat", element=gif, repeat=3, keep_last_frame=False)
    _open(page, alert, alert.title)

    life: Final = _bar(page, "life", alert.title)
    expect(life).to_have_count(1)
    expect(life).to_have_attribute("title", re.compile(r"starts after “Rect” has entered"))
    expect(_bar(page, "life", gif)).to_have_attribute("data-loops", "3")
    timeline: Final = page.get_by_test_id("alert-timeline")
    expect(timeline.locator(f'[data-link="{alert.card}>{alert.title}"]')).to_have_count(1)
    expect(timeline.locator('[data-phase="hold"]')).to_have_text("hold 1.00 s")

    # Dragging the title's bar 0.5 s to the right: it starts 0.5 s after the card has entered.
    ms_per_pixel: Final = _ms_per_pixel(page, life)
    box: Final = life.bounding_box()
    assert box is not None
    # (Above the motions drawn on it.)
    start: Final = (box["x"] + 10, box["y"] + 2)
    _drag(page, start, (start[0] + 500 / ms_per_pixel, start[1]))
    expect(page.get_by_test_id("alert-status")).to_contain_text("start")
    _settle(page, alert)
    rule: Final = alert.element(alert.title).start
    assert isinstance(rule, AfterStart) and (rule.item, rule.edge) == (alert.card, "entered")
    assert abs(rule.offset_ms - 500) <= 100
