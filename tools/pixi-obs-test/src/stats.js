// Frame statistics: frame intervals (what the viewer sees) and the work per frame (ticker callbacks + render, what
// the page costs), as percentiles over a sliding window and over recordings.

export function percentile(sorted, p) {
    if (sorted.length === 0) return null;
    const index = Math.min(sorted.length - 1, Math.max(0, Math.ceil((p / 100) * sorted.length) - 1));
    return sorted[index];
}

export function summarize(values) {
    const sorted = Float64Array.from(values).sort();
    const round = (v) => (v == null ? null : Math.round(v * 100) / 100);
    const sum = sorted.reduce((a, b) => a + b, 0);
    return {
        count: sorted.length,
        mean: round(sorted.length ? sum / sorted.length : null),
        p50: round(percentile(sorted, 50)),
        p95: round(percentile(sorted, 95)),
        p99: round(percentile(sorted, 99)),
        max: round(sorted.length ? sorted[sorted.length - 1] : null),
    };
}

/** Ring buffer of the last `size` samples. */
class Window {
    constructor(size) {
        this.values = new Float64Array(size);
        this.length = 0;
        this.next = 0;
    }
    push(value) {
        this.values[this.next] = value;
        this.next = (this.next + 1) % this.values.length;
        this.length = Math.min(this.length + 1, this.values.length);
    }
    toArray() {
        return this.values.subarray(0, this.length);
    }
    clear() {
        this.length = 0;
        this.next = 0;
    }
}

export class FrameStats {
    constructor(ticker, { windowSize = 300 } = {}) {
        this.intervals = new Window(windowSize);
        this.work = new Window(windowSize);
        this.recording = null;
        this.lastFrame = 0;
        this.frameStart = 0;
        // First listener of a frame (highest priority) and last one (after the render at LOW).
        ticker.add(this.begin, this, 100);
        ticker.add(this.end, this, -100);
    }

    begin(ticker) {
        this.frameStart = performance.now();
        const time = ticker.lastTime;
        if (this.lastFrame > 0) {
            const interval = time - this.lastFrame;
            this.intervals.push(interval);
            this.recording?.intervals.push(interval);
        }
        this.lastFrame = time;
    }

    end() {
        const work = performance.now() - this.frameStart;
        this.work.push(work);
        this.recording?.work.push(work);
    }

    /** Clears the sliding window (after a scene change, so its numbers belong to the new scene). */
    reset() {
        this.intervals.clear();
        this.work.clear();
        this.lastFrame = 0;
    }

    startRecording() {
        this.recording = { start: performance.now(), intervals: [], work: [] };
    }

    stopRecording() {
        const recording = this.recording;
        this.recording = null;
        if (!recording) return null;
        const seconds = (performance.now() - recording.start) / 1000;
        const intervals = summarize(recording.intervals);
        return {
            seconds: Math.round(seconds * 10) / 10,
            frames: recording.intervals.length,
            fps: Math.round((recording.intervals.length / seconds) * 10) / 10,
            frameIntervalMs: intervals,
            // Frames that took more than 1.5 times the median interval (a visible hitch).
            longFrames: intervals.p50 ? recording.intervals.filter((v) => v > intervals.p50 * 1.5).length : 0,
            workMs: summarize(recording.work),
        };
    }

    current() {
        const intervals = summarize(this.intervals.toArray());
        return {
            fps: intervals.mean ? Math.round((1000 / intervals.mean) * 10) / 10 : null,
            frameIntervalMs: intervals,
            workMs: summarize(this.work.toArray()),
        };
    }
}

export function heapMegabytes() {
    const memory = performance.memory;
    if (!memory) return null;
    return {
        used: Math.round((memory.usedJSHeapSize / 1048576) * 10) / 10,
        total: Math.round((memory.totalJSHeapSize / 1048576) * 10) / 10,
    };
}

export function countElements(container) {
    let count = 0;
    const stack = [...container.children];
    while (stack.length) {
        const child = stack.pop();
        count++;
        if (child.children?.length) stack.push(...child.children);
    }
    return count;
}
