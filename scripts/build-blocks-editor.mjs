// Builds the block editor bundle (#436): frontend/blocks_editor.js → static/js/blocks_editor.bundle.js.
// `--watch` rebuilds on changes (with a source map, unminified), as `npm run dev` does for the other bundles.
//
// Two aliases keep the bundle smaller:
// - Blockly's code generators (blockly/javascript, blockly/python, …) are replaced by an empty stub.
//   @blockly/field-multilineinput imports them for its optional text block, which isn't used: the server writes the
//   code (chatbot2k.visual_scripts.blocks_to_code). They would add ~140 kB.
// - The English messages are imported from the plain file: the ESM wrapper (blockly/msg/en.mjs) adds ~40 kB of export
//   names.
import * as esbuild from "esbuild";

const watch = process.argv.includes("--watch");
const stub = "./frontend/blockly-generators-stub.js";

const options = {
    entryPoints: ["frontend/blocks_editor.js"],
    outfile: "static/js/blocks_editor.bundle.js",
    bundle: true,
    format: "esm",
    minify: !watch,
    sourcemap: watch,
    legalComments: "none",
    logLevel: "info",
    alias: {
        "blockly/dart": stub,
        "blockly/javascript": stub,
        "blockly/lua": stub,
        "blockly/php": stub,
        "blockly/python": stub,
        "blockly-messages-en": "./node_modules/blockly/msg/en.js",
    },
};

if (watch) {
    const context = await esbuild.context(options);
    await context.watch();
} else {
    await esbuild.build(options);
}
