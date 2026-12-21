"""End-to-end tests for the mixer page (#392): channel strips with input gain, a limiter slot, fader, mute and solo."""

import time
from collections.abc import Callable
from typing import Final

from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.mixer import MixerChannel
from chatbot2k.mixer import MixerChannelState
from chatbot2k.mixer import load_mixer_state
from e2e.helpers import assert_accessible
from e2e.server import E2EAppState


def _open_overlay(page: Page, state: E2EAppState) -> None:
    connected_before: Final = set(state.overlay_event_queues)
    page.goto("/overlay")
    # Browsers only start the audio context after a user interaction. OBS doesn't have this restriction.
    page.mouse.click(1, 1)
    page.wait_for_function("window.overlayMixer.contextState() === 'running'")
    deadline: Final = time.monotonic() + 5
    while not set(state.overlay_event_queues) - connected_before:
        assert time.monotonic() < deadline, "The overlay didn't connect to /overlay/events"
        time.sleep(0.05)


def _wait_for_gain(page: Page, channel: str, expected: float) -> None:
    page.wait_for_function(
        "([channel, expected]) => Math.abs(window.overlayMixer.gain(channel) - expected) < 0.01",
        arg=[channel, expected],
        polling=100,
    )


def _wait_until(state: E2EAppState, channel: MixerChannel, condition: Callable[[MixerChannelState], bool]) -> None:
    deadline: Final = time.monotonic() + 5
    while not condition(load_mixer_state(state.database).channel(channel)):
        assert time.monotonic() < deadline, f"{channel}: {load_mixer_state(state.database).channel(channel)}"
        time.sleep(0.05)


def test_the_mixer_page_shows_a_strip_per_channel_with_the_master_last(page: Page) -> None:
    page.goto("/admin/")
    viewport: Final = page.viewport_size
    if viewport is not None and viewport["width"] >= 1024:
        page.get_by_role("navigation", name="Admin sections").get_by_role("link", name="Mixer").click()
    else:
        page.get_by_role("navigation", name="Admin").get_by_role("button", name="More").click()
        page.get_by_role("navigation", name="All admin sections").get_by_role("link", name="Mixer").click()
    expect(page).to_have_url("/admin/mixer")

    strips = page.get_by_test_id("mixer-strip")
    expect(strips).to_have_count(4)
    assert [strip.get_attribute("data-strip-channel") for strip in strips.all()] == [
        "soundboard",
        "entrance_sound",
        "tts",
        "master",
    ]
    master = strips.last
    # The master has no input gain and no solo.
    expect(master.get_by_role("slider", name="Master input gain")).to_have_count(0)
    expect(master.get_by_role("button", name="Solo Master")).to_have_count(0)
    expect(master.get_by_role("slider", name="Master volume")).to_have_attribute("aria-valuetext", "0.0 dB")
    assert_accessible(page)


def test_the_strips_change_the_overlay(page: Page, e2e_state: E2EAppState) -> None:
    overlay = page.context.new_page()
    _open_overlay(overlay, e2e_state)
    page.bring_to_front()
    page.goto("/admin/mixer")
    tts = page.locator('[data-strip-channel="tts"]')
    soundboard = page.locator('[data-strip-channel="soundboard"]')

    # The fader has a desk taper: 62 % of the travel is −10 dB.
    fader = tts.get_by_role("slider", name="TTS volume")
    fader.fill("62")
    expect(fader).to_have_attribute("aria-valuetext", "−10.0 dB")
    expect(tts.locator("[data-strip-fader-value]")).to_have_text("−10.0 dB")
    _wait_for_gain(overlay, "tts", 10 ** (-10 / 20))
    _wait_until(e2e_state, MixerChannel.TTS, lambda state: abs(state.volume - 10 ** (-10 / 20)) < 1e-6)

    # The gain knob: a range input, so the keyboard works.
    gain = tts.get_by_role("slider", name="TTS input gain")
    gain.focus()
    for _ in range(4):
        page.keyboard.press("ArrowRight")
    expect(gain).to_have_attribute("aria-valuetext", "+2.0 dB")
    overlay.wait_for_function("Math.abs(window.overlayMixer.inputGain('tts') - 10 ** (2 / 20)) < 0.01", polling=100)
    _wait_until(e2e_state, MixerChannel.TTS, lambda state: state.input_gain_db == 2.0)

    # Solo: the other channels go silent (and dim), the master doesn't.
    soundboard.get_by_role("button", name="Solo Soundboard").click()
    expect(soundboard.get_by_role("button", name="Solo Soundboard")).to_have_attribute("aria-pressed", "true")
    expect(tts).to_have_attribute("data-solo-silenced", "true")
    expect(page.locator('[data-strip-channel="master"]')).to_have_attribute("data-solo-silenced", "false")
    _wait_for_gain(overlay, "tts", 0.0)
    _wait_for_gain(overlay, "soundboard", 1.0)
    soundboard.get_by_role("button", name="Solo Soundboard").click()
    _wait_for_gain(overlay, "tts", 10 ** (-10 / 20))

    # Mute.
    tts.get_by_role("button", name="Mute TTS").click()
    expect(tts).to_have_attribute("data-muted", "true")
    expect(tts.get_by_text("Muted", exact=True)).to_be_visible()
    _wait_for_gain(overlay, "tts", 0.0)
    _wait_until(e2e_state, MixerChannel.TTS, lambda state: state.is_muted and not state.is_soloed)

    # Double-clicking the fader sets it back to 0 dB.
    fader.dblclick()
    expect(fader).to_have_attribute("aria-valuetext", "0.0 dB")
    _wait_until(e2e_state, MixerChannel.TTS, lambda state: abs(state.volume - 1.0) < 1e-9)


def test_the_limiter_slot_switches_the_bypass_and_opens_the_settings(page: Page, e2e_state: E2EAppState) -> None:
    page.goto("/admin/mixer")
    slot = page.get_by_test_id("limiter").and_(page.locator('[data-limiter-channel="tts"]'))
    power = slot.get_by_role("button", name="Limiter of TTS on")

    expect(power).to_have_attribute("aria-pressed", "false")
    expect(slot.locator("[data-limiter-state]")).to_have_text("Bypassed")
    power.click()
    expect(power).to_have_attribute("aria-pressed", "true")
    expect(slot).to_have_attribute("data-enabled", "true")
    _wait_until(e2e_state, MixerChannel.TTS, lambda state: not state.limiter.is_bypassed)

    slot.get_by_role("button", name="Limiter settings, TTS").click()
    settings = page.get_by_role("dialog", name="Limiter · TTS")
    expect(settings).to_be_visible()
    # The settings' switch follows the power light.
    expect(settings.get_by_role("switch", name="Bypass the limiter of TTS")).not_to_be_checked()
    settings.get_by_role("slider", name="Output gain").fill("3")
    expect(settings.locator("[data-setting-value]").nth(1)).to_have_text("3.0 dB")
    _wait_until(e2e_state, MixerChannel.TTS, lambda state: state.limiter.output_gain_db == 3.0)
    assert_accessible(page)

    page.keyboard.press("Escape")
    expect(settings).to_be_hidden()
