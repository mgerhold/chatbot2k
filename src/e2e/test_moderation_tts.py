"""End-to-end tests for the moderators' TTS queue (/moderation/tts): live updates, removing and skipping texts."""

import asyncio
from collections.abc import Callable
from typing import Final
from typing import final
from typing import override

from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.models.tts_event import TtsOverlayEvent
from chatbot2k.tts.engine import TtsEngine
from chatbot2k.tts.player import TtsPlayer
from chatbot2k.tts.player import TtsRequest
from chatbot2k.tts.player import TtsRequestInfo
from chatbot2k.tts.types import SynthesizedAudio
from chatbot2k.tts.types import TtsLanguage
from chatbot2k.tts.types import TtsOutcome
from e2e.helpers import assert_accessible
from e2e.server import E2EAppState
from test.tts_fakes import EnglishDetector

_ALICE: Final = TtsRequestInfo(redemption_id="redemption-1", user_display_name="Alice", reward_title="Read my message")


@final
class _SlowEngine(TtsEngine):
    """Every sentence "lasts" 30 seconds (the e2e player doesn't send audio to an overlay), so a text is read out for
    long enough to be skipped."""

    @override
    async def synthesize(self, text: str, language: TtsLanguage) -> SynthesizedAudio:
        return SynthesizedAudio(wav=b"", duration_seconds=30.0)


async def _no_overlay(event: TtsOverlayEvent) -> None:
    pass


def _in_server[T](state: E2EAppState, function: Callable[[], T]) -> T:
    """Runs the function in the server's event loop (the TTS player lives there)."""
    assert state.server_loop is not None

    async def run() -> T:
        return function()

    return asyncio.run_coroutine_threadsafe(run(), state.server_loop).result(timeout=5)


def _enqueue(state: E2EAppState, text: str) -> TtsRequest:
    return _in_server(state, lambda: state.tts_player.enqueue(text, info=_ALICE))


def test_texts_show_up_live_and_can_be_removed(page: Page, e2e_state: E2EAppState) -> None:
    page.goto("/moderation/tts")
    expect(page.get_by_role("heading", name="TTS queue", level=1)).to_be_visible()
    expect(page.get_by_text("No texts are waiting.")).to_be_visible()
    assert_accessible(page)

    # The player isn't running here: the text waits.
    request: Final = _enqueue(e2e_state, "Hello stream!")
    waiting = page.get_by_test_id("tts-waiting-item")
    expect(waiting).to_have_count(1)
    expect(waiting).to_contain_text("Alice")
    expect(waiting).to_contain_text("Hello stream!")
    assert_accessible(page)

    waiting.get_by_role("button", name="Remove").click()
    expect(page.get_by_role("status").filter(has_text="Skipped Alice's text.")).to_be_visible()
    expect(waiting).to_have_count(0)
    expect(page.get_by_test_id("tts-recent-item")).to_contain_text("Skipped by")
    assert request.outcome == TtsOutcome.SKIPPED


def test_the_text_being_read_out_can_be_skipped(page: Page, e2e_state: E2EAppState) -> None:
    e2e_state.tts_player = TtsPlayer(
        engine=_SlowEngine(),
        language_detector=EnglishDetector(),
        audio_store=e2e_state.tts_audio_store,
        publish=_no_overlay,
    )
    page.goto("/moderation/tts")
    expect(page.get_by_text("Nothing is being read out right now.")).to_be_visible()
    assert e2e_state.server_loop is not None
    running: Final = asyncio.run_coroutine_threadsafe(e2e_state.tts_player.run(), e2e_state.server_loop)
    try:
        request: Final = _enqueue(
            e2e_state,
            "Hello stream, this is a text that takes a while to read out.",
        )
        playing = page.get_by_test_id("tts-playing")
        expect(playing).to_contain_text("Alice")
        assert_accessible(page)

        playing.get_by_role("button", name="Skip").click()
        expect(page.get_by_role("status").filter(has_text="Skipped Alice's text.")).to_be_visible()
        expect(page.get_by_text("Nothing is being read out right now.")).to_be_visible()
        assert request.outcome == TtsOutcome.SKIPPED
    finally:
        running.cancel()


def test_tts_can_be_turned_off_on_the_page(page: Page, e2e_state: E2EAppState) -> None:
    page.goto("/moderation/tts")
    request: Final = _enqueue(e2e_state, "Hello stream!")
    expect(page.get_by_test_id("tts-waiting-item")).to_have_count(1)

    page.get_by_role("switch", name="Read texts out").uncheck()

    expect(page.get_by_role("status").filter(has_text="TTS is off.")).to_be_visible()
    expect(page.get_by_test_id("tts-waiting-item")).to_have_count(0)
    assert request.outcome == TtsOutcome.SKIPPED
    page.get_by_role("switch", name="Read texts out").check()
    expect(page.get_by_role("status").filter(has_text="TTS is on.")).to_be_visible()


def test_the_admin_workspace_has_its_own_live_page(page: Page, e2e_state: E2EAppState) -> None:
    # The broadcaster's page (#495): the admin navigation, the same live content and controls.
    page.goto("/admin/tts")
    expect(page.get_by_role("heading", name="TTS queue", level=1)).to_be_visible()
    expect(page.locator('nav[aria-label="Admin"]')).to_have_count(1)
    expect(page.locator('nav[aria-label="Moderation"]')).to_have_count(0)
    assert_accessible(page)

    _enqueue(e2e_state, "Hello admin!")
    waiting = page.get_by_test_id("tts-waiting-item")
    expect(waiting).to_contain_text("Hello admin!")

    waiting.get_by_role("button", name="Remove").click()
    expect(page.get_by_role("status").filter(has_text="Skipped Alice's text.")).to_be_visible()
    expect(waiting).to_have_count(0)
    expect(page).to_have_url("/admin/tts")
