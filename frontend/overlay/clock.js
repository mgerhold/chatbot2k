// The renderer's clocks (#574): everything time-dependent on the timeline (tweens, animation presets, GIF frames,
// videos, callbacks scheduled with `after`) reads the time from one clock, so the overlay can also be driven by hand.
//
// - `RealClock` (default, the live overlay in OBS): the PixiJS ticker's frame time, as before. Nothing about the live
//   overlay changes: the tweener stays attached to the ticker (tween.js), GIFs and videos play on their own.
// - `ManualClock` (tests and previews only, see main.js for how it's enabled): starts at 0 and doesn't move on its own.
//   `seek(t)` and `step(dt)` move it; callbacks scheduled with `after` fire when the clock passes their time, in time
//   order, each with the clock at its own time (so a jump fires them as a frame-by-frame run would). A fired callback
//   is gone: seeking back and forth again doesn't fire it twice. `play()` and `pause()` let it follow the ticker, for a
//   preview that plays.
//
// Timers that are about loading (font and video load timeouts, releasing cached assets) aren't on the timeline and keep
// using the browser's timers in both modes.

/** The live overlay's clock: the ticker's frame time (`performance.now()` before the first frame). */
export class RealClock {
    constructor(ticker) {
        this.ticker = ticker;
        this.isManual = false;
    }

    now() {
        return this.ticker.lastTime > 0 ? this.ticker.lastTime : performance.now();
    }

    /** Calls `callback` after `ms`; returns a function that cancels it. */
    after(ms, callback) {
        const timer = setTimeout(callback, Math.max(0, ms));
        return () => clearTimeout(timer);
    }

    /**
     * Calls `listener(time)` on every frame, before it's rendered (the timelines of templates' nodes follow it, #577).
     * Returns a function that removes it.
     */
    onChange(listener) {
        const tick = (ticker) => listener(ticker.lastTime);
        this.ticker.add(tick, undefined, 25 /* UPDATE_PRIORITY.HIGH, like the tweener */);
        return () => this.ticker.remove(tick);
    }
}

/** A clock that only moves when it's told to (`seek`, `step`, or `play` until `pause`). */
export class ManualClock {
    constructor(ticker = null) {
        this.ticker = ticker;
        this.isManual = true;
        this.time = 0;
        this.timers = new Set(); // {at, order, callback}
        this.order = 0;
        this.listeners = new Set();
        this.pending = [];
        this.playing = false;
        this.tick = (ticker) => this.step(ticker.deltaMS);
    }

    now() {
        return this.time;
    }

    /** Calls `callback` once the clock has passed `now() + ms`; returns a function that cancels it. */
    after(ms, callback) {
        const timer = { at: this.time + Math.max(0, Number(ms) || 0), order: this.order++, callback };
        this.timers.add(timer);
        return () => this.timers.delete(timer);
    }

    /**
     * Calls `listener(time)` whenever the clock has moved (the tweener, GIFs and videos follow it). A listener may
     * return a promise (a video seeking to its frame); `settle()` waits for them. Returns a function that removes it.
     */
    onChange(listener) {
        this.listeners.add(listener);
        return () => this.listeners.delete(listener);
    }

    /** Moves the clock to `t` (ms; backwards, too), firing the callbacks that are due on the way. */
    seek(t) {
        const target = Number(t);
        if (!Number.isFinite(target)) throw new Error(`ManualClock: can't seek to ${t}`);
        for (let timer = this.nextDue(target); timer; timer = this.nextDue(target)) {
            this.timers.delete(timer);
            if (timer.at > this.time) this.moveTo(timer.at);
            try {
                timer.callback();
            } catch (error) {
                console.warn("ManualClock: a scheduled callback failed:", error);
            }
        }
        this.moveTo(target);
    }

    /** Moves the clock forward by `dt` ms. */
    step(dt) {
        this.seek(this.time + Math.max(0, Number(dt) || 0));
    }

    /** Follows the ticker (real time) from where it is, until `pause()`. */
    play() {
        if (this.playing || !this.ticker) return;
        this.playing = true;
        this.ticker.add(this.tick);
    }

    pause() {
        if (!this.playing) return;
        this.playing = false;
        this.ticker.remove(this.tick);
    }

    /** Resolves once everything that follows the clock shows the current time (videos have seeked). */
    async settle() {
        while (this.pending.length) await Promise.all(this.pending.splice(0));
    }

    /** @internal The earliest callback due at `target` or before (ties: in the order they were scheduled). */
    nextDue(target) {
        let next = null;
        for (const timer of this.timers) {
            if (timer.at > target) continue;
            if (!next || timer.at < next.at || (timer.at === next.at && timer.order < next.order)) next = timer;
        }
        return next;
    }

    /** @internal */
    moveTo(time) {
        this.time = time;
        for (const listener of [...this.listeners]) {
            const result = listener(time);
            if (result && typeof result.then === "function") this.pending.push(result);
        }
    }
}
