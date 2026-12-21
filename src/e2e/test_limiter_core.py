"""Tests for the limiter of the overlay's mixer (#386, static/overlay/mixer-worklet.js), rendered offline in Chromium.

Each test renders a known signal through the worklet in an `OfflineAudioContext` (no speakers, no timing) and checks
the samples that come out.
"""

import math
from typing import Any
from typing import Final

from playwright.sync_api import Page

from chatbot2k.utils.assets import asset_url

_SAMPLE_RATE: Final = 48_000

# Renders `signal(channel, i)` (`channels` channels, `seconds` long) through a limiter with `settings` and returns the
# input and output samples. Runs in the page.
_RENDER: Final = """
async ({ workletUrl, sampleRate, channels, seconds, settings, signal }) => {
  const frames = Math.round(sampleRate * seconds);
  const context = new OfflineAudioContext(channels, frames, sampleRate);
  await context.audioWorklet.addModule(workletUrl);
  const input = context.createBuffer(channels, frames, sampleRate);
  const generate = new Function("channel", "i", "sampleRate", `return ${signal};`);
  for (let channel = 0; channel < channels; channel++) {
    const data = input.getChannelData(channel);
    for (let i = 0; i < frames; i++) data[i] = generate(channel, i, sampleRate);
  }
  const source = context.createBufferSource();
  source.buffer = input;
  const limiter = new AudioWorkletNode(context, "limiter", {
    processorOptions: { settings },
    outputChannelCount: [channels],
  });
  source.connect(limiter);
  limiter.connect(context.destination);
  source.start();
  const output = await context.startRendering();
  const result = { input: [], output: [] };
  for (let channel = 0; channel < channels; channel++) {
    result.input.push(Array.from(input.getChannelData(channel)));
    result.output.push(Array.from(output.getChannelData(channel)));
  }
  return result;
}
"""


def _render(
    page: Page, *, signal: str, settings: dict[str, Any], channels: int = 1, seconds: float = 0.5
) -> tuple[list[list[float]], list[list[float]]]:
    # Any page of the server: the worklet needs a secure context (localhost is one) and the same origin.
    page.goto("/static/css/app.css")
    result: Final = page.evaluate(
        _RENDER,
        {
            "workletUrl": asset_url("overlay/mixer-worklet.js"),
            "sampleRate": _SAMPLE_RATE,
            "channels": channels,
            "seconds": seconds,
            "settings": settings,
            "signal": signal,
        },
    )
    return result["input"], result["output"]


def _amplitude(db: float) -> float:
    return 10 ** (db / 20)


def _harmonic_distortion(samples: list[float], frequency: float) -> float:
    """Total harmonic distortion (2nd to 10th harmonic, relative to the fundamental) of a whole number of periods."""

    def magnitude(f: float) -> float:
        real = sum(sample * math.cos(2 * math.pi * f * i / _SAMPLE_RATE) for i, sample in enumerate(samples))
        imaginary = sum(sample * math.sin(2 * math.pi * f * i / _SAMPLE_RATE) for i, sample in enumerate(samples))
        return math.hypot(real, imaginary)

    fundamental: Final = magnitude(frequency)
    harmonics: Final = [magnitude(frequency * n) for n in range(2, 11)]
    return math.sqrt(sum(h * h for h in harmonics)) / fundamental


def test_a_loud_sine_comes_out_at_the_ceiling_without_distortion(page: Page) -> None:
    # A 1 kHz sine at 0 dBFS into a limiter at −6 dBFS.
    _, output = _render(
        page,
        signal="Math.sin(2 * Math.PI * 1000 * i / sampleRate)",
        settings={"enabled": True, "ceilingDb": -6.0},
    )

    # After the lookahead and the attack (well within 50 ms): steady state, 0.4 s = 400 whole periods.
    steady: Final = output[0][int(0.05 * _SAMPLE_RATE) : int(0.45 * _SAMPLE_RATE)]
    ceiling: Final = _amplitude(-6.0)
    assert max(abs(sample) for sample in output[0]) <= ceiling + 1e-6
    assert max(abs(sample) for sample in steady) > ceiling * 0.99
    assert _harmonic_distortion(steady[:4800], 1000.0) < 0.001  # Below −60 dB.


def test_below_the_ceiling_the_sound_passes_unchanged_but_delayed(page: Page) -> None:
    # Noise peaking at −12 dBFS, a 2 ms lookahead.
    signal, output = _render(
        page,
        signal="0.25 * Math.sin(i * 12.9898 + channel) * Math.cos(i * 0.731)",
        settings={"enabled": True, "ceilingDb": -1.0, "lookaheadMs": 2.0},
        seconds=0.2,
    )

    delay: Final = round(0.002 * _SAMPLE_RATE)
    assert all(abs(sample) < 1e-9 for sample in output[0][:delay])
    for i in range(delay, len(output[0])):
        assert abs(output[0][i] - signal[0][i - delay]) < 1e-6, i


def test_the_input_gain_drives_quiet_sounds_up_to_the_ceiling(page: Page) -> None:
    # A sine at −12 dBFS with +12 dB input gain: 0 dBFS into a limiter at −3 dBFS.
    _, output = _render(
        page,
        signal="0.25 * Math.sin(2 * Math.PI * 500 * i / sampleRate)",
        settings={"enabled": True, "ceilingDb": -3.0, "inputGainDb": 12.0},
    )

    steady: Final = output[0][int(0.05 * _SAMPLE_RATE) :]
    assert abs(max(abs(sample) for sample in steady) - _amplitude(-3.0)) < 0.005


def test_both_channels_get_the_same_gain(page: Page) -> None:
    # Loud on the left (0 dBFS), quiet on the right (−20 dBFS): the right channel is turned down just as much, so
    # the balance between them stays.
    signal, output = _render(
        page,
        signal="(channel === 0 ? 1.0 : 0.1) * Math.sin(2 * Math.PI * 440 * i / sampleRate)",
        settings={"enabled": True, "ceilingDb": -6.0},
        channels=2,
    )

    delay: Final = round(0.005 * _SAMPLE_RATE)
    checked = 0
    for i in range(int(0.05 * _SAMPLE_RATE), len(output[0])):
        left_in, right_in = signal[0][i - delay], signal[1][i - delay]
        if abs(right_in) > 0.05:
            assert abs(output[0][i] / left_in - output[1][i] / right_in) < 1e-3, i
            checked += 1
    assert checked > 1000


def test_a_limiter_that_is_off_changes_nothing(page: Page) -> None:
    signal, output = _render(
        page,
        signal="Math.sin(2 * Math.PI * 1000 * i / sampleRate)",
        settings={"enabled": False, "ceilingDb": -6.0},
        seconds=0.1,
    )

    assert output == signal
