"""End-to-end tests for the audio mixer (#318, #392, #435): the mixer page, the summary on the overview and the mixing
on the overlay. The strips are the Stage layers (and the groups); the kinds of sounds are routed to the layers."""

import time
from typing import Final

import pytest
from playwright.sync_api import Page
from playwright.sync_api import expect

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
from e2e.overlay import OverlayPage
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


def _open_overlay(overlay: OverlayPage, state: E2EAppState, *, click: bool = True) -> None:
    connected_before: Final = set(state.overlay_event_queues)
    overlay.page.add_init_script(_RECORD_TONES)
    overlay.goto(state)
    if click:
        # Browsers only start the audio context after a user interaction. OBS doesn't have this restriction.
        overlay.page.mouse.click(1, 1)
        overlay.wait_for_function("window.overlayMixer.contextState() === 'running'")
    deadline: Final = time.monotonic() + 5
    while not set(state.overlay_event_queues) - connected_before:
        assert time.monotonic() < deadline, "The overlay didn't connect to /overlay/events"
        time.sleep(0.05)


def _wait_for_gain(overlay: OverlayPage, key: str, expected: float) -> None:
    overlay.wait_for_function(
        "([key, expected]) => Math.abs(window.overlayMixer.gain(key) - expected) < 0.01",
        arg=[key, expected],
        # (The overlay may be a background tab, where animation frames are paused.)
        polling=100,
    )


def _strip_state(state: E2EAppState, key: str) -> MixerChannelState:
    strip: Final = load_mixer_state(state.database).strip(key)
    assert strip is not None, f"There is no strip {key}"
    return strip


def _is_close(actual: MixerChannelState, expected: MixerChannelState) -> bool:
    # The volume comes from a dB value converted in the browser.
    return actual.is_muted == expected.is_muted and abs(actual.volume - expected.volume) < 1e-9


def _wait_for_saved(state: E2EAppState, key: str, expected: MixerChannelState) -> None:
    # The volume control saves shortly after the last change.
    deadline: Final = time.monotonic() + 5
    while not _is_close(_strip_state(state, key), expected):
        assert time.monotonic() < deadline, f"{key} is {_strip_state(state, key)}, not {expected}"
        time.sleep(0.05)


def test_a_fresh_mixer_has_only_the_master(page: Page) -> None:
    page.goto("/admin/mixer")

    mixer = page.get_by_test_id("mixer")
    expect(mixer.get_by_test_id("mixer-strip")).to_have_count(1)
    expect(mixer.locator('[data-strip-channel="master"]')).to_be_visible()
    expect(page.get_by_test_id("mixer-no-layers")).to_contain_text("Stage")
    assert_accessible(page)


def test_the_overview_links_to_the_mixer_and_says_whats_muted(page: Page, data: E2EData) -> None:
    data.add_layer("Alerts", kinds=("tts",), is_muted=True)
    page.goto("/admin/")

    summary = page.get_by_test_id("mixer-summary")
    expect(summary).to_contain_text("Muted: Alerts")
    summary.get_by_role("link", name="Open the Audio Mixer").click()
    expect(page).to_have_url("/admin/mixer")
    expect(page.get_by_role("button", name="Mute Alerts")).to_have_attribute("aria-pressed", "true")


def test_the_mixer_page_saves_the_faders_and_mute(page: Page, e2e_state: E2EAppState, data: E2EData) -> None:
    voices: Final = f"layer-{data.add_layer('Voices', kinds=('tts',))}"
    clips: Final = f"layer-{data.add_layer('Clips', kinds=('soundboard',))}"
    page.goto("/admin/mixer")
    mixer = page.get_by_test_id("mixer")
    assert_accessible(page)

    voices_strip = mixer.locator(f'[data-strip-channel="{voices}"]')
    # The faders have a desk taper (70 % is −6 dB); the volume is saved as linear gain (and is the layer's volume).
    voices_fader = voices_strip.get_by_role("slider", name="Voices volume")
    expect(voices_fader).to_have_value("82")
    voices_fader.fill("70")
    expect(voices_strip.locator("[data-strip-fader-value]")).to_have_text("−6.0 dB")
    _wait_for_saved(e2e_state, voices, MixerChannelState(volume=fader_gain(-6.0)))

    # The bottom is off.
    clips_fader = mixer.get_by_role("slider", name="Clips volume")
    clips_fader.fill("0")
    expect(clips_fader).to_have_attribute("aria-valuetext", "Off")
    _wait_for_saved(e2e_state, clips, MixerChannelState(volume=0.0))
    # Above 0 dB, up to +6 dB.
    clips_fader.fill("100")
    expect(clips_fader).to_have_attribute("aria-valuetext", "+6.0 dB")
    _wait_for_saved(e2e_state, clips, MixerChannelState(volume=10 ** (6 / 20)))

    master_mute = mixer.get_by_role("button", name="Mute Master")
    master_mute.click()
    expect(master_mute).to_have_attribute("aria-pressed", "true")
    expect(mixer.locator('[data-strip-channel="master"]')).to_have_attribute("data-muted", "true")
    _wait_for_saved(e2e_state, "master", MixerChannelState(is_muted=True))
    # The layers didn't change.
    assert not _strip_state(e2e_state, voices).is_muted

    # The saved state is shown after a reload.
    page.reload()
    expect(page.get_by_role("slider", name="Voices volume")).to_have_value("70")
    expect(page.get_by_role("button", name="Mute Master")).to_have_attribute("aria-pressed", "true")


def test_the_mixer_saves_while_the_fader_is_dragged(page: Page, e2e_state: E2EAppState, data: E2EData) -> None:
    key: Final = f"layer-{data.add_layer('Clips')}"
    page.goto("/admin/mixer")
    fader = page.get_by_role("slider", name="Clips volume")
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
    while _strip_state(e2e_state, key).volume == 1.0:
        assert time.monotonic() < deadline, "The volume wasn't saved while dragging"
        time.sleep(0.05)
    page.mouse.move(x, thumb_y + box["height"] * 0.4, steps=5)
    page.mouse.up()

    # The last position is what stays saved.
    expected = _taper_gain(float(fader.input_value()))
    _wait_for_saved(e2e_state, key, MixerChannelState(volume=expected))
    time.sleep(0.5)
    assert _is_close(_strip_state(e2e_state, key), MixerChannelState(volume=expected))


def _taper_gain(position: float) -> float:
    db = position_db(position)
    return 0.0 if db is None else 10 ** (db / 20)


def test_test_button_without_an_overlay_says_so(page: Page) -> None:
    page.goto("/admin/mixer")

    page.get_by_role("button", name="Test Master").click()

    expect(page.get_by_role("status").filter(has_text="No overlay connected")).to_be_visible()


def _wait_for_media_volumes(overlay: OverlayPage, expected: list[tuple[str, float]]) -> None:
    """Waits until the media playing on the overlay have these kinds and volumes (in the order they started)."""
    overlay.wait_for_function(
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


def _wait_for_routed_media(overlay: OverlayPage, expected: list[tuple[str, float, str | None]]) -> None:
    """Waits until the media playing through the overlay's Web Audio graph have these kinds, clip gains and strips
    (`None`: no layer, straight into the master)."""
    overlay.wait_for_function(
        """(expected) => {
          const actual = window.overlayMixer.routedMedia();
          return actual.length === expected.length && actual.every(
            (media, i) => media.kind === expected[i][0] && Math.abs(media.clipGain - expected[i][1]) < 0.001
              && media.strip === expected[i][2]
          );
        }""",
        arg=expected,
        polling=100,
    )


def test_the_overlay_follows_the_mixer_live(page: Page, e2e_state: E2EAppState, data: E2EData) -> None:
    voices: Final = f"layer-{data.add_layer('Voices', kinds=('tts',), volume=0.5)}"
    clips: Final = f"layer-{data.add_layer('Clips', kinds=('soundboard',))}"
    overlay = OverlayPage(page.context.new_page())
    _open_overlay(overlay, e2e_state)
    # The overlay starts with the saved settings.
    _wait_for_gain(overlay, voices, 0.5)
    _wait_for_gain(overlay, "master", 1.0)

    # Media play through the Web Audio graph: clip gain → layer strip → master strip (#384, #392, #435).
    _play_long_tts(e2e_state, volume=0.8)
    _wait_for_routed_media(overlay, [("tts", 0.8, voices)])
    assert overlay.evaluate("window.overlayMixer.mediaVolumes()") == []

    # Changes reach the gains while the media play (44 % of the fader is −20 dB, 70 % is −6 dB).
    page.goto("/admin/mixer")
    page.get_by_role("slider", name="Voices volume").fill("44")
    _wait_for_gain(overlay, voices, 0.1)
    page.get_by_role("slider", name="Master volume").fill("70")
    _wait_for_gain(overlay, "master", fader_gain(-6.0))
    page.get_by_role("button", name="Mute Voices").click()
    _wait_for_gain(overlay, voices, 0.0)

    # Input gain and solo (#392).
    page.request.post(f"/admin/mixer/{voices}", data={"input_gain_db": 6.0, "is_muted": False})
    overlay.wait_for_function(
        "(key) => Math.abs(window.overlayMixer.inputGain(key) - 10 ** (6 / 20)) < 0.01", arg=voices, polling=100
    )
    _wait_for_gain(overlay, voices, 0.1)
    page.request.post(f"/admin/mixer/{clips}", data={"is_soloed": True})
    # Another strip is soloed: Voices is silent, the master isn't, sounds without a layer are.
    _wait_for_gain(overlay, voices, 0.0)
    _wait_for_gain(overlay, clips, 1.0)
    _wait_for_gain(overlay, "master", fader_gain(-6.0))
    overlay.wait_for_function("window.overlayMixer.directGain() === 0", polling=100)
    page.request.post(f"/admin/mixer/{voices}", data={"is_soloed": True})
    _wait_for_gain(overlay, voices, 0.1)

    # The test tone of the master is synthesized, and plays through the master strip.
    page.get_by_role("button", name="Test Master").click()
    expect(page.get_by_role("status").filter(has_text="Played a test tone for Master")).to_be_visible()
    overlay.wait_for_function("window.__tones === 1", polling=100)


def test_the_overlay_follows_the_routing_and_the_groups(page: Page, e2e_state: E2EAppState, data: E2EData) -> None:
    data.add_clip("hello", seconds=10.0)
    layer_id: Final = data.add_layer("Voices")
    voices: Final = f"layer-{layer_id}"
    overlay = OverlayPage(page.context.new_page())
    _open_overlay(overlay, e2e_state)
    overlay.wait_for_function("(key) => window.overlayMixer.output(key) === 'master'", arg=voices, polling=100)

    # Without a route, TTS goes straight into the master.
    _play_long_tts(e2e_state, volume=1.0)
    _wait_for_routed_media(overlay, [("tts", 1.0, None)])

    # Routed on the mixer page, soundboard clips play on the layer (the TTS that plays stays where it is).
    page.goto("/admin/mixer")
    page.get_by_test_id("mixer-routes").get_by_label("Soundboard", exact=True).select_option(label="Voices")
    overlay.wait_for_function(f"window.overlayMixer.state().sound_routes.soundboard === {layer_id}", polling=100)
    e2e_state.send_to_overlays(SoundboardEvent(clip_url="/static/soundboard/hello.wav", volume=0.5))
    _wait_for_routed_media(overlay, [("tts", 1.0, None), ("soundboard", 0.5, voices)])

    # A group: the layer feeds it, it feeds the master.
    page.get_by_role("button", name="Add group").first.click()
    page.get_by_role("dialog", name="Add group").get_by_label("Name").fill("Talk")
    page.get_by_role("dialog", name="Add group").get_by_role("button", name="Add group").click()
    group_strip = page.locator('[data-strip-kind="group"]')
    expect(group_strip).to_have_count(1)
    # (The new desk is ready: htmx has processed it and its strips are set up.)
    expect(group_strip).to_have_attribute("data-strip-ready", "")
    group_key: Final = group_strip.get_attribute("data-strip-channel")
    assert group_key is not None
    page.locator(f'[data-strip-channel="{voices}"]').get_by_test_id("strip-output").select_option(label="Talk")
    overlay.wait_for_function(
        "([key, group]) => window.overlayMixer.output(key) === group", arg=[voices, group_key], polling=100
    )
    overlay.wait_for_function("(key) => window.overlayMixer.output(key) === 'master'", arg=group_key, polling=100)
    # Soloing the group keeps its layers audible; sounds without a layer are silent.
    page.request.post(f"/admin/mixer/{group_key}", data={"is_soloed": True})
    _wait_for_gain(overlay, group_key, 1.0)
    _wait_for_gain(overlay, voices, 1.0)
    overlay.wait_for_function("window.overlayMixer.directGain() === 0", polling=100)

    # Deleting the layer: its media keep playing, straight into the master.
    page.request.post(f"/admin/stage/layers/{layer_id}/delete", headers={"HX-Request": "true"})
    overlay.wait_for_function("(key) => !window.overlayMixer.strips().includes(key)", arg=voices, polling=100)
    _wait_for_routed_media(overlay, [("tts", 1.0, None), ("soundboard", 0.5, None)])


def test_a_layer_test_button_plays_the_tts_routed_to_it(page: Page, e2e_state: E2EAppState, data: E2EData) -> None:
    voices: Final = f"layer-{data.add_layer('Voices', kinds=('tts',))}"
    overlay = OverlayPage(page.context.new_page())
    _open_overlay(overlay, e2e_state)

    page.goto("/admin/mixer")
    page.get_by_role("button", name="Test Voices").click()

    expect(page.get_by_role("status").filter(has_text="(TTS)")).to_be_visible()
    _wait_for_routed_media(overlay, [("tts", 1.0, voices)])
    assert overlay.evaluate("window.__tones") == 0


def test_a_layer_without_sounds_plays_the_test_tone(page: Page, e2e_state: E2EAppState, data: E2EData) -> None:
    data.add_layer("Empty")
    overlay = OverlayPage(page.context.new_page())
    _open_overlay(overlay, e2e_state)

    page.goto("/admin/mixer")
    page.get_by_role("button", name="Test Empty").click()

    expect(page.get_by_role("status").filter(has_text="Played a test tone for Empty")).to_be_visible()
    overlay.wait_for_function("window.__tones === 1", polling=100)


def test_the_test_button_is_busy_while_the_tts_sentence_is_synthesized(
    page: Page, e2e_state: E2EAppState, data: E2EData
) -> None:
    voices: Final = f"layer-{data.add_layer('Voices', kinds=('tts',))}"
    overlay = OverlayPage(page.context.new_page())
    _open_overlay(overlay, e2e_state)
    page.goto("/admin/mixer")
    button = page.get_by_role("button", name="Test Voices")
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
    _wait_for_routed_media(overlay, [("tts", 1.0, voices)])


def test_entrance_sounds_play_on_their_own_layer(overlay: OverlayPage, e2e_state: E2EAppState, data: E2EData) -> None:
    data.add_clip("hello", seconds=10.0)
    entrances: Final = f"layer-{data.add_layer('Entrances', kinds=('entrance_sound',), volume=0.3)}"
    data.add_layer("Clips", kinds=("soundboard",), volume=0.6)
    _open_overlay(overlay, e2e_state)

    e2e_state.send_to_overlays(
        SoundboardEvent(clip_url="/static/soundboard/hello.wav", volume=0.5, sound_kind=SoundKind.ENTRANCE_SOUND)
    )

    # Through the entrance sounds' layer (0.3), not the soundboard's (0.6).
    _wait_for_routed_media(overlay, [("entrance_sound", 0.5, entrances)])
    _wait_for_gain(overlay, entrances, 0.3)


def test_without_a_running_audio_context_the_media_still_follow_the_mixer(
    page: Page, overlay: OverlayPage, e2e_state: E2EAppState, data: E2EData
) -> None:
    """In a browser that wasn't clicked, the audio context stays suspended; that mustn't matter for media."""
    e2e_state.database.store_mixer_channel_setting(channel="master", volume=0.5, is_muted=False)
    voices: Final = f"layer-{data.add_layer('Voices', kinds=('tts',), volume=0.5)}"
    _open_overlay(overlay, e2e_state, click=False)
    if overlay.evaluate("window.overlayMixer.contextState()") == "running":
        pytest.skip("This browser starts the audio context without a click.")
    _play_long_tts(e2e_state, volume=0.8)

    _wait_for_media_volumes(overlay, [("tts", 0.2)])
    # Changes apply to it as well.
    page.request.post(f"/admin/mixer/{voices}", data={"volume": 1.0})
    _wait_for_media_volumes(overlay, [("tts", 0.4)])
