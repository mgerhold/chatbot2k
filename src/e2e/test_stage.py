"""End-to-end tests for the Stage page (#346): the overlay URL and its key, the connected overlays, the preview, and the
layers, which the overlay follows live (its renderer and its audio)."""

import time
from collections.abc import Callable
from typing import Final

import pytest
from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.models.tts_event import TtsEvent
from chatbot2k.stage.layers import load_stage_layers
from chatbot2k.stage.overlay_key import get_overlay_key
from e2e.helpers import assert_accessible
from e2e.helpers import silent_wav
from e2e.overlay import OverlayPage
from e2e.overlay import Secret
from e2e.overlay import fetch_overlay
from e2e.server import E2EAppState

# The overlay URL as the Stage page shows it until "Reveal" is pressed (#430).
_MASKED_URL: Final = "http://localhost/overlay?key=" + "\u2022" * 12


def _wait_until(condition: Callable[[], bool], message: str) -> None:
    deadline: Final = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline, message
        time.sleep(0.05)


def _open_overlay(overlay: OverlayPage, state: E2EAppState) -> None:
    before: Final = set(state.overlay_event_queues)
    overlay.goto(state)
    # Browsers only start the audio context after a user interaction. OBS doesn't have this restriction.
    overlay.page.mouse.click(1, 1)
    overlay.wait_for_function("window.overlayMixer.contextState() === 'running'")
    _wait_until(lambda: bool(set(state.overlay_event_queues) - before), "The overlay didn't connect")
    # The renderer started (or reported why not).
    overlay.wait_for_function("(() => { const s = window.overlayStage.status(); return s.renderer || s.error; })()")


def _layer_names_in_overlay(overlay: OverlayPage) -> list[str]:
    """The layers the overlay's renderer has, from the bottom up."""
    return overlay.evaluate(
        "window.overlayStage.layers().layers.slice().sort((a, b) => a.position - b.position).map((l) => l.name)"
    )


def test_the_stage_page_manages_the_layers_and_the_overlay_follows(page: Page, e2e_state: E2EAppState) -> None:
    overlay: Final = OverlayPage(page.context.new_page())
    _open_overlay(overlay, e2e_state)
    renderer: Final = overlay.evaluate("window.overlayStage.status().renderer")
    assert renderer in ("webgl", "webgpu", "canvas"), overlay.evaluate("window.overlayStage.status().error")

    page.goto("/admin/")
    viewport: Final = page.viewport_size
    if viewport is not None and viewport["width"] >= 1024:
        page.get_by_role("navigation", name="Admin sections").get_by_role("link", name="Stage").click()
    else:
        page.get_by_role("navigation", name="Admin").get_by_role("button", name="More").click()
        page.get_by_role("navigation", name="All admin sections").get_by_role("link", name="Stage").click()
    expect(page).to_have_url("/admin/stage")

    # The overlay is connected (the page's own preview doesn't count) and says what it renders with.
    status: Final = page.get_by_test_id("stage-status")
    expect(status).to_contain_text("1 overlay connected")
    expect(status).to_contain_text("Renders with")
    expect(page.get_by_test_id("overlay-url")).to_have_value(_MASKED_URL)

    for name in ("Alerts", "Background"):
        page.get_by_label("New layer").fill(name)
        page.get_by_role("button", name="Add layer").click()
        expect(page.get_by_test_id("stage-layer").filter(has_text="")).to_have_count(1 if name == "Alerts" else 2)
    # The top layer first.
    rows = page.get_by_test_id("stage-layer")
    expect(rows.first).to_have_attribute("data-layer-name", "Background")
    overlay.wait_for_function("window.overlayStage.layers().layers.length === 2", polling=100)
    assert _layer_names_in_overlay(overlay) == ["Alerts", "Background"]

    page.get_by_role("button", name="Move Background down").click()
    expect(rows.first).to_have_attribute("data-layer-name", "Alerts")
    overlay.wait_for_function(
        "window.overlayStage.layers().layers.find((l) => l.name === 'Background').position === 0", polling=100
    )
    assert _layer_names_in_overlay(overlay) == ["Background", "Alerts"]

    page.get_by_role("button", name="Hide Alerts").click()
    expect(page.get_by_role("button", name="Show Alerts")).to_be_visible()
    overlay.wait_for_function(
        "window.overlayStage.layers().layers.find((l) => l.name === 'Alerts').is_visible === false", polling=100
    )

    page.get_by_label("Name of the layer Background").fill("Scene")
    page.get_by_role("button", name="Rename Background").click()
    expect(rows.last).to_have_attribute("data-layer-name", "Scene")
    assert [layer.name for layer in load_stage_layers(e2e_state.database).layers] == ["Scene", "Alerts"]
    assert_accessible(page)

    page.get_by_role("button", name="Delete Scene").click()
    page.get_by_role("dialog").get_by_role("button", name="Delete layer").click()
    expect(rows).to_have_count(1)
    overlay.wait_for_function("window.overlayStage.layers().layers.length === 1", polling=100)


def test_a_sound_on_a_layer_follows_the_layers_volume_mute_and_visibility(page: Page, e2e_state: E2EAppState) -> None:
    layer: Final = e2e_state.database.add_stage_layer("Alerts")
    assert layer.id is not None
    overlay: Final = OverlayPage(page.context.new_page())
    _open_overlay(overlay, e2e_state)

    page.goto("/admin/stage")
    page.get_by_label("TTS", exact=True).select_option(label="Alerts")
    expect(page.get_by_test_id("layer-sounds")).to_contain_text("Sounds: TTS")
    overlay.wait_for_function("window.overlayStage.layers().sound_routes.tts !== undefined", polling=100)

    audio_id: Final = e2e_state.tts_audio_store.add(silent_wav(10.0), keep_for_seconds=60)
    e2e_state.send_to_overlays(TtsEvent(tts_audio_url=f"/overlay/tts/{audio_id}.wav", volume=1.0))
    overlay.wait_for_function(
        "(id) => window.overlayMixer.routedMedia().some((m) => m.kind === 'tts' && m.layerId === id)",
        arg=layer.id,
        polling=100,
    )

    def wait_for_layer_gain(expected: float) -> None:
        overlay.wait_for_function(
            "([id, expected]) => Math.abs(window.overlayMixer.layerGain(id) - expected) < 0.001",
            arg=[layer.id, expected],
            polling=100,
        )

    wait_for_layer_gain(1.0)
    assert page.request.post(f"/admin/stage/layers/{layer.id}/volume", data={"volume": 0.5}).ok
    wait_for_layer_gain(0.5)
    page.get_by_role("button", name="Mute Alerts").click()
    wait_for_layer_gain(0.0)
    page.get_by_role("button", name="Unmute Alerts").click()
    wait_for_layer_gain(0.5)
    # Hiding a layer mutes its sounds, too: the mute button shows it muted and grayed out (#433).
    page.get_by_role("button", name="Hide Alerts").click()
    wait_for_layer_gain(0.0)
    mute: Final = page.get_by_test_id("layer-mute")
    expect(mute).to_have_attribute("aria-pressed", "true")
    expect(mute).to_have_attribute("data-muted-while-hidden", "true")
    # Unmuting it plays its sounds while it stays hidden; muting it again goes back to "hidden means muted".
    page.get_by_role("button", name="Unmute Alerts").click()
    wait_for_layer_gain(0.5)
    expect(page.get_by_role("button", name="Show Alerts")).to_be_visible()
    expect(mute).to_have_attribute("data-muted-while-hidden", "false")
    page.get_by_role("button", name="Mute Alerts").click()
    wait_for_layer_gain(0.0)
    page.get_by_role("button", name="Show Alerts").click()
    wait_for_layer_gain(0.5)


def test_a_layer_muted_while_nothing_plays_is_muted_for_the_next_sound(page: Page, e2e_state: E2EAppState) -> None:
    """Regression (OBS, 2026-12-22): after muting a layer (or changing its volume) while nothing played, the next sound
    still started at the old gain. A change while nothing plays is applied at once, and a sound that starts puts its
    nodes at their targets; while something plays, changes ramp."""
    layer: Final = e2e_state.database.add_stage_layer("Alerts")
    assert layer.id is not None
    e2e_state.database.set_stage_sound_route("tts", layer.id)
    overlay: Final = OverlayPage(page.context.new_page())
    _open_overlay(overlay, e2e_state)
    page.goto("/admin/stage")

    def play(seconds: float) -> None:
        audio_id = e2e_state.tts_audio_store.add(silent_wav(seconds), keep_for_seconds=60)
        e2e_state.send_to_overlays(TtsEvent(tts_audio_url=f"/overlay/tts/{audio_id}.wav", volume=1.0))

    def param() -> dict[str, object]:
        return overlay.evaluate("(id) => window.overlayMixer.layerParam(id)", layer.id)

    # A first sound creates the layer's node; then nothing plays.
    play(0.2)
    overlay.wait_for_function("window.overlayMixer.routedMedia().length === 1", polling=50)
    overlay.wait_for_function("window.overlayMixer.routedMedia().length === 0", polling=50, timeout=5000)

    page.get_by_role("button", name="Mute Alerts", exact=True).click()
    overlay.wait_for_function("(id) => window.overlayMixer.layerGain(id) === 0", arg=layer.id, polling=50, timeout=5000)
    assert param() == {"value": 0.0, "change": "set"}

    assert page.request.post(f"/admin/stage/layers/{layer.id}/volume", data={"volume": 0.5}).ok
    page.get_by_role("button", name="Unmute Alerts", exact=True).click()
    overlay.wait_for_function(
        "(id) => window.overlayMixer.layerGain(id) === 0.5", arg=layer.id, polling=50, timeout=5000
    )
    assert param() == {"value": 0.5, "change": "set"}

    # While a sound plays, a change ramps (no click).
    play(10.0)
    overlay.wait_for_function("window.overlayMixer.routedMedia().length === 1", polling=50)
    assert param() == {"value": 0.5, "change": "set"}
    page.get_by_role("button", name="Mute Alerts", exact=True).click()
    overlay.wait_for_function(
        "(id) => window.overlayMixer.layerParam(id).change === 'ramp'", arg=layer.id, polling=50, timeout=5000
    )


def _layers_layout(page: Page) -> list[list[float]]:
    """The boxes of everything in the Layers card, relative to it (scrolled to the top first). Not the insides of the
    icons: the eye and the crossed-out eye have different shapes in the same box."""
    return page.locator("#stage-layers").evaluate(
        """(root) => {
            window.scrollTo({ top: 0, left: 0, behavior: "instant" });
            const origin = root.getBoundingClientRect();
            const shown = [...root.querySelectorAll("*:not(svg *)")].filter((el) => el.getClientRects().length > 0);
            return shown.map((el) => {
                const r = el.getBoundingClientRect();
                return [r.x - origin.x, r.y - origin.y, r.width, r.height];
            });
        }"""
    )


def test_hiding_and_muting_a_layer_dont_shift_the_layout(page: Page, e2e_state: E2EAppState) -> None:
    """#433: no state texts that come and go with the toggles."""
    e2e_state.database.add_stage_layer("Alerts")
    page.goto("/admin/stage")
    before: Final = _layers_layout(page)

    for name in ("Hide Alerts", "Unmute Alerts", "Mute Alerts", "Show Alerts", "Mute Alerts", "Unmute Alerts"):
        page.get_by_role("button", name=name, exact=True).click()
        expect(page.get_by_role("button", name=name, exact=True)).to_have_count(0)
        after = _layers_layout(page)
        assert len(after) == len(before), name
        for actual_box, expected_box in zip(after, before, strict=True):
            assert actual_box == pytest.approx(expected_box, abs=0.5), name  # pyright: ignore[reportUnknownMemberType]


def test_the_elements_layer_list_follows_the_layers(page: Page, e2e_state: E2EAppState) -> None:
    """#433: the Layer select of the Elements card shows a new layer without reloading the page, and keeps its
    choice."""
    page.goto("/admin/stage")
    select: Final = page.get_by_label("Layer", exact=True)
    expect(select.locator("option")).to_have_count(1)

    page.get_by_label("New layer").fill("Alerts")
    page.get_by_role("button", name="Add layer").click()
    expect(select.locator("option")).to_have_text(["Where the overlay's sounds go", "Alerts"])
    select.select_option(label="Alerts")

    page.get_by_label("New layer").fill("Background")
    page.get_by_role("button", name="Add layer").click()
    expect(select.locator("option")).to_have_text(["Where the overlay's sounds go", "Background", "Alerts"])
    expect(select.locator("option:checked")).to_have_text("Alerts")

    page.get_by_label("Name of the layer Alerts").fill("Toasts")
    page.get_by_role("button", name="Rename Alerts").click()
    expect(select.locator("option:checked")).to_have_text("Toasts")

    page.get_by_role("button", name="Delete Toasts").click()
    page.get_by_role("dialog").get_by_role("button", name="Delete layer").click()
    expect(select.locator("option")).to_have_text(["Where the overlay's sounds go", "Background"])


def test_the_setup_link_scrolls_to_the_overlay_card(page: Page, e2e_state: E2EAppState) -> None:
    """#433: while no overlay is connected, the status links to the setup card at the bottom of the page."""
    page.goto("/admin/stage")
    link: Final = page.get_by_test_id("stage-setup-link")
    expect(link).to_be_visible()

    link.click()

    expect(page.get_by_role("heading", name="Overlay in OBS")).to_be_in_viewport()
    overlay: Final = OverlayPage(page.context.new_page())
    _open_overlay(overlay, e2e_state)
    expect(page.get_by_test_id("stage-status")).to_contain_text("1 overlay connected")
    expect(link).to_have_count(0)


def test_the_preview_renders_but_doesnt_count_as_an_overlay(page: Page, e2e_state: E2EAppState) -> None:
    page.goto("/admin/stage")

    preview: Final = page.frame_locator("[data-testid=stage-preview]")
    expect(preview.locator("canvas")).to_be_attached()
    _wait_until(
        lambda: any(client.is_preview for client in e2e_state.stage.clients.values()), "The preview didn't connect"
    )
    expect(page.get_by_test_id("stage-status")).to_contain_text("No overlay connected")
    # The frame's URL carries the key: its `repr` mustn't end up in the `assert`.
    frame: Final = next(frame for frame in page.frames if "preview=1" in frame.url)
    is_preview: Final = frame.evaluate("window.overlayStage.isPreview")
    assert is_preview is True
    frame.wait_for_function("window.overlayStage.status().renderer !== null")


def test_a_new_key_locks_out_the_old_url(
    page: Page, e2e_state: E2EAppState, expected_console_errors: list[str]
) -> None:
    # The preview's connection is cut when the key changes; until it's replaced, reconnecting with the old key fails.
    expected_console_errors.append("403")
    old_key: Final = Secret(get_overlay_key(e2e_state.database))
    page.goto("/admin/stage")

    page.get_by_role("button", name="Generate new key").click()
    page.get_by_role("dialog").get_by_role("button", name="Generate new key").click()

    new_url: Final = Secret(f"http://localhost/overlay?key={get_overlay_key(e2e_state.database)}")
    url_field: Final = page.get_by_test_id("overlay-url")
    # (Compared in Python, not with `expect`, whose message would show both URLs.)
    _wait_until(
        lambda: url_field.get_attribute("data-secret-value") == new_url, "The Stage page doesn't show the new URL"
    )
    # The new URL is masked, too (#430).
    expect(url_field).to_have_value(_MASKED_URL)
    is_new_key: Final = get_overlay_key(e2e_state.database) != old_key
    assert is_new_key, "The key didn't change"
    assert fetch_overlay(page, e2e_state, key=old_key).status == 403
    assert fetch_overlay(page, e2e_state).status == 200


def test_a_template_shows_on_the_overlay_and_leaves_after_its_duration(page: Page, e2e_state: E2EAppState) -> None:
    """#347: an element made from a built-in template (with a GIF and text) renders on the overlay, enters, and leaves
    after its template's duration, timed by the server."""
    overlay: Final = OverlayPage(page.context.new_page())
    _open_overlay(overlay, e2e_state)
    page.goto("/admin/stage")

    page.get_by_test_id("test-template").select_option("alert")
    page.get_by_label("Text", exact=True).fill("Thanks for the follow!")
    page.get_by_role("button", name="Show on the overlay").click()
    expect(page.get_by_text("Showing “alert” on the overlay.")).to_be_visible()

    # It's built (the sparkle GIF loaded), and its pop animation ends fully visible at full size.
    overlay.wait_for_function(
        "(() => { const e = window.overlayStage.elements(); "
        + "return e.length === 1 && e[0].ready && e[0].alpha === 1 && e[0].scale === 1; })()",
        polling=100,
        timeout=5000,
    )
    element: Final = overlay.evaluate("window.overlayStage.elements()[0]")
    assert element["template"] == "alert"
    assert element["layerId"] is None
    # The Stage page's preview shows it, too.
    preview: Final = page.frame_locator("[data-testid='stage-preview']")
    expect(preview.locator("canvas")).to_have_count(1)
    expect(page.get_by_test_id("stage-elements")).to_have_attribute("data-showing-count", "1")

    # 450 ms pop + 5 s, then it leaves (fade, 400 ms) and is removed.
    overlay.wait_for_function("window.overlayStage.elements().length === 0", polling=100, timeout=9000)
    _wait_until(lambda: e2e_state.stage.elements == {}, "The server still has the element")
    expect(page.get_by_test_id("stage-elements")).to_have_attribute("data-showing-count", "0")


def test_an_element_on_a_hidden_layer_is_hidden(page: Page, e2e_state: E2EAppState) -> None:
    e2e_state.database.add_stage_layer("Alerts")
    overlay: Final = OverlayPage(page.context.new_page())
    _open_overlay(overlay, e2e_state)
    page.goto("/admin/stage")
    layer_id: Final = load_stage_layers(e2e_state.database).layers[0].id

    page.get_by_test_id("test-template").select_option("toast")
    page.get_by_label("Layer", exact=True).select_option(str(layer_id))
    page.get_by_role("button", name="Show on the overlay").click()
    overlay.wait_for_function(
        "(() => { const e = window.overlayStage.elements(); return e.length === 1 && e[0].ready; })()",
        polling=100,
        timeout=5000,
    )
    assert overlay.evaluate("window.overlayStage.elements()[0].layerId") == layer_id
    assert overlay.evaluate("window.overlayStage.elements()[0].visible") is True

    page.get_by_test_id("stage-layer").get_by_test_id("layer-visibility").click()
    overlay.wait_for_function("window.overlayStage.elements()[0].visible === false", polling=100, timeout=5000)


def test_the_overlay_url_is_masked_until_revealed_and_copy_works_while_masked(
    page: Page, e2e_state: E2EAppState
) -> None:
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    key: Final = Secret(get_overlay_key(e2e_state.database))
    full_url: Final = Secret(f"http://localhost/overlay?key={key}")
    page.goto("/admin/stage")
    url_field: Final = page.get_by_test_id("overlay-url")
    toggle: Final = page.get_by_test_id("reveal-overlay-url")
    copy_button: Final = page.get_by_test_id("copy-overlay-url")
    url_field.scroll_into_view_if_needed()

    # Masked by default: the key isn't in the page's visible text, nor in the field (its value isn't part of the text).
    expect(url_field).to_have_value(_MASKED_URL)
    expect(toggle).to_have_accessible_name("Reveal")
    # Compared into booleans first, so a failure doesn't print the key (pytest's explanation would show both sides).
    is_key_in_text: Final = key in page.locator("body").inner_text()
    assert not is_key_in_text, "The key is in the page's text"
    boxes_before: Final = [url_field.bounding_box(), toggle.bounding_box(), copy_button.bounding_box()]

    # Copy copies the full URL without revealing it.
    copy_button.click()
    expect(page.get_by_text("Copied.")).to_be_visible()
    is_url_copied: Final = page.evaluate("navigator.clipboard.readText()") == full_url
    assert is_url_copied, "The clipboard doesn't have the overlay URL"
    expect(url_field).to_have_value(_MASKED_URL)

    # Reveal shows it, Hide masks it again; nothing moves.
    toggle.click()
    is_url_revealed: Final = url_field.input_value() == full_url
    assert is_url_revealed, "The field doesn't show the overlay URL"
    expect(toggle).to_have_accessible_name("Hide")
    assert [url_field.bounding_box(), toggle.bounding_box(), copy_button.bounding_box()] == boxes_before
    toggle.click()
    expect(url_field).to_have_value(_MASKED_URL)
    expect(toggle).to_have_accessible_name("Reveal")
    assert [url_field.bounding_box(), toggle.bounding_box(), copy_button.bounding_box()] == boxes_before

    # A reload masks it again.
    toggle.click()
    page.reload()
    expect(page.get_by_test_id("overlay-url")).to_have_value(_MASKED_URL)
