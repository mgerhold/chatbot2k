// Elements on the overlay (#347): built from the tree the server sends (src/chatbot2k/stage/templates.py), put on
// their layer, animated in and out (animations.js).
//
// Assets are shared through `AssetCache`: textures and GIF sources are loaded once and released when no element uses
// them any more (after a grace period, so a repeated alert doesn't decode its GIF again). A GIF sprite is always
// destroyed with `destroy(false)`: `destroy(true)` would destroy the shared source and break every other sprite of it
// (and each GIF frame is a texture of its own, so sources are worth sharing).
import "pixi.js/gif";
import { Assets, Container, Graphics, Rectangle, Sprite, Text, Texture, VideoSource } from "pixi.js";
import { GifSprite } from "pixi.js/gif";
import { animate } from "./animations.js";
import { STAGE_HEIGHT, STAGE_WIDTH } from "./stage.js";

const RELEASE_DELAY_MS = 60_000;
// How long a video may take to load before the element shows without it.
const VIDEO_LOAD_TIMEOUT_MS = 8_000;
const FONT_FAMILIES = { sans: "Inter Variable, Inter, sans-serif", mono: "IBM Plex Mono, monospace" };

// The frame around a clip preview's box (#432).
const PREVIEW_COLOR = 0x38bdf8;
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
            const asset = kind === "gif" ? { alias: key, src, parser: "gif" } : { alias: key, src };
            entry = { promise: Assets.load(asset), refs: 0, timer: null };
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
            Assets.unload(key).catch(() => {});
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

/** Builds the display objects of a node. `cleanups` collects what to undo when the element is removed. */
async function build(node, context, cleanups) {
    switch (node.type) {
        case "group": {
            const container = new Container();
            applyCommon(container, node);
            const children = await Promise.all((node.children || []).map((child) => build(child, context, cleanups)));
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
            const family = FONT_FAMILIES[node.font] || FONT_FAMILIES.sans;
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
            const text = new Text({ text: node.text || "", style });
            text.anchor.set(node.anchor_x || 0, node.anchor_y || 0);
            applyCommon(text, node);
            return text;
        }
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
            const gif = new GifSprite({ source, animationSpeed: node.speed || 1, loop: node.loop ?? true, autoPlay: true });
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
            cleanups.push(() => {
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
            context.startMedia(video);
            return sprite;
        }
        default:
            // A node this overlay doesn't know (a newer server): left out.
            return null;
    }
}

/**
 * The elements on the overlay, and the video clips (#432). `layers` (main.js) gives the container of a layer; `tweener`
 * runs the animations; `connectMedia(video, volume, layerId, kind)` routes a video's sound through the mixer
 * (overlay.html) and returns a function that disconnects it.
 */
export class Elements {
    constructor({ layers, tweener, connectMedia, startMedia, loadFont }) {
        this.layers = layers;
        this.tweener = tweener;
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
    }

    /** `element_show`: builds the element, puts it on its layer and lets it enter. */
    async show(element) {
        if (this.byId.has(element.id)) return;
        const entry = { id: element.id, element, wrapper: null, cleanups: [], hidden: null, ready: null };
        this.byId.set(element.id, entry);
        entry.ready = this.build(entry);
        await entry.ready;
    }

    async build(entry) {
        const { element } = entry;
        const context = {
            assets: this.assets,
            loadFont: this.loadFont,
            connectMedia: (video, volume) => this.connectMedia(video, volume, element.layer_id ?? null),
            startMedia: this.startMedia,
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
        this.layers.container(element.layer_id ?? null).addChild(wrapper);
        await animate(this.tweener, wrapper, element.enter, "enter", anchor);
    }

    /** `element_hide`: lets the element leave and removes it. */
    async hide(id, exit) {
        const entry = this.byId.get(id);
        if (!entry) return;
        entry.hidden = exit || { preset: "none", duration_ms: 0 };
        this.byId.delete(id);
        if (!entry.wrapper) return; // still loading: removed once it's built
        await animate(this.tweener, entry.wrapper, entry.hidden, "exit", entry.base);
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
            if (existing.video) {
                existing.video.currentTime = 0;
                this.startMedia(existing.video);
            }
            return; // (still loading: it starts once it's there)
        }
        await this.buildClip({ id: key, template: "clip", src, layerId, placement, muted: false, volume, kind });
    }

    /**
     * A clip with a frame around its box, while its placement is edited (#432). It plays with its sound, like a real
     * play (#464), and each preview is a play of its own: pressed again, another one plays alongside (with its own
     * drawn placement) instead of restarting the last.
     */
    async previewClip({ src, volume = 1, kind = "soundboard", layerId = null, placement = null, label = "" }) {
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
            label,
        });
    }

    async buildClip({ id, template, src, layerId, placement, muted, volume = 1, kind = "soundboard", label = null }) {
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
        entry.cleanups.push(() => {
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
        if (label != null) {
            const frame = new Graphics()
                .rect(-box.width / 2, -box.height / 2, box.width, box.height)
                .stroke({ color: PREVIEW_COLOR, width: 4 });
            frame.position.set(box.x + box.width / 2, box.y + box.height / 2);
            frame.rotation = (rotation * Math.PI) / 180;
            const text = new Text({
                text: label,
                style: { fontFamily: FONT_FAMILIES.sans, fontSize: 28, fontWeight: "700", fill: 0x0b1220 },
            });
            const tag = new Graphics().rect(0, 0, text.width + 16, text.height + 8).fill({ color: PREVIEW_COLOR });
            tag.position.set(box.x, box.y);
            text.position.set(box.x + 8, box.y + 4);
            wrapper.addChild(frame, tag, text);
        }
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
        video.addEventListener("ended", finish, { once: true });
        video.addEventListener("error", finish, { once: true });
        this.startMedia(video);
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

    teardown(entry) {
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
                  }
                : {}),
        }));
    }
}
