// Copies the self-hosted web fonts from node_modules to static/fonts/, so the site never loads fonts from a
// third-party server (which would send visitors' IP addresses to that server).
import { copyFileSync, mkdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const target = join(root, "static", "fonts");

const fonts = [
    ["@fontsource-variable/inter/files/inter-latin-wght-normal.woff2", "inter-latin-wght-normal.woff2"],
    ["@fontsource-variable/inter/files/inter-latin-ext-wght-normal.woff2", "inter-latin-ext-wght-normal.woff2"],
    ["@fontsource/ibm-plex-mono/files/ibm-plex-mono-latin-400-normal.woff2", "ibm-plex-mono-latin-400-normal.woff2"],
    [
        "@fontsource/ibm-plex-mono/files/ibm-plex-mono-latin-ext-400-normal.woff2",
        "ibm-plex-mono-latin-ext-400-normal.woff2",
    ],
    ["@fontsource/ibm-plex-mono/files/ibm-plex-mono-latin-500-normal.woff2", "ibm-plex-mono-latin-500-normal.woff2"],
    [
        "@fontsource/ibm-plex-mono/files/ibm-plex-mono-latin-ext-500-normal.woff2",
        "ibm-plex-mono-latin-ext-500-normal.woff2",
    ],
    ["@fontsource-variable/inter/LICENSE", "LICENSE-Inter.txt"],
    ["@fontsource/ibm-plex-mono/LICENSE", "LICENSE-IBM-Plex-Mono.txt"],
];

mkdirSync(target, { recursive: true });
for (const [source, name] of fonts) {
    copyFileSync(join(root, "node_modules", source), join(target, name));
}
console.log(`Copied ${fonts.length} font files to ${target}`);
