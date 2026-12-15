# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["pocket-tts", "torch", "numpy"]
#
# [tool.uv.sources]
# torch = { index = "pytorch-cpu" }
#
# [[tool.uv.index]]
# name = "pytorch-cpu"
# url = "https://download.pytorch.org/whl/cpu"
# explicit = true
# ///
"""Pocket TTS by Kyutai (https://github.com/kyutai-labs/pocket-tts): ~100M parameters, one model per language.

A bilingual voice loads the English and the German model, so its memory figure is what
a deployment that speaks both languages would need.
"""

import os

import numpy as np
from _common import Synth
from _common import VoiceSpec
from _common import models_dir
from _common import run_engine

# Keep the downloaded weights in the lab's models folder, so their size can be reported.
os.environ.setdefault("HF_HOME", str(models_dir("pocket") / "hf"))

MODEL_FOR_LANG = {"en": "english", "de": "german"}

# (voice id, label, {lang: predefined voice name})
VOICES = [
    ("alba-juergen", "alba (EN) + juergen (DE), the default voices", {"en": "alba", "de": "juergen"}),
    ("juergen-both", "juergen for both languages", {"en": "juergen", "de": "juergen"}),
    ("alba-both", "alba for both languages", {"en": "alba", "de": "alba"}),
    ("george-juergen", "george (EN) + juergen (DE)", {"en": "george", "de": "juergen"}),
]


def _voice(voice_id: str, label: str, names: dict[str, str]) -> VoiceSpec:
    def load() -> Synth:
        import torch
        from pocket_tts import TTSModel

        torch.set_num_threads(len(os.sched_getaffinity(0)))
        models = {}
        states = {}
        for lang, voice_name in names.items():
            models[lang] = TTSModel.load_model(language=MODEL_FOR_LANG[lang])
            states[lang] = models[lang].get_state_for_audio_prompt(voice_name)

        def synth(text: str, lang: str) -> tuple[np.ndarray, int]:
            with torch.no_grad():
                audio = models[lang].generate_audio(states[lang], text)
            return audio.numpy(), models[lang].sample_rate

        return synth

    return VoiceSpec(voice_id, f"Pocket TTS: {label}", ("en", "de"), load)


if __name__ == "__main__":
    run_engine(
        "pocket",
        "Pocket TTS (Kyutai)",
        [_voice(*v) for v in VOICES],
        notes=(
            "License: check kyutai-labs/pocket-tts (code) and the model card on Hugging Face (weights). "
            + "Voice cloning from your own recording is possible with the gated weights."
        ),
    )
