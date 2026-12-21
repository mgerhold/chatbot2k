// PixiJS spike page for the OBS browser source (#403, Stage concept #345). See README.md.
import { Application, Assets, Container } from "pixi.js";
import { GifSprite } from "pixi.js/gif";
import { attachToTicker, Tweener } from "./tween.js";
import { countElements, FrameStats, heapMegabytes } from "./stats.js";
import gifScene from "./scenes/gif.js";
import rendererScene, { probeWebGL } from "./scenes/renderer.js";
import scaleScene from "./scenes/scale.js";
import stressScene from "./scenes/stress.js";
import textScene from "./scenes/text.js";
import tweenScene from "./scenes/tween.js";
import videoScene from "./scenes/video.js";

const STAGE_WIDTH = 1920;
const STAGE_HEIGHT = 1080;
const SCENES = [textScene, gifScene, videoScene, stressScene, tweenScene, scaleScene, rendererScene];
const FONTS = { sans: "Stage Inter", mono: "Stage Mono" };
const BACKGROUNDS = ["checker", "dark", "green", "none"];
const isObs = typeof window.obsstudio === "object";

const params = new URLSearchParams(location.search);
const flag = (name, fallback) => (params.has(name) ? !["0", "false", "no", "off"].includes(params.get(name)) : fallback);

const $ = (id) => document.getElementById(id);
const errors = [];
const results = { tool: "pixi-obs-test (#403)", started: new Date().toISOString(), environment: {}, runs: [], errors };

function reportError(message) {
    errors.push(message);
    console.error("[pixi-obs-test]", message);
    renderStats();
}
window.addEventListener("error", (event) => reportError(`${event.message} (${event.filename}:${event.lineno})`));
window.addEventListener("unhandledrejection", (event) => reportError(`unhandled rejection: ${event.reason?.stack ?? event.reason}`));

// ---- Background, UI visibility -------------------------------------------------------------------------------------
let background = BACKGROUNDS.includes(params.get("bg")) ? params.get("bg") : isObs ? "none" : "checker";
function applyBackground() {
    document.body.dataset.bg = background;
}
applyBackground();
document.body.classList.toggle("hide-ui", !flag("ui", true));
document.body.classList.toggle("hide-stats", !flag("stats", true));

// ---- Audio (one context for the page, created on first use) -------------------------------------------------------
let audio = null;
function getAudio() {
    if (!audio) {
        const context = new AudioContext();
        const output = context.createGain();
        output.connect(context.destination);
        audio = { context, output };
    }
    return audio;
}
const resumeAudio = () => audio?.context.state === "suspended" && audio.context.resume();
window.addEventListener("pointerdown", resumeAudio);
window.addEventListener("keydown", resumeAudio);

// ---- Renderer and layout -------------------------------------------------------------------------------------------
const preview = flag("preview", false);
document.body.classList.toggle("preview", preview);
let fit = params.get("fit") === "css" ? "css" : "resolution";
const rendererPreference = params.get("renderer") ?? "auto";
let app;
let layoutInfo = {};

function layout() {
    const host = $("stage-host");
    const width = host.clientWidth;
    const height = host.clientHeight;
    const scale = Math.min(width / STAGE_WIDTH, height / STAGE_HEIGHT);
    const dpr = window.devicePixelRatio || 1;
    const resolution = fit === "css" ? 1 : scale * dpr;
    const canvas = app.canvas;
    canvas.style.width = `${STAGE_WIDTH * scale}px`;
    canvas.style.height = `${STAGE_HEIGHT * scale}px`;
    app.renderer.resize(STAGE_WIDTH, STAGE_HEIGHT, resolution);
    layoutInfo = {
        fit,
        cssWidth: Math.round(STAGE_WIDTH * scale),
        cssHeight: Math.round(STAGE_HEIGHT * scale),
        scale: Math.round(scale * 1000) / 1000,
        devicePixelRatio: dpr,
        resolution: Math.round(app.renderer.resolution * 1000) / 1000,
        canvasWidth: canvas.width,
        canvasHeight: canvas.height,
    };
}

function showUnavailable(error) {
    const webgl = probeWebGL();
    $("unavailable").hidden = false;
    $("unavailable-detail").textContent = [
        `PixiJS couldn't start a renderer (requested: ${rendererPreference}).`,
        `Error: ${error.message ?? error}`,
        `WebGL2: ${webgl.webgl2}`,
        `WebGL1: ${webgl.webgl}`,
        `navigator.gpu: ${"gpu" in navigator}`,
        `User agent: ${navigator.userAgent}`,
    ].join("\n");
    results.environment.renderer = { error: String(error.message ?? error), webgl };
    console.log("PIXI_OBS_TEST_RESULTS", JSON.stringify(results));
}

async function createApp() {
    const preference = { auto: undefined, webgl: ["webgl"], webgpu: ["webgpu"], canvas: ["canvas"], none: [] }[rendererPreference];
    const application = new Application();
    await application.init({
        width: STAGE_WIDTH,
        height: STAGE_HEIGHT,
        backgroundAlpha: 0,
        antialias: true,
        autoDensity: false,
        preference,
    });
    return application;
}

// ---- Scenes --------------------------------------------------------------------------------------------------------
const root = new Container();
let current = null; // { scene, instance, tickers, tweener, detachTweener }
let switching = Promise.resolve();
let stats;
let fontLoadMs = null;

function setUrl(changes) {
    const url = new URL(location.href);
    for (const [key, value] of Object.entries(changes)) {
        if (value == null) url.searchParams.delete(key);
        else url.searchParams.set(key, String(value));
    }
    history.replaceState(null, "", url);
}

// Destroys a display object and its children, but no shared textures or GIF sources. Careful: GifSprite.destroy(x)
// destroys the shared GifSource for any truthy x, including Container-style options like { children: true }, which
// breaks every other GifSprite on that source.
function destroyTree(object) {
    for (const child of [...object.children]) destroyTree(child);
    if (object instanceof GifSprite) object.destroy(false);
    else object.destroy();
}

async function destroyCurrent() {
    if (!current) return;
    const old = current;
    current = null;
    old.tickers.forEach((fn) => app.ticker.remove(fn));
    old.detachTweener();
    // Display objects first, then the scene's own cleanup (which may unload the assets they used).
    root.removeChildren().forEach(destroyTree);
    try {
        await old.instance?.destroy?.();
    } catch (error) {
        reportError(`destroying ${old.scene.id}: ${error.message}`);
    }
    $("scene-controls").replaceChildren();
}

function switchScene(id, changes = {}) {
    switching = switching.then(async () => {
        const scene = SCENES.find((s) => s.id === id) ?? SCENES[0];
        await destroyCurrent();
        setUrl({ scene: scene.id, ...changes });
        const tweener = new Tweener();
        const entry = { scene, instance: null, tickers: [], tweener, detachTweener: attachToTicker(tweener, app.ticker) };
        current = entry;
        const ctx = {
            app,
            root,
            fonts: FONTS,
            fontLoadMs,
            params: new URLSearchParams(location.search),
            tweener,
            rendererPreference,
            audio: getAudio,
            onTick: (fn) => {
                entry.tickers.push(fn);
                app.ticker.add(fn);
            },
            addControl: (label, onClick, active = false) => {
                const button = document.createElement("button");
                button.type = "button";
                button.textContent = label;
                button.classList.toggle("active", active);
                button.addEventListener("click", onClick);
                $("scene-controls").append(button);
            },
            restart: (more) => switchScene(scene.id, more),
            viewInfo: () => ({ ...layoutInfo }),
            setFit: (value) => {
                fit = value;
                setUrl({ fit: value });
                layout();
                switchScene(scene.id);
            },
        };
        document.querySelectorAll("#scenes button").forEach((b) => b.classList.toggle("active", b.dataset.scene === scene.id));
        try {
            entry.instance = await scene.create(ctx);
        } catch (error) {
            reportError(`scene ${scene.id}: ${error.stack ?? error.message}`);
        }
        stats.reset();
        window.__pixiObsTest.scene = scene.id;
    });
    return switching;
}

// ---- Stats overlay and results -------------------------------------------------------------------------------------
let recording = null; // { until, label }

function environment() {
    const webgl = probeWebGL();
    return {
        userAgent: navigator.userAgent,
        obs: isObs ? { pluginVersion: window.obsstudio.pluginVersion ?? "unknown" } : null,
        renderer: app ? { name: app.renderer.name, requested: rendererPreference, gpu: webgl.webgl2 ?? webgl.webgl, softwareWebGL: webgl.webgl2Software ?? webgl.webglSoftware ?? null } : null,
        view: { ...layoutInfo, window: `${innerWidth}×${innerHeight}`, preview },
        fontLoadMs,
        audioContext: audio ? { state: audio.context.state, sampleRate: audio.context.sampleRate } : null,
    };
}

function renderStats() {
    const lines = [];
    if (app) {
        const now = stats.current();
        const f = now.frameIntervalMs;
        const w = now.workMs;
        const heap = heapMegabytes();
        lines.push(
            `renderer  ${app.renderer.name}${rendererPreference !== "auto" ? ` (forced: ${rendererPreference})` : ""}`,
            `scene     ${current?.scene.id ?? "–"}`,
            `fps       ${now.fps ?? "–"}`,
            `frame ms  p50 ${f.p50 ?? "–"}  p95 ${f.p95 ?? "–"}  p99 ${f.p99 ?? "–"}  max ${f.max ?? "–"}`,
            `work ms   p50 ${w.p50 ?? "–"}  p95 ${w.p95 ?? "–"}  p99 ${w.p99 ?? "–"}`,
            `elements  ${countElements(app.stage)}`,
            `heap      ${heap ? `${heap.used} / ${heap.total} MB` : "n/a"}`,
            `dpr ${layoutInfo.devicePixelRatio}  canvas ${layoutInfo.canvasWidth}×${layoutInfo.canvasHeight}  css ${layoutInfo.cssWidth}×${layoutInfo.cssHeight}  fit ${layoutInfo.fit}`,
            `OBS       ${isObs ? `yes (${window.obsstudio.pluginVersion ?? "?"})` : "no"}`,
        );
        if (recording) lines.push(`RECORDING ${recording.label}: ${Math.max(0, (recording.until - performance.now()) / 1000).toFixed(1)} s left`);
        lines.push(`runs recorded: ${results.runs.length}`);
    }
    for (const error of errors.slice(-3)) lines.push(`ERROR ${error.slice(0, 160)}`);
    $("stats").textContent = lines.join("\n");
    $("stats").classList.toggle("has-errors", errors.length > 0);
}

function resultsJson() {
    results.environment = environment();
    return JSON.stringify(results, null, 2);
}

function showResults() {
    $("results-text").value = resultsJson();
    $("results").hidden = false;
}

async function copyResults() {
    const text = resultsJson();
    console.log("PIXI_OBS_TEST_RESULTS", text);
    try {
        await navigator.clipboard.writeText(text);
        flash("Results copied to the clipboard.");
    } catch {
        showResults();
        $("results-text").select();
        const ok = document.execCommand?.("copy");
        flash(ok ? "Results copied to the clipboard." : "Couldn't copy: select the text in the results box and copy it.");
    }
}

function flash(message) {
    $("flash").textContent = message;
    $("flash").hidden = false;
    clearTimeout(flash.timer);
    flash.timer = setTimeout(() => ($("flash").hidden = true), 3000);
}

/** Records the frame stats of the current scene for `seconds` and adds a run to the results. */
async function record(seconds, label = current?.scene.id) {
    await switching;
    stats.startRecording();
    recording = { until: performance.now() + seconds * 1000, label };
    await new Promise((resolve) => setTimeout(resolve, seconds * 1000));
    const measured = stats.stopRecording();
    recording = null;
    let info = null;
    try {
        info = current?.instance?.info?.() ?? null;
    } catch (error) {
        info = { error: error.message };
    }
    const run = {
        scene: current?.scene.id,
        label,
        params: Object.fromEntries(new URLSearchParams(location.search)),
        renderer: app.renderer.name,
        ...measured,
        elements: countElements(app.stage),
        heapMB: heapMegabytes(),
        info,
    };
    results.runs.push(run);
    console.log("[pixi-obs-test] run", JSON.stringify(run));
    return run;
}

const AUTO_STEPS = [
    ["text", {}],
    ["gif", {}],
    ["video", {}],
    ["stress", { n: 10, kind: "sprite" }],
    ["stress", { n: 50, kind: "sprite" }],
    ["stress", { n: 200, kind: "sprite" }],
    ["stress", { n: 1000, kind: "sprite" }],
    ["stress", { n: 200, kind: "gif" }],
    ["stress", { n: 200, kind: "text" }],
    ["tween", {}],
    ["scale", {}],
    ["renderer", {}],
];

let autoRunning = false;
async function autoRun(secondsPerStep = 8) {
    if (autoRunning) return;
    autoRunning = true;
    window.__pixiObsTest.autoDone = false;
    const warmup = Math.min(1.5, secondsPerStep / 3);
    for (const [id, changes] of AUTO_STEPS) {
        await switchScene(id, { n: null, kind: null, ...changes });
        await new Promise((resolve) => setTimeout(resolve, warmup * 1000));
        const suffix = Object.values(changes).join(" ");
        await record(secondsPerStep - warmup, suffix ? `${id} ${suffix}` : id);
    }
    autoRunning = false;
    window.__pixiObsTest.autoDone = true;
    showResults();
    console.log("PIXI_OBS_TEST_RESULTS", resultsJson());
}

// ---- Controls ------------------------------------------------------------------------------------------------------
function buildUi() {
    const scenes = $("scenes");
    SCENES.forEach((scene, i) => {
        const button = document.createElement("button");
        button.type = "button";
        button.dataset.scene = scene.id;
        button.textContent = `${i + 1} ${scene.title}`;
        button.addEventListener("click", () => switchScene(scene.id));
        scenes.append(button);
    });
    const actions = {
        "record": () => record(Number(params.get("record") ?? 10)),
        "auto": () => autoRun(Number(params.get("autoSeconds") ?? 8)),
        "copy": copyResults,
        "results": () => ($("results").hidden ? showResults() : ($("results").hidden = true)),
        "background": cycleBackground,
        "preview": togglePreview,
        "hide": () => document.body.classList.add("hide-ui"),
    };
    document.querySelectorAll("[data-action]").forEach((el) => el.addEventListener("click", () => actions[el.dataset.action]()));
    window.addEventListener("keydown", (event) => {
        if (event.target instanceof HTMLTextAreaElement) return;
        const key = event.key.toLowerCase();
        const index = Number(event.key) - 1;
        if (index >= 0 && index < SCENES.length) switchScene(SCENES[index].id);
        else if (key === "h") document.body.classList.toggle("hide-ui");
        else if (key === "o") document.body.classList.toggle("hide-stats");
        else if (key === "r") actions.record();
        else if (key === "a") actions.auto();
        else if (key === "c") copyResults();
        else if (key === "j") actions.results();
        else if (key === "b") cycleBackground();
        else if (key === "p") togglePreview();
    });
}

function cycleBackground() {
    background = BACKGROUNDS[(BACKGROUNDS.indexOf(background) + 1) % BACKGROUNDS.length];
    applyBackground();
    setUrl({ bg: background });
}

function togglePreview() {
    const url = new URL(location.href);
    url.searchParams.set("preview", preview ? "0" : "1");
    location.href = url.toString();
}

// ---- Start ---------------------------------------------------------------------------------------------------------
window.__pixiObsTest = { results, errors, scene: null, ready: false, autoDone: false };

async function main() {
    buildUi();
    const fontStart = performance.now();
    try {
        await Assets.load([
            { src: "dist/fonts/inter-latin-wght-normal.woff2", data: { family: FONTS.sans, weights: ["400", "700", "800"] } },
            { src: "dist/fonts/ibm-plex-mono-latin-400-normal.woff2", data: { family: FONTS.mono } },
        ]);
    } catch (error) {
        reportError(`fonts: ${error.message}`);
    }
    fontLoadMs = Math.round(performance.now() - fontStart);

    try {
        app = await createApp();
    } catch (error) {
        showUnavailable(error);
        window.__pixiObsTest.ready = true;
        window.__pixiObsTest.unavailable = true;
        return;
    }
    $("stage-host").append(app.canvas);
    app.stage.addChild(root);
    stats = new FrameStats(app.ticker);
    layout();
    new ResizeObserver(layout).observe($("stage-host"));
    window.__pixiObsTest.app = app;
    window.__pixiObsTest.record = record;
    window.__pixiObsTest.switchScene = switchScene;
    window.__pixiObsTest.environment = environment;
    setInterval(renderStats, 250);

    await switchScene(params.get("scene") ?? "text");
    window.__pixiObsTest.ready = true;
    if (params.has("auto")) autoRun(Number(params.get("autoSeconds") ?? 8));
}

main();
