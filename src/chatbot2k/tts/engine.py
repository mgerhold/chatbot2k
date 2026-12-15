import asyncio
import io
import logging
import threading
import wave
from abc import ABC
from abc import abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from typing import Final
from typing import Optional
from typing import final
from typing import override

import numpy as np
import numpy.typing as npt

from chatbot2k.tts.types import SynthesizedAudio
from chatbot2k.tts.types import TtsLanguage

logger: Final = logging.getLogger(__name__)


class TtsEngine(ABC):
    @abstractmethod
    async def synthesize(self, text: str, language: TtsLanguage) -> SynthesizedAudio: ...


@final
@dataclass(frozen=True)
class SupertonicSettings:
    """The settings chosen in the investigation (tools/tts-lab/FINDINGS.md)."""

    voice: str = "F2"
    total_steps: int = 16
    speed: float = 0.95
    # More threads were slower on the production server (shared VPS) and would compete with the bot.
    threads: int = 2


@final
class SupertonicEngine(TtsEngine):
    """
    Supertonic 3 via ONNX Runtime, running in a worker thread.

    The model (about 385 MB) is loaded on first use and downloaded into `model_directory` if it
    isn't there yet. The `supertonic` package pins the model revision, so the model only
    changes with a (locked) package update.
    """

    def __init__(self, model_directory: Path, settings: Optional[SupertonicSettings] = None) -> None:
        self._model_directory: Final = model_directory
        self._settings: Final = settings or SupertonicSettings()
        # Only one synthesis at a time: the thread budget is meant for the whole engine.
        self._lock: Final = threading.Lock()
        self._tts: Optional[Any] = None
        self._style: Optional[Any] = None

    @override
    async def synthesize(self, text: str, language: TtsLanguage) -> SynthesizedAudio:
        return await asyncio.to_thread(self._synthesize_blocking, text, language)

    def _synthesize_blocking(self, text: str, language: TtsLanguage) -> SynthesizedAudio:
        with self._lock:
            tts, style = self._load()
            # The `supertonic` package has no type annotations.
            wav, _ = tts.synthesize(  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]
                text,
                style,
                total_steps=self._settings.total_steps,
                speed=self._settings.speed,
                lang=language.value,
            )
            sample_rate = int(tts.sample_rate)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        samples: Final[npt.NDArray[np.float32]] = np.asarray(wav, dtype=np.float32).reshape(-1)
        return SynthesizedAudio(
            wav=encode_wav(samples, sample_rate),
            duration_seconds=len(samples) / sample_rate,
        )

    def _load(self) -> tuple[Any, Any]:
        if self._tts is None or self._style is None:
            from supertonic import TTS  # pyright: ignore[reportMissingTypeStubs]

            logger.info(f"Loading the TTS model from {self._model_directory} (downloading it if needed)...")
            self._model_directory.mkdir(parents=True, exist_ok=True)
            self._tts = TTS(
                model="supertonic-3",
                model_dir=self._model_directory,
                auto_download=True,
                intra_op_num_threads=self._settings.threads,
                inter_op_num_threads=1,
            )
            self._style = self._tts.get_voice_style(self._settings.voice)  # pyright: ignore[reportUnknownMemberType]
            logger.info("TTS model loaded.")
        return self._tts, self._style


def encode_wav(samples: npt.NDArray[np.float32], sample_rate: int) -> bytes:
    """Encodes mono samples in [-1, 1] as a 16-bit PCM WAV file."""
    pcm: Final = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2")
    buffer: Final = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(pcm.tobytes())
    return buffer.getvalue()
