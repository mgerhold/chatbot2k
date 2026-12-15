"""Tests for the Supertonic engine.

The tests against the real model download it (about 385 MB) and take a few seconds, so they
only run when asked: `RUN_TTS_MODEL_TESTS=1 uv run pytest src/test/test_tts_engine.py`.
The model is kept in `TTS_MODEL_TEST_DIRECTORY` (default: data/tts/supertonic-3).
"""

import io
import os
import wave
from pathlib import Path

import numpy as np
import pytest

from chatbot2k.tts.engine import SupertonicEngine
from chatbot2k.tts.engine import encode_wav
from chatbot2k.tts.types import TtsLanguage

_RUN_MODEL_TESTS = os.getenv("RUN_TTS_MODEL_TESTS") == "1"


def _read_wav(data: bytes) -> tuple[int, int, int, bytes]:
    with wave.open(io.BytesIO(data), "rb") as wav_file:
        return (
            wav_file.getnchannels(),
            wav_file.getsampwidth(),
            wav_file.getframerate(),
            wav_file.readframes(wav_file.getnframes()),
        )


def test_encode_wav_writes_16_bit_mono_and_clips() -> None:
    samples = np.array([0.0, 0.5, -0.5, 2.0, -2.0], dtype=np.float32)
    channels, sample_width, sample_rate, frames = _read_wav(encode_wav(samples, 24_000))
    assert (channels, sample_width, sample_rate) == (1, 2, 24_000)
    assert np.frombuffer(frames, dtype="<i2").tolist() == [0, 16383, -16383, 32767, -32767]


@pytest.mark.skipif(not _RUN_MODEL_TESTS, reason="set RUN_TTS_MODEL_TESTS=1 to run tests against the real model")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "language"),
    [
        ("Hallo Chat, schön, dass ihr da seid!", TtsLanguage.GERMAN),
        ("Hello chat, nice to see you!", TtsLanguage.ENGLISH),
    ],
)
async def test_synthesizes_speech_with_the_real_model(text: str, language: TtsLanguage) -> None:
    directory = Path(os.getenv("TTS_MODEL_TEST_DIRECTORY", "data/tts/supertonic-3"))
    audio = await SupertonicEngine(directory).synthesize(text, language)
    channels, sample_width, sample_rate, frames = _read_wav(audio.wav)
    assert (channels, sample_width) == (1, 2)
    assert 1.0 < audio.duration_seconds < 10.0
    assert len(frames) / (sample_width * sample_rate) == pytest.approx(audio.duration_seconds, abs=0.01)
    # Not silence.
    assert np.abs(np.frombuffer(frames, dtype="<i2")).max() > 1000
