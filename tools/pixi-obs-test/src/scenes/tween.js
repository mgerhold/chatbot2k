// The tween engine demo: moves with every easing, fades, scales, rotation. After each pass it checks that every end
// state is exact and how late (relative to start + duration) each tween ended. "Lag spike" blocks the main thread for
// 250 ms during a pass: the tweens still end on time, because they run on absolute time.
import { Container, Graphics, Text } from "pixi.js";
import { Easing } from "../tween.js";

const DURATION = 1500;
const LEFT = 420;
const RIGHT = 1380;

export default {
    id: "tween",
    title: "Tweens",
    async create(ctx) {
        const { root, fonts, tweener } = ctx;
        const style = (size, fill = 0xffffff) => ({ fontFamily: fonts.sans, fontSize: size, fill, stroke: { color: 0x120c22, width: 4 } });
        root.addChild(new Graphics().roundRect(40, 40, 1840, 1000, 24).fill({ color: 0x120c22, alpha: 0.45 }));

        const names = Object.keys(Easing);
        const rows = names.map((name, i) => {
            const y = 80 + i * 62;
            root.addChild(new Graphics().rect(LEFT, y + 24, RIGHT - LEFT + 48, 2).fill({ color: 0xffffff, alpha: 0.2 }));
            const label = new Text({ text: name, style: style(28) });
            label.position.set(80, y + 8);
            root.addChild(label);
            const box = new Graphics().roundRect(0, 0, 48, 48, 10).fill(0xb98cff);
            box.position.set(LEFT, y);
            root.addChild(box);
            return { name, box };
        });

        // Fade, scale, rotation and a combined move on the right.
        const make = (color, x, y) => {
            const shape = new Graphics().roundRect(-50, -50, 100, 100, 18).fill(color);
            shape.position.set(x, y);
            root.addChild(shape);
            return shape;
        };
        const fade = make(0x5fd38d, 1560, 130);
        const scale = make(0xf2c94c, 1760, 130);
        const spin = make(0xeb5757, 1560, 330);
        const combo = new Container();
        combo.addChild(new Graphics().circle(0, 0, 40).fill(0x56ccf2));
        combo.position.set(1760, 330);
        root.addChild(combo);
        for (const [text, x, y] of [["alpha", 1560, 190], ["scale", 1760, 190], ["rotation", 1560, 390], ["x, y, alpha", 1760, 390]]) {
            const t = new Text({ text, style: style(22, 0xc8bfe0) });
            t.anchor.set(0.5, 0);
            t.position.set(x, y);
            root.addChild(t);
        }

        const report = new Text({ text: "running the first pass…", style: { ...style(26), wordWrap: true, wordWrapWidth: 420, lineHeight: 36 } });
        report.position.set(1440, 470);
        root.addChild(report);

        const results = { passes: 0, checked: 0, exact: 0, mismatches: [], maxLateMs: 0, lateMs: [] };
        let lagNext = false;
        let alive = true;

        // Runs one tween and records whether it ended exactly on its end values, and how late its last frame was.
        const run = (target, props, options) => {
            const tween = tweener.to(target, props, options);
            const expectedEnd = tween.endTime;
            return tween.finished.then((completed) => {
                if (!completed || !alive) return;
                const late = tweener.now() - expectedEnd;
                results.lateMs.push(late);
                results.maxLateMs = Math.max(results.maxLateMs, late);
                for (const [path, value] of Object.entries(props)) {
                    const actual = path.split(".").reduce((o, k) => o[k], target);
                    results.checked++;
                    if (actual === value) results.exact++;
                    else if (results.mismatches.length < 10) results.mismatches.push({ path, expected: value, actual });
                }
            });
        };

        const pass = async (forward) => {
            const x = forward ? RIGHT : LEFT;
            const all = rows.map(({ name, box }) => run(box, { x }, { duration: DURATION, easing: name }));
            all.push(run(fade, { alpha: forward ? 0.05 : 1 }, { duration: DURATION, easing: "sineInOut" }));
            all.push(run(scale, { "scale.x": forward ? 1.8 : 1, "scale.y": forward ? 0.6 : 1 }, { duration: DURATION, easing: "backOut" }));
            all.push(run(spin, { rotation: forward ? Math.PI : 0 }, { duration: DURATION, easing: "cubicInOut" }));
            all.push(run(combo, { x: forward ? 1660 : 1760, y: forward ? 280 : 330, alpha: forward ? 0.4 : 1 }, { duration: DURATION / 2, delay: DURATION / 4, easing: "quadInOut" }));
            if (lagNext) {
                lagNext = false;
                setTimeout(() => {
                    const until = performance.now() + 250;
                    while (performance.now() < until) { /* block the main thread */ }
                    results.lagSpikes = (results.lagSpikes ?? 0) + 1;
                }, DURATION / 3);
            }
            await Promise.all(all);
            results.passes++;
            const sortedLate = [...results.lateMs].sort((a, b) => a - b);
            report.text = [
                `pass ${results.passes}: ${results.exact}/${results.checked} end values exact`,
                `ended late by: max ${results.maxLateMs.toFixed(1)} ms, median ${sortedLate[Math.floor(sortedLate.length / 2)].toFixed(1)} ms (≤ 1 frame expected)`,
                results.mismatches.length ? `MISMATCH: ${JSON.stringify(results.mismatches[0])}` : "",
                results.lagSpikes ? `lag spikes so far: ${results.lagSpikes}` : "",
            ].filter(Boolean).join("\n");
        };

        (async () => {
            let forward = true;
            while (alive) {
                await pass(forward);
                forward = !forward;
                await tweener.wait(400);
            }
        })();

        ctx.addControl("Lag spike (250 ms) in the next pass", () => {
            lagNext = true;
        });

        return {
            info: () => ({
                passes: results.passes,
                endValuesExact: `${results.exact}/${results.checked}`,
                allExact: results.checked > 0 && results.exact === results.checked,
                maxLateMs: Math.round(results.maxLateMs * 10) / 10,
                lagSpikes: results.lagSpikes ?? 0,
                mismatches: results.mismatches,
                running: tweener.size,
            }),
            destroy: () => {
                alive = false;
            },
        };
    },
};
