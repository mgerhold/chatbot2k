// The alert editor's preview (#349, A8; templates/admin/partials/alert_editor.html): a canvas that plays the alert as
// the overlay will, and a timeline of its variant.
//
// - **The scene:** the preview card asks the server for the timed scene of the test event (the operation `preview`,
//   which runs the script generated from the draft, A6) and plays it in the overlay's renderer (overlay.bundle.js,
//   loaded by the page) on its manual clock with the scene player (frontend/overlay/player.js). It runs again (debounced)
//   after every change of the draft, and when the test event's "Preview" is pressed (that form's own request is
//   replaced by this one, so only one preview runs at a time). The seed stays the same from run to run until "New seed".
// - **The canvas:** dragging an element moves it; on release, one `move_element` goes to the server (design draft §3.2).
//   An element inside the selected one's bounds is the selected one; otherwise the topmost element under the pointer
//   (an element before a group). A click without moving selects the element. With the keyboard, the arrow keys move the
//   selected element by 1 px (Shift: 10 px); the move is sent once the keys rest. While dragging, the element's center
//   snaps to the overlay's center (Alt: freely), with a guide (#679). The selection's corner handles scale the element
//   (`set_element_props` with `scale`; Shift: width and height on their own, for boxes, images, GIFs and videos), its
//   round handle rotates it (Shift: 15° steps). Right-click or long-press opens the quick actions (center, rotation 0°,
//   original size, bring to front, send to back, duplicate, group with…, ungroup, delete); the element's inspector
//   has the reset buttons (`data-canvas-action`). Deleting goes through the structure tree's confirmation.
// - **Optimistic edits** (#681): a moved element, and a moved or resized bar, stay where they were dropped while the
//   server stores the change and the preview runs again (`optimistic`). Only if the server refuses the change (nothing
//   is swapped; its toast says why) do they go back, and the note says so. If the draft changed meanwhile (a revision
//   conflict), the editor comes back with the current draft and its warning, and the preview shows that.
// - **The timeline:** a row per element with the whole time it shows (striped per play for a GIF or video that plays a
//   number of times), its enter and exit motions and its tweens, the sounds, TTS, and the phases (intro, hold, outro;
//   the hold says what decides it). Arrows link an item that starts after another one to it (#683). Dragging an
//   element's bar, a sound or a TTS changes its start rule: its time, or its offset after the item it follows. Dragging a bar moves it in time, dragging its right edge changes its duration, in steps
//   of 50 ms (the forms' step); on release, `set_motion`, `update_tween` or `update_sound` goes to the server. With the
//   keyboard, a bar's arrow keys move it by 50 ms and Shift with the arrow keys changes its duration. A click on a bar or
//   a row's name selects the element. The playhead is a slider: drag it (or anywhere on the ruler) to scrub, or use the
//   arrow keys (Shift: 500 ms), Page Up/Down (1 s), Home and End. Scrubbing is silent (decision 23).
// - **Play** plays from the playhead in real time with the sound cues and TTS of the scene, through the overlay's mixer
//   graph with the saved mixer settings (#660, decision 21; frontend/mixer/mixer.js, loaded by the page): the strips
//   of the layers, groups and master with their input gains, effect chains, sends, solos and mutes, as on stream.
//   Sounds that started earlier begin mid-clip. The sound switch mutes it.
//
// Edits go through the editor's operations exactly like its forms (to the operation's route, with the draft's revision
// and the selection, one request at a time: alert-requests.js): the answer swaps the editor, keeping this card
// (`hx-preserve`), and the new state comes in through `#alert-editor-state`. Editing is only possible while the scene
// shows the selected variant at the draft's current revision; otherwise the note under the canvas says why.
//
// **Pinning the selected variant** (#661): the runs after a change of the draft or the selection ask the server to fill
// in test values that make the selected variant play (`pin`, `chatbot2k.alerts.pinning`), keeping the form's values
// where they already do; the answer's values are written into the test event's form. "Preview" and "New seed" run the
// form's values as they are; if those play another variant, the note says so and "Play …" pins the selected one again.
// If no values make it play (a variant above catches all its events), the note says why.
//
// For the e2e tests: `window.alertEditorPreview` (`seek(t)`, `idle()`, `frame()`, `position`, `duration`, `scheduled`,
// `bounds(id)`, `mixer.view`: the mixer graph's read-only view, frontend/mixer/mixer.js), and the card's
// `data-state` ("loading", "ready", "error") and `data-scene-revision`.
import { showInspector } from "./alert-layout.js";
import { editorRequest } from "./alert-requests.js";

const STEP_MS = 50;
const NUDGE_DELAY_MS = 600;
const REFRESH_DELAY_MS = 250;
// (Screen pixels.) How far the pointer must move before a press becomes a drag.
const DRAG_THRESHOLD = 3;
// The longest a clip may start after the show or hide, and the longest motion (`stage/templates.py`).
const MAX_AT_MS = 60_000;
// The largest offset of a start "after another item" either way (`alerts/document.py`).
const MAX_OFFSET_MS = 60_000;
const MAX_DURATION_MS = 10_000;
// A sound whose length isn't known yet (not decoded) is drawn this long.
const UNKNOWN_SOUND_MS = 1000;
const MEDIA_KINDS = new Set(["image", "gif", "video"]);
// The kinds whose width and height can be set (Shift while scaling stretches them, #679).
const SIZED_KINDS = new Set(["rect", "image", "gif", "video"]);
// (Overlay pixels.) How close an element's center snaps to the overlay's center while dragging.
const SNAP_DISTANCE = 12;
// Shift while rotating snaps to steps of this many degrees.
const ROTATION_STEP = 15;
// The smallest and largest scale (`stage/templates.py`).
const MIN_SCALE = 0.01;
const MAX_SCALE = 20;
// How long a touch rests before it opens the quick actions.
const LONG_PRESS_MS = 550;
const OVERLAY_CENTER = { x: 960, y: 540 };
// A text's horizontal anchor for its alignment (`ALIGNMENT_ANCHORS` in chatbot2k/alerts/web.py).
const ALIGNMENT_ANCHORS = { left: 0, center: 0.5, right: 1 };

const clamp = (value, low, high) => Math.min(high, Math.max(low, value));
const snap = (ms) => Math.round(ms / STEP_MS) * STEP_MS;
const seconds = (ms) => `${Math.round(ms) / 1000}`;
const label = (ms) => `${(Math.max(0, ms) / 1000).toFixed(2)} s`;

/** The flat rows of the timeline (with their depth) as a tree, for walking the renderer's display objects. */
function treeOf(rows) {
    const roots = [];
    const stack = [];
    for (const row of rows) {
        const node = { ...row, children: [] };
        while (stack.length > row.depth) stack.pop();
        (stack.length ? stack[stack.length - 1].children : roots).push(node);
        stack.push(node);
    }
    return roots;
}

/** The timeline's rows in the structure tree's order (#696): front to back, each group before its children. */
function frontToBack(rows) {
    const ordered = [];
    const walk = (nodes) => {
        for (const node of [...nodes].reverse()) {
            ordered.push(rows.find((row) => row.id === node.id));
            walk(node.children);
        }
    };
    walk(treeOf(rows));
    return ordered;
}

/** Whether a display object looks like an image, GIF or video (a sprite, not a text, a box or a group). */
function looksLikeMedia(object) {
    return Boolean(object.texture) && typeof object.text !== "string" && !object.context;
}

/**
 * Maps the elements of a group to the display objects the renderer built for them, in order. An image, GIF or video
 * whose file couldn't be loaded has no display object (elements.js leaves it out), so those are skipped when the group
 * has fewer children than elements.
 */
function matchChildren(container, nodes, found) {
    const children = container?.children || [];
    let missing = Math.max(0, nodes.length - children.length);
    let index = 0;
    for (const node of nodes) {
        const object = children[index];
        if (missing > 0 && MEDIA_KINDS.has(node.kind) && (!object || !looksLikeMedia(object))) {
            missing -= 1;
            continue;
        }
        if (!object) break;
        index += 1;
        found.set(node.id, object);
        if (node.kind === "group") matchChildren(object, node.children, found);
    }
}

/** Shows a change that is being sent (`this.optimistic`) on a display object. */
function applyTransform(object, change) {
    object.position.set(object.x + (change.dx || 0), object.y + (change.dy || 0));
    if (change.sx || change.sy) object.scale.set(object.scale.x * (change.sx ?? 1), object.scale.y * (change.sy ?? 1));
    if (change.angle) object.angle += change.angle;
}

/** An angle in degrees between -180 (excluded) and 180. */
function normalizeAngle(degrees) {
    let angle = degrees % 360;
    if (angle <= -180) angle += 360;
    if (angle > 180) angle -= 360;
    return angle;
}

const round = (value, digits) => Math.round(value * 10 ** digits) / 10 ** digits;

function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
}

class AlertPreview {
    constructor(card) {
        this.card = card;
        this.host = card.querySelector("[data-canvas]");
        this.selection = card.querySelector("[data-selection]");
        this.guides = { v: card.querySelector('[data-guide="v"]'), h: card.querySelector('[data-guide="h"]') };
        this.menu = card.querySelector("[data-canvas-menu]");
        this.message = card.querySelector("[data-canvas-message]");
        this.note = card.querySelector("[data-canvas-note]");
        this.playButton = card.querySelector("[data-play]");
        this.time = card.querySelector("[data-time]");
        this.seedLabel = card.querySelector("[data-seed]");
        this.rerollButton = card.querySelector("[data-reroll]");
        this.soundButton = card.querySelector("[data-sound]");
        this.timeline = card.querySelector("[data-timeline]");
        this.testForm = card.querySelector("[data-test-form]");
        this.pinButton = card.querySelector("[data-pin]");
        this.previewButton = this.testForm.querySelector('[type="submit"]');
        this.result = card.querySelector("#alert-preview-result");

        this.state = null; // the editor's state (#alert-editor-state)
        this.data = null; // the last answer of the preview route
        this.stage = null;
        this.duration = 0;
        this.position = 0;
        this.target = 0;
        this.shown = 0;
        this.seeking = null;
        this.hasPosition = false;
        this.seed = null;
        this.sound = true;
        this.playing = null;
        this.sources = []; // { source, disconnect }
        this.mixer = null; // the mixer graph (made with the audio context)
        this.scheduled = [];
        this.buffers = new Map(); // src -> Promise<AudioBuffer>
        this.lengths = new Map(); // src -> ms
        this.running = false;
        this.again = false;
        this.refreshTimer = null;
        this.pin = true; // whether the next run pins the selected variant
        this.pendingOperation = false;
        // The change being sent, shown before the server has it (#681): `{ revision, element, dx, dy, sx, sy, angle }`
        // (a canvas move in the coordinates of the element's group, a scale factor and a rotation in degrees, #679) or
        // `{ revision, bar: { key, at, length } }` (a timeline bar).
        this.optimistic = null;
        this.drag = null;
        this.nudge = null;
        this.longPress = null; // { timer, id, client } while a touch may become a long press
        this.menuTarget = null; // the element the quick actions are for
        this.timelineScale = 1;
        this.idleWaiters = [];
        this.decoding = 0; // sounds being decoded (their lengths are drawn once known)

        this.message.textContent = "Loading the preview…";
        this.ready = this.startRenderer();
        this.listen();
    }

    // --- Setup ---

    async startRenderer() {
        for (let tries = 0; !window.StageRenderer && tries < 100; tries += 1) {
            await new Promise((resolve) => setTimeout(resolve, 50));
        }
        if (!window.StageRenderer) {
            this.message.textContent = "The overlay's renderer didn't load.";
            return;
        }
        const stage = await window.StageRenderer.start({ host: this.host, preview: true, clock: "manual", seed: 1 });
        if (!stage.renderer || !stage.player) {
            this.message.textContent = `This browser can't render the preview${stage.error ? ` (${stage.error})` : ""}.`;
            return;
        }
        this.stage = stage;
        this.message.hidden = true;
        // The renderer sizes its canvas on window resizes; the card can change its size without one.
        let size = "";
        new ResizeObserver(() => {
            const next = `${this.host.clientWidth}x${this.host.clientHeight}`;
            if (next === size) return;
            size = next;
            window.dispatchEvent(new Event("resize"));
            this.renderSelection();
        }).observe(this.host);
        if (this.data) await this.load(this.data);
    }

    listen() {
        // The test event's "Preview": this card runs it (one preview at a time), not the form's own request.
        // A removal keeps the current start times of what followed the removed item (#683): the server gets them
        // from the scene this preview shows.
        this.onConfigRequest = (event) => {
            if (!this.card.isConnected) return;
            const path = event.detail.path || "";
            if (/\/set_element_props$/.test(path)) this.keepTextInPlace(event.detail.parameters);
            if (!/\/(remove_element|remove_audio)$/.test(path)) return;
            event.detail.parameters.starts = JSON.stringify(this.starts());
        };
        document.body.addEventListener("htmx:configRequest", this.onConfigRequest);
        this.testForm.addEventListener("htmx:beforeRequest", (event) => {
            if (event.target !== this.testForm) return;
            event.preventDefault();
            this.refresh(0, { pin: false });
        });
        this.pinButton.addEventListener("click", () => this.refresh(0, { pin: true }));
        this.playButton.addEventListener("click", () => (this.playing ? this.pause() : this.play()));
        this.rerollButton.addEventListener("click", () => {
            this.seed = null;
            this.refresh(0, { pin: false });
        });
        this.soundButton.addEventListener("click", () => {
            this.sound = !this.sound;
            // Pressed while muted, with a struck-through speaker (#696).
            this.soundButton.setAttribute("aria-pressed", String(!this.sound));
            this.soundButton.querySelector(".btn-leading-icon use")?.setAttribute("href", `/static/icons.svg#${this.sound ? "volume" : "volume-off"}`);
            this.soundButton.title = this.sound ? "Mute the preview" : "The preview is muted: switch the sound on";
            if (this.master) this.master.gain.value = this.sound ? 1 : 0;
        });

        this.host.addEventListener("pointerdown", (event) => this.canvasDown(event));
        this.host.addEventListener("pointermove", (event) => this.canvasMove(event));
        this.host.addEventListener("pointerup", (event) => this.canvasUp(event));
        this.host.addEventListener("pointercancel", () => this.cancelDrag());
        this.host.addEventListener("keydown", (event) => this.canvasKey(event));
        this.host.addEventListener("blur", () => this.commitNudge());
        this.host.addEventListener("contextmenu", (event) => this.canvasContextMenu(event));
        // The quick actions and reset buttons (#679): in the canvas's menu and in the element's inspector.
        document.addEventListener("click", (event) => {
            const button = event.target.closest?.("[data-canvas-action]");
            if (!button || !this.card.isConnected) return;
            event.preventDefault();
            const id = button.closest("[data-canvas-menu]") ? this.menuTarget : this.state?.element;
            if (this.menu.matches(":popover-open")) this.menu.hidePopover();
            if (id) this.action(button.dataset.canvasAction, id);
        });

        // The links between the bars are placed in pixels: drawn again when the timeline's width changes.
        let timelineWidth = 0;
        new ResizeObserver(() => {
            if (this.timeline.clientWidth === timelineWidth) return;
            timelineWidth = this.timeline.clientWidth;
            if (!this.drag) this.renderTimeline();
        }).observe(this.timeline);
        this.timeline.addEventListener("pointerdown", (event) => this.timelineDown(event));
        this.timeline.addEventListener("pointermove", (event) => this.timelineMove(event));
        this.timeline.addEventListener("pointerup", (event) => this.timelineUp(event));
        this.timeline.addEventListener("pointercancel", () => this.cancelDrag());
        this.timeline.addEventListener("keydown", (event) => this.timelineKey(event));
        this.timeline.addEventListener("focusout", (event) => {
            if (this.nudge?.bar && event.target.closest?.("[data-bar]")) this.commitNudge();
        });
        this.timeline.addEventListener("click", (event) => {
            const name = event.target.closest("[data-select]");
            // (Not the click that ends dragging a lane.)
            if (this.laneDropped) {
                this.laneDropped = false;
                return;
            }
            if (name) this.select(name.dataset.select);
        });
        document.addEventListener("keydown", (event) => {
            if (event.key === "Escape" && this.drag) this.cancelDrag();
        });
    }

    /** The editor (or its inspector) was rendered again: its revision or selection may have changed. */
    update(state) {
        const previous = this.state;
        const wasOperation = this.pendingOperation || this.optimistic !== null;
        this.state = state;
        this.pendingOperation = false;
        // (The same revision: the operation stored nothing, so there's nothing to show on top.)
        if (this.optimistic && state.revision === this.optimistic.revision) this.optimistic = null;
        // Only the selection changed (#696): the scene is the same, so the preview doesn't run again.
        const sameScene = previous && !wasOperation && previous.revision === state.revision && previous.variant === state.variant;
        if (!sameScene) this.refresh();
        this.render();
    }

    // --- Running the preview ---

    refresh(delay = REFRESH_DELAY_MS, { pin = true } = {}) {
        clearTimeout(this.refreshTimer);
        this.pin = pin;
        this.card.dataset.state = "loading";
        this.refreshTimer = setTimeout(() => {
            this.refreshTimer = null;
            this.run();
        }, delay);
    }

    async run() {
        if (this.running) {
            this.again = true;
            return;
        }
        this.running = true;
        this.card.dataset.state = "loading";
        this.previewButton?.setAttribute("aria-busy", "true");
        let failed = false;
        try {
            const body = new FormData(this.testForm);
            body.set("canvas", "1");
            if (this.seed != null) body.set("seed", String(this.seed));
            if (this.pin && this.state) body.set("pin", this.state.variant);
            const response = await fetch(this.testForm.getAttribute("action"), {
                method: "POST",
                body,
                headers: { Accept: "application/json" },
            });
            if (!response.ok) throw new Error(`The server answered with status ${response.status}.`);
            const data = await response.json();
            if (data.pin?.values) this.fillTestForm(data.pin.values);
            // (Rendered by the server, with everything escaped.)
            this.result.innerHTML = data.result_html;
            this.data = data;
            if (data.preview) this.seed = data.preview.seed;
            await this.load(data);
            failed = data.errors.length > 0;
        } catch (error) {
            failed = true;
            this.data = null;
            this.setNote(`The preview couldn't run: ${error.message || error}`);
        } finally {
            this.running = false;
            if (this.again) {
                this.again = false;
                this.run();
            } else {
                this.card.dataset.state = failed ? "error" : "ready";
                this.previewButton?.removeAttribute("aria-busy");
                this.wakeIdle();
            }
        }
    }

    /** Writes pinned test values (as the form sends them) into the test event's fields. */
    fillTestForm(values) {
        for (const [name, value] of Object.entries(values)) {
            const input = this.testForm.elements.namedItem(`test_${name}`);
            if (!input) continue;
            if (input.type === "checkbox") input.checked = value !== "";
            else input.value = value;
        }
    }

    /** Loads the scene of a preview into the renderer and shows it where the playhead was (first: after the intro). */
    async load(data) {
        this.seedLabel.textContent = data.preview ? String(data.preview.seed) : "–";
        this.rerollButton.disabled = false;
        // (A scene of another revision has the change, or not: either way, it's no longer shown on top.)
        if (this.optimistic && data.revision !== this.optimistic.revision) this.optimistic = null;
        if (!this.stage) return;
        this.pause();
        const preview = data.preview;
        const scene = preview
            ? { duration_ms: preview.duration_ms, layers: preview.layers, events: preview.events }
            : { duration_ms: 0, events: [] };
        await this.waitForSeeks();
        await this.stage.player.load(scene);
        this.shown = 0;
        this.duration = this.stage.player.duration;
        const at = this.hasPosition ? Math.min(this.position, this.duration) : this.restTime();
        this.hasPosition = Boolean(preview);
        this.card.dataset.sceneRevision = String(data.revision);
        this.playButton.disabled = !preview || this.duration <= 0;
        // (The settings of the moment the preview ran: a change on the mixer page counts from the next run.)
        if (data.mixer) this.mixer?.apply(data.mixer);
        this.preloadSounds();
        this.render();
        await this.seek(at);
        // A scene of the revision the move was made from (a preview that was already running): the move again.
        const moved = this.optimistic;
        if (moved?.element && moved.revision === data.revision) {
            const object = this.objects().get(moved.element);
            if (object && !object.destroyed) applyTransform(object, moved);
            this.renderSelection();
        }
    }

    // --- Times of the scene ---

    /** The variant's element: when it shows and hides, its intro, and its element (`null`: nothing shows). */
    timing() {
        const events = this.data?.preview?.events || [];
        const show = events.find((event) => event.element_show);
        if (!show) return null;
        const id = show.element_show.id;
        const hide = events.find((event) => event.element_hide && event.element_hide.id === id);
        const start = show.t_ms;
        // The scene the generated script played (#683): each item's times, by the ID of the rule it came from.
        const scene = show.element_show.scene || null;
        const items = new Map((scene?.items || []).map((item) => [item.rule, item]));
        const itemStart = (rowId) => items.get(rowId)?.start_ms || 0;
        // The intro ends with the latest entrance of the elements that stay until the outro; the outro has their exits.
        const rows = (this.data.variant?.elements || []).filter((row) => !row.has_end);
        const intro = Math.max(
            0,
            ...rows.map((row) => itemStart(row.id) + (row.enter ? row.enter.at_ms + row.enter.duration_ms : 0)),
        );
        const hold = this.data.variant?.hold;
        const holdMs = hold ? (hold.mode === "fixed" ? hold.ms : hold.min_ms) : 0;
        const exits = rows.map((row) => (row.exit ? row.exit.at_ms + row.exit.duration_ms : 0));
        const outroStart = scene ? start + scene.outro_start_ms : null;
        return {
            id,
            show: show.element_show,
            start,
            intro,
            items,
            itemStart,
            hide: outroStart ?? (hide ? hide.t_ms : start + intro + holdMs),
            outro: Math.max(0, ...exits),
        };
    }

    /** The items' start times (ms after the show) as the preview shows them, for a removal (#683). */
    starts() {
        const timing = this.timing();
        if (!timing || this.data?.variant?.id !== this.state?.variant) return {};
        return Object.fromEntries([...timing.items].map(([rule, item]) => [rule, item.start_ms]));
    }

    restTime() {
        const timing = this.timing();
        return timing ? timing.start + timing.intro : 0;
    }

    /** Whether the scene shows the selected variant at the draft's revision, so it can be edited. */
    isEditable() {
        const data = this.data;
        return Boolean(
            this.stage &&
                this.state &&
                data?.preview &&
                data.variant &&
                !this.pendingOperation &&
                data.errors.length === 0 &&
                data.revision === this.state.revision &&
                data.variant.id === this.state.variant,
        );
    }

    // --- Seeking ---

    /** Shows the scene at `t` ms (seeks that come while one runs are merged). Resolves with the position. */
    seek(t) {
        this.target = clamp(Number(t) || 0, 0, this.duration);
        this.renderTime(this.target);
        if (!this.seeking) this.seeking = this.drainSeeks();
        return this.seeking;
    }

    async drainSeeks() {
        // (Never finishes before `seek` stored the promise: otherwise `seeking` would stay set.)
        await null;
        try {
            while (this.stage && this.target !== this.shown) {
                const t = this.target;
                await this.stage.player.seek(t);
                this.shown = t;
                this.position = t;
            }
        } finally {
            this.seeking = null;
        }
        this.renderTime(this.position);
        this.renderSelection();
        return this.position;
    }

    async waitForSeeks() {
        while (this.seeking) await this.seeking;
    }

    isBusy() {
        return this.refreshTimer !== null || this.running || this.pendingOperation || this.decoding > 0;
    }

    /** Resolves once no preview runs or waits to run, no operation is pending and no seek either (for the tests). */
    async idle() {
        while (this.isBusy()) await new Promise((resolve) => this.idleWaiters.push(resolve));
        await this.ready;
        await this.waitForSeeks();
        return this.position;
    }

    wakeIdle() {
        for (const resolve of this.idleWaiters.splice(0)) resolve();
    }

    // --- Playing with sound ---

    /** The audio context of the mixer graph (made on first use; its master goes through the sound switch). */
    audioContext() {
        if (!this.context) {
            let assets = {};
            try {
                assets = JSON.parse(this.card.dataset.mixerAssets || "{}");
            } catch {
                // (No worklet effects and reverbs then; the rest still plays.)
            }
            const mixer = window.StageMixer.createMixer({
                workletUrl: assets.worklet,
                reverbUrls: assets.reverb || {},
                meters: false,
                output: (context) => {
                    this.master = context.createGain();
                    this.master.gain.value = this.sound ? 1 : 0;
                    this.master.connect(context.destination);
                    return this.master;
                },
            });
            const context = mixer.context();
            if (!context) throw new Error("This browser can't play sound.");
            this.mixer = mixer;
            this.context = context;
            if (this.data?.mixer) mixer.apply(this.data.mixer);
        }
        return this.context;
    }

    buffer(src) {
        if (!this.buffers.has(src)) {
            const loading = fetch(src)
                .then((response) => {
                    if (!response.ok) throw new Error(`${src}: ${response.status}`);
                    return response.arrayBuffer();
                })
                .then((bytes) => this.audioContext().decodeAudioData(bytes))
                .then((buffer) => {
                    this.lengths.set(src, Math.round(buffer.duration * 1000));
                    return buffer;
                });
            loading.catch(() => {});
            this.buffers.set(src, loading);
        }
        return this.buffers.get(src);
    }

    /**
     * What plays and when: the elements' sound cues, sounds played by the script and TTS, with their clip volumes and
     * where they enter the mixer as on the overlay (overlay.html): a cue on its element's layer (`layer`; null: none,
     * straight to the master), a sound of the script and TTS on the layer their kind is routed to (`route`).
     */
    audioCues() {
        const preview = this.data?.preview;
        if (!preview) return [];
        const cues = [];
        for (const event of preview.events) {
            if (event.element_show) {
                for (const cue of event.element_show.sounds || []) {
                    if (!cue.src) continue;
                    const at = event.t_ms + (cue.at_ms || 0);
                    const layer = event.element_show.layer_id ?? null;
                    if (cue.kind === "tts") {
                        // A scene's prepared speech (#683): routed like TTS.
                        cues.push({ src: cue.src, at, volume: cue.volume ?? 1, route: "tts", kind: "tts" });
                    } else {
                        cues.push({ src: cue.src, at, volume: cue.volume ?? 1, layer, kind: "sound" });
                    }
                }
            } else if (event.sound?.src) {
                cues.push({ src: event.sound.src, at: event.t_ms, volume: event.sound.volume ?? 1, route: "overlay", kind: "sound" });
            } else if (event.tts) {
                let at = event.t_ms;
                for (const chunk of event.tts.chunks || []) {
                    if (chunk.audio_url) cues.push({ src: chunk.audio_url, at, volume: 1, route: "tts", kind: "tts" });
                    at += chunk.duration_ms || 0;
                }
            }
        }
        return cues;
    }

    preloadSounds() {
        const sources = new Set(this.audioCues().filter((cue) => cue.kind === "sound").map((cue) => cue.src));
        for (const src of sources) {
            if (this.lengths.has(src)) continue;
            this.decoding += 1;
            this.buffer(src)
                .catch(() => {})
                .finally(() => {
                    this.decoding -= 1;
                    // (Not while a bar is dragged: that would replace it.)
                    if (!this.drag && !this.nudge) this.renderTimeline();
                    this.wakeIdle();
                });
        }
    }

    async play() {
        if (!this.stage || this.duration <= 0) return;
        await this.waitForSeeks();
        const from = this.position >= this.duration ? 0 : this.position;
        let context;
        try {
            context = this.audioContext();
        } catch (error) {
            this.setNote(String(error.message || error));
            return;
        }
        await context.resume().catch(() => {});
        const cues = this.audioCues();
        const buffers = await Promise.all(cues.map((cue) => this.buffer(cue.src).catch(() => null)));
        // (The limiters, compressors and bitcrushers, and the reverbs, need their files: on the first play, too.)
        await this.mixer.ready();
        this.stopSources();
        const startAt = context.currentTime + 0.05;
        this.scheduled = [];
        cues.forEach((cue, index) => {
            const buffer = buffers[index];
            if (!buffer) return;
            const offset = (from - cue.at) / 1000;
            if (offset >= buffer.duration) return;
            const source = context.createBufferSource();
            source.buffer = buffer;
            const layer = cue.route ? this.mixer.routeOf(cue.route) : cue.layer;
            const disconnect = this.mixer.connectSource(source, cue.volume, layer);
            source.start(startAt + Math.max(0, -offset), Math.max(0, offset));
            this.sources.push({ source, disconnect });
            const strip = layer != null && this.data.mixer?.layers?.some((item) => item.id === layer) ? `layer-${layer}` : null;
            this.scheduled.push({ src: cue.src, kind: cue.kind, at: cue.at, offset: Math.max(0, offset), volume: cue.volume, strip });
        });
        const playing = { startAt, from };
        this.playing = playing;
        this.renderPlayButton();
        const tick = () => {
            if (this.playing !== playing) return;
            const t = from + Math.max(0, context.currentTime - startAt) * 1000;
            if (t >= this.duration) {
                this.seek(this.duration);
                this.pause();
                return;
            }
            if (!this.seeking) this.seek(t);
            requestAnimationFrame(tick);
        };
        requestAnimationFrame(tick);
    }

    pause() {
        if (!this.playing) return;
        this.playing = null;
        this.stopSources();
        this.renderPlayButton();
    }

    stopSources() {
        for (const { source, disconnect } of this.sources.splice(0)) {
            try {
                source.stop();
            } catch {
                // (Not started yet.)
            }
            disconnect();
        }
    }

    // --- The canvas ---

    /** The display objects of the variant's elements, by element ID. */
    objects() {
        const found = new Map();
        const timing = this.timing();
        const rows = this.data?.variant?.elements;
        if (!timing || !rows || !this.stage) return found;
        const wrapper = this.stage.app.stage.getChildByLabel(`element ${timing.id}`, true);
        const root = wrapper?.children[0];
        if (root) matchChildren(root, treeOf(rows), found);
        return found;
    }

    /** An element's bounds on the overlay (1920×1080), or null. */
    bounds(id) {
        const object = this.objects().get(id);
        if (!object || object.destroyed) return null;
        const bounds = object.getBounds();
        return { x: bounds.x, y: bounds.y, width: bounds.width, height: bounds.height };
    }

    /** A pointer event's place on the overlay (1920×1080). */
    stagePoint(event) {
        const canvas = this.stage.app.canvas.getBoundingClientRect();
        const scale = window.StageRenderer.STAGE_WIDTH / canvas.width;
        return { x: (event.clientX - canvas.left) * scale, y: (event.clientY - canvas.top) * scale };
    }

    hitTest(point) {
        const rows = this.data?.variant?.elements || [];
        const objects = this.objects();
        const contains = (id) => {
            const object = objects.get(id);
            if (!object || object.destroyed) return false;
            const bounds = object.getBounds();
            return (
                point.x >= bounds.x &&
                point.x <= bounds.x + bounds.width &&
                point.y >= bounds.y &&
                point.y <= bounds.y + bounds.height
            );
        };
        if (this.state?.element && contains(this.state.element)) return this.state.element;
        const reversed = [...rows].reverse();
        return (
            reversed.find((row) => row.kind !== "group" && contains(row.id))?.id ||
            reversed.find((row) => row.kind === "group" && contains(row.id))?.id ||
            null
        );
    }

    row(id) {
        return (this.data?.variant?.elements || []).find((row) => row.id === id) || null;
    }

    canvasDown(event) {
        if (event.button !== 0 || !this.isEditable()) return;
        this.commitNudge();
        const point = this.stagePoint(event);
        const handle = event.target.closest?.("[data-handle]");
        if (handle && this.state?.element) {
            this.handleDown(event, handle.dataset.handle, point);
            return;
        }
        const id = this.hitTest(point);
        if (!id) return;
        const object = this.objects().get(id);
        if (!object) return;
        event.preventDefault();
        this.host.focus({ preventScroll: true });
        this.pause();
        this.host.setPointerCapture(event.pointerId);
        if (event.pointerType === "touch") {
            const client = { x: event.clientX, y: event.clientY };
            this.longPress = {
                id,
                client,
                timer: setTimeout(() => {
                    this.longPress = null;
                    this.cancelDrag();
                    this.openMenu(id, client);
                }, LONG_PRESS_MS),
            };
        }
        this.drag = {
            kind: "canvas",
            id,
            object,
            row: this.row(id),
            point,
            client: { x: event.clientX, y: event.clientY },
            start: { x: object.x, y: object.y },
            delta: { x: 0, y: 0 },
            moved: false,
        };
    }

    canvasMove(event) {
        const drag = this.drag;
        if (!drag || drag.kind !== "canvas") {
            if (this.isEditable() && this.stage && event.pointerType === "mouse") {
                this.host.toggleAttribute("data-hovering", Boolean(this.hitTest(this.stagePoint(event))));
            }
            return;
        }
        if (!drag.moved && Math.hypot(event.clientX - drag.client.x, event.clientY - drag.client.y) < DRAG_THRESHOLD) {
            return;
        }
        this.cancelLongPress();
        drag.moved = true;
        if (drag.handle) {
            this.handleMove(event);
            return;
        }
        // In the coordinates of the element's group, so a scaled or rotated group moves it with the pointer.
        const parent = drag.object.parent;
        const from = parent.toLocal(drag.point);
        const to = parent.toLocal(this.stagePoint(event));
        drag.delta = { x: to.x - from.x, y: to.y - from.y };
        drag.object.position.set(drag.start.x + drag.delta.x, drag.start.y + drag.delta.y);
        // The element's center snaps to the overlay's center (Alt: no snapping), with a guide.
        const snapped = { v: false, h: false };
        const bounds = event.altKey ? null : this.bounds(drag.id);
        if (bounds) {
            const off = {
                x: OVERLAY_CENTER.x - (bounds.x + bounds.width / 2),
                y: OVERLAY_CENTER.y - (bounds.y + bounds.height / 2),
            };
            snapped.v = Math.abs(off.x) <= SNAP_DISTANCE;
            snapped.h = Math.abs(off.y) <= SNAP_DISTANCE;
            if (snapped.v || snapped.h) {
                const local = this.localDelta(drag.object, snapped.v ? off.x : 0, snapped.h ? off.y : 0);
                drag.delta = { x: drag.delta.x + local.x, y: drag.delta.y + local.y };
                drag.object.position.set(drag.start.x + drag.delta.x, drag.start.y + drag.delta.y);
            }
        }
        this.renderGuides(snapped);
        this.renderSelection(drag.id);
    }

    /** A move by (dx, dy) overlay pixels in the coordinates of the object's group. */
    localDelta(object, dx, dy) {
        const parent = object.parent;
        const from = parent.toLocal({ x: 0, y: 0 });
        const to = parent.toLocal({ x: dx, y: dy });
        return { x: to.x - from.x, y: to.y - from.y };
    }

    renderGuides(snapped = { v: false, h: false }) {
        if (!this.guides.v || !this.guides.h || !this.stage) return;
        const canvas = this.stage.app.canvas.getBoundingClientRect();
        const host = this.host.getBoundingClientRect();
        const scale = canvas.width / window.StageRenderer.STAGE_WIDTH;
        this.guides.v.hidden = !snapped.v;
        this.guides.h.hidden = !snapped.h;
        Object.assign(this.guides.v.style, {
            left: `${canvas.left - host.left + OVERLAY_CENTER.x * scale}px`,
            top: `${canvas.top - host.top}px`,
            height: `${canvas.height}px`,
        });
        Object.assign(this.guides.h.style, {
            top: `${canvas.top - host.top + OVERLAY_CENTER.y * scale}px`,
            left: `${canvas.left - host.left}px`,
            width: `${canvas.width}px`,
        });
    }

    // --- Scaling and rotating with the selection's handles (#679) ---

    handleDown(event, handle, point) {
        const id = this.state.element;
        const object = this.objects().get(id);
        const row = this.row(id);
        if (!object || !row) return;
        event.preventDefault();
        event.stopPropagation();
        this.host.focus({ preventScroll: true });
        this.pause();
        this.host.setPointerCapture(event.pointerId);
        const origin = object.getGlobalPosition();
        this.drag = {
            kind: "canvas",
            handle,
            id,
            object,
            row,
            point,
            origin: { x: origin.x, y: origin.y },
            matrix: object.worldTransform.clone(),
            client: { x: event.clientX, y: event.clientY },
            start: { x: object.x, y: object.y },
            startScale: { x: object.scale.x, y: object.scale.y },
            startAngle: object.angle,
            local: object.toLocal(point),
            size: object.getLocalBounds(),
            delta: { x: 0, y: 0 },
            change: null,
            moved: false,
        };
    }

    handleMove(event) {
        const drag = this.drag;
        const point = this.stagePoint(event);
        const { origin, row } = drag;
        if (drag.handle === "rotate") {
            const before = Math.atan2(drag.point.y - origin.y, drag.point.x - origin.x);
            const after = Math.atan2(point.y - origin.y, point.x - origin.x);
            let rotation = row.rotation + ((after - before) * 180) / Math.PI;
            if (event.shiftKey) rotation = Math.round(rotation / ROTATION_STEP) * ROTATION_STEP;
            rotation = round(normalizeAngle(rotation), 1);
            drag.change = { rotation };
            drag.object.angle = drag.startAngle + (rotation - row.rotation);
            this.setNote(`“${row.name}” rotated to ${rotation}°.`);
        } else if (event.shiftKey && SIZED_KINDS.has(row.kind)) {
            // Free: the width and height change on their own, in the element's own axes.
            const local = drag.matrix.applyInverse(point);
            const fx = Math.abs(drag.local.x) > 1 ? Math.max(0.01, local.x / drag.local.x) : 1;
            const fy = Math.abs(drag.local.y) > 1 ? Math.max(0.01, local.y / drag.local.y) : 1;
            const width = Math.max(1, Math.round((row.width ?? drag.size.width) * fx));
            const height = Math.max(1, Math.round((row.height ?? drag.size.height) * fy));
            drag.change = { width, height, sx: fx, sy: fy };
            drag.object.scale.set(drag.startScale.x * fx, drag.startScale.y * fy);
            this.setNote(`“${row.name}” at ${width} × ${height}.`);
        } else {
            const before = Math.hypot(drag.point.x - origin.x, drag.point.y - origin.y);
            const after = Math.hypot(point.x - origin.x, point.y - origin.y);
            const factor = before > 1 ? after / before : 1;
            const scale = round(clamp(row.scale * factor, MIN_SCALE, MAX_SCALE), 3);
            const applied = scale / row.scale;
            drag.change = { scale, sx: applied, sy: applied };
            drag.object.scale.set(drag.startScale.x * applied, drag.startScale.y * applied);
            this.setNote(`“${row.name}” scaled to ${Math.round(scale * 100)} %.`);
        }
        this.renderSelection(drag.id);
    }

    handleUp(drag) {
        const change = drag.change;
        if (!change) return;
        const { row } = drag;
        if ("rotation" in change) {
            if (change.rotation === row.rotation) return;
            this.setProps(row, { rotation: change.rotation }, { angle: change.rotation - row.rotation });
        } else if ("width" in change) {
            this.setProps(row, { width: change.width, height: change.height }, { sx: change.sx, sy: change.sy });
        } else if (change.scale !== row.scale) {
            this.setProps(row, { scale: change.scale }, { sx: change.sx, sy: change.sy });
        }
    }

    /** Sends `set_element_props` with only these fields (`optimistic`: how the canvas already shows it). */
    setProps(row, props, optimistic = null) {
        const present = Object.keys(props);
        const values = { element: row.id, present };
        for (const [name, value] of Object.entries(props)) values[name] = value == null ? "" : String(value);
        this.operate("set_element_props", values, optimistic ? { element: row.id, ...optimistic } : null);
    }

    canvasUp(event) {
        const drag = this.drag;
        if (!drag || drag.kind !== "canvas") return;
        this.drag = null;
        this.cancelLongPress();
        this.renderGuides();
        if (this.host.hasPointerCapture(event.pointerId)) this.host.releasePointerCapture(event.pointerId);
        if (drag.handle) {
            this.handleUp(drag);
            return;
        }
        if (!drag.moved) {
            if (drag.id !== this.state.element) this.select(drag.id);
            return;
        }
        const x = Math.round(drag.row.x + drag.delta.x);
        const y = Math.round(drag.row.y + drag.delta.y);
        if (x === Math.round(drag.row.x) && y === Math.round(drag.row.y)) return;
        this.operate("move_element", { element: drag.id, x, y }, { element: drag.id, dx: drag.delta.x, dy: drag.delta.y });
    }

    cancelDrag() {
        const drag = this.drag;
        if (!drag) return;
        this.drag = null;
        this.cancelLongPress();
        if (drag.kind === "canvas") {
            drag.object.position.set(drag.start.x, drag.start.y);
            if (drag.handle) {
                drag.object.scale.set(drag.startScale.x, drag.startScale.y);
                drag.object.angle = drag.startAngle;
            }
            this.renderGuides();
            this.renderSelection();
        } else if (drag.kind === "bar") {
            drag.bar.removeAttribute("data-dragging");
            this.renderTimeline();
        } else if (drag.kind === "scrub") {
            this.renderTime(this.position);
        } else if (drag.kind === "lane") {
            this.clearLaneMarks();
        }
    }

    canvasKey(event) {
        const moves = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
        const move = moves[event.key];
        if (!move || event.altKey || event.ctrlKey || event.metaKey) return;
        event.preventDefault();
        const id = this.state?.element;
        if (!id || !this.isEditable()) {
            this.setNote(id ? this.lockedReason() : "Select an element to move it with the arrow keys.");
            return;
        }
        const object = this.objects().get(id);
        if (!object) return;
        const step = event.shiftKey ? 10 : 1;
        if (!this.nudge || this.nudge.id !== id) {
            this.nudge = { id, object, row: this.row(id), start: { x: object.x, y: object.y }, dx: 0, dy: 0 };
        }
        const nudge = this.nudge;
        nudge.dx += move[0] * step;
        nudge.dy += move[1] * step;
        object.position.set(nudge.start.x + nudge.dx, nudge.start.y + nudge.dy);
        this.renderSelection(id);
        const x = Math.round(nudge.row.x + nudge.dx);
        const y = Math.round(nudge.row.y + nudge.dy);
        this.setNote(`“${nudge.row.name}” at ${x}, ${y}.`);
        clearTimeout(nudge.timer);
        nudge.timer = setTimeout(() => this.commitNudge(), NUDGE_DELAY_MS);
    }

    /** Sends the move or the timeline change made with the keyboard. */
    commitNudge() {
        const nudge = this.nudge;
        if (!nudge) return;
        this.nudge = null;
        clearTimeout(nudge.timer);
        if (nudge.bar) {
            this.commitBar(nudge.bar, nudge.at, nudge.length);
            return;
        }
        if (nudge.dx === 0 && nudge.dy === 0) return;
        this.operate(
            "move_element",
            { element: nudge.id, x: Math.round(nudge.row.x + nudge.dx), y: Math.round(nudge.row.y + nudge.dy) },
            { element: nudge.id, dx: nudge.dx, dy: nudge.dy },
        );
    }

    // --- Quick actions and reset buttons (#679) ---

    cancelLongPress() {
        if (!this.longPress) return;
        clearTimeout(this.longPress.timer);
        this.longPress = null;
    }

    canvasContextMenu(event) {
        if (!this.isEditable()) return;
        const id = this.hitTest(this.stagePoint(event)) || this.state?.element;
        if (!id) return;
        event.preventDefault();
        this.openMenu(id, { x: event.clientX, y: event.clientY });
    }

    /** Opens the quick actions for an element at a place on the screen. */
    openMenu(id, client) {
        if (!this.menu) return;
        if (this.menu.matches(":popover-open")) this.menu.hidePopover();
        this.menuTarget = id;
        const row = this.row(id);
        const title = this.menu.querySelector("[data-canvas-menu-title]");
        if (title) title.textContent = row ? row.name : "";
        for (const button of this.menu.querySelectorAll("[data-canvas-action]")) {
            button.disabled = !this.canDo(button.dataset.canvasAction, id);
        }
        this.menu.showPopover();
        const width = this.menu.offsetWidth;
        const height = this.menu.offsetHeight;
        Object.assign(this.menu.style, {
            left: `${clamp(client.x, 8, window.innerWidth - width - 8)}px`,
            top: `${clamp(client.y, 8, window.innerHeight - height - 8)}px`,
            right: "auto",
        });
        this.menu.querySelector("[data-canvas-action]:not(:disabled)")?.focus();
    }

    /** Whether a quick action changes anything for the element. */
    canDo(action, id) {
        const row = this.row(id);
        if (!row || !this.isEditable()) return false;
        switch (action) {
            case "rotation-0":
                return row.rotation !== 0;
            case "original-size":
                return row.scale !== 1 || (MEDIA_KINDS.has(row.kind) && (row.width != null || row.height != null));
            case "front":
                return row.index < row.siblings - 1;
            case "back":
                return row.index > 0;
            case "group-with":
                return row.siblings > 1;
            case "ungroup":
                return row.kind === "group" || Boolean(row.parent);
            default:
                return true;
        }
    }

    /** Runs a quick action or reset button on an element. */
    action(name, id) {
        const row = this.row(id);
        if (!row) return;
        if (name === "delete") {
            // The tree's 🗑 of the element asks first and says what depends on it.
            const selector = `[data-tree-row="${CSS.escape(id)}"][data-variant="${CSS.escape(this.state.variant)}"] [data-remove-op]`;
            document.querySelector(selector)?.click();
            return;
        }
        if (!this.isEditable()) {
            this.setNote(this.lockedReason());
            return;
        }
        if (!this.canDo(name, id)) return;
        switch (name) {
            case "center-h":
            case "center-v":
                this.center(row, name === "center-h");
                break;
            case "rotation-0":
                this.setProps(row, { rotation: 0 }, { angle: -row.rotation });
                break;
            case "original-size":
                this.setProps(
                    row,
                    MEDIA_KINDS.has(row.kind) ? { scale: 1, width: null, height: null } : { scale: 1 },
                    MEDIA_KINDS.has(row.kind) ? null : { sx: 1 / row.scale, sy: 1 / row.scale },
                );
                break;
            case "front":
            case "back":
                this.operate("reorder_element", {
                    element: id,
                    parent: row.parent || "",
                    position: String(name === "front" ? row.siblings - 1 : 0),
                });
                break;
            case "duplicate":
                this.operate("duplicate_element", { element: id });
                break;
            case "group-with":
                this.openGroupDialog(row);
                break;
            case "ungroup":
                // A group is replaced by its elements; an element in a group takes its group apart (#699).
                this.operate("ungroup_element", { element: row.kind === "group" ? id : row.parent });
                break;
        }
    }

    /** "Group with…" (#699): the elements next to `row` (in the same group) to check; they become a group with it. */
    openGroupDialog(row) {
        const dialog = document.getElementById("alert-group-dialog");
        if (!dialog) return;
        dialog.querySelector("[data-group-element]").value = row.id;
        dialog.querySelector("[data-group-target]").textContent = row.name;
        const choices = dialog.querySelector("[data-group-choices]");
        // Front to back, as in the tree.
        const siblings = (this.data?.variant?.elements || [])
            .filter((other) => other.id !== row.id && (other.parent || null) === (row.parent || null))
            .sort((a, b) => b.index - a.index);
        choices.replaceChildren(
            ...siblings.map((other) => {
                const label = document.createElement("label");
                label.className = "check";
                const input = document.createElement("input");
                input.type = "checkbox";
                input.name = "elements";
                input.value = other.id;
                const text = document.createElement("span");
                text.textContent = other.name;
                label.append(input, text);
                return label;
            }),
        );
        dialog.showModal();
        choices.querySelector("input")?.focus();
    }

    /**
     * A text's new alignment moves its horizontal anchor (the server sets it, #695): its position moves by as much, so
     * that the text stays where it is. `parameters`: the properties form's values as they're sent.
     */
    keepTextInPlace(parameters) {
        const row = this.row(parameters.element);
        const anchor = ALIGNMENT_ANCHORS[parameters.align];
        if (!row || row.kind !== "text" || anchor == null || parameters.align === row.align) return;
        if (Number(parameters.anchor_x) !== row.anchor_x || anchor === row.anchor_x) return;
        if (Number(parameters.x) !== row.x || Number(parameters.y) !== row.y || !this.isEditable()) return;
        const object = this.objects().get(row.id);
        if (!object || object.destroyed) return;
        // Along the text's own x axis, in its group's coordinates: its (unscaled) width times the anchor's change.
        const shift = (anchor - row.anchor_x) * object.getLocalBounds().width * row.scale;
        const angle = (row.rotation * Math.PI) / 180;
        parameters.x = String(Math.round(row.x + shift * Math.cos(angle)));
        parameters.y = String(Math.round(row.y + shift * Math.sin(angle)));
    }

    /** Moves an element so that its center is on the overlay's center, horizontally or vertically. */
    center(row, horizontal) {
        const object = this.objects().get(row.id);
        const bounds = this.bounds(row.id);
        if (!object || !bounds) return;
        const off = horizontal
            ? { x: OVERLAY_CENTER.x - (bounds.x + bounds.width / 2), y: 0 }
            : { x: 0, y: OVERLAY_CENTER.y - (bounds.y + bounds.height / 2) };
        const local = this.localDelta(object, off.x, off.y);
        const x = Math.round(row.x + local.x);
        const y = Math.round(row.y + local.y);
        if (x === Math.round(row.x) && y === Math.round(row.y)) return;
        const dx = x - row.x;
        const dy = y - row.y;
        object.position.set(object.x + dx, object.y + dy);
        this.renderSelection();
        this.operate("move_element", { element: row.id, x, y }, { element: row.id, dx, dy });
    }

    // --- The timeline ---

    /** The bars of the timeline: per element its motions and tweens, then the sound cues and TTS. */
    bars() {
        const timing = this.timing();
        const variant = this.data?.variant;
        if (!timing || !variant) return [];
        const bars = [];
        for (const row of variant.elements) {
            const rowStart = timing.start + timing.itemStart(row.id);
            const rowEnd = row.has_end ? timing.items.get(row.id)?.end_ms : null;
            // The whole time it shows (#683): from its start to its own end, else to the end of its exit in the
            // outro. Dragging it changes its start rule: the time, or the offset after the item it follows.
            const lifeEnd =
                rowEnd != null
                    ? timing.start + rowEnd
                    : timing.hide + (row.exit ? row.exit.at_ms + row.exit.duration_ms : timing.outro);
            bars.push({
                key: `life:${row.id}`,
                kind: "life",
                row,
                ...this.ruleBar(row.start, rowStart, timing),
                length: Math.max(0, lifeEnd - rowStart),
                fixedLength: true,
                // A GIF or video that plays a number of times: one stripe per play.
                loops: rowEnd != null && row.repeat ? row.repeat : null,
                text: row.name,
                clip: row,
                id: row.id,
                rule: row.start,
            });
            if (row.enter) {
                bars.push({
                    key: `enter:${row.id}`,
                    kind: "enter",
                    row,
                    base: rowStart,
                    at: row.enter.at_ms,
                    length: row.enter.duration_ms,
                    text: row.enter.preset,
                    clip: row.enter,
                });
            }
            for (const tween of row.tweens) {
                bars.push({
                    key: `tween:${row.id}:${tween.id}`,
                    kind: "tween",
                    row,
                    base: rowStart,
                    at: tween.at_ms,
                    length: tween.duration_ms * (tween.yoyo ? 2 : 1),
                    factor: tween.yoyo ? 2 : 1,
                    text: `${tween.property} → ${tween.to}${tween.yoyo ? " ↺" : ""}`,
                    clip: tween,
                });
            }
            if (row.exit && rowEnd != null) {
                // Its own lifetime: the exit ends exactly at its end (set its length in the form).
                bars.push({
                    key: `exit:${row.id}`,
                    kind: "exit",
                    row,
                    base: timing.start + rowEnd - row.exit.duration_ms,
                    at: 0,
                    length: row.exit.duration_ms,
                    locked: true,
                    text: row.exit.preset,
                    clip: row.exit,
                });
            } else if (row.exit) {
                bars.push({
                    key: `exit:${row.id}`,
                    kind: "exit",
                    row,
                    base: timing.hide,
                    at: row.exit.at_ms,
                    length: row.exit.duration_ms,
                    text: row.exit.preset,
                    clip: row.exit,
                });
            }
        }
        // Sounds and TTS, where the scene played them; one with a start "at a time" moves with its time.
        for (const audio of variant.audio || []) {
            const item = timing.items.get(audio.id);
            if (!item) continue;
            const length = item.end_ms != null ? item.end_ms - item.start_ms : audio.kind === "sound" ? UNKNOWN_SOUND_MS : 0;
            bars.push({
                key: `audio:${audio.id}`,
                kind: audio.kind === "sound" ? "sound" : "tts",
                ...this.ruleBar(audio.start, timing.start + item.start_ms, timing),
                length,
                fixedLength: true,
                text: audio.name,
                clip: audio,
                id: audio.id,
                rule: audio.start,
            });
        }
        // A bar's change that is being sent shows where it was dropped.
        const pending = this.optimistic?.bar;
        const changed = pending && bars.find((bar) => bar.key === pending.key);
        if (changed) Object.assign(changed, { at: pending.at, length: pending.length });
        return bars;
    }

    /**
     * Where a bar with a start rule sits and what dragging it changes (#683): at a time, the time after the show; after
     * another item, the offset (either way) from where that item ends or has entered. `start`: where the scene played it.
     */
    ruleBar(rule, start, timing) {
        if (rule.mode === "after") {
            return { base: start - rule.offset_ms, at: rule.offset_ms, minAt: -MAX_OFFSET_MS, maxAt: MAX_OFFSET_MS };
        }
        return { base: timing.start, at: rule.at_ms };
    }

    /** The name of an element or audio item of the variant, by ID. */
    itemName(id) {
        const variant = this.data?.variant;
        const found = (variant?.elements || []).find((row) => row.id === id) || (variant?.audio || []).find((item) => item.id === id);
        return found ? found.name : id;
    }

    /** The start rule as a sentence, e.g. "after “Cheer” ends, −0.3 s". */
    ruleText(rule) {
        if (rule.mode !== "after") return `at ${label(rule.at_ms)}`;
        const edge = rule.edge === "entered" ? "has entered" : "ends";
        const offset = rule.offset_ms ? `, ${rule.offset_ms > 0 ? "+" : "−"}${label(Math.abs(rule.offset_ms))}` : "";
        return `after “${this.itemName(rule.item)}” ${edge}${offset}`;
    }

    /** What decides the hold (#683): a fixed time, or the timed item that ends last, or the minimum. */
    holdText(timing) {
        const hold = this.data?.variant?.hold;
        if (!hold) return "hold";
        if (hold.mode === "fixed") return `hold ${label(hold.ms)}`;
        let last = null;
        for (const [rule, item] of timing.items) {
            if (item.end_ms != null && (!last || item.end_ms > last.end_ms)) last = { rule, end_ms: item.end_ms };
        }
        if (last && Math.abs(timing.start + last.end_ms - timing.hide) <= 1) {
            return `hold until “${this.itemName(last.rule)}” ends`;
        }
        return `hold: at least ${label(hold.min_ms)}`;
    }

    /** The length the timeline shows (ms), a little longer than the scene and its bars. */
    span(bars) {
        const ends = bars.map((bar) => bar.base + bar.at + bar.length);
        return Math.max(1000, Math.ceil((Math.max(this.duration, ...ends) * 1.1) / 500) * 500);
    }

    barTitle(bar) {
        if (bar.rule) {
            const what = bar.kind === "life" ? `“${bar.text}”` : `${bar.kind === "tts" ? "TTS" : "Sound"} “${bar.text}”`;
            const rule = { ...bar.rule, ...(bar.rule.mode === "after" ? { offset_ms: bar.at } : { at_ms: bar.at }) };
            const loops = bar.loops ? `, plays ${bar.loops} times` : "";
            return `${what}: starts ${this.ruleText(rule)}${loops}, ${label(bar.length)} long. Drag it or use the arrow keys to change when it starts.`;
        }
        const what = { enter: "Enter", exit: "Exit", tween: "Tween", sound: "Sound", tts: "TTS" }[bar.kind];
        const of = bar.row ? ` of “${bar.row.name}”` : "";
        const from = bar.kind === "exit" ? "after the hide" : "after the show";
        if (bar.locked) return `${what}${of}: “${bar.text}”, at ${label(bar.base + bar.at)} (from its start rule; change it in the form).`;
        const keys = bar.fixedLength
            ? "Arrow keys move it."
            : "Arrow keys move it, Shift with the arrow keys changes its duration.";
        return `${what}${of}: ${bar.text}, ${label(bar.at)} ${from}, ${label(bar.length)} long. ${keys}`;
    }

    renderTimeline() {
        const focused = document.activeElement?.closest?.("[data-bar], [data-knob]");
        const focusKey = focused && this.timeline.contains(focused) ? focused.dataset.bar || "knob" : null;
        this.timeline.replaceChildren();
        const timing = this.timing();
        if (!timing || !this.data?.variant) return;
        const bars = this.bars();
        const span = this.span(bars);
        this.timelineScale = span;
        const pct = (ms) => `${(clamp(ms, 0, span) / span) * 100}%`;
        const editable = this.isEditable();

        const addRow = (name, options = {}) => {
            const row = element("div", `alert-timeline-row${options.className ? ` ${options.className}` : ""}`);
            let nameNode;
            if (options.select) {
                nameNode = element("button", "alert-timeline-label", name);
                nameNode.type = "button";
                nameNode.dataset.select = options.select;
                nameNode.title = `Select “${name}”. Drag up or down (or Alt+↑/↓) to reorder it.`;
                if (options.select === this.state?.selection) nameNode.dataset.selected = "";
                // A lane reorders among the lanes of its group, like the rows of the structure tree (#696).
                Object.assign(nameNode.dataset, { lane: options.lane, position: String(options.position) });
                row.dataset.lane = options.lane;
            } else {
                nameNode = element("div", "alert-timeline-label", name);
            }
            nameNode.style.setProperty("--depth", String(options.depth || 0));
            const track = element("div", "alert-timeline-track");
            row.append(nameNode, track);
            this.timeline.append(row);
            return track;
        };

        // The ruler, with the playhead's knob.
        const ruler = addRow("Time", { className: "alert-timeline-ruler" });
        ruler.dataset.ruler = "";
        const tick = span <= 4000 ? 500 : span <= 10_000 ? 1000 : 5000;
        for (let t = 0; t <= span; t += tick) {
            if (t / span > 0.97) break;
            const mark = element("span", "alert-timeline-tick", `${t / 1000} s`);
            mark.style.left = pct(t);
            if (t === 0) mark.style.transform = "none";
            ruler.append(mark);
        }
        const knob = element("div", "alert-timeline-knob");
        knob.dataset.knob = "";
        knob.tabIndex = 0;
        knob.setAttribute("role", "slider");
        knob.setAttribute("aria-label", "Playhead");
        knob.setAttribute("aria-valuemin", "0");
        knob.setAttribute("aria-valuemax", String(Math.round(this.duration)));
        knob.dataset.testid = "alert-playhead";
        ruler.append(knob);

        // The phases.
        const phases = addRow("Phases");
        const outroEnd = Math.max(timing.hide + timing.outro, timing.hide);
        for (const [name, from, to] of [
            ["intro", timing.start, timing.start + timing.intro],
            ["hold", timing.start + timing.intro, timing.hide],
            ["outro", timing.hide, outroEnd],
        ]) {
            if (to <= from) continue;
            const text = name === "hold" ? this.holdText(timing) : name;
            const phase = element("span", "alert-timeline-phase", text);
            phase.dataset.phase = name;
            phase.style.left = pct(from);
            phase.style.width = `calc(${pct(to)} - ${pct(from)})`;
            phase.title = `${text}: ${label(from)} to ${label(to)}`;
            phases.append(phase);
        }

        const makeBar = (track, bar) => {
            const node = element("button", "alert-timeline-bar", bar.text);
            node.type = "button";
            node.dataset.bar = bar.key;
            node.dataset.kind = bar.kind;
            node.dataset.testid = "alert-timeline-bar";
            node.style.left = pct(bar.base + bar.at);
            node.style.width = `calc(${pct(bar.base + bar.at + bar.length)} - ${pct(bar.base + bar.at)})`;
            node.setAttribute("aria-label", this.barTitle(bar));
            node.title = this.barTitle(bar);
            if (!editable || bar.locked) node.setAttribute("aria-disabled", "true");
            if (bar.loops) {
                node.dataset.loops = String(bar.loops);
                node.style.setProperty("--loops", String(bar.loops));
            }
            if (!bar.fixedLength && !bar.locked) {
                const handle = element("span", "alert-timeline-handle");
                handle.dataset.handle = "";
                node.append(handle);
            }
            track.append(node);
        };

        // The lanes in the structure tree's order (#696): the elements front to back, then each sound and TTS.
        for (const row of frontToBack(this.data.variant.elements)) {
            const track = addRow(row.name, {
                select: row.id,
                depth: row.depth,
                lane: `elements:${row.parent || ""}`,
                position: row.index,
            });
            track.dataset.element = row.id;
            for (const bar of bars) if (bar.row === row) makeBar(track, bar);
        }
        (this.data.variant.audio || []).forEach((audio, position) => {
            const track = addRow(audio.name, { select: audio.id, lane: "audio", position });
            track.dataset.audio = audio.id;
            for (const bar of bars) if (bar.id === audio.id && !bar.row) makeBar(track, bar);
        });

        this.renderLinks(bars, timing, span);

        // The playhead over every track.
        const overlay = element("div", "alert-timeline-playhead-area");
        overlay.style.cssText = "position:absolute;top:0;bottom:0;left:var(--label-width);right:0;pointer-events:none";
        const playhead = element("div", "alert-timeline-playhead");
        overlay.append(playhead);
        this.timeline.append(overlay);
        this.renderTime(this.target);

        if (focusKey) {
            const again =
                focusKey === "knob"
                    ? this.timeline.querySelector("[data-knob]")
                    : this.timeline.querySelector(`[data-bar="${CSS.escape(focusKey)}"]`);
            again?.focus({ preventScroll: true });
        }
    }

    /** Arrows from where an item ends (or has entered) to the start of each item that starts after it (#683). */
    renderLinks(bars, timing, span) {
        const box = this.timeline.getBoundingClientRect();
        const track = this.timeline.querySelector(".alert-timeline-track");
        if (!track || box.width === 0) return;
        const trackBox = track.getBoundingClientRect();
        const x = (ms) => trackBox.left - box.left + (clamp(ms, 0, span) / span) * trackBox.width;
        const nodeOf = (id) =>
            this.timeline.querySelector(`[data-bar="life:${CSS.escape(id)}"], [data-bar="audio:${CSS.escape(id)}"]`);
        const y = (node) => {
            const rect = node.getBoundingClientRect();
            return rect.top - box.top + rect.height / 2;
        };
        const svgNs = "http://www.w3.org/2000/svg";
        const svg = document.createElementNS(svgNs, "svg");
        svg.classList.add("alert-timeline-links");
        svg.setAttribute("aria-hidden", "true");
        svg.setAttribute("width", String(box.width));
        svg.setAttribute("height", String(this.timeline.scrollHeight));
        const marker = document.createElementNS(svgNs, "marker");
        marker.id = "alert-timeline-arrow";
        for (const [name, value] of Object.entries({ viewBox: "0 0 6 6", refX: "6", refY: "3", markerWidth: "6", markerHeight: "6", orient: "auto" })) {
            marker.setAttribute(name, value);
        }
        const tip = document.createElementNS(svgNs, "path");
        tip.setAttribute("d", "M0,0 L6,3 L0,6 z");
        marker.append(tip);
        const defs = document.createElementNS(svgNs, "defs");
        defs.append(marker);
        svg.append(defs);
        let count = 0;
        for (const bar of bars) {
            if (bar.rule?.mode !== "after") continue;
            const from = nodeOf(bar.rule.item);
            const to = this.timeline.querySelector(`[data-bar="${CSS.escape(bar.key)}"]`);
            const ref = timing.items.get(bar.rule.item);
            const item = timing.items.get(bar.id);
            if (!from || !to || !ref || !item) continue;
            const refRow = (this.data.variant.elements || []).find((row) => row.id === bar.rule.item);
            const edge =
                bar.rule.edge === "entered"
                    ? ref.start_ms + (refRow?.enter ? refRow.enter.at_ms + refRow.enter.duration_ms : 0)
                    : (ref.end_ms ?? ref.start_ms);
            const x1 = x(timing.start + edge);
            const y1 = y(from);
            const x2 = x(timing.start + item.start_ms);
            const y2 = y(to);
            const path = document.createElementNS(svgNs, "path");
            const bend = Math.max(12, Math.abs(y2 - y1) / 2);
            path.setAttribute("d", `M${x1},${y1} C${x1},${y1 + Math.sign(y2 - y1) * bend} ${x2},${y2 - Math.sign(y2 - y1) * bend} ${x2},${y2}`);
            path.setAttribute("marker-end", "url(#alert-timeline-arrow)");
            path.dataset.link = `${bar.rule.item}>${bar.id}`;
            svg.append(path);
            count += 1;
        }
        if (count) this.timeline.append(svg);
    }

    barData(key) {
        return this.bars().find((bar) => bar.key === key) || null;
    }

    /** A time (ms) from a pointer's place on a track. */
    trackTime(event, track) {
        const rect = track.getBoundingClientRect();
        return clamp(((event.clientX - rect.left) / rect.width) * this.timelineScale, 0, this.timelineScale);
    }

    timelineDown(event) {
        if (event.button !== 0) return;
        const lane = event.target.closest("[data-lane][data-select]");
        if (lane) {
            // (The pointer is captured once it moves: a click without moving stays a click on the name.)
            this.commitNudge();
            this.drag = { kind: "lane", node: lane, pointerId: event.pointerId, clientY: event.clientY, moved: false };
            return;
        }
        const barNode = event.target.closest("[data-bar]");
        const ruler = event.target.closest("[data-ruler]");
        if (ruler) {
            event.preventDefault();
            this.pause();
            this.commitNudge();
            this.timeline.setPointerCapture(event.pointerId);
            this.drag = { kind: "scrub", track: ruler };
            this.seek(this.trackTime(event, ruler));
            this.timeline.querySelector("[data-knob]")?.focus({ preventScroll: true });
            return;
        }
        if (!barNode) return;
        const bar = this.barData(barNode.dataset.bar);
        if (!bar) return;
        event.preventDefault();
        barNode.focus({ preventScroll: true });
        this.commitNudge();
        this.timeline.setPointerCapture(event.pointerId);
        this.drag = {
            kind: "bar",
            bar,
            node: barNode,
            mode: event.target.closest("[data-handle]") ? "resize" : "move",
            clientX: event.clientX,
            width: barNode.parentElement.getBoundingClientRect().width,
            at: bar.at,
            length: bar.length,
            moved: false,
        };
    }

    timelineMove(event) {
        const drag = this.drag;
        if (!drag) return;
        if (drag.kind === "lane") {
            this.laneMove(event);
            return;
        }
        if (drag.kind === "scrub") {
            this.seek(this.trackTime(event, drag.track));
            return;
        }
        if (drag.kind !== "bar") return;
        if (!drag.moved && Math.abs(event.clientX - drag.clientX) < DRAG_THRESHOLD) return;
        if (!this.isEditable() || drag.bar.locked) return;
        drag.moved = true;
        drag.node.dataset.dragging = "";
        const dt = ((event.clientX - drag.clientX) / drag.width) * this.timelineScale;
        if (drag.mode === "move") {
            drag.at = clamp(snap(drag.bar.at + dt), drag.bar.minAt ?? 0, drag.bar.maxAt ?? MAX_AT_MS);
        } else {
            const factor = drag.bar.factor || 1;
            drag.length = clamp(snap((drag.bar.length + dt) / factor), 0, MAX_DURATION_MS) * factor;
        }
        this.placeBar(drag.node, drag.bar, drag.at, drag.length);
    }

    placeBar(node, bar, at, length) {
        const span = this.timelineScale;
        const pct = (ms) => (clamp(ms, 0, span) / span) * 100;
        node.style.left = `${pct(bar.base + at)}%`;
        node.style.width = `${pct(bar.base + at + length) - pct(bar.base + at)}%`;
        const changed = { ...bar, at, length };
        node.setAttribute("aria-label", this.barTitle(changed));
        node.title = this.barTitle(changed);
    }

    timelineUp(event) {
        const drag = this.drag;
        if (!drag) return;
        this.drag = null;
        if (this.timeline.hasPointerCapture(event.pointerId)) this.timeline.releasePointerCapture(event.pointerId);
        if (drag.kind === "lane") {
            this.laneUp(drag);
            return;
        }
        if (drag.kind !== "bar") return;
        drag.node.removeAttribute("data-dragging");
        if (!drag.moved) {
            // A click: the element (if it isn't selected) and the playhead to the bar's start.
            this.seek(drag.bar.base + drag.bar.at);
            const id = drag.bar.row ? drag.bar.row.id : drag.bar.id;
            if (id && id !== this.state.selection) this.select(id);
            return;
        }
        this.commitBar(drag.bar, drag.at, drag.length);
    }

    // --- Reordering lanes (#696) ---

    /** The lane names of the same group as `lane` (the elements of one group, or the audio), top to bottom. */
    lanesOf(lane) {
        return [...this.timeline.querySelectorAll("[data-lane][data-select]")].filter(
            (other) => other.dataset.lane === lane.dataset.lane,
        );
    }

    clearLaneMarks() {
        for (const row of this.timeline.querySelectorAll(".is-drop-above, .is-drop-below, .is-dragging")) {
            row.classList.remove("is-drop-above", "is-drop-below", "is-dragging");
        }
    }

    laneMove(event) {
        const drag = this.drag;
        if (!drag.moved && Math.abs(event.clientY - drag.clientY) < DRAG_THRESHOLD) return;
        if (!drag.moved) this.timeline.setPointerCapture(drag.pointerId);
        drag.moved = true;
        this.clearLaneMarks();
        drag.node.parentElement.classList.add("is-dragging");
        // The lane of the same group under the pointer, and whether the pointer is in its lower half.
        drag.target = null;
        for (const other of this.lanesOf(drag.node)) {
            if (other === drag.node) continue;
            const rect = other.parentElement.getBoundingClientRect();
            if (event.clientY >= rect.top && event.clientY <= rect.bottom) {
                drag.target = { node: other, below: event.clientY > rect.top + rect.height / 2 };
                other.parentElement.classList.add(drag.target.below ? "is-drop-below" : "is-drop-above");
            }
        }
    }

    laneUp(drag) {
        this.clearLaneMarks();
        if (!drag.moved) return;
        // (The click that follows the drag doesn't select.)
        this.laneDropped = true;
        setTimeout(() => {
            this.laneDropped = false;
        }, 0);
        if (drag.target) this.reorderLane(drag.node, drag.target.node, drag.target.below);
    }

    /**
     * Moves the item of the lane `source` above or below the lane `target` (same group), with the operation the
     * structure tree uses. Positions are in the model's order (elements: drawing order, shown front to back), counted
     * after the moved item is taken out.
     */
    reorderLane(source, target, below) {
        if (!this.isEditable()) {
            this.setNote(this.lockedReason());
            return;
        }
        const from = Number(source.dataset.position);
        const to = Number(target.dataset.position);
        const isAudio = source.dataset.lane === "audio";
        const after = isAudio ? below : !below;
        let position = after ? to + 1 : to;
        if (from < position) position -= 1;
        if (position === from) return;
        const id = source.dataset.select;
        if (isAudio) {
            this.operate("reorder_audio", { sound: id, position: String(position) });
        } else {
            this.operate("reorder_element", {
                element: id,
                parent: this.row(id)?.parent || "",
                position: String(position),
            });
        }
    }

    /** Sends a bar's new start (`at`, ms after the show or hide) and length as the operation of its kind. */
    commitBar(bar, at, length) {
        if (at === bar.at && length === bar.length) return;
        if (!this.isEditable()) {
            this.renderTimeline();
            return;
        }
        const clip = bar.clip;
        const optimistic = { bar: { key: bar.key, at, length } };
        switch (bar.kind) {
            case "enter":
            case "exit":
                this.operate("set_motion", {
                    element: bar.row.id,
                    phase: bar.kind,
                    preset: clip.preset,
                    at: seconds(at),
                    duration: seconds(length),
                    easing: clip.easing || "",
                }, optimistic);
                break;
            case "tween":
                this.operate("update_tween", {
                    element: bar.row.id,
                    tween: clip.id,
                    property: clip.property,
                    to: String(clip.to),
                    at: seconds(at),
                    duration: seconds(length / (bar.factor || 1)),
                    easing: clip.easing,
                    ...(clip.yoyo ? { yoyo: "on" } : {}),
                }, optimistic);
                break;
            case "life":
            case "sound":
            case "tts": {
                // The start rule (#683): its time, or its offset after the item it follows.
                const rule = bar.rule;
                const values =
                    rule.mode === "after"
                        ? { item: bar.id, mode: "after", after: `${rule.item}:${rule.edge}`, offset: seconds(at), at: "0" }
                        : { item: bar.id, mode: "at", at: seconds(at) };
                this.operate("set_start", values, optimistic);
                break;
            }
            default:
                break;
        }
    }

    timelineKey(event) {
        const lane = event.target.closest("[data-lane][data-select]");
        if (lane && event.altKey && (event.key === "ArrowUp" || event.key === "ArrowDown")) {
            // Alt+↑/↓ on a lane's name moves it past its neighbor in its group, as in the structure tree.
            event.preventDefault();
            const lanes = this.lanesOf(lane);
            const neighbor = lanes[lanes.indexOf(lane) + (event.key === "ArrowUp" ? -1 : 1)];
            if (neighbor) this.reorderLane(lane, neighbor, event.key === "ArrowDown");
            return;
        }
        const knob = event.target.closest("[data-knob]");
        if (knob) {
            const steps = {
                ArrowLeft: -STEP_MS,
                ArrowDown: -STEP_MS,
                ArrowRight: STEP_MS,
                ArrowUp: STEP_MS,
                PageDown: -1000,
                PageUp: 1000,
            };
            let t = null;
            if (event.key in steps) t = this.target + steps[event.key] * (event.shiftKey && event.key.startsWith("Arrow") ? 10 : 1);
            else if (event.key === "Home") t = 0;
            else if (event.key === "End") t = this.duration;
            if (t === null) return;
            event.preventDefault();
            this.pause();
            this.seek(t);
            return;
        }
        const barNode = event.target.closest("[data-bar]");
        if (!barNode) return;
        if (event.key === "Enter" || event.key === " ") {
            // (A button's click: handled like a click on the bar.)
            event.preventDefault();
            const bar = this.barData(barNode.dataset.bar);
            if (!bar) return;
            this.seek(bar.base + bar.at);
            const id = bar.row ? bar.row.id : bar.id;
            if (id && id !== this.state.selection) this.select(id);
            return;
        }
        const direction = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
        if (!direction || event.altKey || event.ctrlKey || event.metaKey) return;
        event.preventDefault();
        const bar = this.barData(barNode.dataset.bar);
        if (!bar || bar.locked) return;
        if (!this.isEditable()) {
            this.setNote(this.lockedReason());
            return;
        }
        if (!this.nudge || this.nudge.bar?.key !== bar.key) {
            this.commitNudge();
            this.nudge = { bar, at: bar.at, length: bar.length };
        }
        const nudge = this.nudge;
        if (event.shiftKey && !bar.fixedLength) {
            const factor = bar.factor || 1;
            nudge.length = clamp(nudge.length / factor + direction * STEP_MS, 0, MAX_DURATION_MS) * factor;
        } else {
            nudge.at = clamp(nudge.at + direction * STEP_MS, bar.minAt ?? 0, bar.maxAt ?? MAX_AT_MS);
        }
        this.placeBar(barNode, bar, nudge.at, nudge.length);
        this.setNote(this.barTitle({ ...bar, at: nudge.at, length: nudge.length }).split(". ")[0] + ".");
        clearTimeout(nudge.timer);
        nudge.timer = setTimeout(() => this.commitNudge(), NUDGE_DELAY_MS);
    }

    // --- Operations and selection ---

    /**
     * Posts an operation like the editor's forms do; the answer swaps the editor (and calls `update`). `optimistic`:
     * the change as the canvas or the timeline already shows it (see `this.optimistic`), kept until the preview has it.
     */
    operate(op, values, optimistic = null) {
        const state = this.state;
        this.optimistic = optimistic ? { ...optimistic, revision: state.revision } : null;
        this.pendingOperation = true;
        this.render();
        const url = state.operation_url.replace("OPERATION", op);
        // (Settled at once: `update` runs with the swap, before the request's promise resolves. With htmx's default
        // settle delay the promise came first, and the check below took the swap for a refusal, #681.)
        const request = editorRequest(
            "POST",
            url,
            { base_revision: state.revision, variant: state.variant, selected: state.selection || "", ...values },
            "outerHTML settle:0ms",
        );
        request
            .catch(() => {})
            .then(async () => {
                // Refused (nothing was swapped; the toast says why): back to the scene as it is.
                if (!this.pendingOperation || this.state !== state) return;
                this.pendingOperation = false;
                const undone = this.optimistic !== null;
                this.optimistic = null;
                if (this.data) await this.load(this.data);
                else this.render();
                if (undone) this.setNote("The change wasn't saved, so it was taken back.");
                this.wakeIdle();
            });
    }

    /**
     * Selects an item (`id`: an element, an audio item, "alert", or "" for the variant) of `variant`. In the selected
     * variant (#696), the canvas, the timeline and the structure tree show it at once, and only the inspector is
     * loaded; another variant loads the editor.
     */
    select(id, variant = this.state?.variant) {
        const state = this.state;
        if (!state) return;
        showInspector();
        const query = `variant=${encodeURIComponent(variant)}${id ? `&element=${encodeURIComponent(id)}` : ""}`;
        if (variant !== state.variant) {
            editorRequest("GET", `${state.editor_url}?${query}`);
            return;
        }
        this.state = { ...state, element: this.row(id) ? id : null, selection: id || null };
        markTreeSelection(variant, id || null);
        this.render();
        editorRequest("GET", `${state.editor_url}?${query}&part=inspector`, {}, "outerHTML", "#alert-inspector");
    }

    // --- Rendering ---

    render() {
        this.host.toggleAttribute("data-editable", this.isEditable());
        this.card.toggleAttribute("data-editable", this.isEditable());
        this.renderToolbar();
        this.renderNote();
        this.renderTimeline();
        this.renderSelection();
    }

    lockedReason() {
        const data = this.data;
        if (!this.stage) return "The preview isn't ready.";
        if (!data || this.pendingOperation || (this.state && data.revision !== this.state.revision)) {
            return "Updating the preview…";
        }
        if (data.errors.length) return "The preview didn't run (see below).";
        const pinned = data.pin && data.pin.variant === this.state.variant ? data.pin : null;
        if (pinned?.problem && data.variant?.id !== this.state.variant) return pinned.problem;
        if (!data.variant) {
            return this.state.variant_plays === false
                ? `“${this.state.variant_label}” plays no alert.`
                : `The test event plays no alert, not “${this.state.variant_label}”.`;
        }
        if (data.variant.id !== this.state.variant) {
            return `The test event plays “${data.variant.label}”, not “${this.state.variant_label}”: select “${data.variant.label}” to edit it here.`;
        }
        return "";
    }

    /** Whether the form's values play another variant than the selected one, which pinning can fix. */
    canPin() {
        const data = this.data;
        if (!this.state || !data || data.errors.length || this.pendingOperation) return false;
        if (data.revision !== this.state.revision) return false;
        const pinned = data.pin && data.pin.variant === this.state.variant ? data.pin : null;
        if (pinned?.problem || this.state.variant_plays === false) return false;
        return (data.variant?.id ?? null) !== this.state.variant;
    }

    renderNote() {
        const canPin = this.canPin();
        this.pinButton.hidden = !canPin;
        if (canPin) this.pinButton.querySelector("span:last-child").textContent = `Play “${this.state.variant_label}”`;
        const reason = this.isEditable() ? "" : this.lockedReason();
        if (reason) {
            this.setNote(reason);
            return;
        }
        // (How to edit is in the canvas's label; the note only says what's in the way, #696.)
        this.setNote(this.data.variant.elements.length ? "" : "Add an element to see it here.");
    }

    setNote(text) {
        if (this.note.textContent !== text) this.note.textContent = text;
    }

    renderTime(t) {
        this.time.textContent = `${label(t)} / ${label(this.duration)}`;
        const knob = this.timeline.querySelector("[data-knob]");
        const playhead = this.timeline.querySelector(".alert-timeline-playhead");
        const left = `${(clamp(t, 0, this.timelineScale) / this.timelineScale) * 100}%`;
        if (knob) {
            knob.style.left = left;
            knob.setAttribute("aria-valuenow", String(Math.round(t)));
            knob.setAttribute("aria-valuetext", label(t));
        }
        if (playhead) playhead.style.left = left;
    }

    renderPlayButton() {
        const playing = Boolean(this.playing);
        this.playButton.querySelector("span:not(.sr-only)").textContent = playing ? "Pause" : "Play";
        this.playButton.querySelector(".btn-leading-icon use")?.setAttribute("href", `/static/icons.svg#${playing ? "pause" : "play"}`);
    }

    /** The outline of the selected element (or of `id`, while it's dragged). */
    /** The inspector's reset buttons: usable when they change the selected element. */
    renderToolbar() {
        const id = this.state?.element;
        for (const button of document.querySelectorAll("[data-canvas-action]")) {
            if (button.closest("[data-canvas-menu]")) continue;
            button.disabled = !id || !this.row(id) || !this.canDo(button.dataset.canvasAction, id);
        }
    }

    renderSelection(id = this.state?.element) {
        const bounds = id && this.stage ? this.bounds(id) : null;
        if (!bounds) {
            this.selection.hidden = true;
            return;
        }
        const canvas = this.stage.app.canvas.getBoundingClientRect();
        const host = this.host.getBoundingClientRect();
        const scale = canvas.width / window.StageRenderer.STAGE_WIDTH;
        // The handles only for the selected element while it can be edited; the rotation handle goes below the
        // element when there's no room for it above (the canvas clips it).
        this.selection.toggleAttribute("data-handles", id === this.state?.element && this.isEditable());
        this.selection.toggleAttribute("data-rotate-below", canvas.top - host.top + bounds.y * scale < 32);
        Object.assign(this.selection.style, {
            left: `${canvas.left - host.left + bounds.x * scale}px`,
            top: `${canvas.top - host.top + bounds.y * scale}px`,
            width: `${bounds.width * scale}px`,
            height: `${bounds.height * scale}px`,
        });
        this.selection.hidden = false;
    }

    // --- For the tests ---

    frame() {
        return this.stage.clock.frame();
    }
}

/** Marks the selected row of the structure tree (the server marks it, too, when it renders the tree). */
function markTreeSelection(variant, selection) {
    const tree = document.querySelector("[data-alert-tree]");
    if (!tree) return;
    let row;
    if (selection === "alert") row = tree.querySelector('[data-kind="alert"]');
    else if (!selection) row = tree.querySelector(`[data-kind="variant"][data-tree-row="${CSS.escape(variant)}"]`);
    else {
        row = [...tree.querySelectorAll(`[data-tree-row="${CSS.escape(selection)}"]`)].find((candidate) =>
            (candidate.dataset.ancestors || "").split(" ").includes(variant),
        );
    }
    for (const other of tree.querySelectorAll(".alert-tree-row.is-selected")) {
        other.classList.remove("is-selected");
        other.querySelector("[aria-current]")?.removeAttribute("aria-current");
    }
    if (!row) return;
    row.classList.add("is-selected");
    row.querySelector(".alert-tree-name")?.setAttribute("aria-current", "true");
}

/** Selects an item in the editor's preview (the structure tree's rows, #696); false if there's no preview. */
export function selectInEditor(variant, id) {
    const preview = document.querySelector("[data-alert-preview]")?.alertPreview;
    if (!preview?.state) return false;
    preview.select(id, variant);
    return true;
}

/** Runs for the page and for every swap of the editor: starts the preview once and passes it the editor's state. */
export function initAlertEditorContent(root) {
    const stateNode = root.id === "alert-editor-state" ? root : root.querySelector?.("#alert-editor-state");
    if (!stateNode) return;
    const card = document.querySelector("[data-alert-preview]");
    if (!card) return;
    let preview = card.alertPreview;
    if (!preview) {
        preview = new AlertPreview(card);
        card.alertPreview = preview;
        window.alertEditorPreview = preview;
    }
    preview.update(JSON.parse(stateNode.textContent));
}
