"""End-to-end tests for the mixer's sends and side-chains (#398, ducking): sends are added, changed and removed on the
mixer page and the overlay's graph follows; a group routed to a side-chain target keys that compressor, so a strip is
ducked while another plays; routing that would loop is grayed out, and groups have no sends."""

import time
from typing import Final

import pytest
from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.mixer import OUTPUT_NONE
from chatbot2k.mixer import SendSettings
from chatbot2k.mixer import SendTap
from chatbot2k.mixer import load_mixer_state
from chatbot2k.models.soundboard_event import SoundboardEvent
from chatbot2k.models.tts_event import TtsEvent
from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.helpers import tone_wav
from e2e.overlay import OverlayPage
from e2e.server import E2EAppState

# Two layers, "Music" (the soundboard goes there) and "TTS", and a group "Duck". (The database is fresh for each test,
# so their IDs are known.)
_MUSIC: Final = "layer-1"
_TTS: Final = "layer-2"
_DUCK: Final = "group-1"


@pytest.fixture(autouse=True)
def _strips(data: E2EData) -> None:
    assert f"layer-{data.add_layer('Music', kinds=('soundboard',))}" == _MUSIC
    assert f"layer-{data.add_layer('TTS', kinds=('tts',))}" == _TTS
    assert f"group-{data.database.add_mixer_group('Duck', icon='queue').id}" == _DUCK


def _open_overlay(overlay: OverlayPage, state: E2EAppState) -> None:
    connected_before: Final = set(state.overlay_event_queues)
    overlay.goto(state)
    # Browsers only start the audio context after a user interaction. OBS doesn't have this restriction.
    overlay.page.mouse.click(1, 1)
    overlay.wait_for_function("window.overlayMixer.meters().connected", polling=100)
    deadline: Final = time.monotonic() + 5
    while not set(state.overlay_event_queues) - connected_before:
        assert time.monotonic() < deadline, "The overlay didn't connect to /overlay/events"
        time.sleep(0.05)


def _add_send(page: Page, strip_label: str, group: str) -> None:
    page.get_by_role("button", name=f"Add a send to {strip_label}").click()
    page.get_by_role("dialog", name=f"Add send · {strip_label}").get_by_role("button", name=group).click()


def _side_chained_compressor(page: Page, channel: str, label: str) -> str:
    """Adds a compressor to a strip, switches it on (threshold −40 dBFS, ratio 20, hard knee) and its side-chain on;
    its effect key."""
    strip: Final = page.locator(f'[data-strip-channel="{channel}"]')
    strip.get_by_role("button", name=f"Add an effect to {label}").click()
    page.get_by_role("dialog", name=f"Add effect · {label}").get_by_role("button", name="Compressor").click()
    settings: Final = page.get_by_role("dialog", name=f"Compressor · {label}")
    expect(settings).to_be_visible()
    settings.get_by_role("switch", name=f"Bypass Compressor of {label}").uncheck()
    settings.get_by_role("slider", name="Threshold").fill("-40")
    settings.get_by_role("slider", name="Ratio").fill("1000")
    settings.get_by_role("slider", name="Knee").fill("0")
    with page.expect_response(lambda response: response.url.endswith("/side-chain")):
        settings.get_by_role("switch", name="Side-chain").check()
    # The desk is swapped and the settings open again.
    expect(
        page.get_by_role("dialog", name=f"Compressor · {label}").get_by_role("switch", name="Side-chain")
    ).to_be_checked()
    page.get_by_role("dialog", name=f"Compressor · {label}").get_by_role("button", name="Close").click()
    key: Final = strip.locator('[data-effect-type="compressor"]').get_attribute("data-effect-key")
    assert key is not None
    return key


def test_sends_are_added_changed_and_removed_and_the_overlay_follows(
    page: Page, overlay: OverlayPage, e2e_state: E2EAppState
) -> None:
    _open_overlay(overlay, e2e_state)
    page.bring_to_front()
    page.goto("/admin/mixer")
    tts: Final = page.locator(f'[data-strip-channel="{_TTS}"]')
    expect(tts.get_by_test_id("send")).to_have_count(0)

    _add_send(page, "TTS", "Duck")
    settings: Final = page.get_by_role("dialog", name="Send · TTS")
    expect(settings).to_be_visible()
    expect(tts.get_by_test_id("send")).to_have_count(1)
    expect(tts.get_by_test_id("send").locator("[data-effect-state]")).to_have_text("Off")
    # Off by default: wired, but silent.
    overlay.wait_for_function(
        '(key) => JSON.stringify(window.overlayMixer.sends(key)) === \'[{"id":1,"group":"group-1","gain":0}]\'',
        arg=_TTS,
        polling=100,
    )
    assert_accessible(page)

    settings.get_by_role("switch", name="Send of TTS to Duck on").check()
    expect(tts.get_by_test_id("send").locator("[data-effect-state]")).to_have_text("On")
    settings.get_by_role("slider", name="Level").fill("-6")
    settings.get_by_label("Taken").select_option("post_fader")
    overlay.wait_for_function(
        "(key) => Math.abs(window.overlayMixer.sends(key)[0].gain - 10 ** (-6 / 20)) < 1e-3", arg=_TTS, polling=100
    )
    layer = load_mixer_state(e2e_state.database).layer(2)
    assert layer is not None
    assert layer.sends == (SendSettings(id=1, group_id=1, level_db=-6.0, is_on=True, tap=SendTap.POST_FADER),)

    # After the fader, the send follows the fader's volume, but not its mute.
    tts.get_by_role("button", name="Mute TTS").click()
    overlay.wait_for_function("(key) => window.overlayMixer.gain(key) === 0", arg=_TTS, polling=100)
    assert overlay.evaluate("(key) => window.overlayMixer.sends(key)[0].gain", _TTS) > 0.4

    tts.get_by_test_id("send-open").click()
    settings.get_by_test_id("send-remove").click()
    expect(tts.get_by_test_id("send")).to_have_count(0)
    overlay.wait_for_function("(key) => window.overlayMixer.sends(key).length === 0", arg=_TTS, polling=100)
    layer = load_mixer_state(e2e_state.database).layer(2)
    assert layer is not None and layer.sends == ()


def test_a_side_chained_compressor_ducks_a_strip_while_another_plays(
    page: Page, overlay: OverlayPage, e2e_state: E2EAppState
) -> None:
    _open_overlay(overlay, e2e_state)
    page.bring_to_front()
    page.goto("/admin/mixer")
    target: Final = _side_chained_compressor(page, _MUSIC, "Music")
    _add_send(page, "TTS", "Duck")
    page.get_by_role("dialog", name="Send · TTS").get_by_role("switch", name="Send of TTS to Duck on").check()
    page.get_by_role("dialog", name="Send · TTS").get_by_role("button", name="Close").click()
    duck: Final = page.locator(f'[data-strip-channel="{_DUCK}"]')
    duck.get_by_test_id("group-output").select_option(label="Music · Compressor")
    expect(page.locator(f'[data-strip-channel="{_DUCK}"]').get_by_test_id("group-output")).to_have_attribute(
        "data-output", target
    )
    overlay.wait_for_function(
        "([group, key]) => window.overlayMixer.groupOutput(group) === key", arg=[_DUCK, target], polling=100
    )
    overlay.wait_for_function("(key) => window.overlayMixer.activeLimiters().includes(key)", arg=target, polling=100)
    assert_accessible(page)

    # Music plays for 6 s; TTS (sent into Duck, which keys Music's compressor) for the first 1.5 s.
    music_id: Final = e2e_state.tts_audio_store.add(tone_wav(6.0, amplitude=0.5), keep_for_seconds=60)
    speech_id: Final = e2e_state.tts_audio_store.add(tone_wav(1.5, amplitude=0.5, frequency=660.0), keep_for_seconds=60)
    e2e_state.send_to_overlays(SoundboardEvent(clip_url=f"/overlay/tts/{music_id}.wav", volume=1.0))
    e2e_state.send_to_overlays(TtsEvent(tts_audio_url=f"/overlay/tts/{speech_id}.wav", volume=1.0))

    reduction: Final = f'[data-limiter-channel="{target}"] [data-limiter-meter="reduction"]'
    # While TTS plays, Music is ducked: its key at −6 dBFS is 34 dB over the threshold.
    page.wait_for_function(
        "(selector) => Number(document.querySelector(selector).dataset.reductionDb || 0) < -20",
        arg=reduction,
        polling=50,
    )
    # Once TTS stopped, Music is back (the release is 150 ms), while it still plays.
    page.wait_for_function(
        "(selector) => Number(document.querySelector(selector).dataset.reductionDb ?? -99) > -1",
        arg=reduction,
        polling=50,
        timeout=4_000,
    )
    level = page.locator(f'[data-level-meter="{_MUSIC}"]').get_attribute("data-peak-db")
    assert level is not None and level != "" and abs(float(level) + 6.0) < 1.5
    # The group isn't heard: its fader feeds the compressor, not the master.
    assert overlay.evaluate("(key) => window.overlayMixer.output(key)", _DUCK) is None


def test_routing_that_would_loop_is_grayed_out_and_groups_have_no_sends(page: Page, e2e_state: E2EAppState) -> None:
    page.goto("/admin/mixer")
    target: Final = _side_chained_compressor(page, _TTS, "TTS")
    duck: Final = page.locator(f'[data-strip-channel="{_DUCK}"]')
    expect(duck.get_by_test_id("send-add")).to_have_count(0)
    expect(page.locator('[data-strip-channel="master"]').get_by_test_id("send-add")).to_have_count(0)

    duck.get_by_test_id("group-output").select_option(label="TTS · Compressor")
    expect(page.locator(f'[data-strip-channel="{_DUCK}"]').get_by_test_id("group-output")).to_have_attribute(
        "data-output", target
    )

    # TTS can't send or go into Duck any more: Duck keys TTS's compressor.
    tts: Final = page.locator(f'[data-strip-channel="{_TTS}"]')
    tts.get_by_role("button", name="Add a send to TTS").click()
    menu: Final = page.get_by_role("dialog", name="Add send · TTS")
    expect(menu.get_by_role("button", name="Duck")).to_be_disabled()
    menu.get_by_role("button", name="Close").click()
    expect(tts.get_by_test_id("strip-output").locator('option[value="1"]')).to_be_disabled()
    # Music can.
    music: Final = page.locator(f'[data-strip-channel="{_MUSIC}"]')
    expect(music.get_by_test_id("strip-output").locator('option[value="1"]')).to_be_enabled()
    assert_accessible(page)

    # Switching the side-chain off sets Duck's output to "None".
    tts.locator('[data-effect-type="compressor"]').get_by_test_id("effect-open").click()
    with page.expect_response(lambda response: response.url.endswith("/side-chain")):
        page.get_by_role("dialog", name="Compressor · TTS").get_by_role("switch", name="Side-chain").uncheck()
    expect(page.locator(f'[data-strip-channel="{_DUCK}"]').get_by_test_id("group-output")).to_have_attribute(
        "data-output", OUTPUT_NONE
    )
    group = load_mixer_state(e2e_state.database).group(1)
    assert group is not None and group.output == OUTPUT_NONE
