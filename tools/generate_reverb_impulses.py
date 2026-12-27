"""Generates the impulse responses of the mixer's reverb (#398): static/overlay/reverb/{room,hall,cave}.wav.

They are synthetic (no recordings, so no third-party rights): decaying noise, different in each stereo channel, with a
few early reflections, and highs that die away faster than lows (like air and walls do). The noise comes from a
seeded generator, so running this again gives the same files. They're small: 22.05 kHz, 16 bit, stereo (the overlay's
audio context resamples them).

    uv run python tools/generate_reverb_impulses.py
"""

import math
import random
import struct
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from typing import final

SAMPLE_RATE: Final = 22_050
OUTPUT_DIRECTORY: Final = Path(__file__).resolve().parents[1] / "static" / "overlay" / "reverb"


@final
@dataclass(frozen=True)
class Space:
    name: str
    # Seconds until the tail is 60 dB down.
    rt60: float
    # Length of the file in seconds.
    length: float
    # Early reflections: (delay in seconds, level).
    reflections: tuple[tuple[float, float], ...]
    # Cutoff of the tail's low-pass at the start and at the end (Hz): the highs die away first.
    start_cutoff_hz: float
    end_cutoff_hz: float
    # Silence before the tail starts (seconds).
    tail_delay: float


SPACES: Final = (
    Space(
        name="room",
        rt60=0.5,
        length=0.6,
        reflections=((0.004, 0.7), (0.009, 0.5), (0.013, 0.45), (0.019, 0.3)),
        start_cutoff_hz=9_000.0,
        end_cutoff_hz=2_500.0,
        tail_delay=0.006,
    ),
    Space(
        name="hall",
        rt60=2.2,
        length=2.4,
        reflections=((0.015, 0.6), (0.023, 0.5), (0.037, 0.45), (0.051, 0.35), (0.066, 0.3)),
        start_cutoff_hz=8_000.0,
        end_cutoff_hz=1_500.0,
        tail_delay=0.02,
    ),
    Space(
        name="cave",
        rt60=3.6,
        length=3.0,
        # Hard walls far apart: distinct echoes.
        reflections=((0.045, 0.8), (0.11, 0.6), (0.17, 0.5), (0.26, 0.4), (0.38, 0.3)),
        start_cutoff_hz=5_000.0,
        end_cutoff_hz=900.0,
        tail_delay=0.03,
    ),
)


def _channel(space: Space, generator: random.Random) -> list[float]:
    frames: Final = round(space.length * SAMPLE_RATE)
    samples: Final = [0.0] * frames
    # The tail: noise under an exponential decay (60 dB in rt60), through a low-pass that closes over time.
    filtered = 0.0
    tail_start: Final = round(space.tail_delay * SAMPLE_RATE)
    for i in range(tail_start, frames):
        t = (i - tail_start) / SAMPLE_RATE
        progress = i / frames
        cutoff = space.start_cutoff_hz * (space.end_cutoff_hz / space.start_cutoff_hz) ** progress
        coefficient = math.exp(-2.0 * math.pi * cutoff / SAMPLE_RATE)
        filtered = coefficient * filtered + (1.0 - coefficient) * generator.uniform(-1.0, 1.0)
        envelope = 10.0 ** (-3.0 * t / space.rt60)
        # A short fade-in, so the tail doesn't start with a click.
        fade_in = min(1.0, t / 0.005)
        samples[i] = filtered * envelope * fade_in * 2.0
    # Early reflections: single taps, slightly different per channel.
    for delay, level in space.reflections:
        index = round((delay + generator.uniform(-0.0015, 0.0015)) * SAMPLE_RATE)
        if 0 <= index < frames:
            samples[index] += level * (1.0 if generator.random() < 0.5 else -1.0)
    # The last 50 ms fade out, so the file doesn't end with a click.
    fade_frames: Final = round(0.05 * SAMPLE_RATE)
    for i in range(frames - fade_frames, frames):
        samples[i] *= (frames - i) / fade_frames
    return samples


def write_space(space: Space) -> Path:
    generator: Final = random.Random(f"chatbot2k-reverb-{space.name}")  # noqa: S311 # Not security-sensitive.
    left: Final = _channel(space, generator)
    right: Final = _channel(space, generator)
    peak: Final = max(max(abs(sample) for sample in left), max(abs(sample) for sample in right))
    scale: Final = 0.9 / peak
    path: Final = OUTPUT_DIRECTORY / f"{space.name}.wav"
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as file:
        file.setnchannels(2)
        file.setsampwidth(2)
        file.setframerate(SAMPLE_RATE)
        file.writeframes(
            b"".join(
                struct.pack("<hh", round(l_sample * scale * 32767), round(r_sample * scale * 32767))
                for l_sample, r_sample in zip(left, right, strict=True)
            )
        )
    return path


def main() -> None:
    for space in SPACES:
        path = write_space(space)
        print(f"Wrote {path} ({path.stat().st_size // 1024} KiB)")  # noqa: T201


if __name__ == "__main__":
    main()
