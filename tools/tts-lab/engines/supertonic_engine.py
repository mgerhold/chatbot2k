# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["supertonic>=1.3", "numpy"]
# ///
"""Supertonic 3 by Supertone (https://github.com/supertone-inc/supertonic): one ONNX model, 31 languages."""

import os

import numpy as np
from _common import Synth
from _common import VoiceSpec
from _common import models_dir
from _common import run_engine

# (voice, synthesis steps, speed). The library defaults are 8 steps and speed 1.05;
# more steps should sound better at the cost of speed, a lower speed means slower speech.
DEFAULT_STEPS = 8
DEFAULT_SPEED = 1.05
VOICES = [
    ("F1", DEFAULT_STEPS, DEFAULT_SPEED),
    ("F2", DEFAULT_STEPS, DEFAULT_SPEED),
    ("M1", DEFAULT_STEPS, DEFAULT_SPEED),
    ("M2", DEFAULT_STEPS, DEFAULT_SPEED),
    ("F1", 16, DEFAULT_SPEED),
    ("F1", 32, DEFAULT_SPEED),
    ("F2", 16, DEFAULT_SPEED),
    ("F2", 32, DEFAULT_SPEED),
    ("F1", 16, 0.95),
    ("F2", 16, 0.95),
]


def _voice(name: str, steps: int, speed: float) -> VoiceSpec:
    def load() -> Synth:
        from supertonic import TTS

        threads = len(os.sched_getaffinity(0))
        tts = TTS(
            model="supertonic-3",
            model_dir=models_dir("supertonic") / "supertonic-3",
            intra_op_num_threads=threads,
        )
        style = tts.get_voice_style(name)

        def synth(text: str, lang: str) -> tuple[np.ndarray, int]:
            wav, _durations = tts.synthesize(text, style, total_steps=steps, speed=speed, lang=lang)
            return wav.reshape(-1), tts.sample_rate

        return synth

    voice_id = name.lower()
    label = f"Supertonic 3: voice {name}"
    # The default variants keep their old ids, so ratings given before stay attached to them.
    if (steps, speed) != (DEFAULT_STEPS, DEFAULT_SPEED):
        voice_id += f"-s{steps}" + ("" if speed == DEFAULT_SPEED else f"-speed{speed:g}")
        label += f", {steps} steps" + ("" if speed == DEFAULT_SPEED else f", speed {speed:g}")
    return VoiceSpec(voice_id, label + " (same voice for EN and DE)", ("en", "de"), load)


if __name__ == "__main__":
    run_engine(
        "supertonic",
        "Supertonic 3",
        [_voice(*v) for v in VOICES],
        notes=(
            "Code: MIT. Weights: BigScience OpenRAIL-M (commercial use allowed, with use restrictions such as "
            + "disclosing machine-generated content). The GitHub repository was archived in September 2026."
        ),
    )
