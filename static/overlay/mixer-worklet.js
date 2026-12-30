// AudioWorklet processors of the mixer (loaded by frontend/mixer/mixer.js, for the overlay and the alert editor):
//
// - "level-meter" (#385): passes the audio through unchanged and reports its level.
//     new AudioWorkletNode(context, "level-meter", { processorOptions: { reportIntervalSeconds, rmsWindowSeconds } })
//   About every `reportIntervalSeconds` (default 0.05) it posts `{ peak, rms }` to its port.
//
// - "limiter" (#386): a lookahead peak limiter; the limited signal never goes above the ceiling, then the output
//   (makeup) gain applies (#392).
//     new AudioWorkletNode(context, "limiter", { processorOptions: { settings } })
//   Settings: `{ enabled, ceilingDb, outputGainDb, releaseMs, lookaheadMs }`.
//
// - "compressor" (#398): a feed-forward compressor with a soft knee, stereo-linked, then the makeup gain.
//     new AudioWorkletNode(context, "compressor", { processorOptions: { settings } })
//   Settings: `{ enabled, thresholdDb, ratio, kneeDb, attackMs, releaseMs, makeupGainDb }`.
//
//   Both (the "dynamics" processors) get their settings at the start and then live on their port. While one is on,
//   about every 50 ms it posts `{ input: { peak, rms }, output: { peak, rms }, gainReduction, gainReductionMax }`;
//   while it's off, `null` once. Off, the audio passes unchanged and without delay.
//
// - "bitcrusher" (#398): fewer bits (quantization) and a lower sample rate (sample and hold), mixed with the dry
//   sound. Settings: `{ enabled, bits, sampleRateHz, mix }` (mix 0 … 1), likewise. It reports nothing.
//
// A processor whose node is thrown away gets `{ dispose: true }` and stops (`process` returns false).
//
// Levels are linear (1.0 = 0 dBFS): the highest absolute sample since the last report, and the RMS over a sliding
// window (default 300 ms, closer to perceived loudness than one block). With several channels, the loudest counts.
// Gain reductions are linear gains (1.0 = no reduction).
//
// Nothing allocates while audio runs (no garbage collection pauses on the audio thread).

const DEFAULT_REPORT_INTERVAL_SECONDS = 0.05;
const DEFAULT_RMS_WINDOW_SECONDS = 0.3;
// Audio comes in blocks ("render quanta") of 128 frames.
const BLOCK_FRAMES = 128;

class LevelMeter {
  constructor(rmsWindowSeconds = DEFAULT_RMS_WINDOW_SECONDS) {
    // `sampleRate` is a global of the worklet scope. The mean square of each of the last blocks (a ring buffer).
    this.blockMeanSquares = new Float64Array(Math.max(1, Math.round((rmsWindowSeconds * sampleRate) / BLOCK_FRAMES)));
    this.nextBlock = 0;
    this.sumOfMeanSquares = 0;
    this.peak = 0;
  }

  // `channels`: arrays of samples (the first `frames` of the first `count` arrays count).
  addBlock(channels, frames, count = channels.length) {
    let blockMeanSquare = 0;
    let peak = this.peak;
    for (let channel = 0; channel < count; channel++) {
      const samples = channels[channel];
      let sumOfSquares = 0;
      for (let i = 0; i < frames; i++) {
        const sample = samples[i];
        sumOfSquares += sample * sample;
        const magnitude = sample < 0 ? -sample : sample;
        if (magnitude > peak) peak = magnitude;
      }
      if (frames > 0) blockMeanSquare = Math.max(blockMeanSquare, sumOfSquares / frames);
    }
    this.peak = peak;
    // Without channels (nothing connected or playing), the block counts as silence.
    this.sumOfMeanSquares += blockMeanSquare - this.blockMeanSquares[this.nextBlock];
    this.blockMeanSquares[this.nextBlock] = blockMeanSquare;
    this.nextBlock = (this.nextBlock + 1) % this.blockMeanSquares.length;
    if (this.nextBlock === 0) {
      // Once per window, sum up again, so that rounding errors don't add up over hours.
      let sum = 0;
      for (let i = 0; i < this.blockMeanSquares.length; i++) sum += this.blockMeanSquares[i];
      this.sumOfMeanSquares = sum;
    }
  }

  // The level since the last call (the peak starts again from zero).
  take() {
    // Rounding errors can push the running sum a little below zero; a square root of that would be NaN.
    const meanSquare = Math.max(0, this.sumOfMeanSquares / this.blockMeanSquares.length);
    const level = { peak: this.peak, rms: Math.sqrt(meanSquare) };
    this.peak = 0;
    return level;
  }

  reset() {
    this.blockMeanSquares.fill(0);
    this.sumOfMeanSquares = 0;
    this.peak = 0;
  }
}

function copyThrough(input, output) {
  for (let channel = 0; channel < output.length; channel++) {
    if (input[channel]) output[channel].set(input[channel]);
    else output[channel].fill(0);
  }
}

class LevelMeterProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const processorOptions = (options && options.processorOptions) || {};
    const reportIntervalSeconds = processorOptions.reportIntervalSeconds || DEFAULT_REPORT_INTERVAL_SECONDS;
    this.meter = new LevelMeter(processorOptions.rmsWindowSeconds || DEFAULT_RMS_WINDOW_SECONDS);
    this.reportIntervalFrames = Math.max(BLOCK_FRAMES, Math.round(reportIntervalSeconds * sampleRate));
    this.framesSinceReport = 0;
  }

  process(inputs, outputs) {
    const input = inputs[0] || [];
    const output = outputs[0] || [];
    copyThrough(input, output);
    const frames = input.length ? input[0].length : BLOCK_FRAMES;
    this.meter.addBlock(input, frames);
    this.framesSinceReport += frames;
    if (this.framesSinceReport >= this.reportIntervalFrames) {
      this.port.postMessage(this.meter.take());
      this.framesSinceReport = 0;
    }
    return true;
  }
}

// The lookahead limiter (as tested in tools/obs-audio-test, #345), stereo-linked: one gain for all channels, from
// the loudest, so the stereo image doesn't shift. The audio is delayed by the lookahead; meanwhile the gain moves
// down to what the coming peak needs (a sliding minimum over the lookahead window, smoothed), so the peak arrives
// already limited. A final clamp at the ceiling catches what the smoothing leaves.
const MAX_LOOKAHEAD_SECONDS = 0.01;
const MAX_CHANNELS = 8;

class LimiterCore {
  constructor() {
    this.capacity = Math.ceil(MAX_LOOKAHEAD_SECONDS * sampleRate) + 1;
    this.delays = [];
    for (let channel = 0; channel < MAX_CHANNELS; channel++) this.delays.push(new Float32Array(this.capacity));
    this.writePosition = 0;
    // The sliding minimum of the needed gains: a monotonic queue in a ring buffer (sample index, needed gain).
    this.queueIndices = new Float64Array(this.capacity);
    this.queueGains = new Float32Array(this.capacity);
    this.queueStart = 0;
    this.queueLength = 0;
    this.sampleIndex = 0;
    this.gain = 1;
    this.configure({});
  }

  configure({ ceilingDb = -1, outputGainDb = 0, releaseMs = 100, lookaheadMs = 5 }) {
    this.ceiling = 10 ** (ceilingDb / 20);
    this.outputGain = 10 ** (outputGainDb / 20);
    this.lookahead = Math.max(1, Math.min(this.capacity - 1, Math.round((lookaheadMs / 1000) * sampleRate)));
    // The gain reaches the needed one within the lookahead (five time constants: within 1 %).
    this.attack = Math.exp(-1 / (this.lookahead / 5));
    this.release = Math.exp(-1 / ((releaseMs / 1000) * sampleRate));
  }

  reset() {
    for (const delay of this.delays) delay.fill(0);
    this.queueLength = 0;
    this.gain = 1;
  }

  // Limits `frames` frames of `input` into `output` (and applies the output gain). `inputCopy` receives the input
  // (for the input meter). Returns the lowest gain of the block.
  process(input, output, inputCopy, frames) {
    const channels = Math.min(output.length, input.length, MAX_CHANNELS);
    const capacity = this.capacity;
    let lowestGain = 1;
    for (let i = 0; i < frames; i++) {
      let peak = 0;
      for (let channel = 0; channel < channels; channel++) {
        const sample = input[channel][i];
        inputCopy[channel][i] = sample;
        this.delays[channel][this.writePosition] = sample;
        const magnitude = sample < 0 ? -sample : sample;
        if (magnitude > peak) peak = magnitude;
      }
      const needed = peak > this.ceiling ? this.ceiling / peak : 1;

      // Drop the queued gains that are no lower than this one (they can't be the minimum anymore), then add it.
      while (this.queueLength > 0) {
        const last = (this.queueStart + this.queueLength - 1) % capacity;
        if (this.queueGains[last] < needed) break;
        this.queueLength--;
      }
      const end = (this.queueStart + this.queueLength) % capacity;
      this.queueGains[end] = needed;
      this.queueIndices[end] = this.sampleIndex;
      this.queueLength++;
      // Drop the gains that left the lookahead window.
      while (this.queueIndices[this.queueStart] <= this.sampleIndex - this.lookahead) {
        this.queueStart = (this.queueStart + 1) % capacity;
        this.queueLength--;
      }

      const target = this.queueGains[this.queueStart];
      const coefficient = target < this.gain ? this.attack : this.release;
      this.gain = target + (this.gain - target) * coefficient;
      if (this.gain < lowestGain) lowestGain = this.gain;

      const readPosition = (this.writePosition - this.lookahead + capacity) % capacity;
      for (let channel = 0; channel < channels; channel++) {
        const limited = this.delays[channel][readPosition] * this.gain;
        const clamped = limited > this.ceiling ? this.ceiling : limited < -this.ceiling ? -this.ceiling : limited;
        output[channel][i] = clamped * this.outputGain;
      }
      for (let channel = channels; channel < output.length; channel++) output[channel][i] = 0;
      this.writePosition = (this.writePosition + 1) % capacity;
      this.sampleIndex++;
    }
    return lowestGain;
  }
}

// A compressor (#398): above the threshold, the level rises only 1/ratio as fast; the knee (dB wide, centred on the
// threshold) makes the bend gradual. Feed-forward and stereo-linked like the limiter: the gain is computed from the
// loudest channel's sample, in dB, and smoothed with the attack (more reduction) and release (less) time constants.
// No lookahead, so no delay. The makeup gain applies after the reduction. After the level falls, the reduction is held
// for `holdMs` before the release starts.
// With the side-chain on (#398, ducking), the gain is computed from the key (the processor's second input: the groups
// routed to it) instead of the input; silence (or nothing connected) at the key means no reduction.
class CompressorCore {
  constructor() {
    this.reductionDb = 0;
    this.gain = 1;
    this.holdLeft = 0;
    this.configure({});
  }

  configure({
    thresholdDb = -18, ratio = 4, kneeDb = 6, attackMs = 10, releaseMs = 150, makeupGainDb = 0, holdMs = 0,
    sideChain = false,
  }) {
    this.threshold = thresholdDb;
    this.slope = 1 / Math.max(1, ratio) - 1;
    this.knee = Math.max(0, kneeDb);
    this.attack = Math.exp(-1 / (Math.max(0.01, attackMs) / 1000 * sampleRate));
    this.release = Math.exp(-1 / (Math.max(1, releaseMs) / 1000 * sampleRate));
    this.makeupGain = 10 ** (makeupGainDb / 20);
    this.holdFrames = Math.round((Math.max(0, holdMs) / 1000) * sampleRate);
    this.sideChain = !!sideChain;
  }

  reset() {
    this.reductionDb = 0;
    this.gain = 1;
    this.holdLeft = 0;
  }

  // The gain change (dB, 0 or less) the gain computer asks for at a level (dBFS).
  targetReduction(levelDb) {
    const over = levelDb - this.threshold;
    if (2 * over <= -this.knee) return 0;
    if (2 * over < this.knee) {
      const intoKnee = over + this.knee / 2;
      return (this.slope * intoKnee * intoKnee) / (2 * this.knee);
    }
    return this.slope * over;
  }

  // Same interface as LimiterCore.process (`key`: the side-chain input's channels).
  process(input, output, inputCopy, frames, key) {
    const channels = Math.min(output.length, input.length, MAX_CHANNELS);
    const keyChannels = this.sideChain ? Math.min(key.length, MAX_CHANNELS) : 0;
    let lowestGain = 1;
    for (let i = 0; i < frames; i++) {
      let peak = 0;
      for (let channel = 0; channel < channels; channel++) {
        const sample = input[channel][i];
        inputCopy[channel][i] = sample;
        if (this.sideChain) continue;
        const magnitude = sample < 0 ? -sample : sample;
        if (magnitude > peak) peak = magnitude;
      }
      for (let channel = 0; channel < keyChannels; channel++) {
        const sample = key[channel][i];
        const magnitude = sample < 0 ? -sample : sample;
        if (magnitude > peak) peak = magnitude;
      }
      const target = peak > 1e-6 ? this.targetReduction(20 * Math.log10(peak)) : 0;
      let coefficient;
      if (target <= this.reductionDb) {
        // As much reduction as now, or more: the hold starts again once the level falls.
        coefficient = target < this.reductionDb ? this.attack : 1;
        this.holdLeft = this.holdFrames;
      } else if (this.holdLeft > 0) {
        this.holdLeft--;
        coefficient = 1;
      } else {
        coefficient = this.release;
      }
      this.reductionDb = target + (this.reductionDb - target) * coefficient;
      this.gain = 10 ** (this.reductionDb / 20);
      if (this.gain < lowestGain) lowestGain = this.gain;
      const gain = this.gain * this.makeupGain;
      for (let channel = 0; channel < channels; channel++) output[channel][i] = input[channel][i] * gain;
      for (let channel = channels; channel < output.length; channel++) output[channel][i] = 0;
    }
    return lowestGain;
  }
}

// What the limiter and the compressor share: switching on and off (a reset when switched on), the input and output
// meters, the gain reduction, and the reports. `core`: a LimiterCore or CompressorCore (`configure`, `reset`,
// `process`, `gain`).
class DynamicsProcessor extends AudioWorkletProcessor {
  constructor(options, core) {
    super();
    this.core = core;
    this.enabled = false;
    this.disposed = false;
    this.inputMeter = new LevelMeter();
    this.outputMeter = new LevelMeter();
    this.inputCopy = [];
    for (let channel = 0; channel < MAX_CHANNELS; channel++) this.inputCopy.push(new Float32Array(BLOCK_FRAMES));
    this.reportIntervalFrames = Math.round(DEFAULT_REPORT_INTERVAL_SECONDS * sampleRate);
    this.framesSinceReport = 0;
    this.lowestGainSinceReport = 1;
    this.port.onmessage = (event) => {
      const settings = event.data || {};
      if (settings.dispose) this.disposed = true;
      else this.configure(settings);
    };
    const processorOptions = (options && options.processorOptions) || {};
    if (processorOptions.settings) this.configure(processorOptions.settings);
  }

  configure(settings) {
    this.core.configure(settings);
    const enabled = !!settings.enabled;
    if (enabled && !this.enabled) {
      // Starts afresh (the limiter with an empty delay line: a moment of silence rather than old audio).
      this.core.reset();
      this.inputMeter.reset();
      this.outputMeter.reset();
      this.lowestGainSinceReport = 1;
    } else if (!enabled && this.enabled) {
      this.port.postMessage(null);
    }
    this.enabled = enabled;
  }

  process(inputs, outputs) {
    if (this.disposed) return false;
    const input = inputs[0] || [];
    const output = outputs[0] || [];
    if (!this.enabled) {
      copyThrough(input, output);
      return true;
    }
    const frames = output.length ? output[0].length : BLOCK_FRAMES;
    if (frames > BLOCK_FRAMES) {
      // (Not with today's browsers; a bigger block would need bigger buffers.)
      copyThrough(input, output);
      return true;
    }
    const channels = Math.min(input.length, MAX_CHANNELS);
    if (channels === 0) {
      // Nothing connected: silence goes in (and the limiter's delay line runs empty).
      for (let channel = 0; channel < this.inputCopy.length; channel++) this.inputCopy[channel].fill(0, 0, frames);
    }
    const key = inputs[1] || [];
    const lowestGain = this.core.process(
      channels === 0 ? this.inputCopy : input, output, this.inputCopy, frames, key
    );
    if (lowestGain < this.lowestGainSinceReport) this.lowestGainSinceReport = lowestGain;
    this.inputMeter.addBlock(this.inputCopy, frames, channels);
    this.outputMeter.addBlock(output, frames);

    this.framesSinceReport += frames;
    if (this.framesSinceReport >= this.reportIntervalFrames) {
      this.port.postMessage({
        input: this.inputMeter.take(),
        output: this.outputMeter.take(),
        gainReduction: this.core.gain,
        gainReductionMax: this.lowestGainSinceReport,
      });
      this.framesSinceReport = 0;
      this.lowestGainSinceReport = 1;
    }
    return true;
  }
}

class LimiterProcessor extends DynamicsProcessor {
  constructor(options) {
    super(options, new LimiterCore());
  }
}

class CompressorProcessor extends DynamicsProcessor {
  constructor(options) {
    super(options, new CompressorCore());
  }
}

// The bitcrusher (#398): each sample is rounded to `bits` bits (2^(bits − 1) steps per polarity), and only
// `sampleRateHz` times a second a new sample is taken (held in between, without a filter: the aliasing is the point).
// `mix` crossfades between the dry and the crushed sound.
class BitcrusherProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super();
    this.enabled = false;
    this.disposed = false;
    this.held = new Float32Array(MAX_CHANNELS);
    this.phase = 1;
    this.configure({});
    this.port.onmessage = (event) => {
      const settings = event.data || {};
      if (settings.dispose) this.disposed = true;
      else this.configure(settings);
    };
    const processorOptions = (options && options.processorOptions) || {};
    if (processorOptions.settings) this.configure(processorOptions.settings);
  }

  configure({ enabled = false, bits = 8, sampleRateHz = 8000, mix = 1 }) {
    this.steps = 2 ** (Math.max(1, Math.min(24, bits)) - 1);
    this.step = Math.max(1, Math.min(sampleRate, sampleRateHz)) / sampleRate;
    this.mix = Math.max(0, Math.min(1, mix));
    if (enabled && !this.enabled) {
      this.held.fill(0);
      this.phase = 1;
    }
    this.enabled = !!enabled;
  }

  process(inputs, outputs) {
    if (this.disposed) return false;
    const input = inputs[0] || [];
    const output = outputs[0] || [];
    if (!this.enabled || input.length === 0) {
      copyThrough(input, output);
      return true;
    }
    const channels = Math.min(input.length, output.length, MAX_CHANNELS);
    const frames = output[0].length;
    const steps = this.steps;
    const wet = this.mix;
    const dry = 1 - wet;
    let phase = this.phase;
    for (let i = 0; i < frames; i++) {
      // (A new sample whenever a whole period of the lower rate has passed; the first one right away.)
      const take = phase >= 1;
      if (take) phase -= Math.floor(phase);
      phase += this.step;
      for (let channel = 0; channel < channels; channel++) {
        const sample = input[channel][i];
        if (take) {
          const crushed = Math.round(sample * steps) / steps;
          this.held[channel] = crushed > 1 ? 1 : crushed < -1 ? -1 : crushed;
        }
        output[channel][i] = sample * dry + this.held[channel] * wet;
      }
    }
    for (let channel = channels; channel < output.length; channel++) output[channel].fill(0);
    this.phase = phase;
    return true;
  }
}

registerProcessor("level-meter", LevelMeterProcessor);
registerProcessor("limiter", LimiterProcessor);
registerProcessor("compressor", CompressorProcessor);
registerProcessor("bitcrusher", BitcrusherProcessor);
