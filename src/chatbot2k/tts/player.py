import asyncio
import logging
import time
from collections import deque
from collections.abc import Awaitable
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from typing import Final
from typing import Optional
from typing import final
from uuid import UUID
from uuid import uuid4

from chatbot2k.constants import TTS_AUDIO_ROUTE_PREFIX
from chatbot2k.models.tts_event import TtsEvent
from chatbot2k.models.tts_event import TtsOverlayEvent
from chatbot2k.models.tts_event import TtsStopEvent
from chatbot2k.tts.audio_store import TtsAudioStore
from chatbot2k.tts.engine import TtsEngine
from chatbot2k.tts.language_detection import LanguageDetector
from chatbot2k.tts.text_splitting import normalize_whitespace
from chatbot2k.tts.text_splitting import split_into_chunks
from chatbot2k.tts.types import SynthesizedAudio
from chatbot2k.tts.types import TtsLanguage
from chatbot2k.tts.types import TtsOutcome
from chatbot2k.utils.changes import ChangeSignal

logger: Final = logging.getLogger(__name__)


class TtsError(Exception):
    pass


@final
class TtsQueueFullError(TtsError):
    pass


@final
class TtsInvalidTextError(TtsError):
    pass


@final
@dataclass(frozen=True)
class TtsPlayerSettings:
    max_text_length: int = 500
    # Requests waiting to be read out (the one being read out doesn't count).
    max_pending_requests: int = 20
    max_chunk_length: int = 200
    min_chunk_length: int = 40
    pause_between_chunks_seconds: float = 0.25
    pause_between_requests_seconds: float = 1.0
    # How long the overlay can still fetch a piece of audio after it was announced.
    audio_retention_seconds: float = 60.0
    # How long the audio of a preview (see `TtsPlayer.preview`) can be played in the browser.
    preview_retention_seconds: float = 30 * 60.0
    # How many finished texts `TtsPlayer.queue_state` lists.
    recent_requests: int = 10
    # Texts prepared for scenes (`TtsPlayer.prepare`, #683): how many are kept, and for how long (less than the audio
    # is kept, so a cached text's audio can still be fetched).
    prepared_cache_size: int = 50
    prepared_cache_seconds: float = 20 * 60.0


@final
@dataclass(frozen=True)
class TtsRequestInfo:
    """Where a text comes from, for the moderators' view of the queue."""

    redemption_id: str
    user_display_name: str
    reward_title: str


@final
class TtsRequest:
    """A text waiting to be, or being, read out. `wait()` returns once it has been played (or failed)."""

    def __init__(
        self,
        text: str,
        language: Optional[TtsLanguage],
        volume: float,
        info: Optional[TtsRequestInfo] = None,
    ) -> None:
        self.id: Final[UUID] = uuid4()
        self.text: Final = text
        self.language: Final = language
        self.volume: Final = volume
        self.info: Final = info
        self.queued_at: Final = datetime.now(UTC)
        self._finished: Final = asyncio.Event()
        self._outcome: Optional[TtsOutcome] = None
        self.finished_at: Optional[datetime] = None
        # Who skipped it (see `TtsPlayer.skip`).
        self.skipped_by: Optional[str] = None
        # The chunks (sentences) the text is read out in: known once synthesis started.
        self.chunk_count: Optional[int] = None
        # How many chunks have started playing.
        self.chunks_started = 0

    @property
    def outcome(self) -> Optional[TtsOutcome]:
        """`None` while the request is still queued or being played."""
        return self._outcome

    async def wait(self) -> TtsOutcome:
        await self._finished.wait()
        if self._outcome is None:
            raise AssertionError("A finished TTS request must have an outcome.")
        return self._outcome

    def _finish(self, outcome: TtsOutcome) -> None:
        # E.g. skipped while its last chunk was being synthesized: the first outcome counts.
        if self._outcome is not None:
            return
        self._outcome = outcome
        self.finished_at = datetime.now(UTC)
        self._finished.set()


@final
@dataclass(frozen=True)
class TtsQueueState:
    """What the player does right now, for the moderators' view of the queue."""

    is_enabled: bool
    playing: Optional[TtsRequest]
    # In the order they will be read out (the next one may already be synthesized).
    waiting: list[TtsRequest]
    # The latest finished texts, the newest first.
    recent: list[TtsRequest]


@final
@dataclass(frozen=True)
class _Chunk:
    request: TtsRequest
    audio: SynthesizedAudio
    is_last: bool


@final
@dataclass(frozen=True)
class _RequestFailed:
    request: TtsRequest


@final
@dataclass(frozen=True)
class TtsPreviewChunk:
    text: str
    # Where the browser can play it (the overlay's audio route).
    audio_url: str
    duration_seconds: float


@final
@dataclass(frozen=True)
class TtsPreview:
    """How a text would be read out: the language and the chunks (sentences), with their audio."""

    language: TtsLanguage
    # Whether the language was detected, instead of given.
    is_language_detected: bool
    # The chunks that were synthesized. If `failed`, the chunks after these weren't.
    chunks: list[TtsPreviewChunk]
    # The chunks the text was split into, synthesized or not.
    chunk_texts: list[str]
    failed: bool


@final
class TtsPlayer:
    """
    Reads texts out on the overlay, one after another, never overlapping.

    Texts are split into chunks (sentences). Two tasks work in parallel: one synthesizes the
    chunks in order, the other announces each chunk to the overlay and then waits for as long
    as the chunk plays. Between them is a queue that holds at most one chunk, so the next
    chunk is synthesized while the current one plays, and playback can't get ahead of
    synthesis. Unlike soundboard clips, TTS audio therefore never overlaps with itself.

    The waiting is done here (from the audio's duration) instead of relying on the overlay,
    since there can be no overlay connected or several of them. The overlay additionally plays
    TTS audio in order, so network delays can't cause overlaps either.

    Moderators can skip the text being played or a waiting one (`skip`), and turn TTS off (`set_enabled`), which also
    drops the waiting texts. Skipped texts finish with `TtsOutcome.SKIPPED`, and so do texts queued while TTS is off.
    `queue_state` shows what happens, and `changes` tells when that changed.
    """

    def __init__(
        self,
        *,
        engine: TtsEngine,
        language_detector: LanguageDetector,
        audio_store: TtsAudioStore,
        publish: Callable[[TtsOverlayEvent], Awaitable[None]],
        settings: Optional[TtsPlayerSettings] = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        enabled: bool = True,
    ) -> None:
        self._engine: Final = engine
        self._language_detector: Final = language_detector
        self._audio_store: Final = audio_store
        self._publish: Final = publish
        self._settings: Final = settings or TtsPlayerSettings()
        self._sleep: Final = sleep
        # Unbounded: skipped requests stay in it until the synthesis gets to them; the limit counts `_active`.
        self._requests: Final = asyncio.Queue[TtsRequest]()
        # The requests that aren't finished yet, in order (including the one being played).
        self._active: Final[list[TtsRequest]] = []
        self._recent: Final = deque[TtsRequest](maxlen=self._settings.recent_requests)
        self.changes: Final = ChangeSignal()
        self._is_enabled = enabled
        # The request whose audio the overlay plays, from its first chunk until it is finished.
        self._playing: Optional[TtsRequest] = None
        # Waits while a chunk plays; cancelled to skip the rest of it.
        self._waiting_for_chunk: Optional[asyncio.Future[None]] = None
        # Prepared texts by (text, language), with when they were prepared (`prepare`).
        self._prepared: Final[dict[tuple[str, TtsLanguage], tuple[float, TtsPreview]]] = {}

    @property
    def is_enabled(self) -> bool:
        return self._is_enabled

    def queue_state(self) -> TtsQueueState:
        playing: Final = self._playing
        return TtsQueueState(
            is_enabled=self._is_enabled,
            playing=playing,
            waiting=[request for request in self._active if request is not playing],
            recent=list(reversed(self._recent)),
        )

    @property
    def is_playing(self) -> bool:
        """Whether a text is being read out right now (including the pauses between its chunks)."""
        return self._playing is not None

    async def set_enabled(self, enabled: bool) -> None:
        """Turns TTS on or off. Turning it off stops the text being played and drops the waiting ones: they finish
        with `TtsOutcome.SKIPPED`, like the texts queued while TTS is off."""
        self._is_enabled = enabled
        if enabled:
            self.changes.notify()
            return
        for request in list(self._active):
            if request is not self._playing:
                self._complete(request, TtsOutcome.SKIPPED)
        if not await self.skip():
            self.changes.notify()

    async def skip(self, request_id: Optional[UUID] = None, *, by: Optional[str] = None) -> bool:
        """
        Skips a text: it finishes with `TtsOutcome.SKIPPED`. Without `request_id`, the text being read out; with one,
        that text, whether it is being read out or waits. Returns `False` if there is no such text (anymore), e.g.
        because it has ended meanwhile: then nothing is skipped.
        """
        playing: Final = self._playing
        if request_id is None or (playing is not None and playing.id == request_id):
            if playing is None:
                return False
            playing.skipped_by = by
            self._complete(playing, TtsOutcome.SKIPPED)
            # Also if it is skipped between two of its chunks: the chunks still coming are dropped.
            self._playing = None
            if self._waiting_for_chunk is not None:
                self._waiting_for_chunk.cancel()
            await self._publish(TtsStopEvent())
            return True
        waiting: Final = next((request for request in self._active if request.id == request_id), None)
        if waiting is None:
            return False
        waiting.skipped_by = by
        # The synthesis and the playback drop it when they get to it.
        self._complete(waiting, TtsOutcome.SKIPPED)
        return True

    def _complete(self, request: TtsRequest, outcome: TtsOutcome) -> None:
        if request.outcome is not None:
            return
        request._finish(outcome)  # pyright: ignore[reportPrivateUsage]
        if request in self._active:
            self._active.remove(request)
        self._recent.append(request)
        self.changes.notify()

    def detect_language(self, text: str) -> TtsLanguage:
        """The language a text is read out in if `enqueue` doesn't get one."""
        return self._language_detector.detect(text)

    @property
    def pending_request_count(self) -> int:
        """The texts waiting to be read out (the one being read out doesn't count)."""
        return sum(request is not self._playing for request in self._active)

    def enqueue(
        self,
        text: str,
        *,
        language: Optional[TtsLanguage] = None,
        volume: float = 1.0,
        info: Optional[TtsRequestInfo] = None,
    ) -> TtsRequest:
        """
        Queues a text to be read out and returns immediately. Without a `language`, it is detected.

        Raises `TtsInvalidTextError` for empty or too long texts and `TtsQueueFullError` if too many
        texts are already waiting. While TTS is off, the request is finished (`TtsOutcome.SKIPPED`) right away.
        """
        request: Final = TtsRequest(self._normalized(text), language, max(0.0, min(1.0, volume)), info)
        if not self._is_enabled:
            request._finish(TtsOutcome.SKIPPED)  # pyright: ignore[reportPrivateUsage]
            return request
        if self.pending_request_count >= self._settings.max_pending_requests:
            raise TtsQueueFullError(f"There are already {self._settings.max_pending_requests} texts waiting.")
        self._requests.put_nowait(request)
        self._active.append(request)
        self.changes.notify()
        return request

    async def preview(self, text: str, *, language: Optional[TtsLanguage] = None) -> TtsPreview:
        """
        Synthesizes the text as it would be read out, without reading it out (e.g. for testing a reward script). The
        audio can be played from the audio store for a while.

        Raises `TtsInvalidTextError` like `enqueue`. Synthesis shares the engine with the texts read out on stream.
        """
        normalized: Final = self._normalized(text)
        chosen: Final = language or self._language_detector.detect(normalized)
        chunk_texts: Final = self._chunks(normalized)
        chunks: Final[list[TtsPreviewChunk]] = []
        failed = False
        for chunk in chunk_texts:
            try:
                audio = await self._engine.synthesize(chunk, chosen)
            except Exception:
                logger.exception("Failed to synthesize a TTS preview.")
                failed = True
                break
            audio_id = self._audio_store.add(audio.wav, keep_for_seconds=self._settings.preview_retention_seconds)
            chunks.append(
                TtsPreviewChunk(
                    text=chunk,
                    audio_url=f"{TTS_AUDIO_ROUTE_PREFIX}/{audio_id}.wav",
                    duration_seconds=audio.duration_seconds,
                )
            )
        return TtsPreview(
            language=chosen,
            is_language_detected=language is None,
            chunks=chunks,
            chunk_texts=chunk_texts,
            failed=failed,
        )

    @property
    def pause_between_chunks_ms(self) -> int:
        return round(self._settings.pause_between_chunks_seconds * 1000)

    async def prepare(
        self, text: str, *, language: Optional[TtsLanguage] = None, now: Callable[[], float] = time.monotonic
    ) -> TtsPreview:
        """Synthesizes a text ahead of time, to be played as part of a scene (`tts.prepare`, #683), like `preview`.
        The result is cached per text and language for a while, so the alert editor's previews, which run again after
        every change, don't synthesize the same text every time. A failed synthesis isn't cached. Raises
        `TtsInvalidTextError` like `enqueue`."""
        normalized: Final = self._normalized(text)
        chosen: Final = language or self._language_detector.detect(normalized)
        key: Final = (normalized, chosen)
        current: Final = now()
        for cached_key, (prepared_at, _) in list(self._prepared.items()):
            if current - prepared_at > self._settings.prepared_cache_seconds:
                del self._prepared[cached_key]
        cached: Final = self._prepared.get(key)
        if cached is not None:
            return cached[1]
        result: Final = await self.preview(normalized, language=chosen)
        if not result.failed:
            self._prepared[key] = (current, result)
            while len(self._prepared) > self._settings.prepared_cache_size:
                del self._prepared[next(iter(self._prepared))]
        return result

    def _normalized(self, text: str) -> str:
        normalized: Final = normalize_whitespace(text)
        if not normalized:
            raise TtsInvalidTextError("The text is empty.")
        if len(normalized) > self._settings.max_text_length:
            raise TtsInvalidTextError(f"The text is longer than {self._settings.max_text_length} characters.")
        return normalized

    def _chunks(self, text: str) -> list[str]:
        return split_into_chunks(
            text, max_chunk_length=self._settings.max_chunk_length, min_chunk_length=self._settings.min_chunk_length
        )

    async def run(self) -> None:
        """Processes the queue until cancelled."""
        ready: Final = asyncio.Queue[_Chunk | _RequestFailed](maxsize=1)
        async with asyncio.TaskGroup() as task_group:
            task_group.create_task(self._synthesize(ready))
            task_group.create_task(self._play(ready))

    async def _synthesize(self, ready: asyncio.Queue[_Chunk | _RequestFailed]) -> None:
        while True:
            request = await self._requests.get()
            if request.outcome is not None:
                # Skipped while waiting.
                continue
            try:
                language = request.language or self._language_detector.detect(request.text)
                chunks = self._chunks(request.text)
                request.chunk_count = len(chunks)
                for i, chunk in enumerate(chunks):
                    audio = await self._engine.synthesize(chunk, language)
                    if request.outcome is not None:
                        break
                    await ready.put(_Chunk(request, audio, is_last=i == len(chunks) - 1))
            except Exception:
                # One failing text must not stop the queue.
                logger.exception(f"Failed to synthesize TTS request {request.id}.")
                await ready.put(_RequestFailed(request))

    async def _play(self, ready: asyncio.Queue[_Chunk | _RequestFailed]) -> None:
        while True:
            item = await ready.get()
            match item:
                case _RequestFailed(request=request):
                    if self._playing is request:
                        self._playing = None
                    self._complete(request, TtsOutcome.FAILED)
                case _Chunk(request=request, audio=audio, is_last=is_last):
                    if request.outcome is not None:
                        # Skipped: the rest of it isn't played.
                        continue
                    self._playing = request
                    request.chunks_started += 1
                    self.changes.notify()
                    audio_id = self._audio_store.add(
                        audio.wav,
                        keep_for_seconds=audio.duration_seconds + self._settings.audio_retention_seconds,
                    )
                    await self._publish(
                        TtsEvent(tts_audio_url=f"{TTS_AUDIO_ROUTE_PREFIX}/{audio_id}.wav", volume=request.volume)
                    )
                    await self._wait_while_playing(audio.duration_seconds)
                    if request.outcome is not None:
                        self._playing = None
                        await self._sleep(self._settings.pause_between_requests_seconds)
                    elif is_last:
                        self._playing = None
                        self._complete(request, TtsOutcome.PLAYED)
                        await self._sleep(self._settings.pause_between_requests_seconds)
                    else:
                        await self._sleep(self._settings.pause_between_chunks_seconds)

    async def _wait_while_playing(self, seconds: float) -> None:
        """Waits for as long as a chunk plays, or until it is skipped."""
        waiting: Final = asyncio.ensure_future(self._sleep(seconds))
        self._waiting_for_chunk = waiting
        try:
            # Unlike awaiting it, this doesn't raise when `skip` cancels the waiting.
            await asyncio.wait([waiting])
        finally:
            self._waiting_for_chunk = None
            waiting.cancel()
