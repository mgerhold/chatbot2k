"""Shared runner for the engine scripts (standard library + numpy only).

Each engine script describes its voices as `VoiceSpec`s and calls `run_engine()`.
The runner loads each voice, warms it up, synthesizes every corpus item in the
voice's languages and writes WAV files plus a `metrics.json` for the report.
"""

import argparse
import json
import os
import resource
import subprocess
import sys
import time
import tomllib
import wave
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np

# synth(text, lang) -> (mono float32 samples in [-1, 1], sample rate)
type Synth = Callable[[str, str], tuple[np.ndarray, int]]

LAB_DIR = Path(__file__).resolve().parent.parent
MODELS_DIR = LAB_DIR / "models"
WARMUP_TEXT = {"en": "This is a warm-up sentence.", "de": "Das ist ein Satz zum Aufwärmen."}


@dataclass(frozen=True)
class VoiceSpec:
    id: str
    label: str
    languages: tuple[str, ...]
    # Loads the model(s) and returns the synth function. Its duration is reported as load time.
    load: Callable[[], Synth]
    # Shown in the report, e.g. the license of this voice.
    notes: str = ""


def models_dir(engine: str) -> Path:
    path = MODELS_DIR / engine
    path.mkdir(parents=True, exist_ok=True)
    return path


def download(url: str, target: Path) -> Path:
    """Downloads `url` to `target` unless it is already there."""
    import urllib.request

    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        print(f"  downloading {url}", flush=True)
        tmp = target.with_suffix(target.suffix + ".part")
        urllib.request.urlretrieve(url, tmp)
        tmp.rename(target)
    return target


def directory_size(path: Path) -> int:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file() and not f.is_symlink())


def _write_wav(path: Path, samples: np.ndarray, sample_rate: int) -> None:
    samples = np.clip(np.asarray(samples, dtype=np.float32).reshape(-1), -1.0, 1.0)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes((samples * 32767).astype("<i2").tobytes())


def _peak_rss_mib() -> float:
    # ru_maxrss is in KiB on Linux.
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def run_engine(engine: str, title: str, voices: list[VoiceSpec], notes: str = "") -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--corpus", type=Path, default=LAB_DIR / "corpus.toml")
    parser.add_argument("--out", type=Path, default=LAB_DIR / "out")
    parser.add_argument("--voices", nargs="*", help="Only run these voice ids.")
    parser.add_argument("--list", action="store_true", help="Print the voice ids and exit.")
    args = parser.parse_args()

    if args.list:
        for voice in voices:
            print(voice.id)
        return

    selected = [v for v in voices if not args.voices or v.id in args.voices]
    if len(selected) > 1:
        # One process per voice, so that the peak memory belongs to that voice alone.
        for voice in selected:
            command = [sys.executable, sys.argv[0], "--corpus", str(args.corpus), "--out", str(args.out)]
            subprocess.run([*command, "--voices", voice.id], check=False)
        return
    if not selected:
        sys.exit(f"[{engine}] no such voice: {args.voices}")
    _run_voice(engine, title, notes, selected[0], args.corpus, args.out)


def _run_voice(engine: str, title: str, notes: str, voice: VoiceSpec, corpus: Path, out: Path) -> None:
    items = tomllib.loads(corpus.read_text(encoding="utf-8"))["item"]
    voice_dir = out / engine / voice.id
    voice_dir.mkdir(parents=True, exist_ok=True)
    print(f"[{engine}] {voice.label}", flush=True)

    start = time.perf_counter()
    synth = voice.load()
    load_seconds = time.perf_counter() - start
    rss_after_load = _peak_rss_mib()

    # The first call is often much slower (lazy initialization), so it isn't measured.
    start = time.perf_counter()
    synth(WARMUP_TEXT[voice.languages[0]], voice.languages[0])
    warmup_seconds = time.perf_counter() - start

    samples_out: list[dict] = []
    for item in items:
        if item["lang"] not in voice.languages:
            continue
        start = time.perf_counter()
        try:
            audio, sample_rate = synth(item["text"], item["lang"])
        except Exception as error:  # Keep going: one bad sentence shouldn't hide the rest.
            print(f"  {item['id']}: FAILED: {error!r}", flush=True)
            samples_out.append({"id": item["id"], "error": repr(error)})
            continue
        seconds = time.perf_counter() - start
        duration = len(np.asarray(audio).reshape(-1)) / sample_rate
        _write_wav(voice_dir / f"{item['id']}.wav", audio, sample_rate)
        rtf = seconds / duration if duration else float("inf")
        print(f"  {item['id']}: {seconds:.2f}s for {duration:.2f}s audio (RTF {rtf:.2f})", flush=True)
        samples_out.append(
            {
                "id": item["id"],
                "file": f"{engine}/{voice.id}/{item['id']}.wav",
                "synth_seconds": seconds,
                "audio_seconds": duration,
                "rtf": rtf,
            }
        )

    metrics = {
        "engine": engine,
        "engine_title": title,
        "engine_notes": notes,
        "id": voice.id,
        "label": voice.label,
        "languages": list(voice.languages),
        "notes": voice.notes,
        "cpu_affinity": sorted(os.sched_getaffinity(0)),
        "load_seconds": load_seconds,
        "warmup_seconds": warmup_seconds,
        "peak_rss_after_load_mib": rss_after_load,
        "peak_rss_mib": _peak_rss_mib(),
        "python_env_bytes": directory_size(Path(sys.prefix)),
        "models_bytes": directory_size(models_dir(engine)),
        "samples": samples_out,
    }
    (voice_dir / "metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
