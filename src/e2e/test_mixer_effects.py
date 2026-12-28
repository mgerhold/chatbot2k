"""End-to-end tests for the effect chains of the mixer (#398): adding, reordering, switching on and removing effects on
the mixer page, with the overlay following live, and the limiters the migration carried over. The strips are a layer
"TTS" (TTS is routed to it) and the master."""

import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import Final

import pytest
from alembic import command
from alembic.config import Config
from playwright.sync_api import Locator
from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.config import DATABASE_FILE_ENV_VARIABLE
from chatbot2k.database.engine import Database
from chatbot2k.mixer import EchoSettings
from chatbot2k.mixer import EffectSettings
from chatbot2k.mixer import EffectType
from chatbot2k.mixer import EqSettings
from chatbot2k.mixer import LimiterSettings
from chatbot2k.mixer import load_mixer_state
from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.helpers import expect_htmx_settled
from e2e.overlay import OverlayPage
from e2e.server import E2EAppState

# (The database is fresh for each test, so the layer's ID is known.)
_TTS: Final = "layer-1"
_MIGRATIONS: Final = Path(__file__).resolve().parents[2] / "migrations"
# The revision before the effect chains (#398).
_BEFORE_CHAINS: Final = "b8e2f4a6c1d3"


def _open_overlay(overlay: OverlayPage, state: E2EAppState) -> None:
    connected_before: Final = set(state.overlay_event_queues)
    overlay.goto(state)
    # Browsers only start the audio context after a user interaction. OBS doesn't have this restriction.
    overlay.page.mouse.click(1, 1)
    overlay.wait_for_function("window.overlayMixer.contextState() === 'running'")
    overlay.wait_for_function("window.overlayMixer.meters().ready")
    deadline: Final = time.monotonic() + 5
    while not set(state.overlay_event_queues) - connected_before:
        assert time.monotonic() < deadline, "The overlay didn't connect to /overlay/events"
        time.sleep(0.05)


def _effects(state: E2EAppState, key: str) -> tuple[EffectSettings, ...]:
    strip: Final = load_mixer_state(state.database).strip(key)
    assert strip is not None, f"There is no strip {key}"
    return strip.effects


def _wait_until(state: E2EAppState, key: str, condition: Callable[[tuple[EffectSettings, ...]], bool]) -> None:
    deadline: Final = time.monotonic() + 5
    while not condition(_effects(state, key)):
        assert time.monotonic() < deadline, f"{key}: {_effects(state, key)}"
        time.sleep(0.05)


def _overlay_effects(overlay: OverlayPage, key: str, expected: list[tuple[int, str, bool]]) -> None:
    """Waits until the overlay's graph has these effects in this order: (ID, type, whether it processes)."""
    overlay.wait_for_function(
        """([key, expected]) => JSON.stringify(
            (window.overlayMixer.effects(key) || []).map((effect) => [effect.id, effect.type, effect.processes])
        ) === JSON.stringify(expected)""",
        arg=[key, [list(entry) for entry in expected]],
        polling=100,
    )


def _overlay_wiring(overlay: OverlayPage, key: str, expected: list[str]) -> None:
    overlay.wait_for_function(
        "([key, expected]) => JSON.stringify(window.overlayMixer.wiring(key)) === JSON.stringify(expected)",
        arg=[key, expected],
        polling=100,
    )


def _slot_keys(strip: Locator) -> list[str | None]:
    return [slot.get_attribute("data-effect-key") for slot in strip.get_by_test_id("effect").all()]


def _drag(page: Page, grip: Locator, target: Locator) -> None:
    """Drags a slot by its grip to the upper part of another slot."""
    grip.scroll_into_view_if_needed()
    start: Final = grip.bounding_box()
    end: Final = target.bounding_box()
    assert start is not None and end is not None
    page.mouse.move(start["x"] + start["width"] / 2, start["y"] + start["height"] / 2)
    page.mouse.down()
    page.mouse.move(end["x"] + end["width"] / 2, end["y"] + end["height"] * 0.25, steps=8)
    page.mouse.up()


def test_effects_are_added_switched_on_reordered_and_removed_live(
    page: Page, data: E2EData, e2e_state: E2EAppState
) -> None:
    assert f"layer-{data.add_layer('TTS', kinds=('tts',))}" == _TTS
    overlay: Final = OverlayPage(page.context.new_page())
    _open_overlay(overlay, e2e_state)
    page.bring_to_front()
    page.goto("/admin/mixer")
    strip: Final = page.locator(f'[data-strip-channel="{_TTS}"]')
    expect(strip.get_by_test_id("effect")).to_have_count(1)
    _overlay_effects(overlay, _TTS, [(1, "limiter", True)])

    # Add an echo: it goes before the limiter, bypassed, and its settings open.
    strip.get_by_role("button", name="Add an effect to TTS").click()
    menu: Final = page.get_by_role("dialog", name="Add effect · TTS")
    expect(menu).to_be_visible()
    menu.get_by_role("button", name="Echo").click()
    expect_htmx_settled(page)
    echo_settings: Final = page.get_by_role("dialog", name="Echo · TTS")
    expect(echo_settings).to_be_visible()
    expect(strip.get_by_test_id("effect")).to_have_count(2)
    assert _slot_keys(strip) == [f"{_TTS}/2", f"{_TTS}/1"]
    _overlay_effects(overlay, _TTS, [(2, "echo", False), (1, "limiter", True)])
    _overlay_wiring(overlay, _TTS, [f"{_TTS}/1"])
    assert_accessible(page)

    # Switch it on and change a setting: saved, and the overlay wires it in.
    echo_settings.get_by_role("switch", name="Bypass Echo of TTS").uncheck()
    echo_settings.get_by_role("slider", name="Mix").fill("60")
    _wait_until(e2e_state, _TTS, lambda effects: effects[0] == EchoSettings(id=2, is_bypassed=False, mix_percent=60.0))
    _overlay_effects(overlay, _TTS, [(2, "echo", True), (1, "limiter", True)])
    _overlay_wiring(overlay, _TTS, [f"{_TTS}/2", f"{_TTS}/1"])
    echo_slot: Final = strip.locator(f'[data-effect-key="{_TTS}/2"]')
    expect(echo_slot).to_have_attribute("data-enabled", "true")
    expect(echo_slot.get_by_role("button", name="Echo of TTS on")).to_have_attribute("aria-pressed", "true")
    page.keyboard.press("Escape")
    expect(echo_settings).to_be_hidden()

    # A second effect, then drag it above the echo.
    strip.get_by_role("button", name="Add an effect to TTS").click()
    menu.get_by_role("button", name="Reverb").click()
    expect_htmx_settled(page)
    reverb_settings: Final = page.get_by_role("dialog", name="Reverb · TTS")
    expect(reverb_settings).to_be_visible()
    page.keyboard.press("Escape")
    assert _slot_keys(strip) == [f"{_TTS}/2", f"{_TTS}/3", f"{_TTS}/1"]
    _drag(
        page,
        strip.locator(f'[data-effect-key="{_TTS}/3"]').get_by_test_id("effect-grip"),
        strip.locator(f'[data-effect-key="{_TTS}/2"]'),
    )
    assert _slot_keys(strip) == [f"{_TTS}/3", f"{_TTS}/2", f"{_TTS}/1"]
    _wait_until(e2e_state, _TTS, lambda effects: [effect.id for effect in effects] == [3, 2, 1])
    _overlay_effects(overlay, _TTS, [(3, "reverb", False), (2, "echo", True), (1, "limiter", True)])

    # The keyboard moves a slot, too: the limiter one up.
    limiter_grip: Final = strip.locator(f'[data-effect-key="{_TTS}/1"]').get_by_test_id("effect-grip")
    limiter_grip.focus()
    page.keyboard.press("ArrowUp")
    expect(limiter_grip).to_be_focused()
    assert _slot_keys(strip) == [f"{_TTS}/3", f"{_TTS}/1", f"{_TTS}/2"]
    _wait_until(e2e_state, _TTS, lambda effects: [effect.id for effect in effects] == [3, 1, 2])
    _overlay_wiring(overlay, _TTS, [f"{_TTS}/1", f"{_TTS}/2"])

    # Remove the echo (in its settings).
    echo_slot.get_by_role("button", name="Echo settings, TTS").click()
    echo_settings.get_by_role("button", name="Remove Echo").click()
    expect_htmx_settled(page)
    expect(strip.get_by_test_id("effect")).to_have_count(2)
    assert _slot_keys(strip) == [f"{_TTS}/3", f"{_TTS}/1"]
    _wait_until(e2e_state, _TTS, lambda effects: [effect.id for effect in effects] == [3, 1])
    _overlay_effects(overlay, _TTS, [(3, "reverb", False), (1, "limiter", True)])
    _overlay_wiring(overlay, _TTS, [f"{_TTS}/1"])


def test_every_effect_runs_on_the_overlay_when_switched_on(page: Page, e2e_state: E2EAppState) -> None:
    """Each type of effect, on the master: its settings work on the page, and the overlay builds and wires it (the
    reverb loads its impulse response)."""
    overlay: Final = OverlayPage(page.context.new_page())
    _open_overlay(overlay, e2e_state)
    page.bring_to_front()
    page.goto("/admin/mixer")
    master: Final = page.locator('[data-strip-channel="master"]')
    for effect_type in EffectType:
        if effect_type == EffectType.LIMITER:
            continue
        master.get_by_role("button", name="Add an effect to Master").click()
        page.get_by_role("dialog", name="Add effect · Master").get_by_role("button", name=_label(effect_type)).click()
        expect_htmx_settled(page)
        settings = page.get_by_role("dialog", name=f"{_label(effect_type)} · Master")
        expect(settings).to_be_visible()
        settings.get_by_role("switch", name=f"Bypass {_label(effect_type)} of Master").uncheck()
        page.keyboard.press("Escape")
    keys: Final = [f"master/{effect.id}" for effect in _effects(e2e_state, "master")[:-1]]
    _wait_until(e2e_state, "master", lambda effects: sum(not effect.is_bypassed for effect in effects) == len(keys))
    # (The master's limiter stays last, bypassed by itself.)
    _overlay_wiring(overlay, "master", [*keys, "master/1"])
    overlay.wait_for_function(
        "window.overlayMixer.effects('master').every((effect) => effect.processes || effect.type === 'limiter')"
    )


def _label(effect_type: EffectType) -> str:
    return {
        EffectType.EQ: "EQ",
        EffectType.ECHO: "Echo",
        EffectType.PAN: "Pan",
        EffectType.TELEPHONE: "Telephone",
        EffectType.DISTORTION: "Distortion",
        EffectType.REVERB: "Reverb",
        EffectType.COMPRESSOR: "Compressor",
        EffectType.BITCRUSHER: "Bitcrusher",
        EffectType.ROBOT: "Robot voice",
        EffectType.LIMITER: "Limiter",
    }[effect_type]


def test_frequencies_have_a_logarithmic_slider_and_can_be_typed(page: Page, e2e_state: E2EAppState) -> None:
    page.goto("/admin/mixer")
    master: Final = page.locator('[data-strip-channel="master"]')
    master.get_by_role("button", name="Add an effect to Master").click()
    page.get_by_role("dialog", name="Add effect · Master").get_by_role("button", name="EQ").click()
    expect_htmx_settled(page)
    settings: Final = page.get_by_role("dialog", name="EQ · Master")
    band: Final = settings.get_by_role("group", name="Band 2")
    frequency: Final = band.get_by_role("slider", name="Frequency")
    expect(frequency).to_have_attribute("aria-valuetext", "1000 Hz")
    # The middle of 20 Hz … 20 kHz on a logarithmic scale is about 632 Hz.
    frequency.fill("500")
    expect(frequency).to_have_attribute("aria-valuetext", "632 Hz")
    band.get_by_role("button", name="Edit frequency").click()
    field: Final = band.get_by_role("textbox", name="Frequency in Hz")
    field.fill("2500")
    field.press("Enter")
    expect(frequency).to_have_attribute("aria-valuetext", "2500 Hz")
    settings.get_by_role("group", name="High-pass").get_by_role("switch", name="On").check()
    _wait_until(
        e2e_state,
        "master",
        lambda effects: effects[0] == EqSettings(id=2, band_2_hz=2500.0, is_high_pass_on=True),
    )


def test_the_migration_carries_the_limiters_over(
    page: Page, e2e_state: E2EAppState, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A database from before #398 with limiters on: after the upgrade, the master and the layer have their limiter as
    a chain entry, with the same settings, on the page and on the overlay."""
    path: Final = tmp_path / "old.sqlite"
    monkeypatch.setenv(DATABASE_FILE_ENV_VARIABLE, str(path))
    config: Final = Config()
    config.set_main_option("script_location", str(_MIGRATIONS))
    command.upgrade(config, _BEFORE_CHAINS)
    connection: Final = sqlite3.connect(path)
    connection.execute(
        "INSERT INTO stagelayer (id, name, position, is_visible, volume, is_muted) VALUES (1, 'TTS', 0, 1, 1.0, 0)"
    )
    connection.executemany(
        """INSERT INTO limitersetting (channel, ceiling_db, release_ms, lookahead_ms, is_bypassed, output_gain_db)
        VALUES (?, ?, ?, ?, ?, ?)""",
        [("master", -9.0, 250.0, 4.0, 0, 1.5), ("layer-1", -6.0, 100.0, 5.0, 1, 0.0)],
    )
    connection.commit()
    connection.close()
    command.upgrade(config, "head")
    e2e_state.reset(Database(path))

    overlay: Final = OverlayPage(page.context.new_page())
    _open_overlay(overlay, e2e_state)
    page.bring_to_front()
    page.goto("/admin/mixer")

    master_limiter: Final = page.locator('[data-effect-key="master/1"]')
    expect(master_limiter).to_have_attribute("data-enabled", "true")
    master_limiter.get_by_role("button", name="Limiter settings, Master").click()
    settings: Final = page.get_by_role("dialog", name="Limiter · Master")
    expect(settings.get_by_role("slider", name="Ceiling")).to_have_attribute("aria-valuetext", "−9.0 dBFS")
    expect(settings.get_by_role("slider", name="Release")).to_have_attribute("aria-valuetext", "250 ms")
    expect(page.locator(f'[data-effect-key="{_TTS}/1"]')).to_have_attribute("data-enabled", "false")
    overlay.wait_for_function("window.overlayMixer.activeLimiters().includes('master/1')", polling=100)
    assert _effects(e2e_state, "master") == (
        LimiterSettings(
            id=1, is_bypassed=False, ceiling_db=-9.0, output_gain_db=1.5, release_ms=250.0, lookahead_ms=4.0
        ),
    )
