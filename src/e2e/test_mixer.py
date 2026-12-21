"""End-to-end tests for the audio mixer (#318): the mixer card on the admin overview and the mixing on the overlay."""

import time
from typing import Final

import pytest
from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.mixer import MixerChannel
from chatbot2k.mixer import MixerChannelState
from chatbot2k.mixer import SoundKind
from chatbot2k.mixer import load_mixer_state
from chatbot2k.models.soundboard_event import SoundboardEvent
from chatbot2k.models.tts_event import TtsEvent
from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.helpers import silent_wav
from e2e.server import E2EAppState

# Counts the test tones the overlay plays.
_RECORD_TONES: Final = """
window.__tones = 0;
const originalCreateOscillator = AudioContext.prototype.createOscillator;
AudioContext.prototype.createOscillator = function () {
  window.__tones += 1;
  return originalCreateOscillator.call(this);
};
"""


def _open_overlay(page: Page, state: E2EAppState, *, click: bool = True) -> None:
    connected_before: Final = set(state.overlay_event_queues)
    page.add_init_script(_RECORD_TONES)
    page.goto("/overlay")
    if click:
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
        # (The overlay may be a background tab, where animation frames are paused.)
        polling=100,
    )


def _channel_state(state: E2EAppState, channel: MixerChannel) -> MixerChannelState:
    return load_mixer_state(state.database).channel(channel)


def _wait_for_saved(state: E2EAppState, channel: MixerChannel, expected: MixerChannelState) -> None:
    # The volume control saves shortly after the last change.
    deadline: Final = time.monotonic() + 5
    while _channel_state(state, channel) != expected:
        assert time.monotonic() < deadline, f"{channel} is {_channel_state(state, channel)}, not {expected}"
        time.sleep(0.05)


def test_mixer_card_saves_volume_and_mute(page: Page, e2e_state: E2EAppState) -> None:
    page.goto("/admin/")
    mixer = page.get_by_test_id("mixer")
    expect(mixer.get_by_test_id("mixer-channel")).to_have_count(4)
    assert_accessible(page)

    tts = mixer.locator('[data-channel="tts"]')
    tts.get_by_role("slider", name="TTS").fill("40")
    expect(tts.get_by_role("status")).to_contain_text("Saved")
    _wait_for_saved(e2e_state, MixerChannel.TTS, MixerChannelState(volume=0.4))

    tts.get_by_role("button", name="Decrease TTS volume").click()
    expect(tts.get_by_role("slider", name="TTS")).to_have_value("35")
    _wait_for_saved(e2e_state, MixerChannel.TTS, MixerChannelState(volume=0.35))

    master_mute = mixer.get_by_role("switch", name="Mute Master")
    master_mute.click()
    expect(mixer.locator('[data-channel="master"]')).to_contain_text("Muted")
    expect(master_mute).to_be_checked()
    _wait_for_saved(e2e_state, MixerChannel.MASTER, MixerChannelState(is_muted=True))
    # The other channels didn't change.
    assert _channel_state(e2e_state, MixerChannel.SOUNDBOARD) == MixerChannelState()

    # The saved state is shown after a reload.
    page.reload()
    expect(page.get_by_role("slider", name="TTS")).to_have_value("35")
    expect(page.get_by_role("switch", name="Mute Master")).to_be_checked()


def test_test_button_without_an_overlay_says_so(page: Page) -> None:
    page.goto("/admin/")

    page.get_by_role("button", name="Test Soundboard").click()

    expect(page.get_by_role("status").filter(has_text="No overlay connected")).to_be_visible()


def test_the_overlay_follows_the_mixer_live(page: Page, e2e_state: E2EAppState) -> None:
    e2e_state.database.store_mixer_channel_setting(channel="tts", volume=0.5, is_muted=False)
    overlay = page.context.new_page()
    _open_overlay(overlay, e2e_state)
    # The overlay starts with the saved settings.
    overlay.wait_for_function("window.overlayMixer.state().kinds.tts?.volume === 0.5")
    _wait_for_gain(overlay, "master", 1.0)

    page.goto("/admin/")
    page.get_by_role("button", name="Test Master").click()
    expect(page.get_by_role("status").filter(has_text="Played a test tone for Master")).to_be_visible()
    overlay.wait_for_function("window.__tones === 1", polling=100)
    # The TTS test reads out a test sentence (synthesized, not a tone) through the TTS channel.
    page.get_by_role("button", name="Test TTS").click()
    expect(page.get_by_role("status").filter(has_text="(TTS)")).to_be_visible()
    _wait_for_gain(overlay, "tts", 0.5)
    assert overlay.evaluate("window.__tones") == 1

    # Changes reach the overlay right away (also while a sound plays through the channel).
    page.get_by_role("slider", name="TTS").fill("20")
    _wait_for_gain(overlay, "tts", 0.2)
    page.get_by_role("switch", name="Mute TTS").click()
    _wait_for_gain(overlay, "tts", 0.0)
    page.get_by_role("slider", name="Master").fill("60")
    _wait_for_gain(overlay, "master", 0.6)
    _wait_for_gain(overlay, "tts", 0.0)


def test_entrance_sounds_play_through_their_own_channel(page: Page, e2e_state: E2EAppState, data: E2EData) -> None:
    data.add_clip("hello")
    e2e_state.database.store_mixer_channel_setting(channel="entrance_sound", volume=0.3, is_muted=False)
    _open_overlay(page, e2e_state)

    e2e_state.send_to_overlays(
        SoundboardEvent(clip_url="/static/soundboard/hello.wav", volume=1.0, sound_kind=SoundKind.ENTRANCE_SOUND)
    )

    _wait_for_gain(page, "entrance_sound", 0.3)
    assert page.evaluate("window.overlayMixer.gain('soundboard')") is None
    assert page.evaluate("window.overlayMixer.unmixedVolumes()") == []


def test_without_a_running_audio_context_the_volume_is_set_on_the_media(page: Page, e2e_state: E2EAppState) -> None:
    """In a browser that wasn't clicked, the audio context stays suspended; media mustn't be silent because of it."""
    e2e_state.database.store_mixer_channel_setting(channel="master", volume=0.5, is_muted=False)
    e2e_state.database.store_mixer_channel_setting(channel="tts", volume=0.5, is_muted=False)
    _open_overlay(page, e2e_state, click=False)
    if page.evaluate("window.overlayMixer.contextState()") == "running":
        pytest.skip("This browser starts the audio context without a click.")
    audio_id = e2e_state.tts_audio_store.add(silent_wav(5.0), keep_for_seconds=60)
    e2e_state.send_to_overlays(TtsEvent(tts_audio_url=f"/overlay/tts/{audio_id}.wav", volume=0.8))

    page.wait_for_function("window.overlayMixer.unmixedVolumes().length === 1")
    assert abs(page.evaluate("window.overlayMixer.unmixedVolumes()[0]") - 0.2) < 0.001
    # Changes apply to it as well.
    page.request.post("/admin/mixer/tts/volume", data={"volume": 1.0})
    page.wait_for_function("Math.abs(window.overlayMixer.unmixedVolumes()[0] - 0.4) < 0.001")
