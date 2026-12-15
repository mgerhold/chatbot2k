# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["kokoro-onnx>=0.4", "numpy"]
# ///
"""Kokoro-82M (https://huggingface.co/hexgrad/Kokoro-82M) via kokoro-onnx.

Officially English only (there are no German voices).
"""

import numpy as np
from _common import Synth
from _common import VoiceSpec
from _common import download
from _common import models_dir
from _common import run_engine

RELEASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"

# (voice id, kokoro language code)
VOICES = [("af_heart", "en-us"), ("am_michael", "en-us"), ("bf_emma", "en-gb"), ("bm_george", "en-gb")]


def _voice(voice: str, kokoro_lang: str) -> VoiceSpec:
    def load() -> Synth:
        from kokoro_onnx import Kokoro

        directory = models_dir("kokoro")
        model = download(f"{RELEASE}/kokoro-v1.0.onnx", directory / "kokoro-v1.0.onnx")
        voices = download(f"{RELEASE}/voices-v1.0.bin", directory / "voices-v1.0.bin")
        kokoro = Kokoro(str(model), str(voices))

        def synth(text: str, _lang: str) -> tuple[np.ndarray, int]:
            return kokoro.create(text, voice=voice, lang=kokoro_lang)

        return synth

    return VoiceSpec(voice, f"Kokoro {voice}", ("en",), load)


if __name__ == "__main__":
    run_engine(
        "kokoro",
        "Kokoro-82M",
        [_voice(*v) for v in VOICES],
        notes="Apache-2.0. English only: would need a second engine (e.g. Piper) for German, with a different voice.",
    )
