# PixiJS OBS browser source test

The spike page for #403, the Stage concept (#345). Before the renderer is built (#347), it checks PixiJS's open points
in the OBS browser source with measurements:

- text with a custom web font, outline and shadow, emoji, and emotes
- animated GIFs
- WebM with alpha and its audio
- frame times with many elements
- renderer detection without WebGL
- our own tween engine
- scaling
- a scaled-down preview

The page is a tool, not product code. Its results go into #403 and #345.

`src/tween.js` is the tween engine meant to move into the renderer: absolute time, exact end values, and a property
taken over by a newer tween.

## Running it

The page is bundled with esbuild from `src/`, together with PixiJS (`pixi.js` in package.json). The bundle goes into
`dist/`, which isn't committed and isn't part of `npm run build`.

```sh
nix develop --command npm ci                 # once, or after package.json changes
nix develop --command npm run pixi-obs-test  # builds, rebuilds on changes, serves http://localhost:8767/
```

Open <http://localhost:8767/> in a browser. Click once if a browser blocks audio until a click. With the repository in
WSL2, OBS on Windows reaches the same `http://localhost:8767/`.

To build once and serve the folder some other way: `npm run build:pixi-obs-test`, then e.g.
`python3 -m http.server 8767 -d tools/pixi-obs-test`. Use `PORT=8768 npm run pixi-obs-test` for another port.

Serve it over `http://localhost`, not OBS's "Local file" mode. OBS loads local files as `http://absolute/...`, which
isn't a secure context (#380/#383): there the clipboard doesn't work, and the fonts and assets may not load.

## Adding it to OBS

1. Add a **Browser** source with the URL `http://localhost:8767/`.
2. Set the width to **1920** and the height to **1080**, and check **Control audio via OBS**.
3. Right-click the source → **Interact** to click the control bar or press its keys.
4. **Run all** (key `A`) plays every scene for 8 s and records each. Then the results box opens: **Copy results**.

Things to try (each needs the source's properties, or an OBS restart):

- **Frame rate:** run "Run all" with OBS at 60 FPS and at 30 FPS (Settings → Video), and with the source's **Use custom
  frame rate** on (e.g. 60) and off. The page's "frame ms" shows how often the page gets to draw. Note which setting
  limits it.
- **No hardware acceleration:** Settings → Advanced → Sources → uncheck **Enable Browser Source Hardware
  Acceleration**, then restart OBS. Open scene 7 (`?scene=renderer`) and run "Run all" once more. Scene 7 shows
  whether WebGL is gone or software rendered (SwiftShader), and which renderer PixiJS picked.
- **Scaling:** set the source to **1280×720**, or scale it down in the OBS scene, and compare scene 6 with
  `?fit=resolution` (the default) and `?fit=css`.
- **Transparency:** in OBS the page background is transparent by default. Put the source over another source, such
  as a colour source, and check the video's and GIFs' edges.

A specific test opens directly by URL, e.g. `http://localhost:8767/?scene=stress&n=1000&ui=0`.

## Scenes

| Key | Scene (`?scene=`) | What to look at |
|---|---|---|
| 1 | Text (`text`) | The custom font differs from the fallback line. Outline and shadow aren't clipped. Small sizes are readable. The emoji are in colour (Windows: Segoe UI Emoji). The long name wraps and is shortened with "…" at the red line. Emote images line up with the text. HTMLText (CSS shadow and stroke) is there for comparison. |
| 2 | GIFs (`gif`) | 24 small GIFs share one source at different speeds; a scaled one; a larger GIF twice. They play smoothly. The labels show the decoded size (GIF frames are kept as separate textures). `?gif=<url>` loads a real alert instead (put the file next to `index.html`). |
| 3 | Video + alpha (`video`) | A WebM VP9 with alpha is a video texture, seven sprites on one texture. Transparent over the blue backdrop and over the OBS scene, with no black or white fringe. Its tone (−18 dBFS) plays through Web Audio at `?gain=` (default −6 dB). **OBS mixer meter: about −24 dB.** The status line shows the page's own meter and the loop count. Gain ±6 dB changes it live. `?video=<url>` plays your own file. |
| 4 | Stress (`stress`) | N elements that move, rotate, pulse and fade every frame. The presets are 10, 50, 200 and 1000 (`?n=`, any number). The kinds are sprites, GIFs, text or mixed (`?kind=`). |
| 5 | Tweens (`tween`) | Every easing, plus alpha, scale and rotation, and a delayed tween of x, y and alpha. After each pass: "N/N end values exact" and how late each tween ended (at most one frame). **Lag spike** blocks the page for 250 ms during a pass: the boxes jump, but still end on time, because tweens run on absolute time like the server's `wait`. |
| 6 | Scaling (`scale`) | 1 px and 2 px lines, a 1 px checkerboard, small text. `fit: resolution` renders at the output size (crisp text, but lines thinner than a pixel alias). `fit: css` renders 1920×1080 and lets the browser scale it down (smoother, softer). |
| 7 | Renderer / no WebGL (`renderer`) | What the browser offers (WebGL2, WebGL1 with the GPU name, WebGPU) and what PixiJS starts, including a test start of each renderer. |

Other modes:

- **Preview** (`?preview=1`, key `P`): the same renderer and scene, scaled into a 640×360 box on a normal page. This is
  what the Stage page preview (#346) would show.
- **Forced renderer** (`?renderer=webgl|webgpu|canvas`): only that renderer, for every scene. `?renderer=none` shows
  the "Rendering unavailable" message the overlay would show.

## Stats and results

The box at the bottom right shows:

- **renderer**: `webgl`, `webgpu` or `canvas`.
- **fps** and **frame ms**: the interval between frames, with p50, p95 and p99 over the last 300 frames. This is what
  viewers see.
- **work ms**: the time the page spends per frame in its code and in submitting the render. This is the main-thread
  cost, without GPU time.
- **elements**: the number of display objects.
- **heap**: the JS heap (Chromium only).
- devicePixelRatio, canvas size, and whether it runs in OBS (`window.obsstudio`).

`R` records 10 s of the current scene (`?record=<s>`), and `A` records every scene. Each recording adds a run:

- frame and work percentiles
- long frames (more than 1.5 times the median)
- scene details: font load time, GIF sizes and decode times, video start times, decoded FPS, the audio meter, tween
  exactness

**Copy results** (`C`) copies the JSON. If the clipboard is blocked, select it in the results box (`J`). The JSON is
also logged to the console with the prefix `PIXI_OBS_TEST_RESULTS`.

## Reporting back into #403

Post a comment on #403 with:

1. OBS version, OBS FPS, the custom frame rate setting, the hardware acceleration setting, and the GPU (scene 7 or
   `environment.renderer.gpu` in the JSON).
2. The results JSON of "Run all", in a fenced block. Add one run per setting you tried (60/30 FPS, hardware
   acceleration off).
3. What you saw:
   - Is text crisp at 1080p and 720p, and which fit looks better?
   - Are the emoji in colour?
   - Do the GIFs play smoothly?
   - Is the video transparent with clean edges in OBS?
   - Does the OBS meter show about −24 dB in scene 3?
   - Are the tweens smooth?
   - At which N does the stress test stop holding the frame rate?

## Already checked in headless Chromium

Checked with PixiJS 8.24.0 and the Playwright Chromium (software WebGL through SwiftShader, no GPU):

- **GIFs** are part of pixi.js since v8: `import "pixi.js/gif"` registers the loader, and `GifSprite` comes from
  `pixi.js/gif`. No separate package.
  - Gotcha: `GifSprite.destroy(x)` destroys the shared `GifSource` for any truthy `x`. That includes Container-style
    options like `{ children: true }`, and it breaks every other sprite on that source. The page destroys GIF sprites
    with `destroy(false)`.
- **WebM VP9 with alpha** works as a video texture: alpha is kept. Its audio through `createMediaElementSource` →
  gain → destination reaches the expected level.
- **Without WebGL** (Chromium with `--disable-webgl --disable-webgl2` or `--disable-3d-apis`), `autoDetectRenderer`
  falls back to PixiJS 8's **Canvas 2D renderer**. Text with outline and shadow, GIFs, video and tweens all render
  there.
  - Only `?renderer=none` (no renderer at all) shows the "unavailable" message.
  - Software WebGL (SwiftShader) is *not* rejected by `failIfMajorPerformanceCaveat` in current Chromium. The page
    flags it by the renderer's name instead.
- **Tweens:** every end value is exact (`===` the target). They end at most one frame late, also after a 250 ms lag
  spike.
- **Bundle:** about 670 KiB minified (about 200 KiB gzipped) for PixiJS with the GIF, text and canvas parts, plus the
  page.

## Test assets

The assets are made with ffmpeg (about 175 KB in total):

- `assets/alpha.webm`: 256×256, 3 s, VP9 with alpha (`yuva420p`). A disc and a half-transparent ring, plus a
  440/660 Hz tone at −18 dBFS in Opus.
- `assets/small.gif`: 128×128, 24 frames, with transparency.
- `assets/large.gif`: 480×270, 20 frames.

The fonts are Inter and IBM Plex Mono (OFL), copied from the npm packages the app already self-hosts.

```sh
ffmpeg -f lavfi -i "nullsrc=s=256x256:r=30:d=3,format=rgba,geq=r='128+127*sin(2*PI*T/3)':g='128+127*sin(2*PI*T/3+2)':b='230':a='255*clip((44-hypot(X-128-60*cos(2*PI*T/3),Y-128-60*sin(2*PI*T/3)))/4,0,1)+110*between(hypot(X-128,Y-128),100,116)'" \
  -f lavfi -i "sine=f=440:d=1.5[a];sine=f=660:d=1.5[b];[a][b]concat=n=2:v=0:a=1" \
  -c:v libvpx-vp9 -pix_fmt yuva420p -b:v 0 -crf 40 -auto-alt-ref 0 -c:a libopus -b:a 48k -shortest alpha.webm
ffmpeg -f lavfi -i "nullsrc=s=128x128:r=12:d=2,format=rgba,geq=r='255*lt(mod(atan2(Y-64,X-64)+PI*T,2*PI/3),PI/3)':g='80+150*lt(hypot(X-64,Y-64),30)':b='255*gte(mod(atan2(Y-64,X-64)+PI*T,2*PI/3),PI/3)':a='255*lt(hypot(X-64,Y-64),60)'" \
  -filter_complex "[0]split[a][b];[a]palettegen=reserve_transparent=1:max_colors=8[p];[b][p]paletteuse=dither=none:alpha_threshold=128" small.gif
ffmpeg -f lavfi -i "nullsrc=s=480x270:r=10:d=2,format=rgb24,geq=r='40+180*lt(mod(X+240*T,120),60)':g='40':b='60+190*lt(hypot(X-240-120*cos(PI*T),Y-135-60*sin(PI*T)),50)'" \
  -filter_complex "[0]split[a][b];[a]palettegen=max_colors=4[p];[b][p]paletteuse=dither=none" large.gif
```
