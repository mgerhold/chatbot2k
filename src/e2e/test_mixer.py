"""End-to-end tests for the audio mixer (#318, #392): the mixer page, the summary on the overview and the mixing on
the overlay."""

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
from chatbot2k.utils.desk_fader import position_db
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
    page.goto(state.overlay_url())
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


def test_the_overview_links_to_the_mixer_and_says_whats_muted(page: Page, e2e_state: E2EAppState) -> None:
    e2e_state.database.store_mixer_channel_setting(channel="tts", volume=1.0, is_muted=True)
    page.goto("/admin/")

    summary = page.get_by_test_id("mixer-summary")
    expect(summary).to_contain_text("Muted: TTS")
    summary.get_by_role("link", name="Open the Audio Mixer").click()
    expect(page).to_have_url("/admin/mixer")
    expect(page.get_by_role("button", name="Mute TTS")).to_have_attribute("aria-pressed", "true")


def test_the_mixer_page_saves_the_faders_and_mute(page: Page, e2e_state: E2EAppState) -> None:
    page.goto("/admin/mixer")
    mixer = page.get_by_test_id("mixer")
    assert_accessible(page)

    tts = mixer.locator('[data-strip-channel="tts"]')
    # The faders have a desk taper (70 % is −6 dB); the volume is saved as linear gain.
    tts_fader = tts.get_by_role("slider", name="TTS volume")
    expect(tts_fader).to_have_value("82")
    tts_fader.fill("70")
    expect(tts.locator("[data-strip-fader-value]")).to_have_text("−6.0 dB")
    _wait_for_saved(e2e_state, MixerChannel.TTS, MixerChannelState(volume=fader_gain(-6.0)))

    # The bottom is off.
    soundboard_fader = mixer.get_by_role("slider", name="Soundboard volume")
    soundboard_fader.fill("0")
    expect(soundboard_fader).to_have_attribute("aria-valuetext", "Off")
    _wait_for_saved(e2e_state, MixerChannel.SOUNDBOARD, MixerChannelState(volume=0.0))
    # Above 0 dB, up to +6 dB.
    soundboard_fader.fill("100")
    expect(soundboard_fader).to_have_attribute("aria-valuetext", "+6.0 dB")
    _wait_for_saved(e2e_state, MixerChannel.SOUNDBOARD, MixerChannelState(volume=10 ** (6 / 20)))

    master_mute = mixer.get_by_role("button", name="Mute Master")
    master_mute.click()
    expect(master_mute).to_have_attribute("aria-pressed", "true")
    expect(mixer.locator('[data-strip-channel="master"]')).to_have_attribute("data-muted", "true")
    _wait_for_saved(e2e_state, MixerChannel.MASTER, MixerChannelState(is_muted=True))
    # The other channels didn't change.
    assert _channel_state(e2e_state, MixerChannel.ENTRANCE_SOUND) == MixerChannelState()

    # The saved state is shown after a reload.
    page.reload()
    expect(page.get_by_role("slider", name="TTS volume")).to_have_value("70")
    expect(page.get_by_role("button", name="Mute Master")).to_have_attribute("aria-pressed", "true")


def test_the_mixer_saves_while_the_fader_is_dragged(page: Page, e2e_state: E2EAppState) -> None:
    page.goto("/admin/mixer")
    fader = page.get_by_role("slider", name="Soundboard volume")
    fader.scroll_into_view_if_needed()
    box = fader.bounding_box()
    assert box is not None
    x = box["x"] + box["width"] / 2
    # 0 dB is at 82 % of the travel (from the bottom; the thumb is 20 px high).
    thumb_y = box["y"] + 10 + (box["height"] - 20) * (1 - 0.82)

    # Grab the cap and drag it down without letting go.
    page.mouse.move(x, thumb_y)
    page.mouse.down()
    page.mouse.move(x, thumb_y + box["height"] * 0.2, steps=5)
    deadline = time.monotonic() + 5
    while _channel_state(e2e_state, MixerChannel.SOUNDBOARD).volume == 1.0:
        assert time.monotonic() < deadline, "The volume wasn't saved while dragging"
        time.sleep(0.05)
    page.mouse.move(x, thumb_y + box["height"] * 0.4, steps=5)
    page.mouse.up()

    # The last position is what stays saved.
    expected = _taper_gain(float(fader.input_value()))
    _wait_for_saved(e2e_state, MixerChannel.SOUNDBOARD, MixerChannelState(volume=expected))
    time.sleep(0.5)
    assert _is_close(_channel_state(e2e_state, MixerChannel.SOUNDBOARD), MixerChannelState(volume=expected))


def _taper_gain(position: float) -> float:
    db = position_db(position)
    return 0.0 if db is None else 10 ** (db / 20)


def test_test_button_without_an_overlay_says_so(page: Page) -> None:
    page.goto("/admin/mixer")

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

    # Changes reach the gains while the media play (44 % of the fader is −20 dB, 70 % is −6 dB).
    page.goto("/admin/mixer")
    page.get_by_role("slider", name="TTS volume").fill("44")
    _wait_for_gain(overlay, "tts", 0.1)
    page.get_by_role("slider", name="Master volume").fill("70")
    _wait_for_gain(overlay, "master", fader_gain(-6.0))
    page.get_by_role("button", name="Mute TTS").click()
    _wait_for_gain(overlay, "tts", 0.0)

    # Input gain and solo (#392).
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

    page.goto("/admin/mixer")
    page.get_by_role("button", name="Test TTS").click()

    expect(page.get_by_role("status").filter(has_text="(TTS)")).to_be_visible()
    _wait_for_routed_media(overlay, [("tts", 1.0)])
    assert overlay.evaluate("window.__tones") == 0


def test_the_test_button_is_busy_while_the_tts_sentence_is_synthesized(page: Page, e2e_state: E2EAppState) -> None:
    overlay = page.context.new_page()
    _open_overlay(overlay, e2e_state)
    page.goto("/admin/mixer")
    button = page.get_by_role("button", name="Test TTS")
    e2e_state.tts_engine.is_released.clear()
    try:
        button.click()

        # While the engine synthesizes: busy (a spinner instead of the play icon) and not pressable again.
        expect(button).to_have_attribute("aria-busy", "true")
        expect(button).to_be_disabled()
        expect(button.locator(".strip-key-spinner")).to_be_visible()
        expect(button.locator(".strip-key-icon")).to_be_hidden()
        assert_accessible(page)
    finally:
        e2e_state.tts_engine.is_released.set()

    expect(page.get_by_role("status").filter(has_text="(TTS)")).to_be_visible()
    expect(button).not_to_have_attribute("aria-busy", "true")
    expect(button).to_be_enabled()
    expect(button.locator(".strip-key-icon")).to_be_visible()
    expect(button.locator(".strip-key-spinner")).to_be_hidden()
    _wait_for_routed_media(overlay, [("tts", 1.0)])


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
    page.request.post("/admin/mixer/tts", data={"volume": 1.0})
    _wait_for_media_volumes(page, [("tts", 0.4)])
