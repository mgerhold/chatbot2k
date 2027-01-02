// Animated WebPs (#702): the server makes them animated images like GIFs (src/chatbot2k/stage/webp.py), so they're shown
// by a `GifSprite` as well. PixiJS only decodes GIFs into frames, so this decodes a WebP's frames with WebCodecs'
// `ImageDecoder` (available in OBS's browser source) into the same kind of `GifSource`: a texture per frame with its
// start and end. Everything else (speed, loops, the manual clock of the previews) works as for GIFs.
import { CanvasSource, Texture } from "pixi.js";
import { GifSource } from "pixi.js/gif";

// Browsers show a frame of at most 10 ms for 100 ms, as the server counts it for the asset's length.
const MAX_TOO_SHORT_MS = 10;
const DEFAULT_DURATION_MS = 100;

/** Whether an animated image's file is a WebP (else it's a GIF). */
export function isWebp(src) {
    return /\.webp(?:$|[?#])/i.test(src);
}

/** Loads and decodes an animated WebP into a `GifSource`. Throws if it can't be loaded or decoded. */
export async function loadAnimatedWebp(src) {
    if (typeof ImageDecoder === "undefined") throw new Error("This browser can't decode animated WebPs.");
    const response = await fetch(src);
    if (!response.ok) throw new Error(`Loading the animated WebP failed (${response.status}).`);
    const decoder = new ImageDecoder({ data: await response.arrayBuffer(), type: "image/webp" });
    const frames = [];
    try {
        // The tracks first (before them, there's no selected track), then all of the data.
        await decoder.tracks.ready;
        await decoder.completed;
        const count = decoder.tracks.selectedTrack?.frameCount ?? 1;
        let time = 0;
        for (let index = 0; index < count; index += 1) {
            const { image } = await decoder.decode({ frameIndex: index });
            const canvas = document.createElement("canvas");
            canvas.width = image.displayWidth;
            canvas.height = image.displayHeight;
            canvas.getContext("2d").drawImage(image, 0, 0);
            // In microseconds.
            const duration = (image.duration ?? 0) / 1000;
            image.close();
            const delay = duration > MAX_TOO_SHORT_MS ? duration : DEFAULT_DURATION_MS;
            const texture = new Texture({ source: new CanvasSource({ resource: canvas }) });
            frames.push({ start: time, end: time + delay, texture });
            time += delay;
        }
    } catch (error) {
        for (const frame of frames) frame.texture.destroy(true);
        throw error;
    } finally {
        decoder.close();
    }
    return new GifSource(frames);
}
