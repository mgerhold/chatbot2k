// Builds the PixiJS spike page (#403) into tools/pixi-obs-test/dist/ (not committed; not part of `npm run build`, so
// the app's bundle and the committed static/ files stay untouched).
//
//   node tools/pixi-obs-test/build.mjs          build once
//   node tools/pixi-obs-test/build.mjs --serve  build, rebuild on changes, and serve http://localhost:8767/
import { copyFileSync, mkdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import * as esbuild from "esbuild";

const here = dirname(fileURLToPath(import.meta.url));
const root = join(here, "..", "..");
const dist = join(here, "dist");
const port = Number(process.env.PORT ?? 8767);

// The test fonts come from the packages the app already self-hosts (OFL licensed).
mkdirSync(join(dist, "fonts"), { recursive: true });
for (const [source, name] of [
    ["@fontsource-variable/inter/files/inter-latin-wght-normal.woff2", "inter-latin-wght-normal.woff2"],
    ["@fontsource/ibm-plex-mono/files/ibm-plex-mono-latin-400-normal.woff2", "ibm-plex-mono-latin-400-normal.woff2"],
]) {
    copyFileSync(join(root, "node_modules", source), join(dist, "fonts", name));
}

const options = {
    entryPoints: [join(here, "src", "main.js")],
    bundle: true,
    // A classic script (not a module), so the page also loads where module scripts are restricted.
    format: "iife",
    minify: true,
    sourcemap: true,
    // OBS 28+ ships CEF 103 or newer.
    target: "chrome103",
    outfile: join(dist, "pixi-obs-test.js"),
    logLevel: "info",
};

if (process.argv.includes("--serve")) {
    const context = await esbuild.context(options);
    await context.watch();
    await context.serve({ servedir: here, port });
    console.log(`\nPixiJS OBS test: http://localhost:${port}/  (Ctrl+C to stop)`);
} else {
    await esbuild.build({ ...options, metafile: true }).then((result) => {
        const bytes = Object.values(result.metafile.outputs).find((o) => o.entryPoint)?.bytes ?? 0;
        console.log(`Bundle: ${(bytes / 1024).toFixed(0)} KiB (minified, before gzip)`);
    });
}
