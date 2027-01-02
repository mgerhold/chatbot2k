// Elements on the overlay (#347): built from the tree the server sends (src/chatbot2k/stage/templates.py), put on
// their layer, animated in and out (animations.js).
//
// Assets are shared through `AssetCache`: textures and GIF sources (animated WebPs too, #702, webp.js) are loaded once
// and released when no element uses them any more (after a grace period, so a repeated alert doesn't decode its GIF
// again). A GIF sprite is always destroyed with `destroy(false)`: `destroy(true)` would destroy the shared source and
// break every other sprite of it (and each GIF frame is a texture of its own, so sources are worth sharing).
//
// On the manual clock (#574, clock.js; previews only), GIFs and videos don't play on their own: they show the frame of
// the clock's time since they started (videos are paused and sought), and a clip is removed when the clock passes its
// end. On the real clock they play exactly as before.
//
// The timeline of a template's nodes (#577, timeline.js): nodes with a `motion` follow the clock from the moment the
// element enters (`entry.start`), their exits from the moment it's hidden, and it's removed once both its own exit
// animation and its nodes' exits are over. Its sound cues play on the same clock, through the mixer channel of its layer
// (`playSound`, overlay.html; silent in a preview). A cue that is due once the element is removed doesn't play, and one
// that still plays then stops. An element without node motions and sounds behaves exactly as before.
import "pixi.js/gif";
import {
    Assets,
    CanvasTextMetrics,
    Container,
    Graphics,
    Rectangle,
    Sprite,
    Text,
    TextStyle,
    Texture,
    VideoSource,
} from "pixi.js";
import { GifSprite } from "pixi.js/gif";
import { animate } from "./animations.js";
import { createRandom } from "./random.js";
import { NodeTimeline } from "./timeline.js";
import { STAGE_HEIGHT, STAGE_WIDTH } from "./stage.js";
import { isWebp, loadAnimatedWebp } from "./webp.js";

const RELEASE_DELAY_MS = 60_000;
// How long a video may take to load before the element shows without it.
const VIDEO_LOAD_TIMEOUT_MS = 8_000;
const FONT_FAMILIES = { sans: "Inter Variable, Inter, sans-serif", mono: "IBM Plex Mono, monospace" };
// Font assets (#348), by URL: the family each is registered under. A replaced asset has a new URL, so a new family.
const assetFonts = new Map();

/** The font family of a font asset (`font_src`), registered with the document once. */
function assetFontFamily(name, src) {
    let family = assetFonts.get(src);
    if (!family) {
        family = `asset-${String(name).replace(/[^a-z0-9_-]/g, "")}-${assetFonts.size + 1}`;
        assetFonts.set(src, family);
        if ("FontFace" in window && document.fonts) {
            document.fonts.add(new FontFace(family, `url("${encodeURI(src)}")`));
        }
    }
    return family;
}

// The plays of a clip from the placement editor (#432).
const PREVIEW_ID = "clip-preview";

const color = (hex) => Number.parseInt(String(hex || "#000000").slice(1), 16);
const radians = (degrees) => ((degrees || 0) * Math.PI) / 180;

/** Images and GIF sources, shared by all elements, with reference counts. */
export class AssetCache {
    constructor() {
        this.entries = new Map(); // key -> {promise, refs, timer}
    }

    async acquire(src, kind) {
        const key = `${kind}:${src}`;
        let entry = this.entries.get(key);
        if (!entry) {
            // Animated WebPs (#702) are decoded here, not by PixiJS's loader.
            const own = kind === "gif" && isWebp(src);
            const asset = kind === "gif" ? { alias: key, src, parser: "gif" } : { alias: key, src };
            entry = { promise: own ? loadAnimatedWebp(src) : Assets.load(asset), own, refs: 0, timer: null };
            this.entries.set(key, entry);
            entry.promise.catch(() => this.entries.delete(key));
        }
        entry.refs++;
        clearTimeout(entry.timer);
        entry.timer = null;
        return entry.promise;
    }

    release(src, kind) {
        const key = `${kind}:${src}`;
        const entry = this.entries.get(key);
        if (!entry || --entry.refs > 0) return;
        entry.timer = setTimeout(() => {
            if (entry.refs > 0) return;
            this.entries.delete(key);
            if (entry.own) entry.promise.then((source) => source.destroy()).catch(() => {});
            else Assets.unload(key).catch(() => {});
        }, RELEASE_DELAY_MS);
    }

    get size() {
        return this.entries.size;
    }
}

function applyCommon(object, node) {
    object.position.set(node.x || 0, node.y || 0);
    object.alpha = node.alpha ?? 1;
    object.rotation = radians(node.rotation);
    if (node.scale != null && node.scale !== 1) object.scale.set(node.scale);
}

function sizeMedia(sprite, node, width, height) {
    sprite.anchor?.set(node.anchor_x || 0, node.anchor_y || 0);
    if (node.width && node.height) {
        sprite.width = node.width;
        sprite.height = node.height;
    } else if (node.width && width) {
        sprite.width = node.width;
        sprite.height = (height * node.width) / width;
    } else if (node.height && height) {
        sprite.height = node.height;
        sprite.width = (width * node.height) / height;
    }
}

function loadVideo(src, node) {
    const video = document.createElement("video");
    video.crossOrigin = "anonymous";
    video.playsInline = true;
    video.preload = "auto";
    video.loop = Boolean(node.loop);
    video.src = src;
    return new Promise((resolve, reject) => {
        const timer = setTimeout(() => reject(new Error(`video ${src} didn't load`)), VIDEO_LOAD_TIMEOUT_MS);
        video.addEventListener("loadeddata", () => {
            clearTimeout(timer);
            resolve(video);
        }, { once: true });
        video.addEventListener("error", () => {
            clearTimeout(timer);
            reject(new Error(`video ${src} failed to load`));
        }, { once: true });
    });
}

/** Fits a video (its size) into a box, keeping its aspect ratio, centered (like `object-fit: contain`). */
/** The part of a video that a crop (#457; percent per edge) leaves, in video pixels (`null`: all of it). */
function cropFrame(crop, videoWidth, videoHeight) {
    if (!crop || !videoWidth || !videoHeight) return null;
    const percent = (edge) => Math.min(90, Math.max(0, Number(crop[edge]) || 0)) / 100;
    const [left, top, right, bottom] = ["left", "top", "right", "bottom"].map(percent);
    if (!left && !top && !right && !bottom) return null;
    const width = Math.max(1, videoWidth * (1 - left - right));
    const height = Math.max(1, videoHeight * (1 - top - bottom));
    return new Rectangle(videoWidth * left, videoHeight * top, width, height);
}

function fitInto(sprite, width, height, box) {
    const scale = width && height ? Math.min(box.width / width, box.height / height) : 1;
    sprite.width = (width || box.width) * scale;
    sprite.height = (height || box.height) * scale;
    sprite.position.set(box.x + (box.width - sprite.width) / 2, box.y + (box.height - sprite.height) / 2);
}

/**
 * When a GIF's or video's playback starts (ms after the element shows: its lifetime's start, #683) and how often it
 * plays (`null`: as its `loop` says; a number: that often, then it keeps its last frame).
 */
function playbackOf(node) {
    const delay = Math.max(0, Number(node.motion?.start_ms) || 0);
    const loops = Number.isInteger(node.loops) && node.loops > 0 ? node.loops : null;
    return { delay, loops };
}

/** The media time (ms) of a clip of `duration` ms, `elapsed` ms after it started, or null before it starts. */
function mediaTime(elapsed, duration, { loop, loops }) {
    if (elapsed < 0) return null;
    if (loops != null) return elapsed >= duration * loops ? duration : elapsed % duration;
    if (!loop) return Math.min(elapsed, duration);
    return elapsed % duration;
}

/**
 * Manual clock: shows the frame of a GIF sprite for the clock's time since it started (`delay` ms from now). Returns a
 * function that stops following the clock.
 */
function gifFollowsClock(clock, gif, { speed, loop, loops = null, delay = 0 }) {
    const start = clock.now() + delay;
    const frames = gif.source.frames;
    const show = (now) => {
        const duration = gif.duration;
        if (!duration || frames.length < 2) return;
        const local = mediaTime((now - start) * speed, duration, { loop, loops });
        if (local == null) {
            gif.currentFrame = 0;
            return;
        }
        if (local >= duration) {
            gif.currentFrame = frames.length - 1;
            return;
        }
        const index = frames.findIndex((frame) => frame.start <= local && frame.end > local);
        gif.currentFrame = index < 0 ? frames.length - 1 : index;
    };
    show(clock.now());
    return clock.onChange(show);
}

/**
 * Manual clock: keeps a (paused) video at the clock's time since `restart()` was last called (or since `delay` ms from
 * now). Seeking is asynchronous: the clock's `settle()` waits for the `seeked` event.
 */
function videoFollowsClock(clock, video, { loop, loops = null, delay = 0 }) {
    let start = clock.now() + delay;
    const show = (now) => {
        const duration = video.duration;
        let time = Math.max(0, now - start) / 1000;
        if (Number.isFinite(duration) && duration > 0) {
            time = (mediaTime((now - start), duration * 1000, { loop, loops }) ?? 0) / 1000;
        }
        if (video.currentTime === time) return null;
        const seeked = new Promise((resolve) => {
            const done = () => {
                video.removeEventListener("seeked", done);
                video.removeEventListener("error", done);
                resolve();
            };
            video.addEventListener("seeked", done);
            video.addEventListener("error", done);
        });
        video.currentTime = time;
        return seeked;
    };
    video.pause();
    const stop = clock.onChange(show);
    return {
        stop,
        restart() {
            start = clock.now();
            return show(start);
        },
    };
}

/**
 * Real clock: starts a video `delay` ms from now and plays it `loops` times (then it keeps its last frame). Returns a
 * function that cancels it.
 */
function playVideoLater(clock, video, start, { delay, loops }) {
    let played = 0;
    const onEnded = () => {
        played += 1;
        if (played < loops) {
            video.currentTime = 0;
            start(video);
        }
    };
    if (loops != null) {
        video.loop = false;
        video.addEventListener("ended", onEnded);
    }
    const cancel = delay > 0 && clock.after ? clock.after(delay, () => start(video)) : (start(video), () => {});
    return () => {
        cancel();
        video.removeEventListener("ended", onEnded);
    };
}

const ELLIPSIS = "\u2026";
// How far a line may stick out of the box (px): lines are measured by their glyphs' bounds, which can overhang the
// advance widths that the wrapping goes by.
const FIT_TOLERANCE = 1;

/**
 * Fits a text into a box (#622, `fit: "shrink"`): the largest font size from `maxSize` down to `minSize` at which the
 * text, wrapped at `width`, fits into `width` x `height`. Whole pixel sizes are tried in between (by bisection, so a
 * few measurements suffice), so the result is the same on every run with the same fonts. If it doesn't fit even at
 * `minSize`, long words are broken, the lines below the box are cut off and the last line that fits ends with an
 * ellipsis. Returns `{text, fontSize, breakWords, truncated, width, height}`: the text and style it's drawn with, and
 * its measured size.
 */
export function fitText(text, style, width, height, maxSize, minSize) {
    const bottom = Math.min(minSize ?? 12, maxSize);
    const measureAs = (shown, fontSize, breakWords) =>
        CanvasTextMetrics.measureText(shown || " ", new TextStyle({ ...style, fontSize, breakWords }));
    const measure = (fontSize, breakWords = false) => measureAs(text, fontSize, breakWords);
    const fits = (metrics) => metrics.maxLineWidth <= width + FIT_TOLERANCE && metrics.height <= height;
    const result = (shown, fontSize, metrics, { breakWords, truncated }) => ({
        text: shown,
        fontSize,
        breakWords,
        truncated,
        width: Math.round(metrics.maxLineWidth),
        height: Math.round(metrics.height),
    });
    // The sizes to try, largest first: `maxSize`, the whole pixels in between, `bottom`.
    const sizes = [maxSize];
    for (let size = Math.ceil(maxSize) - 1; size > bottom; size--) sizes.push(size);
    if (bottom < maxSize) sizes.push(bottom);
    // Bisection for the first size that fits (a smaller text never needs more room).
    let low = 0;
    let high = sizes.length;
    let found = null;
    while (low < high) {
        const middle = Math.floor((low + high) / 2);
        const metrics = measure(sizes[middle]);
        if (fits(metrics)) {
            found = { index: middle, metrics };
            high = middle;
        } else {
            low = middle + 1;
        }
    }
    if (found) return result(text, sizes[found.index], found.metrics, { breakWords: false, truncated: false });

    // Too long even at the smallest size: break long words; if it still doesn't fit, keep the lines that fit and end
    // the last with an ellipsis.
    const metrics = measure(bottom, true);
    if (fits(metrics)) return result(text, bottom, metrics, { breakWords: true, truncated: false });
    const { lines } = metrics;
    const extra = metrics.height - (lines.length - 1) * metrics.lineHeight;
    const count = Math.max(1, Math.min(lines.length, Math.floor((height - extra) / metrics.lineHeight) + 1));
    const kept = lines.slice(0, count);
    const lineStyle = new TextStyle({ ...style, fontSize: bottom, wordWrap: false });
    const lineWidth = (line) => CanvasTextMetrics.measureText(line || " ", lineStyle).maxLineWidth;
    const last = Array.from(kept[count - 1].trimEnd());
    while (last.length > 0 && lineWidth(`${last.join("")}${ELLIPSIS}`) > width + FIT_TOLERANCE) {
        last.pop();
        while (last.length > 0 && /\s/.test(last[last.length - 1])) last.pop();
    }
    kept[count - 1] = `${last.join("")}${ELLIPSIS}`;
    const shown = kept.join("\n");
    return result(shown, bottom, measureAs(shown, bottom, true), { breakWords: true, truncated: true });
}

/**
 * Builds the display objects of a node. `cleanups` collects what to undo when the element is removed; the nodes with a
 * motion go into `context.timeline`, with their path in the tree ("" for the root, "0.1" for a grandchild).
 */
async function build(node, context, cleanups, path = "") {
    const object = await buildNode(node, context, cleanups, path);
    if (object && node.motion) context.timeline.push({ object, node, path });
    return object;
}

async function buildNode(node, context, cleanups, path) {
    switch (node.type) {
        case "group": {
            const container = new Container();
            applyCommon(container, node);
            const children = await Promise.all(
                (node.children || []).map((child, index) =>
                    build(child, context, cleanups, path ? `${path}.${index}` : String(index)),
                ),
            );
            for (const child of children) if (child) container.addChild(child);
            return container;
        }
        case "rect": {
            const graphics = new Graphics().roundRect(0, 0, node.width, node.height, node.radius || 0);
            graphics.fill({ color: color(node.fill), alpha: node.fill_alpha ?? 1 });
            if (node.stroke && node.stroke_width) graphics.stroke({ color: color(node.stroke), width: node.stroke_width });
            applyCommon(graphics, node);
            return graphics;
        }
        case "text": {
            const family = node.font_src
                ? `${assetFontFamily(node.font, node.font_src)}, ${FONT_FAMILIES.sans}`
                : FONT_FAMILIES[node.font] || FONT_FAMILIES.sans;
            const weight = node.font_weight || "700";
            const size = node.font_size || 48;
            await context.loadFont(`${weight} ${size}px ${family}`);
            const style = {
                fontFamily: family,
                fontSize: size,
                fontWeight: weight,
                fill: color(node.fill || "#ffffff"),
                align: node.align || "left",
                wordWrap: Boolean(node.max_width),
                wordWrapWidth: node.max_width || 0,
            };
            if (node.stroke && node.stroke_width) style.stroke = { color: color(node.stroke), width: node.stroke_width };
            if (node.shadow) style.dropShadow = { color: 0x000000, alpha: 0.55, blur: 6, distance: 3, angle: Math.PI / 3 };
            let content = node.text || "";
            if (node.fit === "shrink" && node.max_width && node.max_height) {
                const fitted = fitText(content, style, node.max_width, node.max_height, size, node.min_font_size);
                content = fitted.text;
                Object.assign(style, { fontSize: fitted.fontSize, breakWords: fitted.breakWords });
                context.fitted.push({ path, ...fitted });
            }
            const text = new Text({ text: content, style });
            text.anchor.set(node.anchor_x || 0, node.anchor_y || 0);
            applyCommon(text, node);
            return text;
        }
        case "image":
        case "gif":
        case "video":
            try {
                return await buildMedia(node, context, cleanups);
            } catch (error) {
                // A file that's gone or broken (#348): the rest of the element shows without it.
                console.warn(`The ${node.type} ${node.asset ?? ""} couldn't be loaded:`, error);
                return null;
            }
        default:
            // A node this overlay doesn't know (a newer server): left out.
            return null;
    }
}

/** Builds an image, a GIF or a video. Throws if its file can't be loaded. */
async function buildMedia(node, context, cleanups) {
    switch (node.type) {
        case "image": {
            const texture = await context.assets.acquire(node.src, "image");
            cleanups.push(() => context.assets.release(node.src, "image"));
            const sprite = new Sprite(texture);
            applyCommon(sprite, node);
            sizeMedia(sprite, node, texture.width, texture.height);
            return sprite;
        }
        case "gif": {
            const source = await context.assets.acquire(node.src, "gif");
            const { delay, loops } = playbackOf(node);
            const loop = loops != null ? loops > 1 : (node.loop ?? true);
            const options = { source, animationSpeed: node.speed || 1, loop, autoPlay: delay === 0 };
            if (context.clock.isManual) Object.assign(options, { autoPlay: false, autoUpdate: false });
            let played = 0;
            if (!context.clock.isManual && loops != null && loops > 1) {
                // Real clock: stops on its last frame after `loops` plays.
                options.onLoop = () => {
                    played += 1;
                    if (played >= loops - 1) gif.loop = false;
                };
            }
            const gif = new GifSprite(options);
            if (context.clock.isManual) {
                const timing = { speed: options.animationSpeed, loop: node.loop ?? true, loops, delay };
                cleanups.push(gifFollowsClock(context.clock, gif, timing));
            } else if (delay > 0 && context.clock.after) {
                cleanups.push(context.clock.after(delay, () => gif.play()));
            }
            // Not with the element's tree: destroy(false) keeps the shared source, which the cache releases.
            cleanups.push(() => {
                gif.removeFromParent();
                gif.destroy(false);
                context.assets.release(node.src, "gif");
            });
            applyCommon(gif, node);
            sizeMedia(gif, node, source.width, source.height);
            return gif;
        }
        case "video": {
            const video = await loadVideo(node.src, node);
            const texture = new Texture({ source: new VideoSource({ resource: video, autoPlay: false }) });
            const sprite = new Sprite(texture);
            const disconnect = context.connectMedia(video, node.volume ?? 1);
            const playback = playbackOf(node);
            const follower = context.clock.isManual
                ? videoFollowsClock(context.clock, video, { loop: video.loop, ...playback })
                : null;
            cleanups.push(() => {
                follower?.stop();
                video.pause();
                disconnect?.();
                video.removeAttribute("src");
                video.load();
                sprite.removeFromParent();
                sprite.destroy();
                texture.destroy(true);
            });
            applyCommon(sprite, node);
            sizeMedia(sprite, node, video.videoWidth, video.videoHeight);
            if (!follower) cleanups.push(playVideoLater(context.clock, video, context.startMedia, playback));
            return sprite;
        }
        default:
            return null;
    }
}

/**
 * The elements on the overlay, and the video clips (#432). `layers` (main.js) gives the container of a layer; `tweener`
 * runs the animations; `connectMedia(video, volume, layerId, kind)` routes a video's sound through the mixer
 * (overlay.html) and returns a function that disconnects it.
 */
export class Elements {
    constructor({ layers, tweener, connectMedia, startMedia, loadFont, clock = null, playSound = null, seed = 0 }) {
        this.layers = layers;
        // Plays a sound cue (`{src, volume, layerId, kind}`) and returns a function that stops it (or null: nothing
        // plays).
        this.playSound = playSound || (() => null);
        // For elements without a seed of their own (from an older server).
        this.seed = seed;
        this.tweener = tweener;
        // The renderer's clock (clock.js). Without one (unit use), media play on their own as on the real clock.
        this.clock = clock || { isManual: false };
        this.connectMedia = connectMedia;
        // A normal browser blocks unmuted autoplay until the page was clicked (OBS doesn't): then it plays muted.
        this.startMedia =
            startMedia ||
            ((video) =>
                video.play().catch(() => {
                    video.muted = true;
                    return video.play().catch(() => {});
                }));
        this.loadFont = loadFont || (() => Promise.resolve());
        this.assets = new AssetCache();
        this.byId = new Map(); // id -> {wrapper, cleanups, hidden, ready}
        this.leaving = new Set(); // hidden entries whose exit still runs
    }

    /** `element_show`: builds the element, puts it on its layer and lets it enter. */
    async show(element) {
        const placed = await this.place(element);
        await placed?.entered;
    }

    /**
     * Builds the element and puts it on its layer. Resolves once it's there and its enter animation has started (the
     * scene player, player.js, moves the clock on only then), with `{entered}`: a promise of the end of its enter
     * animation (`null`: it didn't show).
     */
    async place(element) {
        if (this.byId.has(element.id)) return null;
        const entry = { id: element.id, element, wrapper: null, cleanups: [], hidden: null, ready: null };
        this.byId.set(element.id, entry);
        entry.ready = this.build(entry);
        return entry.ready;
    }

    async build(entry) {
        const { element } = entry;
        const context = {
            assets: this.assets,
            loadFont: this.loadFont,
            connectMedia: (video, volume) => this.connectMedia(video, volume, element.layer_id ?? null),
            startMedia: this.startMedia,
            clock: this.clock,
            timeline: [],
            fitted: [],
        };
        let root;
        try {
            root = await build(element.root, context, entry.cleanups);
        } catch (error) {
            console.warn(`Element ${element.id} couldn't be built:`, error);
            this.teardown(entry);
            return;
        }
        if (entry.hidden || !this.byId.has(element.id)) {
            // Hidden (or replaced) while it was loading. The cleanups take GIF sprites and videos out of the tree
            // first, so destroying the rest can't destroy a shared GIF source.
            this.teardown(entry);
            root?.destroy({ children: true });
            return;
        }
        const wrapper = new Container({ label: `element ${element.id}` });
        const anchor = { x: element.root.x || 0, y: element.root.y || 0 };
        wrapper.pivot.set(anchor.x, anchor.y);
        wrapper.position.set(anchor.x, anchor.y);
        wrapper.alpha = 0;
        if (root) wrapper.addChild(root);
        entry.wrapper = wrapper;
        entry.base = anchor;
        entry.random = createRandom(Number.isInteger(element.seed) ? element.seed : this.seed);
        // The texts fitted into their boxes (#622), by their path in the tree.
        entry.fitted = context.fitted.sort((a, b) => (a.path < b.path ? -1 : a.path > b.path ? 1 : 0));
        entry.start = this.now();
        this.startTimeline(entry, new NodeTimeline(context.timeline));
        this.scheduleScene(entry);
        this.layers.container(element.layer_id ?? null).addChild(wrapper);
        // (Wrapped: an async function's result would wait for the promise.)
        return { entered: animate(this.tweener, wrapper, element.enter, "enter", anchor) };
    }

    /** The clock's time (ms). */
    now() {
        return this.clock.now ? this.clock.now() : performance.now();
    }

    /** The timeline of the nodes and the sound cues (#577), from now (a replayed element: from the end of its intro). */
    startTimeline(entry, timeline) {
        const { element, wrapper } = entry;
        const sounds = element.at_rest ? [] : element.sounds || [];
        if (timeline.isEmpty && sounds.length === 0) return;
        const clock = this.clock;
        const now = () => this.now();
        entry.start = now() - (element.at_rest ? timeline.restMs : 0);
        entry.hiddenAt = null;
        if (!timeline.isEmpty) {
            timeline.measure(wrapper);
            entry.timeline = timeline;
            const apply = (time) => timeline.apply(time - entry.start, entry.hiddenAt);
            apply(now());
            if (clock.onChange) entry.cleanups.push(clock.onChange(apply));
        }
        entry.cues = [];
        const playing = new Set();
        for (const cue of sounds) {
            if (!cue.src || !clock.after) continue;
            const cancel = clock.after(Math.max(0, cue.at_ms || 0), () => {
                if (!entry.wrapper) return;
                entry.cues.push({ asset: cue.asset, at: Math.round(now() - entry.start) });
                const stop = this.playSound({
                    src: cue.src,
                    volume: cue.volume ?? 1,
                    layerId: element.layer_id ?? null,
                    // The mixer channel: the overlay's sounds, or TTS (a scene's prepared speech, #683).
                    kind: cue.kind || "overlay",
                });
                if (stop) playing.add(stop);
            });
            entry.cleanups.push(cancel);
        }
        // Removed: what still plays stops.
        entry.cleanups.push(() => {
            for (const stop of playing) stop();
            playing.clear();
        });
    }

    /**
     * A scene's element (#683): it's hidden at `hide_at_ms` by itself (from the show, on the clock), and removed at
     * `remove_at_ms` (see `hide`).
     */
    scheduleScene(entry) {
        const { element } = entry;
        if (element.hide_at_ms == null || !this.clock.after) return;
        const due = Math.max(0, element.hide_at_ms - (this.now() - entry.start));
        entry.cleanups.push(this.clock.after(due, () => this.hide(element.id, element.exit)));
    }

    /** `element_hide`: lets the element leave and removes it. */
    async hide(id, exit) {
        const entry = this.byId.get(id);
        if (!entry) return;
        entry.hidden = exit || { preset: "none", duration_ms: 0 };
        this.byId.delete(id);
        if (!entry.wrapper) return; // still loading: removed once it's built
        this.leaving.add(entry);
        const outroMs = entry.timeline ? entry.timeline.outroMs : 0;
        // A scene's element is removed at its `remove_at_ms` (#683): its audio and the nodes with an end of their own
        // may go on after the outro.
        const removeAt = entry.element.remove_at_ms;
        const untilRemoved = removeAt == null ? 0 : Math.max(0, removeAt - (this.now() - entry.start));
        // Without an exit animation of its own, an element whose nodes have exits stays until they're over.
        const keepsShowing =
            (outroMs > 0 || untilRemoved > 0) && (entry.hidden.preset === "none" || !entry.hidden.duration_ms);
        const leaving = keepsShowing
            ? Promise.resolve()
            : animate(this.tweener, entry.wrapper, entry.hidden, "exit", entry.base);
        if (entry.timeline) {
            // The nodes' exits count from now; it's removed once they and its own exit are over.
            entry.hiddenAt = this.now() - entry.start;
        }
        await Promise.all([
            leaving,
            outroMs > 0 ? this.tweener.wait(outroMs) : null,
            untilRemoved > 0 ? this.tweener.wait(untilRemoved) : null,
        ]);
        this.teardown(entry);
    }

    /**
     * A video clip (soundboard clip or entrance sound, #432) on the layer its kind is routed to (`layerId`; `null`:
     * above every layer), fitted into `placement` (`null`: the whole canvas); its sound goes through the mixer. The
     * same clip again restarts it. It's removed when it ends.
     */
    async showClip({ id, src, volume = 1, kind, layerId = null, placement = null }) {
        const key = `clip:${id}`;
        const existing = this.byId.get(key);
        if (existing) {
            if (existing.restart) {
                existing.restart();
            } else if (existing.video) {
                existing.video.currentTime = 0;
                this.startMedia(existing.video);
            }
            return; // (still loading: it starts once it's there)
        }
        await this.buildClip({ id: key, template: "clip", src, layerId, placement, muted: false, volume, kind });
    }

    /**
     * A clip from the placement editor, with its unsaved placement (#432). It looks like a real play (#475: no frame,
     * no label) and plays with its sound (#464), and each preview is a play of its own: pressed again, another one
     * plays alongside (with its own drawn placement) instead of restarting the last.
     */
    async previewClip({ src, volume = 1, kind = "soundboard", layerId = null, placement = null }) {
        this.previewCount = (this.previewCount || 0) + 1;
        await this.buildClip({
            id: `${PREVIEW_ID}:${this.previewCount}`,
            template: "clip-preview",
            src,
            layerId,
            placement,
            muted: false,
            volume,
            kind,
        });
    }

    async buildClip({ id, template, src, layerId, placement, muted, volume = 1, kind = "soundboard" }) {
        const entry = {
            id,
            element: { template, layer_id: layerId },
            isClip: true,
            wrapper: null,
            video: null,
            sprite: null,
            cleanups: [],
            hidden: null,
            ready: null,
        };
        this.byId.set(id, entry);
        let video;
        try {
            video = await loadVideo(src, { loop: false });
        } catch (error) {
            console.warn(`Clip ${src} couldn't be shown:`, error);
            if (this.byId.get(id) === entry) this.byId.delete(id);
            return;
        }
        if (entry.hidden || this.byId.get(id) !== entry) {
            video.removeAttribute("src");
            video.load();
            return;
        }
        video.muted = muted;
        const box = placement || { x: 0, y: 0, width: STAGE_WIDTH, height: STAGE_HEIGHT };
        // The crop (#457): the part of the video that shows, as the texture's frame.
        const crop = cropFrame(placement?.crop, video.videoWidth, video.videoHeight);
        const source = new VideoSource({ resource: video, autoPlay: false });
        const texture = crop ? new Texture({ source, frame: crop }) : new Texture({ source });
        const sprite = new Sprite(texture);
        fitInto(sprite, crop ? crop.width : video.videoWidth, crop ? crop.height : video.videoHeight, box);
        const bounds = [sprite.x, sprite.y, sprite.width, sprite.height];
        // The rotation (#457): around the box's center.
        const rotation = Number(placement?.rotation) || 0;
        if (rotation) {
            sprite.anchor.set(0.5);
            sprite.position.set(box.x + box.width / 2, box.y + box.height / 2);
            sprite.rotation = (rotation * Math.PI) / 180;
        }
        const disconnect = muted ? null : this.connectMedia(video, volume, layerId, kind);
        const follower = this.clock.isManual ? videoFollowsClock(this.clock, video, { loop: false }) : null;
        entry.cleanups.push(() => {
            follower?.stop();
            video.pause();
            disconnect?.();
            video.removeAttribute("src");
            video.load();
            sprite.removeFromParent();
            sprite.destroy();
            texture.destroy(true);
        });
        const wrapper = new Container({ label: `${template} ${id}` });
        wrapper.addChild(sprite);
        entry.wrapper = wrapper;
        entry.video = video;
        entry.sprite = sprite;
        entry.clip = { bounds, rotation, crop: crop ? [crop.x, crop.y, crop.width, crop.height] : null };
        entry.base = { x: 0, y: 0 };
        this.layers.container(layerId).addChild(wrapper);
        const finish = () => {
            if (this.byId.get(id) !== entry) return;
            this.byId.delete(id);
            this.teardown(entry);
        };
        video.addEventListener("error", finish, { once: true });
        if (!follower) {
            video.addEventListener("ended", finish, { once: true });
            this.startMedia(video);
            return;
        }
        // Manual clock: a paused video never ends by itself. It's removed when the clock passes its end; played
        // again (`showClip`), it starts over from the clock's time.
        let cancelEnd = null;
        const scheduleEnd = () => {
            cancelEnd?.();
            const duration = Number.isFinite(video.duration) ? video.duration * 1000 : 0;
            cancelEnd = this.clock.after(duration, finish);
        };
        entry.cleanups.push(() => cancelEnd?.());
        entry.restart = () => {
            scheduleEnd();
            return follower.restart();
        };
        scheduleEnd();
    }

    /** `stage_elements`: the persistent elements, after a (re)connect. Others that showed before are removed. */
    async replace(elements) {
        const wanted = new Set(elements.map((element) => element.id));
        for (const [id, entry] of [...this.byId]) {
            if (entry.isClip) continue; // (clips aren't elements)
            if (!wanted.has(id)) {
                this.byId.delete(id);
                entry.hidden = { preset: "none", duration_ms: 0 };
                if (entry.wrapper) this.teardown(entry);
            }
        }
        await Promise.all(elements.map((element) => this.show(element)));
    }

    /** Removes every element and clip at once, without exits (the scene player starting over, player.js). */
    clear() {
        for (const entry of [...this.byId.values(), ...this.leaving]) {
            entry.hidden = entry.hidden || { preset: "none", duration_ms: 0 };
            this.teardown(entry);
        }
        this.byId.clear();
    }

    teardown(entry) {
        this.leaving.delete(entry);
        if (entry.wrapper) {
            this.tweener.killTweensOf(entry.wrapper);
            // GIF sprites and videos first (their cleanups take them out of the tree), then the rest.
            for (const cleanup of entry.cleanups.splice(0)) cleanup();
            entry.wrapper.destroy({ children: true });
            entry.wrapper = null;
        } else {
            for (const cleanup of entry.cleanups.splice(0)) cleanup();
        }
    }

    /** For tests and debugging: what shows. */
    describe() {
        return [...this.byId.values()].map((entry) => ({
            id: entry.id,
            template: entry.element.template,
            layerId: entry.element.layer_id ?? null,
            ready: Boolean(entry.wrapper),
            alpha: entry.wrapper ? Math.round(entry.wrapper.alpha * 1000) / 1000 : 0,
            x: entry.wrapper ? Math.round(entry.wrapper.x) : null,
            y: entry.wrapper ? Math.round(entry.wrapper.y) : null,
            scale: entry.wrapper ? Math.round(entry.wrapper.scale.x * 1000) / 1000 : null,
            visible: entry.wrapper ? entry.wrapper.parent?.visible !== false : false,
            // The timeline (#577): its seed, the nodes with a motion, and the sound cues it has played (ms after it
            // entered).
            ...(entry.random ? { seed: entry.random.seed } : {}),
            ...(entry.timeline && entry.wrapper ? { nodes: entry.timeline.describe(entry.wrapper) } : {}),
            ...(entry.cues ? { cues: entry.cues.map((cue) => ({ ...cue })) } : {}),
            // The texts that shrink to fit their boxes (#622): the font size and text they are drawn with.
            ...(entry.fitted?.length ? { fitted: entry.fitted.map((fitted) => ({ ...fitted })) } : {}),
            // Clips (#432): the container they are in, where the video is drawn (fitted into its box), and whether it's
            // muted.
            ...(entry.isClip
                ? {
                      container: entry.wrapper?.parent?.label ?? null,
                      // (Before the rotation, which is around the box's center; the crop in video pixels, #457.)
                      bounds: entry.clip ? entry.clip.bounds.map(Math.round) : null,
                      rotation: entry.clip ? entry.clip.rotation : null,
                      crop: entry.clip?.crop ? entry.clip.crop.map(Math.round) : null,
                      muted: entry.video ? entry.video.muted : null,
                      // Where the video is (s).
                      time: entry.video ? Math.round(entry.video.currentTime * 1000) / 1000 : null,
                      // (1: the video alone; a preview has no frame or label either, #475.)
                      parts: entry.wrapper ? entry.wrapper.children.length : null,
                  }
                : {}),
        }));
    }
}
