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
from chatbot2k.utils.volume_fader import fader_gain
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


def _is_close(actual: MixerChannelState, expected: MixerChannelState) -> bool:
    # The volume comes from a dB value converted in the browser.
    return actual.is_muted == expected.is_muted and abs(actual.volume - expected.volume) < 1e-9


def _wait_for_saved(state: E2EAppState, channel: MixerChannel, expected: MixerChannelState) -> None:
    # The volume control saves shortly after the last change.
    deadline: Final = time.monotonic() + 5
    while not _is_close(_channel_state(state, channel), expected):
        assert time.monotonic() < deadline, f"{channel} is {_channel_state(state, channel)}, not {expected}"
        time.sleep(0.05)


def test_mixer_card_saves_volume_and_mute(page: Page, e2e_state: E2EAppState) -> None:
    page.goto("/admin/")
    mixer = page.get_by_test_id("mixer")
    expect(mixer.get_by_test_id("mixer-channel")).to_have_count(4)
    assert_accessible(page)

    tts = mixer.locator('[data-channel="tts"]')
    # The faders work in dB; the volume is saved as linear gain.
    tts_slider = tts.get_by_role("slider", name="TTS")
    expect(tts_slider).to_have_value("0")
    expect(tts).to_contain_text("0.0 dB")
    tts_slider.fill("-6")
    expect(tts).to_contain_text("−6.0 dB")
    _wait_for_saved(e2e_state, MixerChannel.TTS, MixerChannelState(volume=fader_gain(-6.0)))

    tts.get_by_role("button", name="Decrease TTS volume").click()
    expect(tts_slider).to_have_value("-7")
    _wait_for_saved(e2e_state, MixerChannel.TTS, MixerChannelState(volume=fader_gain(-7.0)))

    # The lowest position is off.
    soundboard = mixer.locator('[data-channel="soundboard"]')
    soundboard.get_by_role("slider", name="Soundboard").fill("-61")
    expect(soundboard).to_contain_text("Off")
    expect(soundboard.get_by_role("slider", name="Soundboard")).to_have_attribute("aria-valuetext", "Off")
    _wait_for_saved(e2e_state, MixerChannel.SOUNDBOARD, MixerChannelState(volume=0.0))
    soundboard.get_by_role("button", name="Increase Soundboard volume").click()
    expect(soundboard).to_contain_text("−60.0 dB")
    _wait_for_saved(e2e_state, MixerChannel.SOUNDBOARD, MixerChannelState(volume=fader_gain(-60.0)))

    master_mute = mixer.get_by_role("switch", name="Mute Master")
    master_mute.click()
    expect(mixer.locator('[data-channel="master"]')).to_contain_text("Muted")
    expect(master_mute).to_be_checked()
    _wait_for_saved(e2e_state, MixerChannel.MASTER, MixerChannelState(is_muted=True))
    # The other channels didn't change.
    assert _channel_state(e2e_state, MixerChannel.ENTRANCE_SOUND) == MixerChannelState()

    # The saved state is shown after a reload.
    page.reload()
    expect(page.get_by_role("slider", name="TTS")).to_have_value("-7")
    expect(page.get_by_role("switch", name="Mute Master")).to_be_checked()


def test_the_mixer_saves_while_the_slider_is_dragged(page: Page, e2e_state: E2EAppState) -> None:
    page.goto("/admin/")
    slider = page.get_by_role("slider", name="Soundboard")
    slider.scroll_into_view_if_needed()
    box = slider.bounding_box()
    assert box is not None
    y = box["y"] + box["height"] / 2

    # Grab the thumb at 0 dB (the right end) and drag it to the left without letting go.
    page.mouse.move(box["x"] + box["width"] - 4, y)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] * 0.6, y, steps=5)
    deadline = time.monotonic() + 5
    while _channel_state(e2e_state, MixerChannel.SOUNDBOARD).volume == 1.0:
        assert time.monotonic() < deadline, "The volume wasn't saved while dragging"
        time.sleep(0.05)
    page.mouse.move(box["x"] + box["width"] * 0.2, y, steps=5)
    page.mouse.up()

    # The last position is what stays saved.
    expected = fader_gain(float(slider.input_value()))
    _wait_for_saved(e2e_state, MixerChannel.SOUNDBOARD, MixerChannelState(volume=expected))
    time.sleep(0.5)
    assert _is_close(_channel_state(e2e_state, MixerChannel.SOUNDBOARD), MixerChannelState(volume=expected))


def test_test_button_without_an_overlay_says_so(page: Page) -> None:
    page.goto("/admin/")

    page.get_by_role("button", name="Test Soundboard").click()

    expect(page.get_by_role("status").filter(has_text="No overlay connected")).to_be_visible()


def _wait_for_media_volumes(page: Page, expected: list[tuple[str, float]]) -> None:
    """Waits until the media playing on the overlay have these kinds and volumes (in the order they started)."""
    page.wait_for_function(
        """(expected) => {
          const actual = window.overlayMixer.mediaVolumes();
          return actual.length === expected.length && actual.every(
            (media, i) => media.kind === expected[i][0] && Math.abs(media.volume - expected[i][1]) < 0.001
          );
        }""",
        arg=expected,
        polling=100,
    )


def _play_long_tts(state: E2EAppState, volume: float) -> None:
    audio_id = state.tts_audio_store.add(silent_wav(10.0), keep_for_seconds=60)
    state.send_to_overlays(TtsEvent(tts_audio_url=f"/overlay/tts/{audio_id}.wav", volume=volume))


def _wait_for_routed_media(page: Page, expected: list[tuple[str, float]]) -> None:
    """Waits until the media playing through the overlay's Web Audio graph have these kinds and clip gains."""
    page.wait_for_function(
        """(expected) => {
          const actual = window.overlayMixer.routedMedia();
          return actual.length === expected.length && actual.every(
            (media, i) => media.kind === expected[i][0] && Math.abs(media.clipGain - expected[i][1]) < 0.001
          );
        }""",
        arg=expected,
        polling=100,
    )


def test_the_overlay_follows_the_mixer_live(page: Page, e2e_state: E2EAppState) -> None:
    e2e_state.database.store_mixer_channel_setting(channel="tts", volume=0.5, is_muted=False)
    overlay = page.context.new_page()
    _open_overlay(overlay, e2e_state)
    # The overlay starts with the saved settings.
    overlay.wait_for_function("window.overlayMixer.state().channels.tts?.volume === 0.5")
    _wait_for_gain(overlay, "master", 1.0)

    # Media play through the Web Audio graph: clip gain → channel strip → master strip (#384, #392).
    _play_long_tts(e2e_state, volume=0.8)
    _wait_for_routed_media(overlay, [("tts", 0.8)])
    _wait_for_gain(overlay, "tts", 0.5)
    assert overlay.evaluate("window.overlayMixer.mediaVolumes()") == []

    # Changes reach the gains while the media play.
    page.goto("/admin/")
    page.get_by_role("slider", name="TTS").fill("-20")
    _wait_for_gain(overlay, "tts", 0.1)
    page.get_by_role("slider", name="Master").fill("-6")
    _wait_for_gain(overlay, "master", fader_gain(-6.0))
    page.get_by_role("switch", name="Mute TTS").click()
    _wait_for_gain(overlay, "tts", 0.0)

    # Input gain and solo (#392; set through the API: the overview has no controls for them yet).
    page.request.post("/admin/mixer/tts", data={"input_gain_db": 6.0, "is_muted": False})
    overlay.wait_for_function("Math.abs(window.overlayMixer.inputGain('tts') - 10 ** (6 / 20)) < 0.01", polling=100)
    _wait_for_gain(overlay, "tts", 0.1)
    page.request.post("/admin/mixer/soundboard", data={"is_soloed": True})
    # Another channel is soloed: TTS is silent, the master isn't.
    _wait_for_gain(overlay, "tts", 0.0)
    _wait_for_gain(overlay, "soundboard", 1.0)
    _wait_for_gain(overlay, "master", fader_gain(-6.0))
    page.request.post("/admin/mixer/tts", data={"is_soloed": True})
    _wait_for_gain(overlay, "tts", 0.1)

    # The test tone of the master is synthesized, and plays through the master strip.
    page.get_by_role("button", name="Test Master").click()
    expect(page.get_by_role("status").filter(has_text="Played a test tone for Master")).to_be_visible()
    overlay.wait_for_function("window.__tones === 1", polling=100)


def test_the_tts_test_button_reads_out_a_sentence(page: Page, e2e_state: E2EAppState) -> None:
    overlay = page.context.new_page()
    _open_overlay(overlay, e2e_state)

    page.goto("/admin/")
    page.get_by_role("button", name="Test TTS").click()

    expect(page.get_by_role("status").filter(has_text="(TTS)")).to_be_visible()
    _wait_for_routed_media(overlay, [("tts", 1.0)])
    assert overlay.evaluate("window.__tones") == 0


def test_entrance_sounds_play_through_their_own_channel(page: Page, e2e_state: E2EAppState, data: E2EData) -> None:
    data.add_clip("hello", seconds=10.0)
    e2e_state.database.store_mixer_channel_setting(channel="entrance_sound", volume=0.3, is_muted=False)
    e2e_state.database.store_mixer_channel_setting(channel="soundboard", volume=0.6, is_muted=False)
    _open_overlay(page, e2e_state)

    e2e_state.send_to_overlays(
        SoundboardEvent(clip_url="/static/soundboard/hello.wav", volume=0.5, sound_kind=SoundKind.ENTRANCE_SOUND)
    )

    # Through the entrance sound channel (0.3), not the soundboard's (0.6).
    _wait_for_routed_media(page, [("entrance_sound", 0.5)])
    _wait_for_gain(page, "entrance_sound", 0.3)


def test_without_a_running_audio_context_the_media_still_follow_the_mixer(page: Page, e2e_state: E2EAppState) -> None:
    """In a browser that wasn't clicked, the audio context stays suspended; that mustn't matter for media."""
    e2e_state.database.store_mixer_channel_setting(channel="master", volume=0.5, is_muted=False)
    e2e_state.database.store_mixer_channel_setting(channel="tts", volume=0.5, is_muted=False)
    _open_overlay(page, e2e_state, click=False)
    if page.evaluate("window.overlayMixer.contextState()") == "running":
        pytest.skip("This browser starts the audio context without a click.")
    _play_long_tts(e2e_state, volume=0.8)

    _wait_for_media_volumes(page, [("tts", 0.2)])
    # Changes apply to it as well.
    page.request.post("/admin/mixer/tts/volume", data={"volume": 1.0})
    _wait_for_media_volumes(page, [("tts", 0.4)])
