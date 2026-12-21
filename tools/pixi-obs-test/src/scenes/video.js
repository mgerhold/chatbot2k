// WebM VP9 with an alpha channel as a video texture. Its audio goes through Web Audio
// (media element -> createMediaElementSource -> gain -> analyser -> destination), with a gain in dB.
// `?video=<url>` plays a video of your own instead; `?gain=<dB>` sets the start gain (default -6).
import { Graphics, Sprite, Text, Texture, VideoSource } from "pixi.js";

const dbToGain = (db) => 10 ** (db / 20);
const gainToDb = (gain) => (gain > 0 ? 20 * Math.log10(gain) : -Infinity);

export default {
    id: "video",
    title: "Video + alpha",
    async create(ctx) {
        const { root, fonts, params } = ctx;
        const src = params.get("video") || "assets/alpha.webm";
        const created = performance.now();
        const timings = {};
        const mark = (name) => {
            if (!(name in timings)) timings[name] = Math.round(performance.now() - created);
        };

        const video = document.createElement("video");
        video.crossOrigin = "anonymous";
        video.loop = true;
        video.playsInline = true;
        video.preload = "auto";
        video.src = src;
        video.addEventListener("loadeddata", () => mark("loadeddata"));
        video.addEventListener("playing", () => mark("playing"));

        // Audio: the element's output goes only through the graph (createMediaElementSource takes it over).
        const { context, output } = ctx.audio();
        const gainDb = { value: Number(params.get("gain") ?? -6) };
        const gain = context.createGain();
        gain.gain.value = dbToGain(gainDb.value);
        const analyser = context.createAnalyser();
        analyser.fftSize = 2048;
        context.createMediaElementSource(video).connect(gain);
        gain.connect(analyser);
        analyser.connect(output);
        const samples = new Float32Array(analyser.fftSize);
        let peakHold = 0;

        // Frame statistics from requestVideoFrameCallback: first frame, loops, decoded frame rate.
        let loops = 0;
        let lastMediaTime = -1;
        let presented = 0;
        let firstPresented = null;
        const onFrame = (now, metadata) => {
            mark("firstFrame");
            if (metadata.mediaTime < lastMediaTime) loops++;
            lastMediaTime = metadata.mediaTime;
            presented = metadata.presentedFrames;
            firstPresented ??= { frames: metadata.presentedFrames, time: now };
            if (!stopped) video.requestVideoFrameCallback(onFrame);
        };
        let stopped = false;
        if (video.requestVideoFrameCallback) video.requestVideoFrameCallback(onFrame);

        let autoplay = "with sound";
        try {
            await video.play();
        } catch (error) {
            // A normal browser blocks unmuted autoplay until the first click; OBS allows it.
            autoplay = `blocked (${error.name}), playing muted until a click`;
            video.muted = true;
            await video.play().catch(() => {});
        }
        if (context.state !== "running") await context.resume().catch(() => {});

        const texture = new Texture({ source: new VideoSource({ resource: video, autoPlay: false, autoLoad: true }) });
        mark("texture");

        const style = { fontFamily: fonts.sans, fontSize: 28, fill: 0xffffff, stroke: { color: 0x120c22, width: 5 } };
        const label = (text, x, y) => {
            const t = new Text({ text, style });
            t.position.set(x, y);
            root.addChild(t);
            return t;
        };

        // Half of the area has a coloured backdrop, half is transparent (OBS shows the scene below there).
        root.addChild(new Graphics().roundRect(60, 120, 900, 900, 24).fill({ color: 0x3a6df0, alpha: 0.9 }));
        root.addChild(new Graphics().rect(60, 560, 900, 20).fill(0xffffff));
        label("over a solid backdrop", 80, 130);
        label("over nothing (transparent page)", 1000, 130);

        const sprites = [];
        const addVideo = (x, y, scale) => {
            const sprite = new Sprite(texture);
            sprite.anchor.set(0.5);
            sprite.position.set(x, y);
            sprite.scale.set(scale);
            root.addChild(sprite);
            sprites.push(sprite);
            return sprite;
        };
        addVideo(510, 570, 3);
        addVideo(1250, 420, 1.5);
        const spinning = addVideo(1600, 420, 1.5);
        for (let i = 0; i < 4; i++) addVideo(1100 + i * 220, 860, 0.8);

        const status = label("", 80, 1032);
        ctx.onTick((ticker) => {
            spinning.rotation += 0.0006 * ticker.deltaMS;
            analyser.getFloatTimeDomainData(samples);
            let peak = 0;
            for (const s of samples) peak = Math.max(peak, Math.abs(s));
            peakHold = Math.max(peak, peakHold * 0.97);
            const db = gainToDb(peakHold);
            status.text = `audio ${context.state}, gain ${gainDb.value} dB, meter ${Number.isFinite(db) ? db.toFixed(1) : "−∞"} dBFS, ${video.muted ? "element muted" : "unmuted"}, loops ${loops}`;
        });

        const setGain = (db) => {
            gainDb.value = db;
            gain.gain.setTargetAtTime(dbToGain(db), context.currentTime, 0.02);
        };
        ctx.addControl("Unmute / resume audio", () => {
            video.muted = false;
            context.resume();
            video.play();
        });
        ctx.addControl("Gain −6 dB", () => setGain(gainDb.value - 6));
        ctx.addControl("Gain +6 dB", () => setGain(Math.min(12, gainDb.value + 6)));
        ctx.addControl("Restart video", () => {
            video.currentTime = 0;
            video.play();
        });

        return {
            info: () => ({
                src,
                size: `${video.videoWidth}×${video.videoHeight}`,
                autoplay,
                startMs: timings,
                loops,
                decodedFps: firstPresented && presented > firstPresented.frames
                    ? Math.round(((presented - firstPresented.frames) / ((performance.now() - firstPresented.time) / 1000)) * 10) / 10
                    : null,
                audio: { state: context.state, muted: video.muted, gainDb: gainDb.value, meterDb: Math.round(gainToDb(peakHold) * 10) / 10 },
                alphaMode: texture.source.alphaMode,
            }),
            destroy: () => {
                stopped = true;
                video.pause();
                video.removeAttribute("src");
                video.load();
                gain.disconnect();
                analyser.disconnect();
                texture.destroy(true);
            },
        };
    },
};
