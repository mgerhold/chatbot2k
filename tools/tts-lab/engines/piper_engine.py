# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["piper-tts>=1.3", "numpy"]
# ///
"""Piper (https://github.com/OHF-Voice/piper1-gpl): one small ONNX model per voice and language."""

import re

import numpy as np
from _common import Synth
from _common import VoiceSpec
from _common import download
from _common import models_dir
from _common import run_engine

BASE_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0"

# (voice id, language, path in the piper-voices repository)
VOICES = [
    ("en_US-lessac-high", "en", "en/en_US/lessac/high"),
    ("en_US-ryan-high", "en", "en/en_US/ryan/high"),
    ("en_GB-cori-high", "en", "en/en_GB/cori/high"),
    ("de_DE-thorsten-high", "de", "de/de_DE/thorsten/high"),
    ("de_DE-thorsten-medium", "de", "de/de_DE/thorsten/medium"),
    ("de_DE-kerstin-low", "de", "de/de_DE/kerstin/low"),
]


def _license_from_model_card(card: str) -> str:
    match = re.search(r"license[^:\n]*:\s*(.+)", card, re.IGNORECASE)
    return f"Voice dataset license (model card): {match.group(1).strip()}" if match else "License: see MODEL_CARD"


def _voice(voice_id: str, lang: str, path: str) -> VoiceSpec:
    target_dir = models_dir("piper") / voice_id
    model = download(f"{BASE_URL}/{path}/{voice_id}.onnx", target_dir / f"{voice_id}.onnx")
    download(f"{BASE_URL}/{path}/{voice_id}.onnx.json", target_dir / f"{voice_id}.onnx.json")
    card = download(f"{BASE_URL}/{path}/MODEL_CARD", target_dir / "MODEL_CARD").read_text(encoding="utf-8")

    def load() -> Synth:
        from piper_tts import PiperVoice

        voice = PiperVoice.load(model)

        def synth(text: str, _lang: str) -> tuple[np.ndarray, int]:
            chunks = list(voice.synthesize(text))
            audio = np.concatenate([chunk.audio_float_array for chunk in chunks])
            return audio, chunks[0].sample_rate

        return synth

    return VoiceSpec(voice_id, f"Piper {voice_id}", (lang,), load, _license_from_model_card(card))


if __name__ == "__main__":
    run_engine(
        "piper",
        "Piper",
        [_voice(*v) for v in VOICES],
        notes="Engine: GPL-3.0 (piper1-gpl). Run it as a separate process to keep it apart from the MIT bot code.",
    )
