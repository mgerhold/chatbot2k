// Text: a custom web font, outline and drop shadow, sizes, long names, emoji, and emotes as image + text runs.
import { BitmapText, Container, Graphics, HTMLText, Sprite, Text } from "pixi.js";
import { emoteTexture } from "../textures.js";

const WHITE = 0xffffff;

/** Lays out text runs and emote images on one line, like a chat message or a name with emotes. */
export function richLine(parts, style) {
    const line = new Container();
    const size = style.fontSize ?? 26;
    let x = 0;
    for (const part of parts) {
        if (typeof part === "string") {
            const text = new Text({ text: part, style });
            text.anchor.set(0, 0.5);
            text.position.set(x, 0);
            line.addChild(text);
            x += text.width;
        } else {
            const sprite = new Sprite(part);
            const height = size * 1.25;
            sprite.scale.set(height / part.height);
            sprite.anchor.set(0, 0.5);
            sprite.position.set(x + size * 0.08, 0);
            line.addChild(sprite);
            x += sprite.width + size * 0.16;
        }
    }
    return line;
}

/** Shortens a text with an ellipsis until it fits `maxWidth` (names in templates have a fixed box). */
function ellipsize(text, maxWidth) {
    const full = text.text;
    if (text.width <= maxWidth) return false;
    let low = 0;
    let high = full.length;
    while (low < high) {
        const middle = Math.ceil((low + high) / 2);
        text.text = `${full.slice(0, middle).trimEnd()}…`;
        if (text.width <= maxWidth) low = middle;
        else high = middle - 1;
    }
    text.text = `${full.slice(0, low).trimEnd()}…`;
    return true;
}

export default {
    id: "text",
    title: "Text",
    async create(ctx) {
        const { root, fonts } = ctx;
        const started = performance.now();
        const sans = (size, extra = {}) => ({ fontFamily: fonts.sans, fontSize: size, fill: WHITE, ...extra });
        const outline = { color: 0x1a1030, width: 8, join: "round" };
        const shadow = { color: 0x000000, alpha: 0.7, blur: 6, distance: 6, angle: Math.PI / 3 };

        const panel = new Graphics().roundRect(40, 40, 1840, 1000, 24).fill({ color: 0x120c22, alpha: 0.55 });
        root.addChild(panel);

        const add = (object, x, y) => {
            object.position.set(x, y);
            root.addChild(object);
            return object;
        };

        // ---- Left column: the font itself and sizes ------------------------------------------------------------------
        add(new Text({ text: `Web font "${fonts.sans}" (Inter, loaded with Assets.load)`, style: sans(30, { fontWeight: "700" }) }), 80, 70);
        add(new Text({ text: "The same line in the browser's fallback sans-serif", style: { ...sans(30), fontFamily: "sans-serif", fill: 0xa89cc8 } }), 80, 112);
        add(new Text({ text: `Mono "${fonts.mono}": 0123456789 {}[]<>=`, style: { ...sans(30), fontFamily: fonts.mono, fill: 0xbfe3ff } }), 80, 154);

        let y = 214;
        for (const size of [12, 16, 20, 28, 40, 64]) {
            add(new Text({ text: size < 40 ? `${size}px Quick brown fox, Größe 1920×1080` : `${size}px Größe, Wölfe`, style: sans(size) }), 80, y);
            y += size * 1.35 + 6;
        }
        add(new Text({ text: "160px", style: sans(160, { fontWeight: "800", stroke: outline, dropShadow: shadow, padding: 16 }) }), 70, y - 10);

        // ---- Right column: outline, shadow, long names, emoji, emotes ------------------------------------------------
        const right = 980;
        add(new Text({ text: "Outline 8px", style: sans(64, { fontWeight: "800", stroke: outline, padding: 8 }) }), right, 70);
        add(new Text({ text: "Drop shadow", style: sans(64, { fontWeight: "800", dropShadow: shadow, padding: 12 }) }), right + 420, 70);
        add(new Text({ text: "Outline + shadow, thick", style: sans(56, { fontWeight: "800", fill: 0xffd84d, stroke: { color: 0x3a0d5c, width: 14, join: "round" }, dropShadow: { ...shadow, blur: 10, distance: 8 }, padding: 20 }) }), right, 160);

        const longName = "xX_TheVeryLongestDisplayNameOnTwitch_Xx (Ölfrid von Größenwahn-Überlänge)";
        const wrapped = add(new Text({ text: `Wrapped: ${longName}`, style: sans(34, { wordWrap: true, wordWrapWidth: 820, breakWords: true, stroke: { color: 0x1a1030, width: 5 } }) }), right, 250);
        const cut = add(new Text({ text: longName, style: sans(34, { fontWeight: "700" }) }), right, wrapped.y + wrapped.height + 14);
        const wasCut = ellipsize(cut, 820);
        add(new Graphics().rect(right + 820, cut.y - 4, 2, 48).fill(0xff5577), 0, 0);

        add(new Text({ text: "Emoji: 🎉 🔥 💜 👀 🐸 🇩🇪 👍🏽", style: sans(44) }), right, cut.y + 74);
        add(new Text({ text: "Emoji with outline: 🎉 💜 🐸", style: sans(44, { stroke: outline, padding: 8 }) }), right, cut.y + 134);

        const emotes = [emoteTexture(280), emoteTexture(30, "open"), emoteTexture(140, "flat")];
        const emoteStyle = sans(40, { fontWeight: "700", stroke: { color: 0x1a1030, width: 6, join: "round" }, padding: 6 });
        const run1 = richLine(["Thanks ", emotes[0], " CoolViewer42 ", emotes[1], emotes[1], " for the raid!"], emoteStyle);
        add(run1, right, cut.y + 230);
        const run2 = richLine([emotes[2], " Name", emotes[0], "WithEmote ", emotes[1]], sans(28, { fill: 0xbfe3ff }));
        add(run2, right, cut.y + 290);

        // HTMLText (SVG foreignObject): CSS text-shadow and -webkit-text-stroke, for comparison with canvas Text.
        const html = add(new HTMLText({
            text: "<b>HTMLText</b> with <i>CSS</i> 🎉 <span style='color:#ffd84d'>inline styles</span>",
            style: { ...sans(34), cssOverrides: ["text-shadow: 3px 3px 4px rgba(0,0,0,0.8)", "-webkit-text-stroke: 1px #1a1030"] },
        }), right, cut.y + 330);

        // Text that changes every frame: canvas Text re-rasterizes, BitmapText (dynamic atlas) only re-lays out glyphs.
        const counterText = add(new Text({ text: "", style: sans(34, { fill: 0x9dffb0 }) }), right, cut.y + 400);
        const counterBitmap = add(new BitmapText({ text: "", style: sans(34, { fill: 0x9dffb0 }) }), right, cut.y + 450);
        let frames = 0;
        ctx.onTick(() => {
            frames++;
            counterText.text = `Text, updated every frame: ${frames}`;
            counterBitmap.text = `BitmapText, updated every frame: ${frames}`;
        });

        const buildMs = performance.now() - started;
        return {
            info: () => ({
                fontLoadMs: ctx.fontLoadMs,
                fontAvailable: document.fonts.check(`30px "${fonts.sans}"`) && document.fonts.check(`30px "${fonts.mono}"`),
                buildMs: Math.round(buildMs),
                longNameEllipsized: wasCut,
                emoteRunWidth: Math.round(run1.width),
                htmlTextWidth: Math.round(html.width),
            }),
            destroy: () => emotes.forEach((texture) => texture.destroy(true)),
        };
    },
};
