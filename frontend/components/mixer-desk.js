// The channel strips of the mixer page (#392): input gain knob, fader, mute and solo. Every change is saved at once
// (`POST` to the strip's `data-url`) and reaches the overlay live; while a control moves, the newest value is saved
// one request after the other (save-queue.js). The limiter in the effect slot is limiter.js, the meters
// mixer-meters.js, the test buttons post with htmx.
//
// The fader has a taper like a mixing desk (position 0–100 → dB; see `chatbot2k.utils.desk_fader`, which does the
// same conversion: keep the two in step). Double-clicking the fader or the gain knob sets it back to 0 dB.
import { saveMerged } from "./save-queue.js";
import { showToast } from "./toast.js";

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

function initStrip(strip) {
    if (strip.dataset.stripReady !== undefined) {
        return;
    }
    strip.dataset.stripReady = "";
    const gain = strip.querySelector("[data-strip-gain]");
    if (gain) {
        gain.addEventListener("input", () => save(strip, { input_gain_db: renderGain(strip, gain) }));
        gain.addEventListener("dblclick", () => {
            gain.value = "0";
            save(strip, { input_gain_db: renderGain(strip, gain) });
        });
    }
    const fader = strip.querySelector("[data-strip-fader]");
    fader.addEventListener("input", () => save(strip, { volume: renderFader(strip, fader) }));
    fader.addEventListener("dblclick", () => {
        fader.value = String(ZERO_DB_POSITION);
        save(strip, { volume: renderFader(strip, fader) });
    });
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
