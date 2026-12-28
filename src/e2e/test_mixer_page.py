"""End-to-end tests for the mixer page (#392, #435): channel strips with input gain, a limiter slot, fader, mute and
solo. The strips are two layers, "Soundboard" and "TTS" (on top), with these kinds of sounds routed to them."""

import re
import time
from collections.abc import Callable
from typing import Final

import pytest
from playwright.sync_api import Locator
from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.mixer import LimiterSettings
from chatbot2k.mixer import MixerChannelState
from chatbot2k.mixer import load_mixer_state
from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.overlay import OverlayPage
from e2e.server import E2EAppState

# (The database is fresh for each test, so the layers' IDs are known.)
_SOUNDBOARD: Final = "layer-1"
_TTS: Final = "layer-2"


@pytest.fixture(autouse=True)
def _layers(data: E2EData) -> None:
    assert f"layer-{data.add_layer('Soundboard', kinds=('soundboard',))}" == _SOUNDBOARD
    assert f"layer-{data.add_layer('TTS', kinds=('tts',))}" == _TTS


def _open_overlay(overlay: OverlayPage, state: E2EAppState) -> None:
    connected_before: Final = set(state.overlay_event_queues)
    overlay.goto(state)
    # Browsers only start the audio context after a user interaction. OBS doesn't have this restriction.
    overlay.page.mouse.click(1, 1)
    overlay.wait_for_function("window.overlayMixer.contextState() === 'running'")
    deadline: Final = time.monotonic() + 5
    while not set(state.overlay_event_queues) - connected_before:
        assert time.monotonic() < deadline, "The overlay didn't connect to /overlay/events"
        time.sleep(0.05)


def _wait_for_gain(overlay: OverlayPage, channel: str, expected: float) -> None:
    overlay.wait_for_function(
        "([channel, expected]) => Math.abs(window.overlayMixer.gain(channel) - expected) < 0.01",
        arg=[channel, expected],
        polling=100,
    )


def _strip_state(state: E2EAppState, key: str) -> MixerChannelState:
    strip: Final = load_mixer_state(state.database).strip(key)
    assert strip is not None, f"There is no strip {key}"
    return strip


def _limiter(strip: MixerChannelState) -> LimiterSettings:
    return next(effect for effect in strip.effects if isinstance(effect, LimiterSettings))


def _wait_until(state: E2EAppState, key: str, condition: Callable[[MixerChannelState], bool]) -> None:
    deadline: Final = time.monotonic() + 5
    while not condition(_strip_state(state, key)):
        assert time.monotonic() < deadline, f"{key}: {_strip_state(state, key)}"
        time.sleep(0.05)


def test_the_mixer_page_shows_a_strip_per_layer_with_the_master_last(page: Page) -> None:
    page.goto("/admin/")
    viewport: Final = page.viewport_size
    if viewport is not None and viewport["width"] >= 1024:
        page.get_by_role("navigation", name="Admin sections").get_by_role("link", name="Audio Mixer").click()
    else:
        page.get_by_role("navigation", name="Admin").get_by_role("button", name="More").click()
        page.get_by_role("navigation", name="All admin sections").get_by_role("link", name="Audio Mixer").click()
    expect(page).to_have_url("/admin/mixer")

    strips = page.get_by_test_id("mixer-strip")
    # The layers from the top one down, then the master.
    expect(strips).to_have_count(3)
    assert [strip.get_attribute("data-strip-channel") for strip in strips.all()] == [_TTS, _SOUNDBOARD, "master"]
    master = strips.last
    # The master has no input gain and no solo.
    expect(master.get_by_role("slider", name="Master input gain")).to_have_count(0)
    expect(master.get_by_role("button", name="Solo Master")).to_have_count(0)
    expect(master.get_by_role("slider", name="Master volume")).to_have_attribute("aria-valuetext", "0.0 dB")
    assert_accessible(page)


def test_the_strips_change_the_overlay(page: Page, e2e_state: E2EAppState) -> None:
    overlay = OverlayPage(page.context.new_page())
    _open_overlay(overlay, e2e_state)
    page.bring_to_front()
    page.goto("/admin/mixer")
    tts = page.locator(f'[data-strip-channel="{_TTS}"]')
    soundboard = page.locator(f'[data-strip-channel="{_SOUNDBOARD}"]')

    # The fader has a desk taper: 62 % of the travel is −10 dB.
    fader = tts.get_by_role("slider", name="TTS volume")
    fader.fill("62")
    expect(fader).to_have_attribute("aria-valuetext", "−10.0 dB")
    expect(tts.locator("[data-strip-fader-value]")).to_have_text("−10.0 dB")
    _wait_for_gain(overlay, _TTS, 10 ** (-10 / 20))
    _wait_until(e2e_state, _TTS, lambda state: abs(state.volume - 10 ** (-10 / 20)) < 1e-6)

    # The gain knob: a range input, so the keyboard works.
    gain = tts.get_by_role("slider", name="TTS input gain")
    gain.focus()
    for _ in range(4):
        page.keyboard.press("ArrowRight")
    expect(gain).to_have_attribute("aria-valuetext", "+2.0 dB")
    overlay.wait_for_function(
        "(key) => Math.abs(window.overlayMixer.inputGain(key) - 10 ** (2 / 20)) < 0.01", arg=_TTS, polling=100
    )
    _wait_until(e2e_state, _TTS, lambda state: state.input_gain_db == 2.0)

    # Solo: the other strips go silent (and dim), the master doesn't.
    soundboard.get_by_role("button", name="Solo Soundboard").click()
    expect(soundboard.get_by_role("button", name="Solo Soundboard")).to_have_attribute("aria-pressed", "true")
    expect(tts).to_have_attribute("data-solo-silenced", "true")
    expect(page.locator('[data-strip-channel="master"]')).to_have_attribute("data-solo-silenced", "false")
    _wait_for_gain(overlay, _TTS, 0.0)
    _wait_for_gain(overlay, _SOUNDBOARD, 1.0)
    soundboard.get_by_role("button", name="Solo Soundboard").click()
    _wait_for_gain(overlay, _TTS, 10 ** (-10 / 20))

    # Mute.
    tts.get_by_role("button", name="Mute TTS").click()
    expect(tts).to_have_attribute("data-muted", "true")
    expect(tts.get_by_role("button", name="Mute TTS")).to_have_attribute("aria-pressed", "true")
    _wait_for_gain(overlay, _TTS, 0.0)
    _wait_until(e2e_state, _TTS, lambda state: state.is_muted and not state.is_soloed)

    # Double-clicking the fader sets it back to 0 dB.
    fader.dblclick()
    expect(fader).to_have_attribute("aria-valuetext", "0.0 dB")
    _wait_until(e2e_state, _TTS, lambda state: abs(state.volume - 1.0) < 1e-9)


def _desk_layout(page: Page) -> list[list[float]]:
    """The size of the mixer desk and the boxes of everything on its strips, relative to the strips. Clicking a button
    may scroll the page or the strips (and the master strip is sticky), so both are scrolled back first."""
    return page.get_by_test_id("mixer").evaluate(
        """(desk) => {
            const strips = desk.querySelector(".desk-strips");
            window.scrollTo({ top: 0, left: 0, behavior: "instant" });
            strips.scrollTo({ left: 0, behavior: "instant" });
            const origin = strips.getBoundingClientRect();
            // Hidden elements (e.g. closed popovers) have no box.
            const boxes = [...strips.querySelectorAll("*")].filter((el) => el.getClientRects().length > 0).map((el) => {
                const r = el.getBoundingClientRect();
                return [r.x - origin.x, r.y - origin.y, r.width, r.height];
            });
            const size = desk.getBoundingClientRect();
            return [[size.width, size.height, origin.width, origin.height, strips.scrollWidth], ...boxes];
        }"""
    )


def _assert_same_layout(page: Page, expected: list[list[float]]) -> None:
    actual: Final = _desk_layout(page)
    assert len(actual) == len(expected)
    for actual_box, expected_box in zip(actual, expected, strict=True):
        assert actual_box == pytest.approx(expected_box, abs=0.1)  # pyright: ignore[reportUnknownMemberType]


def test_mute_and_solo_dont_shift_the_layout(page: Page, e2e_state: E2EAppState) -> None:
    page.goto("/admin/mixer")
    tts = page.locator(f'[data-strip-channel="{_TTS}"]')
    mute = tts.get_by_role("button", name="Mute TTS")
    solo = tts.get_by_role("button", name="Solo TTS")
    master_mute = page.get_by_role("button", name="Mute Master")
    # The first meter snapshot shows the status line above the strips ("No overlay connected"), which makes the desk
    # taller. It arrives over its own connection after the page has loaded, so measure only once it is there (#595).
    expect(page.get_by_test_id("mixer")).to_have_attribute("data-metering", re.compile(r".+"))
    before: Final = _desk_layout(page)

    mute.click()
    expect(mute).to_have_attribute("aria-pressed", "true")
    _assert_same_layout(page, before)
    solo.click()
    expect(solo).to_have_attribute("aria-pressed", "true")
    expect(page.locator(f'[data-strip-channel="{_SOUNDBOARD}"]')).to_have_attribute("data-solo-silenced", "true")
    _assert_same_layout(page, before)
    mute.click()
    expect(mute).to_have_attribute("aria-pressed", "false")
    _assert_same_layout(page, before)
    master_mute.click()
    expect(master_mute).to_have_attribute("aria-pressed", "true")
    _assert_same_layout(page, before)
    _wait_until(e2e_state, "master", lambda state: state.is_muted)


def test_the_limiter_slot_switches_the_bypass_and_opens_the_settings(page: Page, e2e_state: E2EAppState) -> None:
    page.goto("/admin/mixer")
    slot = page.locator(f'[data-effect-key="{_TTS}/1"]')
    power = slot.get_by_role("button", name="Limiter of TTS on")

    expect(power).to_have_attribute("aria-pressed", "false")
    expect(slot.locator("[data-effect-state]")).to_have_text("Bypassed")
    power.click()
    expect(power).to_have_attribute("aria-pressed", "true")
    expect(slot).to_have_attribute("data-enabled", "true")
    _wait_until(e2e_state, _TTS, lambda state: not _limiter(state).is_bypassed)

    slot.get_by_role("button", name="Limiter settings, TTS").click()
    settings = page.get_by_role("dialog", name="Limiter · TTS")
    expect(settings).to_be_visible()
    # The settings' switch follows the power light.
    expect(settings.get_by_role("switch", name="Bypass Limiter of TTS")).not_to_be_checked()
    settings.get_by_role("slider", name="Output gain").fill("3")
    expect(settings.locator("[data-setting-value]").nth(1)).to_have_text("3.0 dB")
    _wait_until(e2e_state, _TTS, lambda state: _limiter(state).output_gain_db == 3.0)
    assert_accessible(page)

    page.keyboard.press("Escape")
    expect(settings).to_be_hidden()


def _scroll_to_center(target: Locator) -> None:
    # (On a phone the desk scrolls sideways and the master stays in view on the right, covering the other strips.)
    target.evaluate("element => element.scrollIntoView({ block: 'center', inline: 'center' })")


def _drag(page: Page, target: Locator, dx: float, dy: float) -> None:
    _scroll_to_center(target)
    box: Final = target.bounding_box()
    assert box is not None
    x: Final = box["x"] + box["width"] / 2
    y: Final = box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + dx, y + dy, steps=10)
    page.mouse.up()


def test_the_gain_knob_turns_by_dragging_up_and_down(page: Page, e2e_state: E2EAppState) -> None:
    page.goto("/admin/mixer")
    tts = page.locator(f'[data-strip-channel="{_TTS}"]')
    gain = tts.get_by_role("slider", name="TTS input gain")
    knob = tts.locator(".gain-knob")
    read_out = tts.locator("[data-strip-gain-value]")

    # A click doesn't change the gain (with a range input on top it would jump to the click position)...
    _scroll_to_center(knob)
    knob.click(position={"x": 8, "y": 22})
    knob.click(position={"x": 36, "y": 22})
    expect(gain).to_have_attribute("aria-valuetext", "0.0 dB")
    # ...but focuses the slider for the keyboard.
    expect(gain).to_be_focused()

    # 200 px of vertical travel are the whole 48 dB: 50 px up are +12 dB.
    _drag(page, knob, 0, -50)
    expect(gain).to_have_attribute("aria-valuetext", "+12.0 dB")
    expect(read_out).to_have_text("+12.0 dB")
    _wait_until(e2e_state, _TTS, lambda state: state.input_gain_db == 12.0)

    # Relative: 25 px down from there are −6 dB.
    _drag(page, knob, 0, 25)
    expect(gain).to_have_attribute("aria-valuetext", "+6.0 dB")
    _wait_until(e2e_state, _TTS, lambda state: state.input_gain_db == 6.0)

    # Sideways does nothing.
    _drag(page, knob, 80, 0)
    _drag(page, knob, -80, 0)
    expect(gain).to_have_attribute("aria-valuetext", "+6.0 dB")

    # It stops at the ends.
    _drag(page, knob, 0, 150)
    expect(gain).to_have_attribute("aria-valuetext", "−24.0 dB")
    _wait_until(e2e_state, _TTS, lambda state: state.input_gain_db == -24.0)

    # With Shift, four times finer: 40 px up are +2.4 dB, rounded to the 0.5 dB steps.
    page.keyboard.down("Shift")
    _drag(page, knob, 0, -40)
    page.keyboard.up("Shift")
    expect(gain).to_have_attribute("aria-valuetext", "−21.5 dB")

    # The keyboard still works, and a double-click goes back to 0 dB.
    gain.focus()
    page.keyboard.press("ArrowUp")
    expect(gain).to_have_attribute("aria-valuetext", "−21.0 dB")
    _wait_until(e2e_state, _TTS, lambda state: state.input_gain_db == -21.0)
    knob.dblclick()
    expect(gain).to_have_attribute("aria-valuetext", "0.0 dB")
    _wait_until(e2e_state, _TTS, lambda state: state.input_gain_db == 0.0)


def test_the_input_gain_can_be_typed(page: Page, e2e_state: E2EAppState) -> None:
    page.goto("/admin/mixer")
    tts = page.locator(f'[data-strip-channel="{_TTS}"]')
    gain = tts.get_by_role("slider", name="TTS input gain")
    edit = tts.get_by_role("button", name="Edit TTS input gain")
    field = tts.get_by_role("textbox", name="TTS input gain in dB")

    edit.click()
    expect(field).to_be_focused()
    expect(field).to_have_value("0")
    assert_accessible(page)
    field.fill("−3.5 dB")
    field.press("Enter")
    expect(field).to_have_count(0)
    expect(edit).to_have_text("−3.5 dB")
    expect(edit).to_be_focused()
    expect(gain).to_have_attribute("aria-valuetext", "−3.5 dB")
    _wait_until(e2e_state, _TTS, lambda state: state.input_gain_db == -3.5)

    # Out of range: clamped. Between two steps: rounded. Leaving the field takes the value, too.
    edit.click()
    field.fill("+30")
    field.press("Enter")
    expect(edit).to_have_text("+24.0 dB")
    _wait_until(e2e_state, _TTS, lambda state: state.input_gain_db == 24.0)
    edit.click()
    field.fill("3.3")
    field.blur()
    expect(edit).to_have_text("+3.5 dB")
    expect(gain).to_have_attribute("aria-valuetext", "+3.5 dB")
    _wait_until(e2e_state, _TTS, lambda state: state.input_gain_db == 3.5)

    # Not a number: the field stays (marked invalid) until it's corrected or given up with Escape.
    edit.click()
    field.fill("loud")
    field.press("Enter")
    expect(field).to_have_attribute("aria-invalid", "true")
    field.press("Escape")
    expect(field).to_have_count(0)
    expect(edit).to_have_text("+3.5 dB")

    # Escape keeps the old value.
    edit.click()
    field.fill("-10")
    field.press("Escape")
    expect(edit).to_have_text("+3.5 dB")
    expect(gain).to_have_attribute("aria-valuetext", "+3.5 dB")
    assert _strip_state(e2e_state, _TTS).input_gain_db == 3.5


def test_the_limiter_settings_can_be_typed(page: Page, e2e_state: E2EAppState) -> None:
    page.goto("/admin/mixer")
    slot = page.locator(f'[data-effect-key="{_TTS}/1"]')
    slot.get_by_role("button", name="Limiter settings, TTS").click()
    settings = page.get_by_role("dialog", name="Limiter · TTS")
    ceiling = settings.get_by_role("slider", name="Ceiling")

    settings.get_by_role("button", name="Edit ceiling").click()
    field = settings.get_by_role("textbox", name="Ceiling in dBFS")
    expect(field).to_be_focused()
    field.fill("-6.5")
    field.press("Enter")
    expect(ceiling).to_have_attribute("aria-valuetext", "−6.5 dBFS")
    expect(settings.get_by_role("button", name="Edit ceiling")).to_have_text("−6.5 dBFS")
    _wait_until(e2e_state, _TTS, lambda state: _limiter(state).ceiling_db == -6.5)

    # Clamped to the slider's range, rounded to its step.
    settings.get_by_role("button", name="Edit ceiling").click()
    field.fill("-40")
    field.press("Enter")
    expect(ceiling).to_have_attribute("aria-valuetext", "−30.0 dBFS")
    _wait_until(e2e_state, _TTS, lambda state: _limiter(state).ceiling_db == -30.0)
    settings.get_by_role("button", name="Edit release").click()
    release = settings.get_by_role("textbox", name="Release in ms")
    release.fill("123 ms")
    release.press("Enter")
    expect(settings.get_by_role("slider", name="Release")).to_have_attribute("aria-valuetext", "120 ms")
    _wait_until(e2e_state, _TTS, lambda state: _limiter(state).release_ms == 120.0)

    # Invalid text is rejected; Escape ends the typing without closing the settings.
    settings.get_by_role("button", name="Edit output gain").click()
    output_gain = settings.get_by_role("textbox", name="Output gain in dB")
    output_gain.fill("3..5")
    output_gain.press("Enter")
    expect(output_gain).to_have_attribute("aria-invalid", "true")
    output_gain.press("Escape")
    expect(output_gain).to_have_count(0)
    expect(settings).to_be_visible()
    expect(settings.get_by_role("slider", name="Output gain")).to_have_attribute("aria-valuetext", "0.0 dB")
    assert _limiter(_strip_state(e2e_state, _TTS)).output_gain_db == 0.0


def test_the_fader_level_can_be_typed(page: Page, e2e_state: E2EAppState) -> None:
    page.goto("/admin/mixer")
    tts = page.locator(f'[data-strip-channel="{_TTS}"]')
    fader = tts.get_by_role("slider", name="TTS volume")
    edit = tts.get_by_role("button", name="Edit TTS volume")
    field = tts.get_by_role("textbox", name="TTS volume in dB")

    edit.click()
    expect(field).to_be_focused()
    expect(field).to_have_value("0")
    field.fill("−6 dB")
    field.press("Enter")
    expect(edit).to_have_text("−6.0 dB")
    expect(fader).to_have_attribute("aria-valuetext", "−6.0 dB")
    _wait_until(e2e_state, _TTS, lambda state: abs(state.volume - 10 ** (-6 / 20)) < 1e-6)

    # Snapped to the fader's nearest position, and what's shown is what's saved: −3.4 dB is −3.5 dB.
    edit.click()
    field.fill("-3.4")
    field.press("Enter")
    expect(edit).to_have_text("−3.5 dB")
    expect(fader).to_have_attribute("aria-valuetext", "−3.5 dB")
    _wait_until(e2e_state, _TTS, lambda state: abs(state.volume - 10 ** (-3.5 / 20)) < 1e-6)

    # Above +6 dB: +6 dB.
    edit.click()
    field.fill("+10")
    field.press("Enter")
    expect(edit).to_have_text("+6.0 dB")
    _wait_until(e2e_state, _TTS, lambda state: abs(state.volume - 10 ** (6 / 20)) < 1e-6)

    # Off: "off", "-inf" or "−∞", or below −60 dB.
    for text in ("off", "−∞", "-inf", "-70"):
        edit.click()
        field.fill("0")
        field.press("Enter")
        expect(edit).to_have_text("0.0 dB")
        edit.click()
        field.fill(text)
        field.press("Enter")
        expect(edit).to_have_text("Off")
        expect(fader).to_have_attribute("aria-valuetext", "Off")
        _wait_until(e2e_state, _TTS, lambda state: state.volume == 0.0)

    # Escape keeps the old level; invalid text is rejected.
    edit.click()
    expect(field).to_have_value("off")
    field.fill("-12")
    field.press("Escape")
    expect(edit).to_have_text("Off")
    edit.click()
    field.fill("quiet")
    field.press("Enter")
    expect(field).to_have_attribute("aria-invalid", "true")
    field.press("Escape")
    expect(edit).to_have_text("Off")
    assert _strip_state(e2e_state, _TTS).volume == 0.0


def test_the_icon_picker_changes_the_strips_icon(page: Page, e2e_state: E2EAppState) -> None:
    page.goto("/admin/mixer")
    tts = page.locator(f'[data-strip-channel="{_TTS}"]')

    tts.get_by_role("button", name="Icon of TTS").click()
    picker = page.get_by_role("dialog", name="Icon · TTS")
    expect(picker).to_be_visible()
    expect(picker.get_by_role("button", name="layers", exact=True)).to_have_attribute("aria-pressed", "true")
    assert_accessible(page)
    picker.get_by_role("button", name="speaking head").click()

    expect(picker).to_be_hidden()
    expect(tts.locator(".strip-icon-button use")).to_have_attribute("href", "/static/icons.svg#speaking-head")
    deadline: Final = time.monotonic() + 5
    while (layer := load_mixer_state(e2e_state.database).layer(2)) is None or layer.icon != "speaking-head":
        assert time.monotonic() < deadline, f"The icon wasn't saved: {layer}"
        time.sleep(0.05)
    # It stays after a reload.
    page.reload()
    expect(tts.locator(".strip-icon-button use")).to_have_attribute("href", "/static/icons.svg#speaking-head")


def test_a_hidden_layers_mute_is_grayed_out_and_can_be_switched_off(page: Page, e2e_state: E2EAppState) -> None:
    e2e_state.database.update_stage_layer(2, is_visible=False)
    page.goto("/admin/mixer")
    tts = page.locator(f'[data-strip-channel="{_TTS}"]')
    mute = tts.get_by_role("button", name="Mute TTS")
    before: Final = _desk_layout(page)

    # Hidden: muted (shown grayed out), but the mute still works: switched off, the layer plays while hidden (#433).
    expect(tts).to_have_attribute("data-muted-while-hidden", "true")
    expect(mute).to_have_attribute("aria-pressed", "true")
    mute.click()
    expect(mute).to_have_attribute("aria-pressed", "false")
    expect(tts).to_have_attribute("data-muted-while-hidden", "false")
    _assert_same_layout(page, before)
    deadline: Final = time.monotonic() + 5
    while (layer := load_mixer_state(e2e_state.database).layer(2)) is None or not layer.plays_while_hidden:
        assert time.monotonic() < deadline, f"The layer doesn't play while hidden: {layer}"
        time.sleep(0.05)

    # Muted again while hidden: grayed out again.
    mute.click()
    expect(mute).to_have_attribute("aria-pressed", "true")
    expect(tts).to_have_attribute("data-muted-while-hidden", "true")
    _assert_same_layout(page, before)


def test_a_layer_can_feed_a_group(page: Page, e2e_state: E2EAppState) -> None:
    group_id: Final = e2e_state.database.add_mixer_group("Talk", icon="queue").id
    page.goto("/admin/mixer")
    tts = page.locator(f'[data-strip-channel="{_TTS}"]')
    output = tts.get_by_test_id("strip-output")

    expect(output).to_have_value("")
    output.select_option(label="Talk")
    expect(tts).to_have_attribute("data-group-id", str(group_id))
    deadline: Final = time.monotonic() + 5
    while (layer := load_mixer_state(e2e_state.database).layer(2)) is None or layer.group_id != group_id:
        assert time.monotonic() < deadline, f"The layer doesn't feed the group: {layer}"
        time.sleep(0.05)
    page.reload()
    expect(output).to_have_value(str(group_id))
    expect(page.locator(f'[data-strip-channel="group-{group_id}"]')).to_be_visible()
    assert_accessible(page)


def test_a_group_is_added_on_the_desk_with_its_layers(page: Page, e2e_state: E2EAppState) -> None:
    page.goto("/admin/mixer")
    # (Marks this page load: the desk updates in place, without reloading the page.)
    page.evaluate("window.__sameLoad = true")
    # The plus doesn't widen the page (only the desk scrolls sideways).
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")

    page.get_by_role("button", name="Add group").first.click()
    dialog = page.get_by_role("dialog", name="Add group")
    expect(dialog).to_be_visible()
    assert_accessible(page)
    dialog.get_by_label("Name").fill("Talk")
    dialog.get_by_label("TTS").check()
    dialog.get_by_role("button", name="Add group").click()

    expect(dialog).to_be_hidden()
    group = page.locator('[data-strip-kind="group"]')
    expect(group).to_have_count(1)
    # (The new desk is ready: htmx has processed it and its strips are set up.)
    expect(group).to_have_attribute("data-strip-ready", "")
    expect(group.locator(".strip-name")).to_have_text("Talk")
    group_key: Final = group.get_attribute("data-strip-channel")
    assert group_key is not None
    group_id: Final = int(group_key.removeprefix("group-"))
    tts = page.locator(f'[data-strip-channel="{_TTS}"]')
    expect(tts).to_have_attribute("data-group-id", str(group_id))
    expect(tts.get_by_test_id("strip-output")).to_have_value(str(group_id))
    expect(page.locator(f'[data-strip-channel="{_SOUNDBOARD}"]').get_by_test_id("strip-output")).to_have_value("")
    # Its pen opens its dialog (#463).
    expect(group.get_by_role("button", name="Rename or delete Talk")).to_be_visible()
    assert page.evaluate("window.__sameLoad") is True
    state: Final = load_mixer_state(e2e_state.database)
    assert [(group.id, group.name) for group in state.groups] == [(group_id, "Talk")]
    tts_layer: Final = state.layer(2)
    assert tts_layer is not None
    assert tts_layer.group_id == group_id

    # The swapped desk works: its fader saves.
    group.get_by_role("slider", name="Talk volume").focus()
    page.keyboard.press("ArrowDown")
    _wait_until(e2e_state, group_key, lambda strip: strip.volume < 1.0)


def test_a_group_is_renamed_with_the_pen_on_its_strip(page: Page, e2e_state: E2EAppState) -> None:
    group_id: Final = e2e_state.database.add_mixer_group("Talk", icon="queue").id
    e2e_state.database.update_stage_layer(2, group_id=group_id)
    page.goto("/admin/mixer")
    page.evaluate("window.__sameLoad = true")
    group = page.locator(f'[data-strip-channel="group-{group_id}"]')

    group.get_by_role("button", name="Rename or delete Talk").click()
    dialog = page.get_by_role("dialog", name="Group Talk")
    expect(dialog).to_be_visible()
    assert_accessible(page)
    name = dialog.get_by_label("Name")
    expect(name).to_have_value("Talk")
    name.fill("Voices")
    dialog.get_by_role("button", name="Rename").click()

    expect(dialog).to_be_hidden()
    expect(group.locator(".strip-name")).to_have_text("Voices")
    expect(group).to_have_attribute("data-strip-ready", "")
    # Back on the pen (now of the renamed group).
    expect(group.get_by_role("button", name="Rename or delete Voices")).to_be_focused()
    expect(page.locator(f'[data-strip-channel="{_TTS}"]').get_by_test_id("strip-output")).to_contain_text("Voices")
    assert page.evaluate("window.__sameLoad") is True
    assert [group.name for group in load_mixer_state(e2e_state.database).groups] == ["Voices"]


def test_a_group_is_deleted_with_the_pen_on_its_strip_after_a_prompt(page: Page, e2e_state: E2EAppState) -> None:
    group_id: Final = e2e_state.database.add_mixer_group("Talk", icon="queue").id
    e2e_state.database.update_stage_layer(2, group_id=group_id)
    page.goto("/admin/mixer")
    page.evaluate("window.__sameLoad = true")
    group = page.locator(f'[data-strip-channel="group-{group_id}"]')
    dialog = page.get_by_role("dialog", name="Group Talk")
    prompt = page.get_by_role("dialog", name="Delete the group Talk?")

    # Cancelled: nothing happens, and the group's dialog is still open.
    group.get_by_role("button", name="Rename or delete Talk").click()
    dialog.get_by_role("button", name="Delete group…").click()
    expect(prompt).to_be_visible()
    prompt.get_by_role("button", name="Cancel").click()
    expect(prompt).to_be_hidden()
    expect(dialog).to_be_visible()
    expect(group).to_have_count(1)
    assert load_mixer_state(e2e_state.database).groups != ()

    dialog.get_by_role("button", name="Delete group…").click()
    prompt.get_by_role("button", name="Delete group").click()

    expect(group).to_have_count(0)
    expect(dialog).to_be_hidden()
    expect(prompt).to_be_hidden()
    # Its layer goes to the master again.
    tts = page.locator(f'[data-strip-channel="{_TTS}"]')
    expect(tts.get_by_test_id("strip-output")).to_have_value("")
    expect(tts.get_by_test_id("strip-output").locator("option")).to_have_count(1)
    expect(page.get_by_role("button", name="Add group")).to_be_focused()
    assert page.evaluate("window.__sameLoad") is True
    state: Final = load_mixer_state(e2e_state.database)
    assert state.groups == ()
    tts_layer: Final = state.layer(2)
    assert tts_layer is not None
    assert tts_layer.group_id is None


@pytest.mark.parametrize("modifier", ["Control", "Meta"])
def test_ctrl_click_sets_the_fader_back_to_0_db_anywhere_on_it(
    page: Page, e2e_state: E2EAppState, modifier: str
) -> None:
    page.goto("/admin/mixer")
    tts = page.locator(f'[data-strip-channel="{_TTS}"]')
    fader = tts.get_by_role("slider", name="TTS volume")
    area = tts.locator(".strip-fader")
    edit = tts.get_by_role("button", name="Edit TTS volume")
    field = tts.get_by_role("textbox", name="TTS volume in dB")

    def points() -> list[tuple[float, float]]:
        # The cap (off: at the bottom), the track above and below it, beside the track, the scale and the meter.
        area.evaluate("element => element.scrollIntoView({ block: 'center' })")
        box = area.bounding_box()
        fader_box = fader.bounding_box()
        assert box is not None
        assert fader_box is not None
        x: Final = fader_box["x"] + fader_box["width"] / 2
        top: Final = fader_box["y"]
        height: Final = fader_box["height"]
        return [
            (x, top + height - 10),
            (x, top + 20),
            (x, top + height * 0.5),
            (x + 14, top + height * 0.3),
            (box["x"] + 4, box["y"] + box["height"] * 0.6),
            (box["x"] + box["width"] - 4, box["y"] + box["height"] * 0.9),
        ]

    for index in range(len(points())):
        edit.click()
        field.fill("off")
        field.press("Enter")
        expect(edit).to_have_text("Off")
        _wait_until(e2e_state, _TTS, lambda state: state.volume == 0.0)
        x, y = points()[index]
        page.keyboard.down(modifier)
        page.mouse.click(x, y)
        page.keyboard.up(modifier)
        expect(edit).to_have_text("0.0 dB")
        expect(fader).to_have_value("82")
        _wait_until(e2e_state, _TTS, lambda state: abs(state.volume - 1.0) < 1e-6)

    # The gain knob, too.
    gain = tts.get_by_role("slider", name="TTS input gain")
    gain.focus()
    page.keyboard.press("PageUp")
    _wait_until(e2e_state, _TTS, lambda state: state.input_gain_db > 0)
    knob = tts.locator(".gain-knob")
    page.keyboard.down(modifier)
    knob.click()
    page.keyboard.up(modifier)
    expect(tts.get_by_role("button", name="Edit TTS input gain")).to_have_text("0.0 dB")
    _wait_until(e2e_state, _TTS, lambda state: state.input_gain_db == 0.0)


def test_the_desks_scrollbar_is_below_the_strips(page: Page) -> None:
    page.goto("/admin/mixer")
    # Enough strips to scroll sideways.
    page.evaluate("""() => {
        const channels = document.querySelector(".desk-channels");
        const strip = channels.querySelector("[data-strip]");
        for (let i = 0; i < 12; i++) {
            channels.prepend(strip.cloneNode(true));
        }
    }""")
    strips = page.locator(".desk-strips")
    assert strips.evaluate("element => element.scrollWidth > element.clientWidth")
    # The strips end above the scroller's bottom padding, where a scrollbar that floats over the content is drawn.
    room: Final = strips.evaluate("""element => {
        const box = element.getBoundingClientRect();
        const strips = [...element.querySelectorAll(".strip")];
        const bottom = Math.max(...strips.map((strip) => strip.getBoundingClientRect().bottom));
        return box.top + element.clientHeight - bottom;
    }""")
    assert room >= 10


def test_a_layers_strip_links_to_the_layer_on_the_stage_page(page: Page, data: E2EData) -> None:
    viewport: Final = page.viewport_size
    assert viewport is not None
    # Enough layers above it that the TTS layer needs scrolling to get to the middle of the screen.
    for number in range(8):
        data.add_layer(f"Extra {number}")
    # (Notes when a layer starts breathing: the breath is short.)
    page.add_init_script("""
        window.__arrivals = [];
        new MutationObserver((records) => {
            for (const record of records) {
                if (record.target.hasAttribute?.("data-arrived")) {
                    window.__arrivals.push(record.target.id);
                }
            }
        }).observe(document, { subtree: true, attributeFilter: ["data-arrived"] });
    """)
    page.goto("/admin/mixer")
    tts = page.locator(f'[data-strip-channel="{_TTS}"]')
    link = tts.get_by_role("link", name="Show TTS on the Stage page")
    expect(link).to_have_attribute("href", "/admin/stage#layer-2")
    link.click()

    page.wait_for_url("**/admin/stage#layer-2")
    layer = page.locator("#layer-2")
    expect(layer).to_have_attribute("data-layer-name", "TTS")
    # It breathes once.
    page.wait_for_function("window.__arrivals.includes('layer-2')", polling=100)
    # Centered vertically in what's visible below the sticky app bar (once the page has settled).
    page.wait_for_function(
        """() => {
            const box = document.getElementById("layer-2").getBoundingClientRect();
            const top = parseFloat(getComputedStyle(document.documentElement).scrollPaddingTop) || 0;
            return Math.abs(box.top + box.height / 2 - (top + innerHeight) / 2) < 16;
        }""",
        polling=100,
    )
    expect(layer).not_to_have_attribute("data-arrived", "", timeout=5000)


def test_the_icon_picker_follows_its_strip_when_the_page_scrolls(page: Page) -> None:
    viewport: Final = page.viewport_size
    if viewport is None or viewport["width"] < 768:
        pytest.skip("On phones the icon picker is a bottom sheet.")
    page.goto("/admin/mixer")
    # Room to scroll.
    page.evaluate("document.body.style.paddingBottom = '2000px'")
    tts = page.locator(f'[data-strip-channel="{_TTS}"]')
    button = tts.get_by_role("button", name="Icon of TTS")
    button.scroll_into_view_if_needed()
    button.click()
    picker = page.get_by_role("dialog", name="Icon · TTS")
    expect(picker).to_be_visible()

    def offset() -> float:
        picker_box = picker.bounding_box()
        nameplate_box = tts.locator(".strip-nameplate").bounding_box()
        assert picker_box is not None
        assert nameplate_box is not None
        return picker_box["y"] - nameplate_box["y"]

    def settled_offset() -> float:
        # The picker is placed in an animation frame: wait until two reads agree.
        previous = offset()
        for _ in range(50):
            page.wait_for_timeout(50)
            current = offset()
            if abs(current - previous) < 1:
                return current
            previous = current
        return previous

    before: Final = settled_offset()
    page.mouse.wheel(0, 60)
    page.wait_for_function("window.scrollY > 0")
    assert abs(settled_offset() - before) < 2

    # Scrolled out of view: it closes.
    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    expect(picker).to_be_hidden()
