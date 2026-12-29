// The scene player (#349, alert editor A6): plays a recorded scene back to any time on the manual clock (clock.js).
//
// A scene is what a preview run would have sent to the overlay, with the time of each message on the run's virtual
// clock (the alert operation `preview`, src/chatbot2k/script_runs/scene.py):
//
//   { duration_ms, layers, events: [{t_ms: 0, element_show: {…}}, {t_ms: 4450, element_hide: {id, exit}}, …] }
//
// `seek(t)` puts the renderer where the scene is at `t` ms: it applies every message up to `t`, each with the clock at
// the message's own time, then moves the clock to `t`. Seeking back starts over: the player removes every element, ends
// every tween and replays from 0. Since every animation follows the clock (tweens on absolute time, the timelines of
// templates' nodes as pure functions of the time, GIFs and videos at the clock's frame) and every element carries its
// seed, the frame at `t` is the same every time, whichever way the playhead got there.
//
// Only `element_show` and `element_hide` reach the renderer: seeking is silent (#349, decision 23); sounds, TTS and the
// chat message are in the scene for the timeline and for playing with sound (later, with the editor's canvas). The
// player takes the renderer over: it's meant for a renderer of its own (the editor's preview, the tests), and starting
// over removes everything that shows.
//
// Seeks run one after another: a seek that comes while another runs waits for it.

/** Plays scenes back on a renderer with a manual clock (main.js creates it as `stage.player`). */
export class ScenePlayer {
    constructor({ elements, layers, clock, tweener }) {
        this.elements = elements;
        this.layers = layers;
        this.clock = clock;
        this.tweener = tweener;
        this.events = [];
        this.duration = 0;
        this.next = 0; // the first event that isn't applied yet
        this.position = 0;
        this.queue = Promise.resolve();
    }

    /** Loads a scene (replacing the last one) and shows it at 0. Resolves with the position (0). */
    load(scene) {
        return this.enqueue(async () => {
            const events = Array.isArray(scene?.events) ? scene.events : [];
            // In time order; events at the same time keep their order (Array.prototype.sort is stable).
            this.events = events
                .filter((event) => Number.isFinite(Number(event?.t_ms)))
                .map((event) => ({ ...event, t_ms: Math.max(0, Number(event.t_ms)) }))
                .sort((a, b) => a.t_ms - b.t_ms);
            this.duration = Math.max(0, Number(scene?.duration_ms) || 0, ...this.events.map((event) => event.t_ms));
            if (scene?.layers) this.layers.apply(scene.layers);
            this.startOver();
            await this.moveTo(0);
            return this.position;
        });
    }

    /** Shows the scene at `t` ms. Resolves with the position once every video shows its frame. */
    seek(t) {
        const target = Number(t);
        if (!Number.isFinite(target)) return Promise.reject(new Error(`ScenePlayer: can't seek to ${t}`));
        return this.enqueue(async () => {
            const at = Math.max(0, target);
            if (at < this.position) this.startOver();
            await this.moveTo(at);
            return this.position;
        });
    }

    /** The events up to `t` (default: the position), for a timeline and the tests. */
    eventsUntil(t = this.position) {
        return this.events.filter((event) => event.t_ms <= t);
    }

    /** @internal */
    enqueue(task) {
        const run = this.queue.then(task);
        this.queue = run.catch(() => {});
        return run;
    }

    /** @internal Back to 0 with nothing showing. */
    startOver() {
        this.clock.pause();
        this.elements.clear();
        for (const tween of [...this.tweener.tweens]) tween.cancel();
        this.clock.seek(0);
        this.next = 0;
        this.position = 0;
    }

    /** @internal Applies the events up to `t`, each at its own time, and moves the clock to `t`. */
    async moveTo(t) {
        while (this.next < this.events.length && this.events[this.next].t_ms <= t) {
            const event = this.events[this.next++];
            this.clock.seek(event.t_ms);
            await this.clock.settle();
            await this.apply(event);
            // Again at the same time: tweens that the event started take their start values now, not at the next
            // seek's time (which differs between seeking straight to `t` and getting there in steps).
            this.clock.seek(event.t_ms);
        }
        this.clock.seek(t);
        await this.clock.settle();
        this.position = t;
    }

    /** @internal */
    async apply(event) {
        if (event.element_show) {
            // Waits until it's built and on its layer, so it enters at the event's time.
            await this.elements.place(event.element_show);
        } else if (event.element_hide) {
            // Not waited for: its exit follows the clock.
            this.elements.hide(event.element_hide.id, event.element_hide.exit);
        }
    }
}
