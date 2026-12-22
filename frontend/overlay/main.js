// The overlay's renderer (#346, #347): PixiJS on a fixed virtual canvas of 1920×1080, scaled to the browser source
// (Stage concept #345, spike #403). Built to static/js/overlay.bundle.js (a classic script, `npm run build:overlay`)
// and loaded by templates/overlay.html, which owns the event stream and the audio mixer and calls into this API:
//
//   const stage = await window.StageRenderer.start({ host, preview });
//   stage.renderer            // "webgl" | "webgpu" | "canvas", or null if no renderer started (see `stage.error`)
//   stage.applyLayers(state)  // the `stage_layers` message
//
// Rendering decisions (#403): PixiJS's default renderer selection (it can fall back to Canvas 2D); only when no
// renderer starts at all, the overlay reports "rendering unavailable" to the Stage page. The canvas is scaled with
// `resolution` (it renders at the size it is shown, so text stays crisp), letterboxed to 16:9.
import { Application, Container } from "pixi.js";

export const STAGE_WIDTH = 1920;
export const STAGE_HEIGHT = 1080;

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

async function start({ host, preview = false } = {}) {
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
        return { renderer: null, error: String(error?.message || error), applyLayers() {} };
    }
    app.canvas.classList.add("stage-canvas");
    host.appendChild(app.canvas);
    const relayout = () => layout(app, host);
    relayout();
    window.addEventListener("resize", relayout);

    const layers = new Layers(app.stage);
    return {
        renderer: app.renderer.name,
        error: null,
        preview,
        app,
        layers,
        applyLayers: (state) => layers.apply(state),
    };
}

window.StageRenderer = { start, STAGE_WIDTH, STAGE_HEIGHT };
