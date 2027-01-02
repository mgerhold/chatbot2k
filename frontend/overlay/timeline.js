// The timeline of a template's nodes (#577, alert editor #349): per-node enter and exit presets and tweens of x, y,
// scale, rotation and alpha (src/chatbot2k/stage/templates.py: `NodeMotion`).
//
// Everything here is a pure function of the element's time: `apply(t, hiddenAt)` puts every node with a motion where
// it is `t` ms after the element showed (`hiddenAt`: ms after the show when it was hidden, or null). So seeking the
// manual clock (#574) to a time shows the same frame every time, backwards too, and a frame doesn't depend on the
// frames before it.
//
// How motions combine (decided on #577, 2026-12-27):
// - Like the tree: a node's x/y/scale/rotation are relative to its group, alpha multiplies down the tree, so a group's
//   motion moves its children with it, and their own motions play inside it.
// - On one node, the tweens animate its own values, and the presets act on top of them: fade and pop multiply alpha and
//   scale (pop around the center of the node's bounds), slide and shake add an offset.
// - A later tween of a property takes over from wherever the property is when it starts. `yoyo` goes there and back
//   again, each half in `duration_ms`, the way back with the easing reversed in time.
// - An enter preset's `at_ms` counts from the show: before it, the node is in the preset's start state (invisible, or
//   off screen). An exit's `at_ms` counts from the hide; after it, the node stays in its end state until the element
//   is removed.
//
// The presets are the element animations' presets (animations.js), with the same default easings; a node's `easing`
// overrides the main movement (pop: its scale; its fade-in stays quadOut).
//
// A node's lifetime (#683, a scene: `overlay.play`): with `motion.start_ms`, the node is hidden until then, and its
// enter and tweens count from there; with `motion.end_ms`, its exit ends exactly at `end_ms` (whenever the element is
// hidden) and it's hidden from then on. Nodes without an end leave with the element's outro, as before.

import { slideOffsetOf } from "./animations.js";
import { Easing } from "./tween.js";

const SHAKE_AMPLITUDE = 24;
const POP_FROM = 0.3;
const POP_TO = 0.6;
const PROPERTIES = ["x", "y", "scale", "rotation", "alpha"];

const radians = (degrees) => ((degrees || 0) * Math.PI) / 180;
const clamp01 = (value) => Math.min(1, Math.max(0, value));

function easingOf(name, fallback) {
    return Easing[name] || Easing[fallback];
}

/** A tween's value at `t`, starting from `from`. */
function tweenValue(track, from, t) {
    const { start, duration, to, yoyo, ease } = track;
    const elapsed = t - start;
    if (duration <= 0) return yoyo ? from : to;
    const progress = elapsed / duration;
    if (!yoyo) return progress >= 1 ? to : from + (to - from) * ease(progress);
    if (progress >= 2) return from;
    if (progress <= 1) return progress === 1 ? to : from + (to - from) * ease(progress);
    return from + (to - from) * ease(2 - progress);
}

/** The tracks of one property, in start order, each with the value it starts from (a later one takes over). */
function tracksOf(tweens, property, base, offset = 0) {
    const tracks = tweens
        .map((tween, order) => ({ tween, order }))
        .filter(({ tween }) => tween.property === property)
        .sort((a, b) => a.tween.at_ms - b.tween.at_ms || a.order - b.order)
        .map(({ tween }) => ({
            start: offset + Math.max(0, tween.at_ms || 0),
            duration: Math.max(0, tween.duration_ms || 0),
            to: property === "rotation" ? radians(tween.to) : Number(tween.to),
            yoyo: Boolean(tween.yoyo),
            ease: easingOf(tween.easing, "linear"),
            from: base,
        }));
    for (let i = 1; i < tracks.length; i++) tracks[i].from = tweenValue(tracks[i - 1], tracks[i - 1].from, tracks[i].start);
    return tracks;
}

function propertyAt(tracks, base, t) {
    let current = null;
    for (const track of tracks) {
        if (track.start > t) break;
        current = track;
    }
    return current ? tweenValue(current, current.from, t) : base;
}

/** A preset's effect on a node at `elapsed` ms after it starts: {alpha, scale, dx, dy} (dx/dy on the canvas). */
function presetAt(clip, phase, elapsed, slide) {
    const effect = { alpha: 1, scale: 1, dx: 0, dy: 0 };
    const entering = phase === "enter";
    const duration = Math.max(0, clip.duration_ms || 0);
    if (elapsed < 0) {
        // Not started: an exit hasn't changed anything yet; an enter is in its start state.
        if (!entering) return effect;
        return startState(clip.preset, slide, effect);
    }
    const progress = duration === 0 ? 1 : clamp01(elapsed / duration);
    const done = progress >= 1;
    switch (clip.preset) {
        case "fade": {
            const ease = easingOf(clip.easing, entering ? "quadOut" : "quadIn");
            effect.alpha = entering ? (done ? 1 : ease(progress)) : done ? 0 : 1 - ease(progress);
            return effect;
        }
        case "pop": {
            const ease = easingOf(clip.easing, entering ? "backOut" : "backIn");
            if (entering) {
                effect.alpha = clamp01(Easing.quadOut(clamp01(progress / 0.4)));
                effect.scale = done ? 1 : POP_FROM + (1 - POP_FROM) * ease(progress);
            } else {
                effect.alpha = done ? 0 : 1 - Easing.quadIn(progress);
                effect.scale = done ? POP_TO : 1 - (1 - POP_TO) * ease(progress);
            }
            return effect;
        }
        case "shake": {
            const ease = easingOf(clip.easing, "linear");
            const p = done ? 1 : ease(progress);
            effect.dx = done ? 0 : Math.sin(p * Math.PI * 8) * SHAKE_AMPLITUDE * (1 - p);
            if (!entering) effect.alpha = done ? 0 : 1 - Easing.quadIn(progress);
            return effect;
        }
        case "slide-left":
        case "slide-right":
        case "slide-top":
        case "slide-bottom": {
            const offset = slide(clip.preset);
            const ease = easingOf(clip.easing, entering ? "cubicOut" : "cubicIn");
            const share = entering ? (done ? 0 : 1 - ease(progress)) : done ? 1 : ease(progress);
            effect.dx = offset.x * share;
            effect.dy = offset.y * share;
            return effect;
        }
        default:
            // "none", or a preset this overlay doesn't know (a newer server): shown when an enter starts, gone when an
            // exit ends.
            if (!entering && done) effect.alpha = 0;
            return effect;
    }
}

function startState(preset, slide, effect) {
    switch (preset) {
        case "pop":
            effect.alpha = 0;
            effect.scale = POP_FROM;
            return effect;
        case "shake":
            return effect;
        case "slide-left":
        case "slide-right":
        case "slide-top":
        case "slide-bottom": {
            const offset = slide(preset);
            effect.dx = offset.x;
            effect.dy = offset.y;
            return effect;
        }
        default:
            effect.alpha = 0;
            return effect;
    }
}

function combine(a, b) {
    return { alpha: a.alpha * b.alpha, scale: a.scale * b.scale, dx: a.dx + b.dx, dy: a.dy + b.dy };
}

/** The rotation and scale from `object`'s parent up to (and with) `root`, for turning canvas offsets into local ones. */
function parentChain(object, root) {
    let rotation = 0;
    let scale = 1;
    for (let current = object.parent; current; current = current.parent) {
        rotation += current.rotation;
        scale *= current.scale.x || 1;
        if (current === root) break;
    }
    return { rotation, scale };
}

function rotate(x, y, angle) {
    const cos = Math.cos(angle);
    const sin = Math.sin(angle);
    return { x: x * cos - y * sin, y: x * sin + y * cos };
}

/** One node with a motion. `object` is its display object; `node` its template node. */
class NodeTrack {
    constructor(object, node, path) {
        this.object = object;
        this.node = node;
        this.path = path;
        const motion = node.motion || {};
        this.enter = motion.enter || null;
        this.exit = motion.exit || null;
        const tweens = motion.tweens || [];
        // Its lifetime (#683): from `startMs`, until `endMs` (null: until the element's outro).
        this.startMs = Math.max(0, Number(motion.start_ms) || 0);
        this.endMs = motion.end_ms == null ? null : Math.max(this.startMs, Number(motion.end_ms) || 0);
        // Its values as the template has them (the object's scale also holds a media node's fitted size).
        this.rest = { x: object.x, y: object.y, scaleX: object.scale.x, scaleY: object.scale.y };
        this.base = {
            x: object.x,
            y: object.y,
            scale: node.scale ?? 1,
            rotation: object.rotation,
            alpha: object.alpha,
        };
        this.tracks = Object.fromEntries(
            PROPERTIES.map((property) => [property, tracksOf(tweens, property, this.base[property], this.startMs)]),
        );
        this.slides = new Map();
        this.center = { x: 0, y: 0 };
        this.chain = { rotation: 0, scale: 1 };
        // When its intro is over (enter and tweens have ended), from the show.
        this.restMs =
            this.startMs +
            Math.max(
                this.enter ? (this.enter.at_ms || 0) + (this.enter.duration_ms || 0) : 0,
                ...tweens.map((tween) => (tween.at_ms || 0) + (tween.duration_ms || 0) * (tween.yoyo ? 2 : 1)),
            );
        // A node with an end of its own isn't part of the outro.
        this.outroMs = this.exit && this.endMs == null ? (this.exit.at_ms || 0) + (this.exit.duration_ms || 0) : 0;
    }

    resetToBase() {
        const { object, rest, base } = this;
        object.position.set(rest.x, rest.y);
        object.scale.set(rest.scaleX, rest.scaleY);
        object.rotation = base.rotation;
        object.alpha = base.alpha;
    }

    /** Measures it at rest (every node at its template values): its bounds for slides, its center for pop. */
    measure(root) {
        const bounds = this.object.getBounds();
        this.chain = parentChain(this.object, root);
        for (const preset of ["slide-left", "slide-right", "slide-top", "slide-bottom"]) {
            this.slides.set(preset, slideOffsetOf(bounds, preset));
        }
        const local = this.object.getLocalBounds();
        this.center = { x: local.x + local.width / 2, y: local.y + local.height / 2 };
    }

    apply(t, hiddenAt) {
        const value = (property) => propertyAt(this.tracks[property], this.base[property], t);
        const x = value("x");
        const y = value("y");
        const scale = value("scale");
        const rotation = value("rotation");
        const alpha = value("alpha");
        const slide = (preset) => this.slides.get(preset) || { x: 0, y: 0 };
        let effect = { alpha: 1, scale: 1, dx: 0, dy: 0 };
        if (this.enter) {
            effect = combine(effect, presetAt(this.enter, "enter", t - this.startMs - (this.enter.at_ms || 0), slide));
        }
        if (this.exit && this.endMs != null) {
            // Its own lifetime: the exit ends exactly at its end.
            const exitStart = Math.max(this.startMs, this.endMs - Math.max(0, this.exit.duration_ms || 0));
            effect = combine(effect, presetAt(this.exit, "exit", t - exitStart, slide));
        } else if (this.exit && hiddenAt != null) {
            effect = combine(effect, presetAt(this.exit, "exit", t - hiddenAt - (this.exit.at_ms || 0), slide));
        }
        // Outside its lifetime, it's hidden.
        if (t < this.startMs || (this.endMs != null && t >= this.endMs)) effect.alpha = 0;
        // Slides and shakes are in canvas pixels: into its parent's coordinates.
        const turned = rotate(effect.dx, effect.dy, -this.chain.rotation);
        const offset = { x: turned.x / this.chain.scale, y: turned.y / this.chain.scale };
        const factor = scale / (this.node.scale || 1);
        const scaleX = this.rest.scaleX * factor;
        const scaleY = this.rest.scaleY * factor;
        // Pop scales around the center of its bounds: that point stays where it is.
        const center = rotate(this.center.x * scaleX, this.center.y * scaleY, rotation);
        const m = effect.scale;
        this.object.position.set(x + center.x * (1 - m) + offset.x, y + center.y * (1 - m) + offset.y);
        this.object.scale.set(scaleX * m, scaleY * m);
        this.object.rotation = rotation;
        this.object.alpha = clamp01(alpha * effect.alpha);
    }
}

/**
 * The timeline of an element's nodes. `entries`: [{object, node, path}] of the nodes that have a motion. Call `measure`
 * once the tree is built (before it's on a layer), then `apply(t, hiddenAt)` whenever the clock moves.
 */
export class NodeTimeline {
    constructor(entries) {
        this.tracks = entries.map(({ object, node, path }) => new NodeTrack(object, node, path));
        this.restMs = Math.max(0, ...this.tracks.map((track) => track.restMs));
        this.outroMs = Math.max(0, ...this.tracks.map((track) => track.outroMs));
        // When the last node with an end of its own has ended, from the show (#683).
        this.endMs = Math.max(0, ...this.tracks.map((track) => track.endMs ?? 0));
    }

    get isEmpty() {
        return this.tracks.length === 0;
    }

    measure(root) {
        for (const track of this.tracks) track.resetToBase();
        for (const track of this.tracks) track.measure(root);
    }

    apply(t, hiddenAt = null) {
        for (const track of this.tracks) track.apply(t, hiddenAt);
    }

    /** For tests: each node with a motion, by its path in the tree ("" for the root, "0.1" for a grandchild). */
    describe(root) {
        const round = (value) => Math.round(value * 1000) / 1000;
        return this.tracks.map(({ object, path }) => {
            let alpha = 1;
            for (let current = object; current; current = current.parent) {
                alpha *= current.alpha;
                if (current === root) break;
            }
            const global = object.getGlobalPosition();
            return {
                path,
                x: round(object.x),
                y: round(object.y),
                scale: round(object.scale.x),
                rotation: round((object.rotation * 180) / Math.PI),
                alpha: round(object.alpha),
                // Its alpha with its groups' and the element's.
                shownAlpha: round(alpha),
                // Where its origin is on the canvas.
                globalX: round(global.x),
                globalY: round(global.y),
            };
        });
    }
}
