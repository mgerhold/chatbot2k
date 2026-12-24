// Clip player (markup: `clip_player` in templates/components/media.html).
//
// - One shared media element plays every clip on the page, so only one clip plays at a time and lists of 100+
//   clips don't create 100+ media elements. Video clips get the shared element moved into their preview slot.
// - The volume goes through the Web Audio API (a GainNode). Setting `HTMLMediaElement.volume` has no effect on
//   iPhones, so the browser's own volume control can't be used for the per-clip volume.
// - Video clips show their first frame until they play: a muted preview <video> per clip, created only when the
//   player comes near the viewport (it loads just the start of the file). Clicking it plays the clip. Its metadata
//   also tells the duration.
// - Otherwise, the duration is only known after a clip has been loaded once; until then the player shows "–:––".
// - An admin player can contain a volume control (`[data-volume-control]`). With `data-save-url`, every change is
//   saved (debounced: once the slider rests) and the result is shown next to the slider. With
//   `data-save-while-dragging` (the mixer), changes are also saved while the slider moves, so the overlay follows it.

let media = null;
let audioContext = null;
let gainNode = null;
let activePlayer = null;

function formatTime(seconds) {
    if (!Number.isFinite(seconds) || seconds < 0) {
        return "–:––";
    }
    const whole = Math.floor(seconds);
    return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
}

function getMedia() {
    if (!media) {
        media = document.createElement("video");
        media.preload = "metadata";
        media.playsInline = true;
        media.setAttribute("playsinline", "");
        media.addEventListener("timeupdate", render);
        media.addEventListener("durationchange", render);
        media.addEventListener("loadedmetadata", () => {
            if (activePlayer) {
                activePlayer.dataset.duration = String(media.duration);
            }
            render();
        });
        media.addEventListener("play", render);
        media.addEventListener("pause", render);
        media.addEventListener("ended", () => {
            media.currentTime = 0;
            // A finished video goes back to its first frame (in list rows, the small thumbnail).
            if (activePlayer?.dataset.media === "video") {
                delete activePlayer.dataset.active;
                media.hidden = true;
                document.body.append(media);
            }
            render();
        });
        media.addEventListener("error", () => {
            if (activePlayer) {
                activePlayer.dataset.state = "error";
                setTime(activePlayer, "Can't play this clip");
            }
            render();
        });
        // Not displayed until a video clip plays; audio clips play from this element while it's detached.
        media.hidden = true;
        document.body.append(media);
    }
    return media;
}

// Routing the element through the Web Audio API requires a user gesture, so this runs on the first click on play.
function ensureAudioGraph() {
    if (audioContext) {
        return;
    }
    const AudioContextClass = window.AudioContext || window.webkitAudioContext;
    if (!AudioContextClass) {
        return;
    }
    audioContext = new AudioContextClass();
    const source = audioContext.createMediaElementSource(getMedia());
    gainNode = audioContext.createGain();
    source.connect(gainNode).connect(audioContext.destination);
}

function volumeOf(player) {
    const volume = Number(player.dataset.volume ?? 1);
    return Number.isFinite(volume) ? Math.min(1, Math.max(0, volume)) : 1;
}

function applyVolume() {
    if (!activePlayer) {
        return;
    }
    const volume = volumeOf(activePlayer);
    if (gainNode) {
        gainNode.gain.value = volume;
    } else {
        // Fallback without Web Audio (works everywhere except on iPhones).
        getMedia().volume = volume;
    }
}

function setTime(player, text, elapsed = "") {
    const time = player.querySelector("[data-clip-time]");
    if (!time) {
        return;
    }
    if (elapsed) {
        // The elapsed part is its own element so small screens can hide it while a row has no room for it.
        const part = document.createElement("span");
        part.className = "clip-player-time-elapsed";
        part.textContent = elapsed;
        time.replaceChildren(part, text);
    } else {
        time.textContent = text;
    }
}

function renderPlayer(player) {
    const isActive = player === activePlayer;
    const element = getMedia();
    const playing = isActive && !element.paused && !element.ended;
    const toggle = player.querySelector("[data-clip-toggle]");
    if (toggle) {
        toggle.setAttribute("aria-pressed", String(playing));
        toggle.setAttribute("aria-label", `${playing ? "Pause" : "Play"} ${player.dataset.label || "clip"}`);
        toggle.querySelector("use")?.setAttribute("href", `/static/icons.svg#${playing ? "pause" : "play"}`);
    }
    if (player.dataset.state === "error" && isActive) {
        return;
    }
    const duration = isActive && Number.isFinite(element.duration) ? element.duration : Number(player.dataset.duration);
    const current = isActive ? element.currentTime : 0;
    const seek = player.querySelector("[data-clip-seek]");
    if (seek) {
        seek.max = Number.isFinite(duration) && duration > 0 ? String(duration) : "0";
        seek.disabled = !(Number.isFinite(duration) && duration > 0);
        if (document.activeElement !== seek || !isActive) {
            seek.value = String(current);
        }
        const fill = Number.isFinite(duration) && duration > 0 ? (current / duration) * 100 : 0;
        seek.style.setProperty("--range-fill", `${fill}%`);
        seek.setAttribute("aria-valuetext", `${formatTime(current)} of ${formatTime(duration)}`);
    }
    const compact = player.hasAttribute("data-time-compact");
    if (compact) {
        setTime(player, playing || current > 0 ? formatTime(current) : formatTime(duration));
    } else {
        setTime(player, formatTime(duration), `${formatTime(current)} / `);
    }
}

function render() {
    if (activePlayer) {
        if (!activePlayer.isConnected) {
            // The player was removed (e.g. by an htmx swap): stop playback.
            getMedia().pause();
            activePlayer = null;
            return;
        }
        if (!getMedia().paused) {
            activePlayer.dataset.active = "";
        }
        renderPlayer(activePlayer);
    }
}

function deactivate(player) {
    delete player.dataset.active;
    if (player.dataset.state === "error") {
        delete player.dataset.state;
    }
    renderPlayer(player);
}

function activate(player) {
    const element = getMedia();
    if (activePlayer && activePlayer !== player) {
        element.pause();
        deactivate(activePlayer);
    }
    activePlayer = player;
    player.dataset.active = "";
    if (element.dataset.src !== player.dataset.src) {
        element.dataset.src = player.dataset.src;
        element.src = player.dataset.src;
    }
    // (The placement editor shows the video in its frame instead, #457.)
    const slot = player.dataset.videoSlot
        ? document.getElementById(player.dataset.videoSlot)
        : player.querySelector("[data-clip-video-slot]");
    if (player.dataset.media === "video" && slot) {
        element.hidden = false;
        slot.prepend(element);
    } else {
        element.hidden = true;
        if (element.parentElement !== document.body) {
            document.body.append(element);
        }
    }
    applyVolume();
}

async function toggle(player) {
    const element = getMedia();
    if (player === activePlayer && !element.paused) {
        element.pause();
        return;
    }
    ensureAudioGraph();
    activate(player);
    try {
        if (audioContext?.state === "suspended") {
            await audioContext.resume();
        }
        await element.play();
    } catch (error) {
        if (error?.name !== "AbortError") {
            player.dataset.state = "error";
            setTime(player, "Can't play this clip");
        }
    }
    render();
}

/** Stops playback if the playing clip is inside `root` (e.g. its card is about to be removed or hidden). */
export function stopClipsIn(root) {
    if (!activePlayer || !root.contains(activePlayer)) {
        return;
    }
    const element = getMedia();
    element.pause();
    element.hidden = true;
    document.body.append(element);
    const player = activePlayer;
    activePlayer = null;
    deactivate(player);
}

// --- First frame of video clips ------------------------------------------------------------------------------------

function loadPoster(poster) {
    const player = poster.closest("[data-clip-player]");
    if (!player || poster.querySelector("video")) {
        return;
    }
    const video = document.createElement("video");
    video.muted = true;
    video.playsInline = true;
    video.setAttribute("playsinline", "");
    video.preload = "metadata";
    video.disablePictureInPicture = true;
    video.tabIndex = -1;
    video.addEventListener("loadedmetadata", () => {
        if (Number.isFinite(video.duration) && !player.dataset.duration) {
            player.dataset.duration = String(video.duration);
            renderPlayer(player);
        }
    });
    // The media fragment makes browsers (Safari in particular) show the first frame instead of an empty box.
    video.src = `${player.dataset.src}#t=0.001`;
    poster.append(video);
}

const posterObserver =
    "IntersectionObserver" in window
        ? new IntersectionObserver(
              (entries) => {
                  for (const entry of entries) {
                      if (entry.isIntersecting) {
                          posterObserver.unobserve(entry.target);
                          loadPoster(entry.target);
                      }
                  }
              },
              { rootMargin: "300px" },
          )
        : null;

// --- Volume control ---------------------------------------------------------------------------------------------

const saveTimers = new WeakMap();
// Per control: whether a save is running, and the newest volume still to be saved.
const continuousSaves = new WeakMap();
// The pause between two saves while a slider moves: about 10 volume changes a second reach the overlay.
const CONTINUOUS_SAVE_INTERVAL_MS = 80;

// Saves one volume after the other, always the newest one: while the slider moves, the saved volume follows it, and
// requests can't overtake each other (the last one saved is always the slider's final position).
function saveContinuously(control, volume) {
    let state = continuousSaves.get(control);
    if (!state) {
        state = { busy: false, next: null };
        continuousSaves.set(control, state);
    }
    state.next = volume;
    if (state.busy) {
        return;
    }
    state.busy = true;
    (async () => {
        while (state.next !== null) {
            const next = state.next;
            state.next = null;
            await saveVolume(control, next);
            await new Promise((resolve) => window.setTimeout(resolve, CONTINUOUS_SAVE_INTERVAL_MS));
        }
        state.busy = false;
    })();
}

// Only a failed save is shown: the slider itself shows the new volume, and the saves while dragging would make a
// "Saving…"/"Saved" line flicker (and shift the layout).
function setVolumeStatus(control, state, text) {
    const status = control.querySelector("[data-volume-status]");
    if (!status) {
        return;
    }
    if (state !== "error") {
        status.hidden = true;
        return;
    }
    status.dataset.state = state;
    status.querySelector("[data-volume-status-text]").textContent = text;
    status.hidden = false;
}

async function saveVolume(control, volume) {
    const url = control.dataset.saveUrl;
    if (!url) {
        return;
    }
    setVolumeStatus(control, "saving", "Saving…");
    try {
        const response = await fetch(url, {
            method: "POST",
            headers: { "Content-Type": "application/json", Accept: "application/json" },
            body: JSON.stringify({ volume }),
        });
        if (!response.ok) {
            throw new Error(`HTTP ${response.status}`);
        }
        setVolumeStatus(control, "saved", "Saved");
        // E.g. the clip's row in the library plays with the new volume as well.
        const src = control.closest("[data-clip-player]")?.dataset.src;
        for (const player of document.querySelectorAll("[data-clip-player]")) {
            if (src && player.dataset.src === src) {
                player.dataset.volume = String(volume);
            }
        }
    } catch {
        setVolumeStatus(control, "error", "Volume not saved. Try adjusting it again.");
    }
}

// The volume faders work in dB (see `chatbot2k.utils.volume_fader`, which does the same conversion): a position is a
// level from MIN_DB to the slider's max (0 dB; a Stage layer's +6 dB), or OFF_POSITION (one step below MIN_DB) for
// silent. Volumes are saved as linear gain.
const MIN_DB = -60;
const STEP_DB = 0.5;
const OFF_POSITION = MIN_DB - 1;

function faderPosition(value, maxDb) {
    const position = Math.round(Math.min(maxDb, Math.max(OFF_POSITION, value)) / STEP_DB) * STEP_DB;
    return position < MIN_DB ? OFF_POSITION : position;
}

function faderGain(position) {
    return position < MIN_DB ? 0 : 10 ** (position / 20);
}

function faderLabel(position) {
    return position < MIN_DB ? "Off" : `${position > 0 ? "+" : ""}${position.toFixed(1)} dB`.replace("-", "−");
}

function setVolume(control, value, { save = true } = {}) {
    const input = control.querySelector("[data-volume-input]");
    const maxDb = Number(input.max || 0);
    const position = faderPosition(value, maxDb);
    const gain = faderGain(position);
    const label = faderLabel(position);
    input.value = String(position);
    input.style.setProperty("--range-fill", `${((position - OFF_POSITION) / (maxDb - OFF_POSITION)) * 100}%`);
    input.setAttribute("aria-valuetext", label);
    control.querySelector("[data-volume-value]").textContent = label;

    const player = control.closest("[data-clip-player]");
    if (player) {
        player.dataset.volume = String(gain);
        if (player === activePlayer) {
            applyVolume();
        }
    }
    if (save) {
        if ("saveWhileDragging" in control.dataset) {
            saveContinuously(control, gain);
        } else {
            window.clearTimeout(saveTimers.get(control));
            saveTimers.set(
                control,
                window.setTimeout(() => saveVolume(control, gain), 400),
            );
        }
    }
}

// --- Initialisation ---------------------------------------------------------------------------------------------

export function initClipPlayers() {
    document.addEventListener("click", (event) => {
        const toggleButton = event.target.closest("[data-clip-toggle]");
        if (toggleButton) {
            const player = toggleButton.closest("[data-clip-player]");
            if (player) {
                toggle(player);
            }
            return;
        }
        const poster = event.target.closest("[data-clip-poster]");
        if (poster) {
            const player = poster.closest("[data-clip-player]");
            if (player) {
                toggle(player);
            }
            return;
        }
        const fullscreenButton = event.target.closest("[data-clip-fullscreen]");
        if (fullscreenButton) {
            const element = getMedia();
            if (element.requestFullscreen) {
                element.requestFullscreen().catch(() => {});
            } else if (element.webkitEnterFullscreen) {
                element.webkitEnterFullscreen();
            }
            return;
        }
        const stepButton = event.target.closest("[data-volume-step]");
        if (stepButton) {
            const control = stepButton.closest("[data-volume-control]");
            const input = control?.querySelector("[data-volume-input]");
            if (input) {
                setVolume(control, Number(input.value) + Number(stepButton.dataset.volumeStep));
                // (A field of a form, #475: the form has unsaved changes.)
                input.dispatchEvent(new Event("change", { bubbles: true }));
            }
        }
    });

    // Content that htmx replaces mustn't keep playing (a detached media element would go on playing).
    document.body.addEventListener("htmx:beforeSwap", (event) => {
        if (event.detail.target instanceof Element) {
            stopClipsIn(event.detail.target);
        }
    });

    document.addEventListener("input", (event) => {
        const target = event.target;
        if (!(target instanceof HTMLInputElement)) {
            return;
        }
        if (target.matches("[data-clip-seek]")) {
            const player = target.closest("[data-clip-player]");
            if (player && player === activePlayer) {
                getMedia().currentTime = Number(target.value);
            }
            target.style.setProperty("--range-fill", `${(Number(target.value) / Number(target.max || 1)) * 100}%`);
        } else if (target.matches("[data-volume-input]")) {
            setVolume(target.closest("[data-volume-control]"), Number(target.value));
        }
    });
}

/** Initialises players inside freshly inserted content. */
export function initClipPlayerContent(root) {
    for (const player of root.querySelectorAll("[data-clip-player]")) {
        renderPlayer(player);
    }
    for (const poster of root.querySelectorAll("[data-clip-poster]")) {
        if (posterObserver) {
            posterObserver.observe(poster);
        } else {
            loadPoster(poster);
        }
    }
    for (const control of root.querySelectorAll("[data-volume-control]")) {
        const input = control.querySelector("[data-volume-input]");
        if (input) {
            setVolume(control, Number(input.value), { save: false });
        }
    }
}
