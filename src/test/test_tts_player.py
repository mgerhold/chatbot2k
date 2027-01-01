"""Tests for the TTS playback queue: order, no overlap, pipelining and error handling.

The engine and the waiting are faked: every synthesis, overlay event and wait is written to
a log, so the tests can check exactly what happens in which order.
"""

import asyncio
from collections.abc import AsyncGenerator
from collections.abc import Callable
from contextlib import asynccontextmanager
from typing import Final
from typing import Optional
from typing import final
from typing import override

import pytest

from chatbot2k.constants import TTS_AUDIO_ROUTE_PREFIX
from chatbot2k.models.tts_event import TtsEvent
from chatbot2k.models.tts_event import TtsOverlayEvent
from chatbot2k.models.tts_event import TtsStopEvent
from chatbot2k.tts.audio_store import TtsAudioStore
from chatbot2k.tts.engine import TtsEngine
from chatbot2k.tts.language_detection import LanguageDetector
from chatbot2k.tts.player import TtsInvalidTextError
from chatbot2k.tts.player import TtsPlayer
from chatbot2k.tts.player import TtsPlayerSettings
from chatbot2k.tts.player import TtsQueueFullError
from chatbot2k.tts.player import TtsRequestInfo
from chatbot2k.tts.types import SynthesizedAudio
from chatbot2k.tts.types import TtsLanguage
from chatbot2k.tts.types import TtsOutcome

type LogEntry = tuple[str, object]

_SETTINGS: Final = TtsPlayerSettings(
    max_pending_requests=3,
    max_text_length=100,
    max_chunk_length=40,
    # Every sentence of the test texts becomes its own chunk.
    min_chunk_length=1,
    pause_between_chunks_seconds=0.25,
    pause_between_requests_seconds=1.0,
)


@final
class _FakeEngine(TtsEngine):
    """Each "audio" is the text itself and lasts 0.1 s per character."""

    def __init__(self, log: list[LogEntry], fail_on: frozenset[str] = frozenset()) -> None:
        self._log: Final = log
        self._fail_on: Final = fail_on
        self.languages: Final[list[TtsLanguage]] = []

    @override
    async def synthesize(self, text: str, language: TtsLanguage) -> SynthesizedAudio:
        self._log.append(("synthesize", text))
        self.languages.append(language)
        await asyncio.sleep(0)
        if text in self._fail_on:
            raise RuntimeError(f"cannot synthesize {text!r}")
        return SynthesizedAudio(wav=text.encode(), duration_seconds=len(text) / 10)


@final
class _FakeDetector(LanguageDetector):
    def __init__(self) -> None:
        self.calls: Final[list[str]] = []

    @override
    def detect(self, text: str) -> TtsLanguage:
        self.calls.append(text)
        return TtsLanguage.GERMAN


@final
class _Harness:
    def __init__(self, *, fail_on: frozenset[str] = frozenset(), sleep_gate: Optional[asyncio.Event] = None) -> None:
        self.log: Final[list[LogEntry]] = []
        self.store: Final = TtsAudioStore()
        self.engine: Final = _FakeEngine(self.log, fail_on)
        self.detector: Final = _FakeDetector()
        self.events: Final[list[TtsEvent]] = []
        self._sleep_gate: Final = sleep_gate
        self.player: Final = TtsPlayer(
            engine=self.engine,
            language_detector=self.detector,
            audio_store=self.store,
            publish=self._publish,
            settings=_SETTINGS,
            sleep=self._sleep,
        )

    async def _publish(self, event: TtsOverlayEvent) -> None:
        if isinstance(event, TtsStopEvent):
            self.log.append(("stop", ""))
            return
        self.events.append(event)
        audio_id = event.tts_audio_url.removeprefix(f"{TTS_AUDIO_ROUTE_PREFIX}/").removesuffix(".wav")
        wav = self.store.get(audio_id)
        assert wav is not None
        self.log.append(("play", wav.decode()))

    async def _sleep(self, seconds: float) -> None:
        self.log.append(("wait", round(seconds, 3)))
        if self._sleep_gate is not None:
            await self._sleep_gate.wait()
        await asyncio.sleep(0)

    def playback_log(self) -> list[LogEntry]:
        """What the audience hears: playback and waiting, without synthesis."""
        return [entry for entry in self.log if entry[0] != "synthesize"]

    @asynccontextmanager
    async def running(self) -> AsyncGenerator[None]:
        task: Final = asyncio.create_task(self.player.run())
        try:
            yield
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task


async def _wait_until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(2):
        while not condition():
            await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_texts_are_played_one_after_another_without_overlap() -> None:
    harness = _Harness()
    async with harness.running():
        first = harness.player.enqueue("Hello there.")
        second = harness.player.enqueue("Bye now.")
        assert await first.wait() == TtsOutcome.PLAYED
        assert await second.wait() == TtsOutcome.PLAYED

    # The second text only starts after the first one has played completely, plus a pause.
    assert harness.playback_log() == [
        ("play", "Hello there."),
        ("wait", 1.2),
        ("wait", 1.0),
        ("play", "Bye now."),
        ("wait", 0.8),
        ("wait", 1.0),
    ]


@pytest.mark.asyncio
async def test_long_texts_are_played_sentence_by_sentence() -> None:
    harness = _Harness()
    async with harness.running():
        request = harness.player.enqueue("One. Two!  Three?")
        assert await request.wait() == TtsOutcome.PLAYED

    assert harness.playback_log() == [
        ("play", "One."),
        ("wait", 0.4),
        ("wait", 0.25),
        ("play", "Two!"),
        ("wait", 0.4),
        ("wait", 0.25),
        ("play", "Three?"),
        ("wait", 0.6),
        ("wait", 1.0),
    ]


@pytest.mark.asyncio
async def test_the_next_sentence_is_synthesized_while_the_current_one_plays() -> None:
    gate = asyncio.Event()
    harness = _Harness(sleep_gate=gate)
    async with harness.running():
        request = harness.player.enqueue("One. Two.")
        # The first sentence is playing (the wait doesn't end until the gate opens) ...
        await _wait_until(lambda: ("wait", 0.4) in harness.log)
        # ... and the second one is synthesized in the meantime, but not played yet.
        await _wait_until(lambda: ("synthesize", "Two.") in harness.log)
        assert ("play", "Two.") not in harness.log
        gate.set()
        assert await request.wait() == TtsOutcome.PLAYED
    assert ("play", "Two.") in harness.log


@pytest.mark.asyncio
async def test_a_failing_text_does_not_stop_the_queue() -> None:
    harness = _Harness(fail_on=frozenset({"Broken."}))
    async with harness.running():
        broken = harness.player.enqueue("Broken.")
        fine = harness.player.enqueue("Fine.")
        assert await broken.wait() == TtsOutcome.FAILED
        assert await fine.wait() == TtsOutcome.PLAYED
    assert harness.playback_log()[0] == ("play", "Fine.")


@pytest.mark.asyncio
async def test_sentences_before_a_failure_are_still_played() -> None:
    harness = _Harness(fail_on=frozenset({"Broken."}))
    async with harness.running():
        request = harness.player.enqueue("Fine. Broken. Never.")
        assert await request.wait() == TtsOutcome.FAILED
    assert [entry for entry in harness.log if entry[0] == "play"] == [("play", "Fine.")]
    # Synthesis stops at the failing sentence.
    assert ("synthesize", "Never.") not in harness.log


@pytest.mark.asyncio
async def test_the_language_is_detected_once_per_text_unless_given() -> None:
    harness = _Harness()
    async with harness.running():
        detected = harness.player.enqueue("Eins. Zwei.")
        given = harness.player.enqueue("One.", language=TtsLanguage.ENGLISH)
        await detected.wait()
        await given.wait()
    assert harness.detector.calls == ["Eins. Zwei."]
    assert harness.engine.languages == [TtsLanguage.GERMAN, TtsLanguage.GERMAN, TtsLanguage.ENGLISH]


@pytest.mark.asyncio
async def test_events_point_to_the_stored_audio_and_clamp_the_volume() -> None:
    harness = _Harness()
    async with harness.running():
        await harness.player.enqueue("Loud.", volume=3.0).wait()
        await harness.player.enqueue("Quiet.", volume=-1.0).wait()
    assert [event.volume for event in harness.events] == [1.0, 0.0]
    for event in harness.events:
        assert event.tts_audio_url.startswith(f"{TTS_AUDIO_ROUTE_PREFIX}/")
        assert event.tts_audio_url.endswith(".wav")
    # The audio stays available for a while after playback, for late overlays.
    assert len(harness.store) == 2


def test_empty_and_too_long_texts_are_rejected() -> None:
    harness = _Harness()
    with pytest.raises(TtsInvalidTextError):
        harness.player.enqueue("   \n ")
    with pytest.raises(TtsInvalidTextError):
        harness.player.enqueue("x" * (_SETTINGS.max_text_length + 1))
    # Whitespace doesn't count towards the limit.
    request = harness.player.enqueue("  a  " + " " * 200 + " b ")
    assert request.text == "a b"


def test_a_full_queue_rejects_new_texts() -> None:
    harness = _Harness()
    for i in range(_SETTINGS.max_pending_requests):
        harness.player.enqueue(f"Text {i}.")
    assert harness.player.pending_request_count == _SETTINGS.max_pending_requests
    with pytest.raises(TtsQueueFullError):
        harness.player.enqueue("One too many.")


@pytest.mark.asyncio
async def test_a_preview_synthesizes_the_chunks_without_reading_them_out() -> None:
    harness = _Harness()

    preview = await harness.player.preview("First sentence. Second one.")

    assert preview.language == TtsLanguage.GERMAN
    assert preview.is_language_detected
    assert not preview.failed
    assert preview.chunk_texts == ["First sentence.", "Second one."]
    assert [chunk.text for chunk in preview.chunks] == preview.chunk_texts
    assert [chunk.duration_seconds for chunk in preview.chunks] == [1.5, 1.1]
    # The audio can be played from the store, but nothing went to the overlay or into the queue.
    for chunk in preview.chunks:
        audio_id = chunk.audio_url.removeprefix(f"{TTS_AUDIO_ROUTE_PREFIX}/").removesuffix(".wav")
        assert harness.store.get(audio_id) == chunk.text.encode()
    assert harness.events == []
    assert harness.player.pending_request_count == 0
    assert harness.engine.languages == [TtsLanguage.GERMAN, TtsLanguage.GERMAN]


@pytest.mark.asyncio
async def test_a_preview_takes_the_given_language_and_stops_at_a_failure() -> None:
    harness = _Harness(fail_on=frozenset({"Second one."}))

    preview = await harness.player.preview("First sentence. Second one. Third.", language=TtsLanguage.ENGLISH)

    assert preview.language == TtsLanguage.ENGLISH
    assert not preview.is_language_detected
    assert harness.detector.calls == []
    assert preview.failed
    assert [chunk.text for chunk in preview.chunks] == ["First sentence."]
    assert preview.chunk_texts == ["First sentence.", "Second one.", "Third."]


@pytest.mark.asyncio
async def test_a_preview_rejects_texts_like_the_queue() -> None:
    harness = _Harness()
    with pytest.raises(TtsInvalidTextError):
        await harness.player.preview(" ")
    with pytest.raises(TtsInvalidTextError):
        await harness.player.preview("x" * (_SETTINGS.max_text_length + 1))


@pytest.mark.asyncio
async def test_skip_stops_the_text_being_played_and_the_queue_goes_on() -> None:
    gate = asyncio.Event()
    harness = _Harness(sleep_gate=gate)
    async with harness.running():
        skipped = harness.player.enqueue("One. Two.")
        following = harness.player.enqueue("Next.")
        await _wait_until(lambda: ("wait", 0.4) in harness.log)
        assert harness.player.is_playing

        assert await harness.player.skip()

        assert skipped.outcome == TtsOutcome.SKIPPED
        assert not harness.player.is_playing
        assert ("stop", "") in harness.log
        gate.set()
        assert await following.wait() == TtsOutcome.PLAYED
    # The rest of the skipped text isn't played.
    assert ("play", "Two.") not in harness.log
    assert harness.playback_log().index(("stop", "")) < harness.playback_log().index(("play", "Next."))


@pytest.mark.asyncio
async def test_skip_without_a_text_being_played() -> None:
    harness = _Harness()
    async with harness.running():
        assert not await harness.player.skip()
    assert ("stop", "") not in harness.log


@pytest.mark.asyncio
async def test_turning_tts_off_skips_the_current_and_the_waiting_texts() -> None:
    gate = asyncio.Event()
    harness = _Harness(sleep_gate=gate)
    async with harness.running():
        playing = harness.player.enqueue("One. Two.")
        waiting = harness.player.enqueue("Waiting.")
        await _wait_until(lambda: ("wait", 0.4) in harness.log)

        await harness.player.set_enabled(False)

        assert not harness.player.is_enabled
        assert playing.outcome == TtsOutcome.SKIPPED
        assert waiting.outcome == TtsOutcome.SKIPPED
        assert ("stop", "") in harness.log
        # While TTS is off, texts aren't queued at all.
        assert harness.player.enqueue("While off.").outcome == TtsOutcome.SKIPPED
        assert harness.player.pending_request_count == 0
        gate.set()

        await harness.player.set_enabled(True)
        assert await harness.player.enqueue("Back on.").wait() == TtsOutcome.PLAYED
    played: Final = [entry for entry in harness.log if entry[0] == "play"]
    assert played == [("play", "One."), ("play", "Back on.")]


@pytest.mark.asyncio
async def test_a_player_can_start_turned_off() -> None:
    harness = _Harness()
    player: Final = TtsPlayer(
        engine=harness.engine,
        language_detector=harness.detector,
        audio_store=harness.store,
        publish=harness._publish,  # pyright: ignore[reportPrivateUsage]
        enabled=False,
    )
    assert not player.is_enabled
    assert player.enqueue("Hello.").outcome == TtsOutcome.SKIPPED


_INFO: Final = TtsRequestInfo(redemption_id="redemption-1", user_display_name="Alice", reward_title="Read my message")


@pytest.mark.asyncio
async def test_the_queue_state_shows_the_playing_the_waiting_and_the_recent_texts() -> None:
    gate = asyncio.Event()
    harness = _Harness(sleep_gate=gate)
    version: Final = harness.player.changes.version
    async with harness.running():
        playing = harness.player.enqueue("One. Two.", info=_INFO)
        waiting = harness.player.enqueue("Waiting.")
        assert harness.player.changes.version > version
        await _wait_until(lambda: ("wait", 0.4) in harness.log)

        state = harness.player.queue_state()
        assert state.is_enabled
        assert state.playing is playing
        assert playing.info == _INFO
        assert (playing.chunks_started, playing.chunk_count) == (1, 2)
        assert state.waiting == [waiting]
        assert state.recent == []
        assert harness.player.pending_request_count == 1

        gate.set()
        await waiting.wait()
        state = harness.player.queue_state()
        assert state.playing is None
        assert state.waiting == []
        # The newest first.
        assert state.recent == [waiting, playing]
        assert playing.finished_at is not None


@pytest.mark.asyncio
async def test_a_waiting_text_can_be_skipped_by_its_id() -> None:
    gate = asyncio.Event()
    harness = _Harness(sleep_gate=gate)
    async with harness.running():
        playing = harness.player.enqueue("One.")
        removed = harness.player.enqueue("Removed.")
        kept = harness.player.enqueue("Kept.")
        await _wait_until(lambda: ("wait", 0.4) in harness.log)

        assert await harness.player.skip(removed.id, by="Mod")

        assert removed.outcome == TtsOutcome.SKIPPED
        assert removed.skipped_by == "Mod"
        # The text being read out goes on, and nothing is stopped on the overlay.
        assert playing.outcome is None
        assert ("stop", "") not in harness.log
        assert harness.player.queue_state().waiting == [kept]
        gate.set()
        assert await kept.wait() == TtsOutcome.PLAYED
    assert ("play", "Removed.") not in harness.log


@pytest.mark.asyncio
async def test_skipping_by_id_does_not_hit_another_text() -> None:
    """A moderator hears the stream with a delay: by the time they skip a text, it may have ended."""
    gate = asyncio.Event()
    harness = _Harness(sleep_gate=gate)
    async with harness.running():
        first = harness.player.enqueue("First.")
        second = harness.player.enqueue("Second.")
        gate.set()
        await first.wait()
        gate.clear()
        await _wait_until(lambda: harness.player.queue_state().playing is second)

        assert not await harness.player.skip(first.id, by="Mod")

        assert second.outcome is None
        gate.set()
        assert await second.wait() == TtsOutcome.PLAYED


@pytest.mark.asyncio
async def test_the_playing_text_can_be_skipped_by_its_id() -> None:
    gate = asyncio.Event()
    harness = _Harness(sleep_gate=gate)
    async with harness.running():
        playing = harness.player.enqueue("One.")
        await _wait_until(lambda: ("wait", 0.4) in harness.log)

        assert await harness.player.skip(playing.id, by="Mod")

        assert playing.outcome == TtsOutcome.SKIPPED
        assert ("stop", "") in harness.log
        gate.set()


@pytest.mark.asyncio
async def test_removed_texts_free_their_place_in_the_queue() -> None:
    harness = _Harness()
    # Not running: the texts stay queued.
    requests = [harness.player.enqueue(f"Text {i}.") for i in range(_SETTINGS.max_pending_requests)]
    with pytest.raises(TtsQueueFullError):
        harness.player.enqueue("One too many.")

    assert await harness.player.skip(requests[0].id)

    assert harness.player.enqueue("Fits now.").outcome is None


@pytest.mark.asyncio
async def test_prepared_texts_are_cached_per_text_and_language_for_a_while() -> None:
    harness = _Harness()
    clock = [0.0]
    first: Final = await harness.player.prepare("Hello  there.", now=lambda: clock[0])
    again: Final = await harness.player.prepare("Hello there.", now=lambda: clock[0])
    assert again is first
    assert not first.failed
    synthesized = [entry for entry in harness.log if entry[0] == "synthesize"]
    assert len(synthesized) == 1

    # Another language is prepared on its own; an expired entry is synthesized again.
    await harness.player.prepare("Hello there.", language=TtsLanguage.ENGLISH, now=lambda: clock[0])
    clock[0] = 21 * 60.0
    later: Final = await harness.player.prepare("Hello there.", now=lambda: clock[0])
    assert later is not first
    synthesized = [entry for entry in harness.log if entry[0] == "synthesize"]
    assert len(synthesized) == 3


@pytest.mark.asyncio
async def test_a_failed_preparation_is_not_cached() -> None:
    harness = _Harness(fail_on=frozenset({"Broken."}))
    assert (await harness.player.prepare("Broken.")).failed
    assert (await harness.player.prepare("Broken.")).failed
    assert len([entry for entry in harness.log if entry[0] == "synthesize"]) == 2
