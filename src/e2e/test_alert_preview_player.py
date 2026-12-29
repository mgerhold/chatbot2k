"""End-to-end tests for the scene player (#618, #349 A6): the timed scene of an alert's preview (the operation
`preview`, which runs the script generated from the draft on a virtual clock) plays back in the overlay renderer on its
manual clock. Frames at fixed times follow the alert's timeline (intro, hold, outro) and are the same every time,
whichever way the playhead got there. The preview is silent, and nothing reaches the live overlay or the chat."""

import asyncio
from typing import Any
from typing import Final
from typing import cast

import pytest
from playwright.sync_api import Page

from chatbot2k.alerts.operations import Actor
from chatbot2k.alerts.preview import AlertPreviewer
from chatbot2k.alerts.publish import AlertPublisher
from chatbot2k.alerts.service import AlertService
from chatbot2k.alerts.service import OperationRequest
from chatbot2k.app_state import AppState
from chatbot2k.config import ALERTS_ENV_VARIABLE
from chatbot2k.config import SCRIPTING_V3_ENV_VARIABLE
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from e2e.overlay import OverlayPage
from e2e.server import E2EAppState

_BROADCASTER: Final = Actor(user_id="1", is_broadcaster=True)
# Seen from the alert: the card pops in (450 ms), the text fades in from 150 ms (500 ms, so the intro is 650 ms), it
# holds 1 s and is hidden at 1650 ms; then the card fades out (400 ms) and the text 100 ms later (200 ms).
_HIDE_MS: Final = 1650
_TIMES_MS: Final = (0, 100, 300, 400, 650, 1200, _HIDE_MS, 1750, 1850, 2000, 2200)


@pytest.fixture(autouse=True)
def flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """The developer flags are on (the e2e server runs in this process and reads it on every request)."""
    monkeypatch.setenv(SCRIPTING_V3_ENV_VARIABLE, "1")
    monkeypatch.setenv(ALERTS_ENV_VARIABLE, "1")


def _run(service: AlertService, op: str, alert: str, **args: object) -> Any:  # noqa: ANN401
    _, revision = service.draft(alert)
    return service.execute(_BROADCASTER, OperationRequest(op=op, alert=alert, base_revision=revision, args=args))


def _scene(state: E2EAppState) -> dict[str, Any]:
    """The timed scene of a follow alert's preview, with seed 7."""
    state.database.store_configuration_setting(ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT, "5")
    app_state: Final = cast(AppState, state)
    service: Final = AlertService(
        state.database, publisher=AlertPublisher(app_state), previewer=AlertPreviewer(app_state)
    )
    created: Final = service.execute(
        _BROADCASTER, OperationRequest(op="create_alert", args={"name": "Follows", "event": "follow"})
    )
    alert: Final = created.alert
    assert alert is not None
    variant: Final = service.draft(alert)[0].otherwise.id
    card: Final = _run(
        service,
        "add_element",
        alert,
        variant=variant,
        kind="rect",
        props={
            "x": -400,
            "y": -80,
            "width": 800,
            "height": 160,
            "fill": "#16112b",
            "stroke": "#8b5cf6",
            "stroke_width": 4,
        },
    ).created
    text: Final = _run(
        service,
        "add_element",
        alert,
        variant=variant,
        kind="text",
        props={"text": "{user} follows!", "x": -360, "y": -30, "font_size": 48, "fill": "#ffffff"},
    ).created
    motions: Final = (
        (card, "enter", {"preset": "pop", "at_ms": 0, "duration_ms": 450}),
        (text, "enter", {"preset": "fade", "at_ms": 150, "duration_ms": 500}),
        (card, "exit", {"preset": "fade", "at_ms": 0, "duration_ms": 400}),
        (text, "exit", {"preset": "fade", "at_ms": 100, "duration_ms": 200}),
    )
    for element, phase, clip in motions:
        _run(service, "set_motion", alert, variant=variant, element=element, phase=phase, clip=clip)
    _run(service, "set_hold", alert, variant=variant, hold={"mode": "fixed", "ms": 1000})
    # On the server's event loop (the test thread runs Playwright's).
    assert state.server_loop is not None
    preview: Final = service.preview(
        _BROADCASTER, OperationRequest(op="preview", alert=alert, args={"event": {"user": "Ada"}, "seed": 7})
    )
    result: Final = asyncio.run_coroutine_threadsafe(preview, state.server_loop).result(timeout=30)
    data: Final[object] = result.data
    assert isinstance(data, dict)
    return cast(dict[str, Any], data)


def _open(page: Page, state: E2EAppState, scene: dict[str, Any]) -> OverlayPage:
    overlay: Final = OverlayPage(page.context.new_page())
    overlay.open_manual(state)
    assert overlay.evaluate("window.overlayStage.player !== null")
    assert overlay.evaluate("(scene) => window.overlayStage.player.load(scene)", scene) == 0
    assert overlay.evaluate("window.overlayStage.player.duration") == scene["duration_ms"]
    return overlay


def _seek(overlay: OverlayPage, t: int) -> None:
    assert overlay.evaluate("(t) => window.overlayStage.player.seek(t)", t) == t


def _record(overlay: OverlayPage) -> tuple[list[dict[str, object]], str]:
    return overlay.evaluate("window.overlayStage.elements()"), overlay.frame_hash()


def _nodes(elements: list[dict[str, object]]) -> dict[str, dict[str, Any]]:
    assert len(elements) == 1, elements
    nodes: Final = elements[0]["nodes"]
    assert isinstance(nodes, list)
    return {str(node["path"]): node for node in cast(list[dict[str, Any]], nodes)}


def _quad_out(t: float) -> float:
    return t * (2 - t)


def test_the_preview_scene_plays_back_to_fixed_times(page: Page, e2e_state: E2EAppState) -> None:
    scene: Final = _scene(e2e_state)
    kinds: Final = [(event["t_ms"], next(key for key in event if key != "t_ms")) for event in scene["events"]]
    assert kinds == [(0, "element_show"), (_HIDE_MS, "element_hide")]
    assert scene["duration_ms"] == _HIDE_MS + 400
    overlay: Final = _open(page, e2e_state, scene)
    empty: Final = overlay.frame_hash()  # (at 0 the card is still invisible: it pops in from alpha 0)
    records: Final[dict[int, tuple[list[dict[str, object]], str]]] = {}
    for t in _TIMES_MS:
        _seek(overlay, t)
        records[t] = _record(overlay)

    # The text (path "1") fades in from 150 ms on; the card (path "0") pops in.
    for t in (0, 100, 400, 650, 1200):
        text = _nodes(records[t][0])["1"]
        expected = 0.0 if t <= 150 else _quad_out(min(1.0, (t - 150) / 500))
        assert abs(float(text["shownAlpha"]) - expected) <= 0.001, (t, text)
    card: Final = _nodes(records[100][0])["0"]
    assert 0 < float(card["shownAlpha"]) < 1
    assert float(card["scale"]) < 1
    assert _nodes(records[1200][0])["0"]["shownAlpha"] == 1
    assert _nodes(records[1200][0])["0"]["scale"] == 1
    assert records[0][0][0]["seed"] == scene["events"][0]["element_show"]["seed"]
    # The text shows filled in, from the fake event.
    assert scene["events"][0]["element_show"]["root"]["children"][1]["text"] == "Ada follows!"
    # Hidden at 1650 ms, it leaves (the renderer lists only the elements that haven't been hidden): card and text fade
    # out, and once the outro is over, the frame is empty again.
    assert all(records[t][0] == [] for t in (_HIDE_MS, 1750, 1850, 2000, 2200))
    leaving: Final = [records[t][1] for t in (_HIDE_MS, 1750, 1850, 2000)]
    assert len(set(leaving)) == 4
    assert empty not in leaving
    assert records[2200][1] == empty
    # The frames change while it moves.
    moving: Final = [records[t][1] for t in (100, 300, 400, 650)]
    assert len(set(moving)) == 4
    # Silent: the preview plays no sound.
    assert all(not cue["played"] for cue in overlay.evaluate("window.overlayStage.cues()"))

    # Backwards, and in a random order: the same elements and frames at each time.
    for t in (*reversed(_TIMES_MS), 1850, 300, 2200, 0, 1200, 400):
        _seek(overlay, t)
        assert _record(overlay) == records[t], t

    # A fresh page, seeking straight to each time: the same again.
    fresh: Final = _open(page, e2e_state, scene)
    for t in (1850, 400, 1200):
        _seek(fresh, t)
        assert _record(fresh) == records[t], t
