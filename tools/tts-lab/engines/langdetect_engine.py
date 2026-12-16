# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["lingua-language-detector>=2.0"]
# ///
"""Language detection with Lingua (Apache-2.0), restricted to English and German.

Writes out/langdetect.json for the report: per message the confidence for each
language, the pick, and how long detection took.
"""

import json
import sys
import time
import tomllib
from pathlib import Path

from lingua import Language
from lingua import LanguageDetectorBuilder

LAB_DIR = Path(__file__).resolve().parent.parent
CODES = {Language.ENGLISH: "en", Language.GERMAN: "de"}


def main() -> None:
    corpus = tomllib.loads((LAB_DIR / "corpus.toml").read_text(encoding="utf-8"))
    messages = [*corpus["item"], *corpus.get("detect", [])]
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else LAB_DIR / "out"
    out.mkdir(parents=True, exist_ok=True)

    detectors = {
        # Low accuracy mode needs much less memory and is said to be weaker on short texts only.
        "high": LanguageDetectorBuilder.from_languages(*CODES).with_preloaded_language_models().build(),
        "low": LanguageDetectorBuilder.from_languages(*CODES)
        .with_low_accuracy_mode()
        .with_preloaded_language_models()
        .build(),
    }
    rows = []
    for message in messages:
        row = {"text": message["text"], "expected": message["lang"]}
        for mode, detector in detectors.items():
            start = time.perf_counter()
            confidences = detector.compute_language_confidence_values(message["text"])
            elapsed = time.perf_counter() - start
            values = {CODES[c.language]: c.value for c in confidences}
            row[mode] = {
                "pick": max(values, key=values.get),
                "confidence": values,
                "ms": elapsed * 1000,
            }
        sections = detectors["high"].detect_multiple_languages_of(message["text"])
        row["sections"] = [
            {"lang": CODES[s.language], "text": message["text"][s.start_index : s.end_index]} for s in sections
        ]
        rows.append(row)
    (out / "langdetect.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[langdetect] wrote {out / 'langdetect.json'}")


if __name__ == "__main__":
    main()
