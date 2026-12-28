"""Tests for the AudioWorklet effects of the overlay's mixer (static/overlay/mixer-worklet.js): the limiter (#386), the
compressor and the bitcrusher (#398), rendered offline in Chromium.

Each test renders a known signal through a processor in an `OfflineAudioContext` (no speakers, no timing) and checks
the samples that come out.
"""

import math
from typing import Any
from typing import Final

from playwright.sync_api import Page

from chatbot2k.utils.assets import asset_url

_SAMPLE_RATE: Final = 48_000

# Renders `signal(channel, i)` (`channels` channels, `seconds` long) through a processor with `settings` and returns
# the input and output samples; `keySignal` (if not null) goes into the processor's second input (the compressor's
# side-chain key). Runs in the page.
_RENDER: Final = """
async ({ workletUrl, sampleRate, channels, seconds, processor, settings, signal, keySignal }) => {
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
  const limiter = new AudioWorkletNode(context, processor, {
    numberOfInputs: keySignal === null ? 1 : 2,
    processorOptions: { settings },
    outputChannelCount: [channels],
  });
  source.connect(limiter);
  limiter.connect(context.destination);
  source.start();
  if (keySignal !== null) {
    const keyBuffer = context.createBuffer(1, frames, sampleRate);
    const generateKey = new Function("channel", "i", "sampleRate", `return ${keySignal};`);
    const keyData = keyBuffer.getChannelData(0);
    for (let i = 0; i < frames; i++) keyData[i] = generateKey(0, i, sampleRate);
    const keySource = context.createBufferSource();
    keySource.buffer = keyBuffer;
    keySource.connect(limiter, 0, 1);
    keySource.start();
  }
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
    page: Page,
    *,
    signal: str,
    settings: dict[str, Any],
    channels: int = 1,
    seconds: float = 0.5,
    processor: str = "limiter",
    key_signal: str | None = None,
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
            "processor": processor,
            "settings": settings,
            "signal": signal,
            "keySignal": key_signal,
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


def test_the_output_gain_applies_after_limiting(page: Page) -> None:
    # A sine at 0 dBFS, limited to −12 dBFS, then +6 dB output gain: −6 dBFS.
    _, output = _render(
        page,
        signal="Math.sin(2 * Math.PI * 500 * i / sampleRate)",
        settings={"enabled": True, "ceilingDb": -12.0, "outputGainDb": 6.0},
    )

    steady: Final = output[0][int(0.05 * _SAMPLE_RATE) :]
    assert abs(max(abs(sample) for sample in steady) - _amplitude(-6.0)) < 0.005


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


def _js_round(value: float) -> float:
    """`Math.round` (halves round up, unlike Python's `round`)."""
    return float(math.floor(value + 0.5))


def _peak_db(samples: list[float]) -> float:
    return 20 * math.log10(max(abs(sample) for sample in samples))


def test_the_compressor_reduces_by_the_ratio_above_the_threshold(page: Page) -> None:
    # A 1 kHz sine at 0 dBFS, threshold −20 dBFS, ratio 4, hard knee: 20 dB over becomes 5 dB over, −15 dBFS.
    _, output = _render(
        page,
        processor="compressor",
        signal="Math.sin(2 * Math.PI * 1000 * i / sampleRate)",
        settings={"enabled": True, "thresholdDb": -20.0, "ratio": 4.0, "kneeDb": 0.0, "attackMs": 1.0},
    )

    steady: Final = output[0][int(0.2 * _SAMPLE_RATE) :]
    assert abs(_peak_db(steady) - -15.0) < 1.0


def test_the_compressor_doesnt_touch_what_stays_below_the_knee(page: Page) -> None:
    # −30 dBFS, threshold −18 dBFS with a 6 dB knee (from −21 dBFS): unchanged and without a delay; the makeup gain
    # (+6 dB) still applies.
    signal, output = _render(
        page,
        processor="compressor",
        signal="0.0316 * Math.sin(2 * Math.PI * 440 * i / sampleRate)",
        settings={"enabled": True, "thresholdDb": -18.0, "kneeDb": 6.0, "makeupGainDb": 6.0},
        seconds=0.1,
    )

    makeup: Final = _amplitude(6.0)
    for i in range(len(output[0])):
        assert abs(output[0][i] - signal[0][i] * makeup) < 1e-6, i


def test_the_compressors_knee_bends_gradually(page: Page) -> None:
    # At the threshold itself, a 12 dB knee already reduces a little (ratio 4: an eighth of the knee's half, 1.125 dB);
    # a hard knee doesn't.
    def peak_at_threshold(knee_db: float) -> float:
        _, output = _render(
            page,
            processor="compressor",
            signal="0.1 * Math.sin(2 * Math.PI * 1000 * i / sampleRate)",
            settings={"enabled": True, "thresholdDb": -20.0, "ratio": 4.0, "kneeDb": knee_db, "attackMs": 1.0},
            seconds=0.3,
        )
        return _peak_db(output[0][int(0.15 * _SAMPLE_RATE) :])

    assert abs(peak_at_threshold(0.0) - -20.0) < 0.2
    assert abs(peak_at_threshold(12.0) - (-20.0 - 1.125)) < 0.5


def test_the_compressor_is_stereo_linked(page: Page) -> None:
    signal, output = _render(
        page,
        processor="compressor",
        signal="(channel === 0 ? 1.0 : 0.1) * Math.sin(2 * Math.PI * 440 * i / sampleRate)",
        settings={"enabled": True, "thresholdDb": -24.0, "ratio": 10.0},
        channels=2,
    )

    checked = 0
    for i in range(int(0.05 * _SAMPLE_RATE), len(output[0])):
        if abs(signal[1][i]) > 0.05:
            assert abs(output[0][i] / signal[0][i] - output[1][i] / signal[1][i]) < 1e-4, i
            checked += 1
    assert checked > 1000


def test_a_compressor_that_is_off_changes_nothing(page: Page) -> None:
    signal, output = _render(
        page,
        processor="compressor",
        signal="Math.sin(2 * Math.PI * 1000 * i / sampleRate)",
        settings={"enabled": False, "thresholdDb": -40.0, "ratio": 20.0},
        seconds=0.1,
    )

    assert output == signal


def test_the_bitcrusher_rounds_to_its_bit_depth(page: Page) -> None:
    # 2 bits: steps of 0.5 (2 per polarity), at the full sample rate.
    signal, output = _render(
        page,
        processor="bitcrusher",
        signal="0.9 * Math.sin(2 * Math.PI * 330 * i / sampleRate)",
        settings={"enabled": True, "bits": 2, "sampleRateHz": _SAMPLE_RATE, "mix": 1.0},
        seconds=0.05,
    )

    for i in range(len(output[0])):
        assert abs(output[0][i] - _js_round(signal[0][i] * 2) / 2) < 1e-6, i


def test_the_bitcrusher_holds_samples_at_its_sample_rate(page: Page) -> None:
    # A quarter of the sample rate: every sample taken is held for four.
    signal, output = _render(
        page,
        processor="bitcrusher",
        signal="0.5 * Math.sin(2 * Math.PI * 330 * i / sampleRate)",
        settings={"enabled": True, "bits": 16, "sampleRateHz": _SAMPLE_RATE / 4, "mix": 1.0},
        seconds=0.05,
    )

    for i in range(0, len(output[0]) - 4, 4):
        held = output[0][i]
        assert abs(held - signal[0][i]) < 1e-4, i
        assert output[0][i : i + 4] == [held] * 4, i


def test_the_bitcrushers_mix_and_off(page: Page) -> None:
    signal, mixed = _render(
        page,
        processor="bitcrusher",
        signal="0.9 * Math.sin(2 * Math.PI * 330 * i / sampleRate)",
        settings={"enabled": True, "bits": 1, "sampleRateHz": _SAMPLE_RATE, "mix": 0.5},
        seconds=0.05,
    )
    for i in range(len(mixed[0])):
        crushed = max(-1.0, min(1.0, _js_round(signal[0][i])))
        assert abs(mixed[0][i] - (0.5 * signal[0][i] + 0.5 * crushed)) < 1e-6, i

    signal, output = _render(
        page,
        processor="bitcrusher",
        signal="0.9 * Math.sin(2 * Math.PI * 330 * i / sampleRate)",
        settings={"enabled": False, "bits": 1},
        seconds=0.05,
    )
    assert output == signal


# A 1 kHz sine at −6 dBFS (below the threshold below) as the compressor's input.
_QUIET_SINE: Final = "0.5 * Math.sin(2 * Math.PI * 1000 * i / sampleRate)"
_SIDE_CHAIN: Final = {"enabled": True, "thresholdDb": -30.0, "ratio": 20.0, "kneeDb": 0.0, "attackMs": 1.0}


def test_a_side_chained_compressor_follows_its_key_not_its_input(page: Page) -> None:
    # The key: a loud sine for the first 0.25 s, then silence. The input stays below the threshold.
    _, output = _render(
        page,
        signal=_QUIET_SINE,
        settings={**_SIDE_CHAIN, "sideChain": True, "releaseMs": 10.0},
        processor="compressor",
        key_signal="i < 0.25 * sampleRate ? Math.sin(2 * Math.PI * 500 * i / sampleRate) : 0",
        seconds=0.5,
    )

    ducked: Final = output[0][int(0.1 * _SAMPLE_RATE) : int(0.2 * _SAMPLE_RATE)]
    released: Final = output[0][int(0.4 * _SAMPLE_RATE) : int(0.5 * _SAMPLE_RATE)]
    # 0 dBFS key, threshold −30 dB at 20:1: about 28.5 dB of reduction.
    assert _peak_db(ducked) < -6.0 - 25.0
    assert abs(_peak_db(released) + 6.02) < 0.1


def test_without_its_side_chain_the_compressor_ignores_the_key(page: Page) -> None:
    _, output = _render(
        page,
        signal=_QUIET_SINE,
        settings=_SIDE_CHAIN,
        processor="compressor",
        key_signal="Math.sin(2 * Math.PI * 500 * i / sampleRate)",
        seconds=0.2,
    )

    # Its own input (−6 dBFS) is above −30 dBFS: reduced by its own level to about −28.8 dBFS (the peak detector lets
    # a little more through), not by the key's (0 dBFS: −34.5 dBFS).
    assert abs(_peak_db(output[0][int(0.1 * _SAMPLE_RATE) :]) - (-30.0 + 24.0 / 20.0)) < 1.0


def test_a_side_chain_without_a_key_changes_nothing(page: Page) -> None:
    signal, output = _render(
        page, signal=_QUIET_SINE, settings={**_SIDE_CHAIN, "sideChain": True}, processor="compressor", seconds=0.1
    )

    assert max(abs(a - b) for a, b in zip(signal[0], output[0], strict=True)) < 1e-6


def test_the_compressor_holds_the_reduction_before_the_release(page: Page) -> None:
    # The key stops at 0.1 s; with a 200 ms hold, the reduction stays until 0.3 s, then a fast release.
    key: Final = "i < 0.1 * sampleRate ? Math.sin(2 * Math.PI * 500 * i / sampleRate) : 0"
    settings: Final = {**_SIDE_CHAIN, "sideChain": True, "releaseMs": 10.0, "holdMs": 200.0}
    _, output = _render(page, signal=_QUIET_SINE, settings=settings, processor="compressor", key_signal=key)

    def peak(start: float, end: float) -> float:
        return _peak_db(output[0][int(start * _SAMPLE_RATE) : int(end * _SAMPLE_RATE)])

    assert peak(0.15, 0.28) < -30.0
    assert peak(0.40, 0.50) > -6.2
    # Without the hold, it's back long before.
    _, unheld = _render(
        page, signal=_QUIET_SINE, settings={**settings, "holdMs": 0.0}, processor="compressor", key_signal=key
    )
    assert _peak_db(unheld[0][int(0.15 * _SAMPLE_RATE) : int(0.28 * _SAMPLE_RATE)]) > -6.2
