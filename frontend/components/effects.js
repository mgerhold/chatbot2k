// The effects of the mixer's strips (#386, #398): in each effect slot, the power light and in its settings the bypass
// switch, sliders, switches and choices. Every change is saved at once (`POST` to the slot's `data-url`) and reaches
// the overlay live; while a slider moves, the newest value is saved one request after the other (save-queue.js), so
// the last one saved is always where the slider stopped. A slider's read-out lets you type the value (value-entry.js).
// Frequencies have a logarithmic slider: its range input goes from 0 to 1000, converted here.
// The limiters' meters are drawn by mixer-meters.js; adding, removing and reordering effects is in mixer-desk.js.
// A layer's sends (#398) work the same way: their slot has an on switch (`data-effect-on`) instead of a bypass.
import { saveMerged } from "./save-queue.js";
import { showToast } from "./toast.js";
import { initValueEntry, parseValue, snapValue } from "./value-entry.js";

const LOG_STEPS = 1000;

function showError(slot, text) {
    const error = slot.querySelector("[data-effect-error]");
    if (error) {
        error.textContent = text;
        error.hidden = text === "";
    }
}

function save(slot, changes) {
    saveMerged(slot, slot.dataset.url, changes, (ok) => {
        if (ok) {
            showError(slot, "");
        } else {
            showError(slot, "Couldn't save the effect. Try again.");
            showToast({ kind: "error", title: "Effect not changed", message: "Check your connection and try again." });
        }
    });
}

function bounds(slider) {
    return { min: Number(slider.dataset.min), max: Number(slider.dataset.max), step: Number(slider.dataset.step) };
}

// A logarithmic slider's value at a position (0 to LOG_STEPS), rounded to its step.
function logValue(slider, position) {
    const { min, max, step } = bounds(slider);
    return snapValue(min * (max / min) ** (position / LOG_STEPS), min, max, step);
}

function logPosition(slider, value) {
    const { min, max } = bounds(slider);
    const clamped = Math.min(max, Math.max(min, value));
    return Math.round((Math.log(clamped / min) / Math.log(max / min)) * LOG_STEPS);
}

function formatValue(slider, value) {
    const digits = Number(slider.dataset.digits || 1);
    if (slider.dataset.format === "pan") {
        const amount = Math.abs(value).toFixed(digits);
        return value === 0 ? "Center" : `${value < 0 ? "L" : "R"} ${amount}`;
    }
    const unit = slider.dataset.unit ? ` ${slider.dataset.unit}` : "";
    return `${value.toFixed(digits)}${unit}`.replace("-", "−");
}

// The setting's value (from the range input), and draws it.
function renderSlider(slider, value = null) {
    const input = slider.querySelector("[data-setting-input]");
    const isLog = slider.dataset.scale === "log";
    const current = value ?? (isLog ? logValue(slider, Number(input.value)) : Number(input.value));
    slider.dataset.value = String(current);
    const text = formatValue(slider, current);
    slider.querySelector("[data-setting-value]").textContent = text;
    input.setAttribute("aria-valuetext", text);
    const min = Number(input.min);
    const max = Number(input.max);
    input.style.setProperty("--range-fill", `${((Number(input.value) - min) / (max - min)) * 100}%`);
    return current;
}

// Typing a frequency: the value in Hz, clamped and rounded to the step (not to a slider position, which is coarser).
function logConversion(slider) {
    const { min, max, step } = bounds(slider);
    const unit = slider.dataset.unit || "";
    return {
        text: () => slider.dataset.value,
        parse: (text) => {
            const value = parseValue(text, unit);
            if (value === null) {
                return null;
            }
            slider.dataset.typed = String(snapValue(value, min, max, step));
            return logPosition(slider, Number(slider.dataset.typed));
        },
        hint: `A number from ${min} to ${max} ${unit}.`,
    };
}

function renderState(slot, enabled) {
    // (Lights the slot's power light, and shows the limiter's reduction meter in the slot.)
    slot.dataset.enabled = String(enabled);
    slot.querySelector("[data-effect-power]")?.setAttribute("aria-pressed", String(enabled));
    const state = slot.querySelector("[data-effect-state]");
    if (state) {
        state.dataset.state = enabled ? "on" : "off";
        state.textContent = enabled ? (state.dataset.onText ?? "On") : (state.dataset.offText ?? "Bypassed");
    }
}

function initSlider(slot, slider) {
    const input = slider.querySelector("[data-setting-input]");
    const isLog = slider.dataset.scale === "log";
    if (isLog) {
        input.value = String(logPosition(slider, Number(slider.dataset.value)));
        renderSlider(slider, Number(slider.dataset.value));
    }
    input.addEventListener("input", () => {
        // A typed frequency keeps its exact value (the slider only shows where it is).
        const typed = slider.dataset.typed;
        delete slider.dataset.typed;
        const value = renderSlider(slider, typed !== undefined ? Number(typed) : null);
        save(slot, { [slider.dataset.field]: value });
    });
    initValueEntry(slider.querySelector("[data-setting-value]"), isLog ? logConversion(slider) : null);
}

function initEffect(slot) {
    if (slot.dataset.effectReady !== undefined) {
        return;
    }
    slot.dataset.effectReady = "";
    const bypass = slot.querySelector("[data-effect-bypass]");
    bypass?.addEventListener("change", () => {
        renderState(slot, !bypass.checked);
        save(slot, { is_bypassed: bypass.checked });
    });
    const on = slot.querySelector("[data-effect-on]");
    on?.addEventListener("change", () => {
        renderState(slot, on.checked);
        save(slot, { is_on: on.checked });
    });
    // The power light of the slot switches the bypass (or a send's on switch) as well.
    slot.querySelector("[data-effect-power]")?.addEventListener("click", () => {
        const toggle = bypass ?? on;
        if (toggle) {
            toggle.checked = !toggle.checked;
            toggle.dispatchEvent(new Event("change", { bubbles: true }));
        }
    });
    for (const slider of slot.querySelectorAll("[data-setting-slider]")) {
        initSlider(slot, slider);
    }
    for (const toggle of slot.querySelectorAll("[data-setting-switch]")) {
        toggle.addEventListener("change", () => save(slot, { [toggle.dataset.field]: toggle.checked }));
    }
    for (const select of slot.querySelectorAll("[data-setting-select]")) {
        select.addEventListener("change", () => save(slot, { [select.dataset.field]: select.value }));
    }
}

export function initEffectsContent(root) {
    for (const slot of root.querySelectorAll("[data-effect]")) {
        initEffect(slot);
    }
}
