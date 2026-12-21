// Animated GIFs with PixiJS's GIF support (`pixi.js/gif`, part of pixi.js since v8): several at once, large ones.
// `?gif=<url>` loads a GIF of your own instead of the large test GIF (e.g. a real alert, put next to index.html).
import "pixi.js/gif";
import { Assets, Graphics, Text } from "pixi.js";
import { GifSprite } from "pixi.js/gif";

async function loadGif(src) {
    const started = performance.now();
    // A fresh alias each time, so a scene restart measures the decode again (GIFs decode on load).
    const alias = `${src}#${Math.random()}`;
    const source = await Assets.load({ alias, src, parser: "gif", data: { fps: 12 } });
    return { source, alias, loadMs: Math.round(performance.now() - started) };
}

function describe(source) {
    const frames = source.totalFrames;
    const megabytes = (source.width * source.height * 4 * frames) / 1048576;
    return { width: source.width, height: source.height, frames, durationMs: Math.round(source.duration), textureMB: Math.round(megabytes * 10) / 10 };
}

export default {
    id: "gif",
    title: "GIFs",
    async create(ctx) {
        const { root, fonts, params } = ctx;
        const custom = params.get("gif");
        const [small, large] = await Promise.all([loadGif("assets/small.gif"), loadGif(custom || "assets/large.gif")]);
        const label = (text, x, y) => {
            const t = new Text({ text, style: { fontFamily: fonts.sans, fontSize: 26, fill: 0xffffff, stroke: { color: 0x120c22, width: 5 } } });
            t.position.set(x, y);
            root.addChild(t);
        };

        root.addChild(new Graphics().roundRect(40, 40, 1840, 1000, 24).fill({ color: 0x120c22, alpha: 0.35 }));

        // 24 small GIFs sharing one source, each with its own playback position and speed.
        const sprites = [];
        for (let i = 0; i < 24; i++) {
            const gif = new GifSprite({ source: small.source, animationSpeed: 0.5 + (i % 6) * 0.25 });
            gif.currentFrame = i % small.source.totalFrames;
            gif.position.set(80 + (i % 6) * 140, 110 + Math.floor(i / 6) * 140);
            root.addChild(gif);
            sprites.push(gif);
        }
        label(`24 × small.gif (shared source, different speeds), ${describe(small.source).frames} frames`, 80, 66);

        // The small GIF scaled up (texture filtering at large sizes).
        const big = new GifSprite({ source: small.source });
        big.position.set(80, 690);
        big.scale.set(2.6);
        root.addChild(big);
        label("small.gif at 2.6×", 80, 660);

        // The large GIF, native size and scaled to 1280 px wide.
        const info = describe(large.source);
        const native = new GifSprite({ source: large.source });
        native.position.set(980, 110);
        const maxNative = 860;
        if (native.width > maxNative) native.scale.set(maxNative / native.width);
        root.addChild(native);
        label(`${custom ? "custom" : "large.gif"}: ${info.width}×${info.height}, ${info.frames} frames (${info.textureMB} MB decoded)`, 980, 66);

        const scaled = new GifSprite({ source: large.source, animationSpeed: 0.75 });
        const width = 860;
        scaled.scale.set(width / large.source.width);
        scaled.position.set(980, 110 + native.height + 60);
        if (scaled.y + scaled.height > 1020) scaled.scale.set((1020 - scaled.y) / large.source.height);
        root.addChild(scaled);
        label("same source, second sprite, 0.75× speed", 980, scaled.y - 34);

        return {
            info: () => ({
                small: { ...describe(small.source), loadMs: small.loadMs },
                large: { ...describe(large.source), loadMs: large.loadMs, custom: Boolean(custom) },
                sprites: sprites.length + 3,
            }),
            destroy: async () => {
                await Assets.unload(small.alias);
                await Assets.unload(large.alias);
            },
        };
    },
};
