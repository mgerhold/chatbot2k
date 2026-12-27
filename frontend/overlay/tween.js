// A small tween engine (#345: our own, no GSAP), from the spike (tools/pixi-obs-test/src/tween.js, #403).
//
// - A tween animates numeric properties of a target (`x`, `alpha`, nested paths such as `scale.x`) to end values over
//   a duration, with an easing function.
// - Time is absolute (milliseconds, e.g. `performance.now()` or the ticker's `lastTime`), not summed frame deltas. A
//   tween therefore ends at `start + delay + duration` even if frames are dropped or the ticker caps its delta (PixiJS
//   caps `deltaMS` at 100 ms by default). This matters because the server times a script's `wait` from the durations
//   alone (#345: no acknowledgements).
// - On the frame a tween ends, every property is set to its end value exactly (no `from + (to - from) * 1` rounding).
// - A new tween on a property that another tween is animating takes the property over: the older tween stops
//   animating that property (it keeps the others).
//
// - On a manual clock (clock.js, #574), `update(now)` may go back in time: a running tween then shows its value at
//   `now` (its start values before it started). Tweens that have ended stay ended.
//
// The engine doesn't depend on PixiJS: call `update(now)` once per frame, or use `attachToTicker`.

/** Easing functions: `t` in [0, 1] -> progress (0 at 0, 1 at 1; back and elastic overshoot in between). */
export const Easing = {
    linear: (t) => t,
    quadIn: (t) => t * t,
    quadOut: (t) => t * (2 - t),
    quadInOut: (t) => (t < 0.5 ? 2 * t * t : 1 - (-2 * t + 2) ** 2 / 2),
    cubicIn: (t) => t * t * t,
    cubicOut: (t) => 1 - (1 - t) ** 3,
    cubicInOut: (t) => (t < 0.5 ? 4 * t * t * t : 1 - (-2 * t + 2) ** 3 / 2),
    sineInOut: (t) => -(Math.cos(Math.PI * t) - 1) / 2,
    backIn: (t) => 2.70158 * t * t * t - 1.70158 * t * t,
    backOut: (t) => 1 + 2.70158 * (t - 1) ** 3 + 1.70158 * (t - 1) ** 2,
    backInOut: (t) => {
        const c = 1.70158 * 1.525;
        return t < 0.5
            ? ((2 * t) ** 2 * ((c + 1) * 2 * t - c)) / 2
            : ((2 * t - 2) ** 2 * ((c + 1) * (t * 2 - 2) + c) + 2) / 2;
    },
    elasticOut: (t) => {
        if (t === 0 || t === 1) return t;
        return 2 ** (-10 * t) * Math.sin(((t * 10 - 0.75) * 2 * Math.PI) / 3) + 1;
    },
};

function resolvePath(target, path) {
    const parts = path.split(".");
    let object = target;
    for (let i = 0; i < parts.length - 1; i++) {
        object = object[parts[i]];
        if (object == null) throw new Error(`Tween: '${path}' doesn't exist on the target`);
    }
    return { object, key: parts[parts.length - 1] };
}

/** One running tween. Created by `Tweener.to`; use `finished`, `cancel()` and `finish()`. */
export class Tween {
    constructor(tweener, target, props, options, now) {
        this.tweener = tweener;
        this.target = target;
        this.duration = Math.max(0, options.duration ?? 0);
        this.delay = Math.max(0, options.delay ?? 0);
        this.easing = typeof options.easing === "function" ? options.easing : Easing[options.easing ?? "linear"];
        if (!this.easing) throw new Error(`Tween: unknown easing '${options.easing}'`);
        this.onUpdate = options.onUpdate ?? null;
        this.startTime = now + this.delay;
        this.endTime = this.startTime + this.duration;
        // Start values are read when the tween starts (after its delay), so chained tweens start where the last ended.
        this.tracks = Object.entries(props).map(([path, to]) => ({ path, ...resolvePath(target, path), from: 0, to }));
        this.started = false;
        this.done = false;
        this.finished = new Promise((resolve) => {
            this.resolve = resolve;
        });
    }

    /** Stops the tween where it is. `finished` resolves with `false`. */
    cancel() {
        this.end(false);
    }

    /** Jumps to the end state now. `finished` resolves with `true`. */
    finish() {
        if (this.done) return;
        for (const track of this.tracks) track.object[track.key] = track.to;
        this.end(true);
    }

    /** @internal */
    end(completed) {
        if (this.done) return;
        this.done = true;
        this.tweener.remove(this);
        this.resolve(completed);
    }

    /** @internal Returns true while the tween runs. */
    step(now) {
        if (this.done) return false;
        if (now < this.startTime) {
            // Only on a manual clock that was sought back to before a running tween's start (#574): its start values.
            if (this.started) for (const track of this.tracks) track.object[track.key] = track.from;
            return true;
        }
        if (!this.started) {
            this.started = true;
            for (const track of this.tracks) {
                this.tweener.claim(this, track);
                track.from = track.object[track.key];
            }
        }
        if (now >= this.endTime) {
            for (const track of this.tracks) track.object[track.key] = track.to;
            this.onUpdate?.(1);
            this.end(true);
            return false;
        }
        const progress = this.easing((now - this.startTime) / this.duration);
        for (const track of this.tracks) track.object[track.key] = track.from + (track.to - track.from) * progress;
        this.onUpdate?.(progress);
        return true;
    }
}

export class Tweener {
    constructor({ now = () => performance.now() } = {}) {
        this.now = now;
        this.tweens = new Set();
        // target -> Map(path -> tween): which tween currently owns a property.
        this.owners = new WeakMap();
    }

    /**
     * Animates `props` (path -> end value) of `target`.
     * Options: `duration` (ms), `easing` (a name from `Easing` or a function), `delay` (ms), `onUpdate(progress)`.
     */
    to(target, props, options = {}) {
        const tween = new Tween(this, target, props, options, this.now());
        this.tweens.add(tween);
        if (tween.duration === 0 && tween.delay === 0) tween.step(tween.startTime);
        return tween;
    }

    /** Resolves after `ms` on the same clock (for sequences in demos and scripts). */
    wait(ms) {
        return this.to({}, {}, { duration: ms }).finished;
    }

    /** Cancels every tween of `target` (e.g. when the element is removed). */
    killTweensOf(target) {
        for (const tween of [...this.tweens]) if (tween.target === target) tween.cancel();
    }

    /** Advances all tweens to `now` (ms, same clock as the constructor's `now`). */
    update(now = this.now()) {
        for (const tween of [...this.tweens]) tween.step(now);
    }

    get size() {
        return this.tweens.size;
    }

    /** @internal */
    remove(tween) {
        this.tweens.delete(tween);
        const owners = this.owners.get(tween.target);
        if (!owners) return;
        for (const track of tween.tracks) if (owners.get(track.path) === tween) owners.delete(track.path);
    }

    /** @internal A starting tween takes over a property from an older tween on the same target. */
    claim(tween, track) {
        let owners = this.owners.get(tween.target);
        if (!owners) this.owners.set(tween.target, (owners = new Map()));
        const previous = owners.get(track.path);
        if (previous && previous !== tween) {
            previous.tracks = previous.tracks.filter((t) => t.path !== track.path);
            if (previous.tracks.length === 0) previous.cancel();
        }
        owners.set(track.path, tween);
    }
}

/**
 * Drives a tweener from a PixiJS ticker, before the render of the same frame. The tweener's clock is the frame's
 * timestamp (`ticker.lastTime`), so every tween in a frame sees the same time.
 */
export function attachToTicker(tweener, ticker, priority = 25 /* UPDATE_PRIORITY.HIGH */) {
    tweener.now = () => (ticker.lastTime > 0 ? ticker.lastTime : performance.now());
    const listener = (t) => tweener.update(t.lastTime);
    ticker.add(listener, undefined, priority);
    return () => ticker.remove(listener);
}
