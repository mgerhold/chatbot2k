// The overlay's renderer (#346, #347): PixiJS on a fixed virtual canvas of 1920×1080, scaled to the browser source
// (Stage concept #345, spike #403). Built to static/js/overlay.bundle.js (a classic script, `npm run build:overlay`)
// and loaded by templates/overlay.html, which owns the event stream and the audio mixer and calls into this API:
//
//   const stage = await window.StageRenderer.start({ host, preview, connectMedia });
//   stage.renderer               // "webgl" | "webgpu" | "canvas", or null if no renderer started (see `stage.error`)
//   stage.applyLayers(state)     // the `stage_layers` message
//   stage.showElement(element)   // `element_show` (elements.js)
//   stage.hideElement(id, exit)  // `element_hide`
//   stage.setElements(elements)  // `stage_elements` (the persistent elements, after connecting)
//   stage.showClip(clip)         // a soundboard or entrance video on its layer (#432, elements.js)
//   stage.previewClip(preview)   // `clip_preview`: a video with a frame, while it's placed (#464: with sound)
//
// `connectMedia(video, volume, layerId, kind)` routes the sound of a video through the mixer (overlay.html) and returns
// a function that disconnects it.
//
// Rendering decisions (#403): PixiJS's default renderer selection (it can fall back to Canvas 2D); only when no
// renderer starts at all, the overlay reports "rendering unavailable" to the Stage page. The canvas is scaled with
// `resolution` (it renders at the size it is shown, so text stays crisp), letterboxed to 16:9.
import { Application, Container } from "pixi.js";
import { Elements } from "./elements.js";
import { attachToTicker, Tweener } from "./tween.js";

import { STAGE_HEIGHT, STAGE_WIDTH } from "./stage.js";

function layout(app, host) {
    const width = host.clientWidth || window.innerWidth;
    const height = host.clientHeight || window.innerHeight;
    const scale = Math.max(0.01, Math.min(width / STAGE_WIDTH, height / STAGE_HEIGHT));
    const resolution = scale * (window.devicePixelRatio || 1);
    app.canvas.style.width = `${STAGE_WIDTH * scale}px`;
    app.canvas.style.height = `${STAGE_HEIGHT * scale}px`;
    app.renderer.resize(STAGE_WIDTH, STAGE_HEIGHT, resolution);
}

/** The layers (`stage_layers`): one container per layer in their order, plus one above them for "no layer". */
class Layers {
    constructor(root) {
        this.root = root;
        this.byId = new Map(); // layer id -> Container
        this.state = { layers: [], sound_routes: {} };
        this.unlayered = new Container({ label: "no layer" });
        root.addChild(this.unlayered);
    }

    apply(state) {
        this.state = { layers: state.layers || [], sound_routes: state.sound_routes || {} };
        const seen = new Set();
        for (const layer of this.state.layers) {
            seen.add(layer.id);
            let container = this.byId.get(layer.id);
            if (!container) {
                container = new Container({ label: `layer ${layer.id}` });
                this.byId.set(layer.id, container);
            }
            container.visible = layer.is_visible;
        }
        // A deleted layer's elements move above the others (like elements on no layer).
        for (const [id, container] of this.byId) {
            if (seen.has(id)) continue;
            for (const child of [...container.children]) this.unlayered.addChild(child);
            container.destroy();
            this.byId.delete(id);
        }
        // From the bottom up; "no layer" stays on top.
        this.root.removeChildren();
        for (const layer of [...this.state.layers].sort((a, b) => a.position - b.position)) {
            this.root.addChild(this.byId.get(layer.id));
        }
        this.root.addChild(this.unlayered);
    }

    /** Where an element on `layerId` goes (`null` or an unknown layer: above every layer). */
    container(layerId) {
        return (layerId != null && this.byId.get(layerId)) || this.unlayered;
    }

    /** The layer a kind of sound plays on (`null`: none). */
    routeOf(kind) {
        const id = this.state.sound_routes[kind];
        return id == null ? null : id;
    }

    layer(id) {
        return this.state.layers.find((layer) => layer.id === id) || null;
    }
}

// The fonts text elements use (the same files as the admin interface, static/fonts).
const FONT_FACES = [
    ["Inter Variable", "inter-latin-wght-normal.woff2", "100 900", "U+0000-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC, U+0304, U+0308, U+0329, U+2000-206F, U+20AC, U+2122, U+2191, U+2193, U+2212, U+2215, U+FEFF, U+FFFD"],
    ["Inter Variable", "inter-latin-ext-wght-normal.woff2", "100 900", "U+0100-02BA, U+02BD-02C5, U+02C7-02CC, U+02CE-02D7, U+02DD-02FF, U+1D00-1DBF, U+1E00-1E9F, U+1EF2-1EFF, U+2020, U+20A0-20AB, U+20AD-20C0, U+2113, U+2C60-2C7F, U+A720-A7FF"],
    ["IBM Plex Mono", "ibm-plex-mono-latin-400-normal.woff2", "400", "U+0000-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC, U+0304, U+0308, U+0329, U+2000-206F, U+20AC, U+2122, U+2191, U+2193, U+2212, U+2215, U+FEFF, U+FFFD"],
    ["IBM Plex Mono", "ibm-plex-mono-latin-ext-400-normal.woff2", "400", "U+0100-02BA, U+02BD-02C5, U+02C7-02CC, U+02CE-02D7, U+02DD-02FF, U+1D00-1DBF, U+1E00-1E9F, U+1EF2-1EFF, U+2020, U+20A0-20AB, U+20AD-20C0, U+2113, U+2C60-2C7F, U+A720-A7FF"],
];

function registerFonts() {
    if (!("FontFace" in window) || !document.fonts) return;
    for (const [family, file, weight, unicodeRange] of FONT_FACES) {
        document.fonts.add(new FontFace(family, `url("/static/fonts/${file}")`, { weight, unicodeRange }));
    }
}

/** Waits (at most 3 s) until the font of a text is loaded, so the text isn't drawn with a fallback font. */
function loadFont(font) {
    if (!document.fonts?.load) return Promise.resolve();
    const timeout = new Promise((resolve) => setTimeout(resolve, 3000));
    return Promise.race([document.fonts.load(font).catch(() => {}), timeout]);
}

async function start({ host, preview = false, connectMedia = () => null } = {}) {
    const app = new Application();
    try {
        await app.init({
            width: STAGE_WIDTH,
            height: STAGE_HEIGHT,
            backgroundAlpha: 0,
            antialias: true,
            autoDensity: false,
            // `preference` left out: PixiJS's default selection, with its own fallbacks.
        });
    } catch (error) {
        return {
            renderer: null,
            error: String(error?.message || error),
            applyLayers() {},
            showElement() {},
            hideElement() {},
            setElements() {},
            showClip() {},
            previewClip() {},
            elements: () => [],
        };
    }
    app.canvas.classList.add("stage-canvas");
    host.appendChild(app.canvas);
    const relayout = () => layout(app, host);
    relayout();
    window.addEventListener("resize", relayout);

    registerFonts();
    const layers = new Layers(app.stage);
    const tweener = new Tweener();
    attachToTicker(tweener, app.ticker);
    const elements = new Elements({ layers, tweener, connectMedia, loadFont });
    return {
        renderer: app.renderer.name,
        error: null,
        preview,
        app,
        layers,
        tweener,
        applyLayers: (state) => layers.apply(state),
        showElement: (element) => elements.show(element),
        hideElement: (id, exit) => elements.hide(id, exit),
        setElements: (list) => elements.replace(list),
        showClip: (clip) => elements.showClip(clip),
        previewClip: (preview) => elements.previewClip(preview),
        elements: () => elements.describe(),
        assetCount: () => elements.assets.size,
    };
}

window.StageRenderer = { start, STAGE_WIDTH, STAGE_HEIGHT };
