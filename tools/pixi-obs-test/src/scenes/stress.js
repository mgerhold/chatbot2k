// Stress test: N animated elements at 1920x1080. `?n=200` sets the count, `?kind=sprite|gif|text|mixed` the kind.
// Every element moves, rotates and pulses each frame, like many alerts or particles at once.
import "pixi.js/gif";
import { Assets, Container, Sprite, Text } from "pixi.js";
import { GifSprite } from "pixi.js/gif";
import { ballTexture } from "../textures.js";

export const PRESETS = [10, 50, 200, 1000];
export const KINDS = ["sprite", "gif", "text", "mixed"];

export default {
    id: "stress",
    title: "Stress",
    async create(ctx) {
        const { root, fonts, params } = ctx;
        const n = Math.max(1, Math.min(20000, Number(params.get("n") ?? 200)));
        const kind = KINDS.includes(params.get("kind")) ? params.get("kind") : "sprite";
        const textures = Array.from({ length: 8 }, (_, i) => ballTexture(i * 45));
        const gifAlias = `stress-gif-${Math.random()}`;
        const gif = kind === "gif" || kind === "mixed" ? await Assets.load({ alias: gifAlias, src: "assets/small.gif", parser: "gif" }) : null;
        const textStyle = { fontFamily: fonts.sans, fontSize: 28, fontWeight: "700", fill: 0xffffff, stroke: { color: 0x120c22, width: 4 } };

        const layer = new Container();
        root.addChild(layer);
        const items = [];
        for (let i = 0; i < n; i++) {
            const type = kind === "mixed" ? KINDS[i % 3] : kind;
            let object;
            if (type === "gif") {
                object = new GifSprite({ source: gif, animationSpeed: 0.75 + Math.random() * 0.5 });
                object.scale.set(0.5);
            } else if (type === "text") {
                object = new Text({ text: `Viewer${i}`, style: textStyle });
            } else {
                object = new Sprite(textures[i % textures.length]);
            }
            object.anchor.set(0.5);
            object.position.set(Math.random() * 1920, Math.random() * 1080);
            layer.addChild(object);
            items.push({
                object,
                vx: (Math.random() - 0.5) * 0.4,
                vy: (Math.random() - 0.5) * 0.4,
                spin: (Math.random() - 0.5) * 0.006,
                phase: Math.random() * Math.PI * 2,
                base: object.scale.x,
            });
        }

        ctx.onTick((ticker) => {
            const dt = ticker.deltaMS;
            const t = ticker.lastTime / 1000;
            for (const item of items) {
                const o = item.object;
                o.x += item.vx * dt;
                o.y += item.vy * dt;
                if (o.x < 0 || o.x > 1920) item.vx = -item.vx;
                if (o.y < 0 || o.y > 1080) item.vy = -item.vy;
                o.rotation += item.spin * dt;
                o.scale.set(item.base * (1 + 0.15 * Math.sin(t * 3 + item.phase)));
                o.alpha = 0.75 + 0.25 * Math.sin(t * 2 + item.phase);
            }
        });

        const label = new Text({ text: `${n} × ${kind}`, style: { ...textStyle, fontSize: 64, stroke: { color: 0x120c22, width: 8 } } });
        label.position.set(60, 980);
        root.addChild(label);

        const go = (changes) => ctx.restart(changes);
        for (const preset of PRESETS) ctx.addControl(String(preset), () => go({ n: preset }), n === preset);
        for (const k of KINDS) ctx.addControl(k, () => go({ kind: k }), kind === k);

        return {
            params: { n, kind },
            info: () => ({ n, kind }),
            destroy: async () => {
                textures.forEach((texture) => texture.destroy(true));
                if (gif) await Assets.unload(gifAlias);
            },
        };
    },
};
