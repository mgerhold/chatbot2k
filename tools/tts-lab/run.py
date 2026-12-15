#!/usr/bin/env python3
"""Runs the TTS engines and the language detection, then builds out/index.html.

Usage (from this folder):
    python3 run.py                      # all engines, pinned to CPUs 0-5, then the report
    python3 run.py --engines piper      # only some engines (others keep their old results)
    python3 run.py --report-only        # just rebuild the report from out/
    python3 run.py --cpus 0-3           # other CPU set (the server has 3 cores / 6 threads)
    python3 run.py --only supertonic/f2-s16-speed0.95 pocket/alba-both   # only these voices

Standard library only: each engine runs in its own uv-managed environment.
"""

import argparse
import html
import json
import os
import platform
import subprocess
import sys
import tomllib
from datetime import datetime
from pathlib import Path

LAB_DIR = Path(__file__).resolve().parent
ENGINES = ["piper", "pocket", "supertonic", "kokoro"]


def _cpu_count(cpus: str) -> int:
    count = 0
    for part in cpus.split(","):
        first, _, last = part.partition("-")
        count += int(last or first) - int(first) + 1
    return count


def run_engines(engines: list[str], cpus: str, out: Path, only: dict[str, list[str]]) -> None:
    env = {
        **os.environ,
        # Torch, ONNX Runtime and BLAS would otherwise size their thread pools by all host CPUs.
        "OMP_NUM_THREADS": str(_cpu_count(cpus)),
        "CUDA_VISIBLE_DEVICES": "",
        "HF_HUB_DISABLE_PROGRESS_BARS": "1",
    }
    for engine in engines:
        script = LAB_DIR / "engines" / f"{engine}_engine.py"
        command = ["taskset", "-c", cpus, "uv", "run", "--quiet", "--script", str(script), "--out", str(out)]
        if engine in only:
            command += ["--voices", *only[engine]]
        print(f"==> {engine}", flush=True)
        result = subprocess.run(command, env=env, cwd=LAB_DIR / "engines", check=False)
        if result.returncode != 0:
            print(f"==> {engine} failed with exit code {result.returncode}", file=sys.stderr)
    script = LAB_DIR / "engines" / "langdetect_engine.py"
    subprocess.run(["uv", "run", "--quiet", "--script", str(script), str(out)], env=env, check=False)


def _cpu_model() -> str:
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "unknown CPU"


def build_report(out: Path) -> Path:
    corpus = tomllib.loads((LAB_DIR / "corpus.toml").read_text(encoding="utf-8"))
    voices = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(out.glob("*/*/metrics.json"))]
    voices.sort(key=lambda v: (ENGINES.index(v["engine"]) if v["engine"] in ENGINES else 99, v["id"]))
    langdetect_file = out / "langdetect.json"
    langdetect = json.loads(langdetect_file.read_text(encoding="utf-8")) if langdetect_file.exists() else []

    data = {
        "generated": datetime.now().isoformat(timespec="minutes"),
        "host": f"{_cpu_model()}, {platform.node()}",
        "items": corpus["item"],
        "voices": voices,
        "langdetect": langdetect,
    }
    template = (LAB_DIR / "report_template.html").read_text(encoding="utf-8")
    # The data goes into a <script type="application/json"> element, so "</" must not appear in it.
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    page = template.replace("__DATA__", payload).replace("__TITLE__", html.escape("TTS lab"))
    target = out / "index.html"
    target.write_text(page, encoding="utf-8")
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--engines", nargs="*", default=ENGINES, choices=ENGINES)
    parser.add_argument("--cpus", default="0-5", help="CPU list for taskset (default: 0-5)")
    parser.add_argument("--out", type=Path, default=LAB_DIR / "out")
    parser.add_argument("--report-only", action="store_true")
    parser.add_argument("--only", nargs="*", default=[], metavar="ENGINE/VOICE", help="Only run these voices.")
    args = parser.parse_args()

    only: dict[str, list[str]] = {}
    for entry in args.only:
        engine, _, voice = entry.partition("/")
        only.setdefault(engine, []).append(voice)
    engines = [e for e in args.engines if not only or e in only]

    if not args.report_only:
        run_engines(engines, args.cpus, args.out.resolve(), only)
    target = build_report(args.out)
    print(f"\nReport: {target}")
    print(f"Open it via a local web server: python3 -m http.server -d {args.out} 8765  ->  http://localhost:8765/")


if __name__ == "__main__":
    main()
