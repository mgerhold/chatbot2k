# TTS lab (issue #283)

The results and the decision are in [`FINDINGS.md`](FINDINGS.md).

A throwaway test bench for comparing self-hosted text-to-speech engines in English and German.
It is not part of the bot: every engine runs in its own uv-managed environment, so none of
these dependencies end up in `pyproject.toml` or the Docker image.

## Run

```bash
cd tools/tts-lab
python3 run.py                          # all engines (first run downloads ~2 GB), then the report
python3 -m http.server -d out 8765      # open http://localhost:8765/
```

Other options: `python3 run.py --help`. Engines are pinned to CPUs `0-5` with no GPU, the same
thread count as the production server, so the speed numbers are at least comparable to each other.

Change or add test sentences in [`corpus.toml`](corpus.toml) and run again.

### On the production server

The numbers in [`FINDINGS.md`](FINDINGS.md) were measured on the server in a
throwaway container, so nothing was installed on the host. Copy this folder (without `models/` and `out/`) to a
temporary directory, then run there:

```bash
docker run --rm -v "$PWD":/lab -w /lab -e UV_CACHE_DIR=/lab/.cache/uv python:3.12-slim sh -c \
  "pip install uv && python3 run.py --only supertonic/f2-s16-speed0.95 pocket/alba-both --cpus 0-1 --out out-2t"
```

All downloads (about 2 GB) end up in that directory; delete it afterwards.

## What is compared

| Engine | Script | Languages | Notes |
|---|---|---|---|
| Piper | `engines/piper_engine.py` | one voice per language | GPL-3.0 engine; voice licenses differ (see report) |
| Pocket TTS (Kyutai) | `engines/pocket_engine.py` | one model per language | voices can be reused across languages |
| Supertonic 3 | `engines/supertonic_engine.py` | one model, 31 languages | same voice in both languages; OpenRAIL-M weights |
| Kokoro-82M | `engines/kokoro_engine.py` | English only | quality reference for English |
| Lingua | `engines/langdetect_engine.py` | – | language detection EN vs. DE |

To add an engine, copy one of the scripts, describe its voices as `VoiceSpec`s and add its
name to `ENGINES` in `run.py`.

## The report

- **Summary**: load time, real-time factor, peak RAM, model and environment size, license notes, your ratings.
- **Listen**: every sentence by every voice. *Blind mode* hides and shuffles the voice names.
  Ratings (1–5 stars) are kept in the browser's local storage and can be exported as JSON.
- **Language detection**: Lingua's picks for the corpus and extra short chat messages, with an
  adjustable confidence threshold and fallback language.
