# Text-to-speech: investigation (issue #283, step 1)

**Decision:** Supertonic 3 (Supertone), voice **F2**, **16 synthesis steps**, **speed 0.95**, running in its own
process limited to **2 CPU threads**. Fallback if Supertonic ever becomes unusable: Pocket TTS (Kyutai), voice "alba".

Investigated in December 2026. The test bench that produced every number below is in
[this folder](README.md) and can be re-run at any time.

## Requirements

- Runs on the production server, without a GPU and without per-use costs. External APIs were ruled out.
- English **and** German, since the chat mixes both.
- No slower than real time (synthesis time ≤ audio length) on the server.
- A license that allows using it on a (possibly monetized) stream.

## Production server

| | |
|---|---|
| CPU | AMD EPYC Milan VPS, 6 vCPUs (3 cores × 2 threads), AVX2, no AVX-512 |
| RAM | 15 GiB, about 11 GiB available, no swap |
| GPU | none |
| Disk | 384 GB free |
| Load | about 0.3; around 30 other containers share the machine |

## Candidates

Models that need a GPU or run slower than real time on a CPU (Chatterbox, Qwen3-TTS, XTTS-v2, F5-TTS)
were excluded up front; XTTS-v2 and F5-TTS also have non-commercial weights.

| Engine | Languages | License | Notes |
|---|---|---|---|
| [Piper](https://github.com/OHF-Voice/piper1-gpl) | one model per voice and language | engine GPL-3.0; voices vary: Thorsten, Kerstin (DE) and Cori (EN) are CC0 or public domain, Ryan (EN) is CC BY-NC-SA, Lessac (EN) uses a research license | fastest by far |
| [Pocket TTS](https://github.com/kyutai-labs/pocket-tts) (Kyutai) | one model per language; voices can be reused across languages | see the repository and model card | needs PyTorch (~1 GB environment), supports streaming |
| [Supertonic 3](https://huggingface.co/Supertone/supertonic-3) (Supertone) | one model for 31 languages, same voice in every language | code MIT, weights OpenRAIL-M | GitHub repository **archived** in September 2026; weights still on Hugging Face |
| [Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M) | English only (German only through community fine-tunes) | Apache-2.0 | English quality reference |

## Quality

One listener rated every sentence of the [test corpus](corpus.toml) from 1 to 5
(8 English and 8 German sentences per voice, partly in blind mode). With 8 ratings per language,
differences below about 0.3 are within noise.

| Voice | English | German | Overall |
|---|---|---|---|
| **Supertonic F2, 16 steps, speed 0.95** | **3.62** | **3.50** | **3.56** |
| Supertonic F2, 16 steps | 3.50 | 3.38 | 3.44 |
| Supertonic F2, 32 steps | 3.00 | 3.50 | 3.25 |
| Kokoro am_michael | 3.25 | – | 3.25 |
| Supertonic F2, 8 steps (default) | 2.75 | 3.25 | 3.00 |
| Pocket TTS, alba for both languages | 3.38 | 2.50 | 2.94 |
| Pocket TTS, george (EN) + juergen (DE) | 3.50 | 2.00 | 2.75 |
| Piper (best German voice: kerstin-low) | – | 2.00 | – |
| Piper (English voices) | 1.75–2.62 | – | – |

German is the weak spot of every small model: only Supertonic reaches about 3.5 there. Using one voice for both
languages also makes wrong language detection much less noticeable (see below).

## Speed on the server

Measured on the production server in a temporary container; the real-time factor (RTF) is
synthesis time ÷ audio length. Below 1 is faster than real time.

| Voice | RTF with 6 threads (mean / max) | RTF with 2 threads (mean / max) | Longest test sentence (10 s audio), 2 threads | Peak RAM |
|---|---|---|---|---|
| Supertonic F2, 8 steps | 0.46 / 0.81 | 0.33 / 0.56 | 2.6 s | 520 MiB |
| **Supertonic F2, 16 steps, speed 0.95** | 0.78 / 1.07 | **0.58 / 0.87** | 5.4 s | 520 MiB |
| Supertonic F2, 32 steps | 1.48 / 2.41 | 1.21 / 1.88 | 10.0 s | 520 MiB |
| Pocket TTS, alba | 0.44 / 0.47 | 0.40 / 0.48 | 3.3 s | 1.4 GiB |

- The server is 4–5 times slower than a current desktop CPU for Supertonic (about 1.7 times for Pocket TTS),
  so numbers measured on a desktop are not useful for this decision.
- **2 threads are faster than 6** on this shared VPS: more threads compete with each other and with the other
  services. Limiting TTS to 2 threads is faster and protects the bot and the other containers.
- 32 steps is slower than real time and therefore ruled out; 16 steps fits, with little headroom.
- Supertonic does not stream: the audio for a text is available once the whole text is synthesized.
  Synthesizing sentence by sentence lets playback start after the first sentence.
  Under load, 8 steps (RTF 0.33) is the fallback setting.
- Model files: about 385 MB. Python environment (ONNX Runtime): about 160 MB.

## Language detection

[Lingua](https://github.com/pemistahl/lingua-py) (Apache-2.0), restricted to English and German, in high
accuracy mode picks the right language for 25 of 29 test messages, including all full sentences. It fails
on messages that are not clearly one language:

- language-neutral chat words (`gg`, `LUL`) and `Moin!` come out as English,
- mostly English messages in German chat (`Bester Streamer, Prime Sub incoming!`) come out as English.

Falling back to a default language below a confidence threshold made the result worse (23 of 29 with
threshold 0.8 and German as the default), because short English messages then switched to German.
Since Supertonic uses the same voice in both languages, a wrong detection only affects pronunciation.

## License obligations (Supertonic weights, OpenRAIL-M)

Commercial use is allowed, subject to the use restrictions in Attachment A of the
[license](https://huggingface.co/Supertone/supertonic-3/blob/main/LICENSE). Two of them shape the implementation:

- **(e)** Generated content must be disclosed as machine generated. TTS on stream is obviously synthetic,
  but the TTS feature should still say so where it is offered (e.g. in its command or redeem description).
- **(f)** No defamation, disparagement or harassment. Moderation of the text to read out is therefore
  required, not optional. The license also requires passing these restrictions on to the users of the model.

Because the GitHub repository is archived, the model files should be pinned to a fixed revision and kept
in our own copy.

## Next steps (step 2 of the issue)

1. A TTS service that the bot can call internally (no public interface yet): synthesis, language detection
   and a playback queue that never overlaps itself, independent of the soundboard.
2. Expose it to the scripting engine, then build triggers (chat commands, channel point redeems) on top,
   with permissions, cooldowns, a maximum text length and moderation.
