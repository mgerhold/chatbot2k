// Scaling: the fixed 1920x1080 stage at the browser source's size (e.g. 1280x720). Fine lines and small text show
// whether the result is crisp. Two modes (`?fit=`):
// - `resolution` (default): the renderer renders at the output size (resolution = scale × devicePixelRatio), so text
//   is rasterized at the size it's shown at.
// - `css`: the renderer always renders 1920x1080 and the browser scales the canvas (cheaper to set up, blurrier).
import { Graphics, Text } from "pixi.js";

export default {
    id: "scale",
    title: "Scaling",
    async create(ctx) {
        const { root, fonts } = ctx;
        const style = (size, extra = {}) => ({ fontFamily: fonts.sans, fontSize: size, fill: 0xffffff, ...extra });
        root.addChild(new Graphics().rect(0, 0, 1920, 1080).fill({ color: 0x120c22, alpha: 0.8 }));

        // 1 px and 2 px line grids, a checkerboard of 1 px cells, circles.
        const grid = new Graphics();
        for (let x = 80; x <= 560; x += 8) grid.rect(x, 80, 1, 240).fill(0xffffff);
        for (let x = 640; x <= 1120; x += 12) grid.rect(x, 80, 2, 240).fill(0xffffff);
        for (let y = 0; y < 120; y++) for (let x = 0; x < 120; x++) if ((x + y) % 2 === 0) grid.rect(1200 + x, 80 + y, 1, 1).fill(0xffffff);
        for (let r = 20; r <= 120; r += 20) grid.circle(1560, 200, r).stroke({ color: 0x56ccf2, width: 1.5 });
        root.addChild(grid);
        const label = (text, x, y, size = 22) => {
            const t = new Text({ text, style: style(size, { fill: 0xc8bfe0 }) });
            t.position.set(x, y);
            root.addChild(t);
            return t;
        };
        label("1 px lines, 8 px apart", 80, 330);
        label("2 px lines, 12 px apart", 640, 330);
        label("1 px checkerboard", 1200, 210);

        let y = 400;
        for (const size of [10, 12, 14, 16, 20, 24, 32, 48]) {
            label(`${size}px The quick brown fox jumps over the lazy dog. 0123456789 ÄÖÜ äöü ß`, 80, y, size).style.fill = 0xffffff;
            y += size * 1.5 + 4;
        }
        const outlined = new Text({ text: "Outlined 72px", style: style(72, { fontWeight: "800", stroke: { color: 0x3a0d5c, width: 10, join: "round" }, padding: 10 }) });
        outlined.position.set(80, y + 10);
        root.addChild(outlined);

        const status = label("", 720, 730, 30);
        status.style.fill = 0xffffff;
        status.style.lineHeight = 44;
        const show = () => {
            const view = ctx.viewInfo();
            status.text = [
                `output: ${view.cssWidth}×${view.cssHeight} CSS px (scale ${view.scale})`,
                `devicePixelRatio: ${view.devicePixelRatio}`,
                `fit: ${view.fit}`,
                `renderer resolution: ${view.resolution}`,
                `canvas backing store: ${view.canvasWidth}×${view.canvasHeight}`,
            ].join("\n");
        };
        show();
        const interval = setInterval(show, 500);
        ctx.addControl("fit: resolution", () => ctx.setFit("resolution"), ctx.viewInfo().fit === "resolution");
        ctx.addControl("fit: css", () => ctx.setFit("css"), ctx.viewInfo().fit === "css");

        return {
            info: () => ctx.viewInfo(),
            destroy: () => clearInterval(interval),
        };
    },
};
