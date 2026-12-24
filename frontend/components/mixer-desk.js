// The strips of the mixer page (#392, #435: layers, groups and the master): input gain knob, fader, mute and solo, where
// a layer goes (its group), and the icon picker. Every change is saved at once
// (`POST` to the strip's `data-url`) and reaches the overlay live; while a control moves, the newest value is saved
// one request after the other (save-queue.js). The limiter in the effect slot is limiter.js, the meters
// mixer-meters.js, the test buttons post with htmx.
//
// The fader has a taper like a mixing desk (position 0–100 → dB; see `chatbot2k.utils.desk_fader`, which does the
// same conversion: keep the two in step). Double-clicking or Ctrl+clicking (⌘ on a Mac) the fader or the gain knob
// sets it back to 0 dB; Ctrl+click works anywhere on the fader's area (track, cap, scale and meter, #463).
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

// Dims the strips that a solo silences, like `chatbot2k.mixer.MixerState.is_silenced` ("solo in place"): while
// anything is soloed, a layer is heard if it or its group is soloed, a group if it or one of its layers is. The master
// never is silenced.
function renderSolo(strip) {
    const strips = [...stripsOf(strip)];
    const anySoloed = strips.some((other) => other.dataset.soloed === "true");
    const soloedGroups = new Set(
        strips.filter((other) => other.dataset.stripKind === "group" && other.dataset.soloed === "true")
            .map((other) => other.dataset.stripChannel),
    );
    const groupsWithSoloedLayers = new Set(
        strips.filter((other) => other.dataset.stripKind === "layer" && other.dataset.soloed === "true" && other.dataset.groupId)
            .map((other) => `group-${other.dataset.groupId}`),
    );
    for (const other of strips) {
        let heard = !anySoloed || other.dataset.stripKind === "master" || other.dataset.soloed === "true";
        if (other.dataset.stripKind === "layer" && other.dataset.groupId) {
            heard ||= soloedGroups.has(`group-${other.dataset.groupId}`);
        } else if (other.dataset.stripKind === "group") {
            heard ||= groupsWithSoloedLayers.has(other.dataset.stripChannel);
        }
        other.dataset.soloSilenced = String(!heard);
    }
}

function setToggle(strip, button, field, dataKey, value) {
    button.setAttribute("aria-pressed", String(value));
    strip.dataset[dataKey] = String(value);
    if (field === "is_soloed") {
        renderSolo(strip);
    }
    // A hidden layer (#433): muted again means "muted because hidden" (grayed out); unmuted, it plays while hidden.
    if (field === "is_muted" && strip.dataset.mutedWhileHidden !== undefined && strip.dataset.hidden === "true") {
        strip.dataset.mutedWhileHidden = String(value);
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
        if (event.button !== 0 || drag !== null || isResetClick(event)) {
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
    const reset = () => {
        input.value = "0";
        save(strip, { input_gain_db: renderGain(strip, input) });
    };
    knob.addEventListener("dblclick", reset);
    onResetClick(knob, () => {
        input.focus({ preventScroll: true });
        reset();
    });
}

// Ctrl+click, or ⌘+click on a Mac.
function isResetClick(event) {
    return event.button === 0 && (event.ctrlKey || event.metaKey);
}

// Ctrl+click on a control sets it back (#463). Handled when the button goes down, on the whole area, before the
// browser's own handling: a range input would otherwise jump to the pointer (or start dragging its thumb) first, so
// the result depended on where exactly the click was. (The mouse events that follow are cancelled, too, and macOS's
// context menu for Ctrl+click.)
function onResetClick(area, reset) {
    area.addEventListener(
        "pointerdown",
        (event) => {
            if (isResetClick(event)) {
                event.preventDefault();
                reset();
            }
        },
        { capture: true },
    );
    area.addEventListener(
        "mousedown",
        (event) => {
            if (isResetClick(event)) {
                event.preventDefault();
            }
        },
        { capture: true },
    );
    area.addEventListener("contextmenu", (event) => {
        if (event.ctrlKey) {
            event.preventDefault();
        }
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
    const resetFader = () => {
        fader.value = String(ZERO_DB_POSITION);
        save(strip, { volume: renderFader(strip, fader) });
    };
    fader.addEventListener("dblclick", resetFader);
    onResetClick(fader.closest(".strip-fader"), () => {
        fader.focus({ preventScroll: true });
        resetFader();
    });
    initValueEntry(strip.querySelector("[data-strip-fader-value]"), faderConversion(fader));
    initToggle(strip, strip.querySelector("[data-strip-mute]"), "is_muted", "muted");
    const solo = strip.querySelector("[data-strip-solo]");
    if (solo) {
        initToggle(strip, solo, "is_soloed", "soloed");
    }
    // Where a layer goes (saved by its form, with htmx): the solo dimming follows.
    strip.querySelector("[data-strip-output]")?.addEventListener("change", (event) => {
        strip.dataset.groupId = event.target.value;
        renderSolo(strip);
    });
    initIconPicker(strip);
    renderSolo(strip);
}

// The icon picker of a layer or group (#435): choosing an icon saves it and shows it on the nameplate at once.
function initIconPicker(strip) {
    const picker = strip.querySelector("[data-icon-picker]");
    if (!picker) {
        return;
    }
    picker.addEventListener("click", async (event) => {
        const choice = event.target.closest("[data-icon-choice]");
        if (!choice) {
            return;
        }
        const icon = choice.dataset.iconChoice;
        const use = strip.querySelector(".strip-icon-button use");
        const previous = use.getAttribute("href");
        const select = (name) => {
            use.setAttribute("href", `/static/icons.svg#${name}`);
            for (const other of picker.querySelectorAll("[data-icon-choice]")) {
                other.setAttribute("aria-pressed", String(other.dataset.iconChoice === name));
            }
        };
        select(icon);
        picker.closest("[popover]")?.hidePopover();
        try {
            const response = await fetch(picker.dataset.url, {
                method: "POST",
                headers: { "Content-Type": "application/x-www-form-urlencoded", "HX-Request": "true" },
                body: new URLSearchParams({ icon }),
            });
            if (!response.ok) {
                throw new Error(`HTTP ${response.status}`);
            }
        } catch {
            select(previous.split("#").pop());
            showToast({ kind: "error", title: "Icon not changed", message: "Check your connection and try again." });
        }
    });
}

// On wide screens, the settings of an effect open beside its slot (right of it, or left if there's no room), and the
// icon picker beside the strip's nameplate; on phones they are a bottom sheet (CSS). Open on a wide screen, they follow
// their strip while the page or the desk scrolls (#456), and close once the strip is scrolled out of view.
const phone = window.matchMedia("(max-width: 47.99rem)");

function anchorOf(popover) {
    return popover.closest(".effect-slot") ?? popover.closest(".strip-nameplate");
}

function placePopover(popover, opening = false) {
    if (phone.matches) {
        popover.style.left = "";
        popover.style.top = "";
        return;
    }
    const anchor = anchorOf(popover);
    if (!anchor) {
        return;
    }
    const rect = anchor.getBoundingClientRect();
    if (rect.bottom < 0 || rect.top > window.innerHeight || rect.right < 0 || rect.left > window.innerWidth) {
        popover.hidePopover();
        return;
    }
    const width = popover.offsetWidth;
    const left = rect.right + 12 + width < window.innerWidth ? rect.right + 12 : rect.left - 12 - width;
    popover.style.left = `${Math.max(12, left)}px`;
    // Level with the top of its anchor; if it doesn't fit below that when it opens, level with the anchor's bottom
    // until it closes (so it still follows the strip while the page scrolls, #463: the icon picker is tall), and
    // always on the screen.
    const height = popover.offsetHeight;
    if (opening) {
        popover.dataset.placeAbove = String(rect.top - 8 + height > window.innerHeight - 12);
    }
    const top = popover.dataset.placeAbove === "true" ? rect.bottom + 8 - height : rect.top - 8;
    popover.style.top = `${Math.max(12, Math.min(top, window.innerHeight - height - 12))}px`;
}

const openPopovers = new Set();
let placeFrame = null;

function placeOpenPopovers() {
    if (placeFrame !== null) {
        return;
    }
    placeFrame = requestAnimationFrame(() => {
        placeFrame = null;
        for (const popover of openPopovers) {
            if (popover.isConnected && popover.matches(":popover-open")) {
                placePopover(popover);
            } else {
                openPopovers.delete(popover);
            }
        }
    });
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
                if (!event.target.classList?.contains("effect-popover")) {
                    return;
                }
                if (event.newState === "open") {
                    openPopovers.add(event.target);
                    placePopover(event.target, true);
                } else {
                    openPopovers.delete(event.target);
                }
            },
            true,
        );
        // (Capturing: the desk's own sideways scrolling, too.)
        document.addEventListener(
            "scroll",
            (event) => {
                // Scrolling inside a popover (its own content) doesn't move it.
                if (openPopovers.size && !(event.target instanceof Element && event.target.closest(".effect-popover"))) {
                    placeOpenPopovers();
                }
            },
            { capture: true, passive: true },
        );
        window.addEventListener("resize", () => openPopovers.size && placeOpenPopovers(), { passive: true });
        initDeskSwaps();
    }
}

// Adding, renaming or deleting a group swaps the desk (#456): keyboard focus goes back to the element that had it
// (by its id, or the dialog it opens: e.g. a group's pen after renaming it, #463), else to the plus that adds a group,
// instead of getting lost. An element in a closed dialog gives the focus to the button that opens the dialog.
function initDeskSwaps() {
    let focused = null;
    document.body.addEventListener("htmx:beforeSwap", (event) => {
        if (event.detail.target?.id === "mixer-desk-area") {
            const active = document.activeElement;
            focused = active ? { id: active.id || null, dialogOpen: active.dataset?.dialogOpen ?? null } : null;
        }
    });
    document.body.addEventListener("htmx:afterSettle", (event) => {
        if (event.detail.target?.id !== "mixer-desk-area" && !event.detail.elt?.closest?.("#mixer-desk-area")) {
            return;
        }
        if (document.activeElement && document.activeElement !== document.body) {
            return;
        }
        let target = null;
        if (focused?.id) {
            target = document.getElementById(focused.id);
        } else if (focused?.dialogOpen) {
            target = document.querySelector(`[data-dialog-open="${CSS.escape(focused.dialogOpen)}"]`);
        }
        const closedDialog = target?.closest("dialog:not([open])");
        if (closedDialog) {
            target = document.querySelector(`[data-dialog-open="${CSS.escape(closedDialog.id)}"]`);
        }
        (target ?? document.getElementById("mixer-add-group-button"))?.focus({ preventScroll: true });
        focused = null;
    });
}
