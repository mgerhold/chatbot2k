// Test textures drawn at runtime with a 2D canvas, so they need no asset files.
import { Texture } from "pixi.js";

function canvasTexture(width, height, draw) {
    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    draw(canvas.getContext("2d"), width, height);
    return Texture.from(canvas);
}

/** A stand-in for a Twitch emote (112x112, the size of a 4x emote): a coloured face. */
export function emoteTexture(hue, mouth = "smile") {
    return canvasTexture(112, 112, (g, w, h) => {
        g.fillStyle = `hsl(${hue} 80% 55%)`;
        g.beginPath();
        g.roundRect(4, 4, w - 8, h - 8, 26);
        g.fill();
        g.fillStyle = "#1a1030";
        g.beginPath();
        g.arc(38, 44, 9, 0, Math.PI * 2);
        g.arc(74, 44, 9, 0, Math.PI * 2);
        g.fill();
        g.strokeStyle = "#1a1030";
        g.lineWidth = 8;
        g.lineCap = "round";
        g.beginPath();
        if (mouth === "smile") g.arc(56, 62, 24, 0.15 * Math.PI, 0.85 * Math.PI);
        else if (mouth === "open") g.ellipse(56, 80, 14, 10, 0, 0, Math.PI * 2);
        else g.moveTo(36, 80), g.lineTo(76, 80);
        g.stroke();
    });
}

/** A small sprite for the stress test (48x48): a glossy ball with a highlight. */
export function ballTexture(hue) {
    return canvasTexture(48, 48, (g) => {
        const gradient = g.createRadialGradient(18, 16, 2, 24, 24, 23);
        gradient.addColorStop(0, "#ffffff");
        gradient.addColorStop(0.25, `hsl(${hue} 90% 65%)`);
        gradient.addColorStop(1, `hsl(${hue} 80% 30%)`);
        g.fillStyle = gradient;
        g.beginPath();
        g.arc(24, 24, 23, 0, Math.PI * 2);
        g.fill();
    });
}
