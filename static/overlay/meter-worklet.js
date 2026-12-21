// Level meter for the overlay's audio graph (#385): passes the audio through unchanged and reports its level.
//
//   new AudioWorkletNode(context, "level-meter", { processorOptions: { reportIntervalSeconds, rmsWindowSeconds } })
//
// About every `reportIntervalSeconds` (default 0.05) it posts `{ peak, rms }` to its port, both linear (1.0 = 0 dBFS):
// the highest absolute sample since the last report, and the RMS over the last `rmsWindowSeconds` (default 0.3, a
// sliding window, closer to perceived loudness than one block). With several channels, the loudest one counts.
//
// Loaded by templates/overlay.html. The limiter (#386) can use it for its input and output meters.
class LevelMeterProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const processorOptions = (options && options.processorOptions) || {};
    const reportIntervalSeconds = processorOptions.reportIntervalSeconds || 0.05;
    const rmsWindowSeconds = processorOptions.rmsWindowSeconds || 0.3;
    // `sampleRate` is a global of the worklet scope. Audio comes in blocks ("render quanta") of 128 frames.
    this.reportIntervalFrames = Math.max(128, Math.round(reportIntervalSeconds * sampleRate));
    // The mean square of each of the last blocks (a ring buffer), for the sliding RMS.
    this.blockMeanSquares = new Float64Array(Math.max(1, Math.round((rmsWindowSeconds * sampleRate) / 128)));
    this.nextBlock = 0;
    this.sumOfMeanSquares = 0;
    this.peak = 0;
    this.framesSinceReport = 0;
  }

  process(inputs, outputs) {
    const input = inputs[0] || [];
    const output = outputs[0] || [];
    let blockFrames = 128;
    let blockMeanSquare = 0;
    for (let channel = 0; channel < output.length; channel++) {
      const samples = input[channel];
      if (!samples) {
        output[channel].fill(0);
        continue;
      }
      output[channel].set(samples);
      blockFrames = samples.length;
      let sumOfSquares = 0;
      let peak = this.peak;
      for (let i = 0; i < samples.length; i++) {
        const sample = samples[i];
        sumOfSquares += sample * sample;
        const magnitude = sample < 0 ? -sample : sample;
        if (magnitude > peak) peak = magnitude;
      }
      this.peak = peak;
      blockMeanSquare = Math.max(blockMeanSquare, sumOfSquares / samples.length);
    }

    // Without input (nothing connected or playing), the block counts as silence.
    this.sumOfMeanSquares += blockMeanSquare - this.blockMeanSquares[this.nextBlock];
    this.blockMeanSquares[this.nextBlock] = blockMeanSquare;
    this.nextBlock = (this.nextBlock + 1) % this.blockMeanSquares.length;
    if (this.nextBlock === 0) {
      // Once per window, sum up again, so that rounding errors don't add up over hours.
      this.sumOfMeanSquares = this.blockMeanSquares.reduce((sum, value) => sum + value, 0);
    }

    this.framesSinceReport += blockFrames;
    if (this.framesSinceReport >= this.reportIntervalFrames) {
      // Rounding errors can push the running sum a little below zero; a square root of that would be NaN.
      const meanSquare = Math.max(0, this.sumOfMeanSquares / this.blockMeanSquares.length);
      this.port.postMessage({ peak: this.peak, rms: Math.sqrt(meanSquare) });
      this.peak = 0;
      this.framesSinceReport = 0;
    }
    return true;
  }
}

registerProcessor("level-meter", LevelMeterProcessor);
