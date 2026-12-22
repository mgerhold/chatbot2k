// Copies the images and cursors of the block editor (#436) from node_modules to static/blockly-media/, so Blockly
// never loads them from a third-party server (its default). Sounds are off, so they aren't copied.
import { copyFileSync, mkdirSync, readdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const source = join(root, "node_modules", "blockly", "media");
const target = join(root, "static", "blockly-media");

mkdirSync(target, { recursive: true });
const files = readdirSync(source).filter((name) => !name.endsWith(".mp3"));
for (const name of files) {
    copyFileSync(join(source, name), join(target, name));
}
copyFileSync(join(root, "node_modules", "blockly", "LICENSE"), join(target, "LICENSE-Blockly.txt"));
console.log(`Copied ${files.length} Blockly media files to ${target}`);
