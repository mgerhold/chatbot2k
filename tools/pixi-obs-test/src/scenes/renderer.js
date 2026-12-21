// Renderer detection ("no WebGL" check): what the browser offers and what PixiJS's autoDetectRenderer picks.
// Run it once with OBS's hardware acceleration on and once with it off. `?renderer=` forces one renderer for the whole
// page (webgl, webgpu, canvas, or none to see the "rendering unavailable" message).
import { autoDetectRenderer, Graphics, isWebGLSupported, isWebGPUSupported, Text } from "pixi.js";

/** Plain browser checks, without PixiJS. */
export function probeWebGL() {
    const result = {};
    for (const type of ["webgl2", "webgl"]) {
        try {
            const canvas = document.createElement("canvas");
            const gl = canvas.getContext(type, { failIfMajorPerformanceCaveat: false });
            if (!gl) {
                result[type] = "unavailable";
                continue;
            }
            const debug = gl.getExtension("WEBGL_debug_renderer_info");
            result[type] = debug ? gl.getParameter(debug.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER);
            const strict = document.createElement("canvas").getContext(type, { failIfMajorPerformanceCaveat: true });
            result[`${type}PerformanceCaveat`] = !strict;
            // failIfMajorPerformanceCaveat doesn't catch SwiftShader in current Chromium, so check the name too.
            result[`${type}Software`] = /swiftshader|llvmpipe|softpipe|software|basic render/i.test(result[type]);
            gl.getExtension("WEBGL_lose_context")?.loseContext();
        } catch (error) {
            result[type] = `error: ${error.message}`;
        }
    }
    return result;
}

export async function probeRenderers() {
    const results = {};
    const withTimeout = (promise, ms) => Promise.race([promise, new Promise((_, reject) => setTimeout(() => reject(new Error(`timeout after ${ms} ms`)), ms))]);
    results.navigatorGpu = "gpu" in navigator;
    results.isWebGPUSupported = await withTimeout(isWebGPUSupported(), 3000).catch((e) => `error: ${e.message}`);
    results.isWebGLSupported = isWebGLSupported(false);
    results.isWebGLSupportedStrict = isWebGLSupported(true);
    results.init = {};
    for (const preference of ["webgl", "webgpu", "canvas"]) {
        const started = performance.now();
        try {
            const renderer = await withTimeout(autoDetectRenderer({ preference: [preference], width: 64, height: 64 }), 5000);
            results.init[preference] = { ok: true, name: renderer.name, ms: Math.round(performance.now() - started) };
            renderer.destroy();
        } catch (error) {
            results.init[preference] = { ok: false, error: String(error.message ?? error) };
        }
    }
    return results;
}

export default {
    id: "renderer",
    title: "Renderer / no WebGL",
    async create(ctx) {
        const { root, fonts, app } = ctx;
        root.addChild(new Graphics().roundRect(40, 40, 1840, 1000, 24).fill({ color: 0x120c22, alpha: 0.85 }));
        const text = new Text({ text: "probing…", style: { fontFamily: fonts.mono, fontSize: 26, fill: 0xffffff, lineHeight: 38, wordWrap: true, wordWrapWidth: 1760 } });
        text.position.set(80, 80);
        root.addChild(text);

        const webgl = probeWebGL();
        const renderers = await probeRenderers();
        const lines = [
            `This page renders with: ${app.renderer.name}  (requested: ${ctx.rendererPreference})`,
            "",
            "Browser:",
            `  WebGL2: ${webgl.webgl2}${webgl.webgl2Software ? "  (SOFTWARE rendering)" : ""}${webgl.webgl2PerformanceCaveat ? "  (major performance caveat)" : ""}`,
            `  WebGL1: ${webgl.webgl}${webgl.webglSoftware ? "  (SOFTWARE rendering)" : ""}${webgl.webglPerformanceCaveat ? "  (major performance caveat)" : ""}`,
            `  navigator.gpu: ${renderers.navigatorGpu}`,
            "",
            "PixiJS:",
            `  isWebGLSupported(): ${renderers.isWebGLSupported}   with failIfMajorPerformanceCaveat: ${renderers.isWebGLSupportedStrict}`,
            `  isWebGPUSupported(): ${renderers.isWebGPUSupported}`,
            ...Object.entries(renderers.init).map(([name, r]) => `  init ${name.padEnd(7)}: ${r.ok ? `ok (${r.name}, ${r.ms} ms)` : `FAILED: ${r.error}`}`),
            "",
            "autoDetectRenderer tries webgl, then webgpu, then canvas (PixiJS 8 has a Canvas 2D renderer as a last resort).",
            "Run this once with OBS's browser source hardware acceleration off: is WebGL software (SwiftShader) or gone?",
            "?renderer=canvas forces the Canvas renderer for every scene, to compare frame times.",
        ];
        text.text = lines.join("\n");
        return { info: () => ({ active: app.renderer.name, webgl, ...renderers }) };
    },
};
