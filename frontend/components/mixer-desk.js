// The channel strips of the mixer page (#392): input gain knob, fader, mute and solo. Every change is saved at once
// (`POST` to the strip's `data-url`) and reaches the overlay live; while a control moves, the newest value is saved
// one request after the other (save-queue.js). The limiter in the effect slot is limiter.js, the meters
// mixer-meters.js, the test buttons post with htmx.
//
// The fader has a taper like a mixing desk (position 0–100 → dB; see `chatbot2k.utils.desk_fader`, which does the
// same conversion: keep the two in step). Double-clicking the fader or the gain knob sets it back to 0 dB.
//
// The gain knob turns by dragging up (more) and down (less), relative to where it was: a click alone changes nothing,
// so the gain can't jump. Its range input stays underneath for the keyboard and screen readers, but doesn't take the
// pointer (CSS). Clicking the read-out of the gain or the fader lets you type the value (value-entry.js).
import { saveMerged } from "./save-queue.js";
import { showToast } from "./toast.js";
import { initValueEntry, parseValue, snapValue } from "./value-entry.js";

// (position, dB) points; linear in dB between them. Below the first point the fader is off.
const TAPER = [
    [2, -60],
    [14, -40],
    [28, -30],
    [44, -20],
    [62, -10],
    [72, -5],
    [82, 0],
    [100, 6],
];
const ZERO_DB_POSITION = 82;

// Vertical pointer travel for the gain knob's whole range (−24 to +24 dB): 0.24 dB per pixel. With Shift held, four
// times finer.
const GAIN_DRAG_PX = 200;
const GAIN_FINE_FACTOR = 4;

// The level of a fader position (null: off).
export function positionDb(position) {
    if (position < TAPER[0][0]) {
        return null;
    }
    for (let i = 1; i < TAPER.length; i++) {
        const [p1, d1] = TAPER[i];
        if (position <= p1) {
            const [p0, d0] = TAPER[i - 1];
            return d0 + ((position - p0) / (p1 - p0)) * (d1 - d0);
        }
    }
    return TAPER[TAPER.length - 1][1];
}

// The fader position that shows a level (null or below −60 dB: off), rounded to the fader's steps (0.5); the
// inverse of `positionDb`, like `db_position` in chatbot2k.utils.desk_fader.
export function dbPosition(db) {
    if (db === null || db < TAPER[0][1]) {
        return 0;
    }
    for (let i = 1; i < TAPER.length; i++) {
        const [p1, d1] = TAPER[i];
        if (db <= d1) {
            const [p0, d0] = TAPER[i - 1];
            return Math.round((p0 + ((db - d0) / (d1 - d0)) * (p1 - p0)) * 2) / 2;
        }
    }
    return TAPER[TAPER.length - 1][0];
}

// Typing the fader's level (value-entry.js): "−6", "+3", "3 dB"; "off", "-inf" or "−∞" (or below −60 dB) is off,
// above +6 dB is +6. The level goes onto the fader's taper and snaps to its nearest position (steps of 0.5), and the
// level of that position is what's saved and shown: the same as if the fader had been dragged there, so read-out,
// aria-valuetext and saved volume always agree (e.g. −3.4 dB becomes −3.5 dB; near 0 dB a step is 1/6 dB, further
// down up to 1 dB).
function faderConversion(fader) {
    return {
        text: () => {
            const db = positionDb(Number(fader.value));
            return db === null ? "off" : String(Math.round(db * 10) / 10);
        },
        parse: (text) => {
            if (/^\s*(off|[-−]\s*(inf|∞))\s*$/i.test(text)) {
                return dbPosition(null);
            }
            const db = parseValue(text, "dB");
            if (db === null) {
                return null;
            }
            return dbPosition(Math.min(TAPER[TAPER.length - 1][1], Math.round(db * 10) / 10));
        },
        hint: "A level in dB up to +6, or off.",
    };
}

export function formatDb(db) {
    if (db === null) {
        return "Off";
    }
    const rounded = Math.round(db * 10) / 10;
    const sign = rounded > 0 ? "+" : rounded < 0 ? "−" : "";
    return `${sign}${Math.abs(rounded).toFixed(1)} dB`;
}

function stripsOf(strip) {
    return strip.closest("[data-mixer-meters]")?.querySelectorAll("[data-strip]") ?? [strip];
}

function save(strip, changes) {
    saveMerged(strip, strip.dataset.url, changes, (ok) => {
        if (!ok) {
            showToast({
                kind: "error",
                title: "Mixer not changed",
                message: "Check your connection and try again.",
            });
        }
    });
}

function renderGain(strip, input) {
    const db = Number(input.value);
    const text = formatDb(db);
    input.setAttribute("aria-valuetext", text);
    input.parentElement.style.setProperty("--knob", String((db + 24) / 48));
    strip.querySelector("[data-strip-gain-value]").textContent = text;
    return db;
}

function renderFader(strip, input) {
    const position = Number(input.value);
    const db = positionDb(position);
    const text = formatDb(db);
    input.setAttribute("aria-valuetext", text);
    input.style.setProperty("--range-fill", `${position}%`);
    strip.querySelector("[data-strip-fader-value]").textContent = text;
    return db === null ? 0 : 10 ** (db / 20);
}

// Dims the strips that a solo silences (the master never is).
function renderSolo(strip) {
    const strips = [...stripsOf(strip)];
    const anySoloed = strips.some((other) => other.dataset.soloed === "true");
    for (const other of strips) {
        const silenced = other.dataset.stripChannel !== "master" && anySoloed && other.dataset.soloed !== "true";
        other.dataset.soloSilenced = String(silenced);
    }
}

function setToggle(strip, button, field, dataKey, value) {
    button.setAttribute("aria-pressed", String(value));
    strip.dataset[dataKey] = String(value);
    if (field === "is_soloed") {
        renderSolo(strip);
    }
}

function initToggle(strip, button, field, dataKey) {
    button.addEventListener("click", () => {
        const value = button.getAttribute("aria-pressed") !== "true";
        setToggle(strip, button, field, dataKey, value);
        saveMerged(strip, strip.dataset.url, { [field]: value }, (ok) => {
            if (!ok) {
                setToggle(strip, button, field, dataKey, !value);
                showToast({ kind: "error", title: "Mixer not changed", message: "Check your connection and try again." });
            }
        });
    });
}

function initGainKnob(strip, input) {
    const knob = input.parentElement;
    const min = Number(input.min);
    const max = Number(input.max);
    const step = Number(input.step);
    // The pointer being dragged, its last y, and the gain before rounding (so that slow drags add up instead of
    // being rounded away pixel by pixel).
    let drag = null;
    knob.addEventListener("pointerdown", (event) => {
        if (event.button !== 0 || drag !== null) {
            return;
        }
        // (No text selection while dragging; the browser doesn't focus anything itself then, so focus the slider
        // for the keyboard.)
        event.preventDefault();
        input.focus({ preventScroll: true });
        knob.setPointerCapture(event.pointerId);
        drag = { pointerId: event.pointerId, y: event.clientY, raw: Number(input.value) };
    });
    knob.addEventListener("pointermove", (event) => {
        if (drag === null || event.pointerId !== drag.pointerId) {
            return;
        }
        const dbPerPx = (max - min) / GAIN_DRAG_PX / (event.shiftKey ? GAIN_FINE_FACTOR : 1);
        drag.raw = Math.min(max, Math.max(min, drag.raw + (drag.y - event.clientY) * dbPerPx));
        drag.y = event.clientY;
        const value = snapValue(drag.raw, min, max, step);
        if (value !== Number(input.value)) {
            input.value = String(value);
            save(strip, { input_gain_db: renderGain(strip, input) });
        }
    });
    const endDrag = (event) => {
        if (drag !== null && event.pointerId === drag.pointerId) {
            drag = null;
        }
    };
    knob.addEventListener("pointerup", endDrag);
    knob.addEventListener("pointercancel", endDrag);
    knob.addEventListener("lostpointercapture", endDrag);
    knob.addEventListener("dblclick", () => {
        input.value = "0";
        save(strip, { input_gain_db: renderGain(strip, input) });
    });
}

function initStrip(strip) {
    if (strip.dataset.stripReady !== undefined) {
        return;
    }
    strip.dataset.stripReady = "";
    const gain = strip.querySelector("[data-strip-gain]");
    if (gain) {
        // (Keyboard and typed values.)
        gain.addEventListener("input", () => save(strip, { input_gain_db: renderGain(strip, gain) }));
        initGainKnob(strip, gain);
        initValueEntry(strip.querySelector("[data-strip-gain-value]"));
    }
    const fader = strip.querySelector("[data-strip-fader]");
    fader.addEventListener("input", () => save(strip, { volume: renderFader(strip, fader) }));
    fader.addEventListener("dblclick", () => {
        fader.value = String(ZERO_DB_POSITION);
        save(strip, { volume: renderFader(strip, fader) });
    });
    initValueEntry(strip.querySelector("[data-strip-fader-value]"), faderConversion(fader));
    initToggle(strip, strip.querySelector("[data-strip-mute]"), "is_muted", "muted");
    const solo = strip.querySelector("[data-strip-solo]");
    if (solo) {
        initToggle(strip, solo, "is_soloed", "soloed");
    }
    renderSolo(strip);
}

// On wide screens, the settings of an effect open beside its slot (right of it, or left if there's no room); on
// phones they are a bottom sheet (CSS).
const phone = window.matchMedia("(max-width: 47.99rem)");

function placePopover(popover) {
    if (phone.matches) {
        popover.style.left = "";
        popover.style.top = "";
        return;
    }
    const slot = popover.closest(".effect-slot");
    const rect = slot.getBoundingClientRect();
    const width = popover.offsetWidth;
    const left = rect.right + 12 + width < window.innerWidth ? rect.right + 12 : rect.left - 12 - width;
    popover.style.left = `${Math.max(12, left)}px`;
    popover.style.top = `${Math.max(12, Math.min(rect.top - 8, window.innerHeight - popover.offsetHeight - 12))}px`;
}

let popoversReady = false;

export function initMixerDeskContent(root) {
    for (const strip of root.querySelectorAll("[data-strip]")) {
        initStrip(strip);
    }
    if (!popoversReady) {
        popoversReady = true;
        document.addEventListener(
            "toggle",
            (event) => {
                if (event.target.classList?.contains("effect-popover") && event.newState === "open") {
                    placePopover(event.target);
                }
            },
            true,
        );
    }
}
