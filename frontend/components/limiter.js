// The limiters of the audio mixer (#386; admin overview and mixer page): a bypass switch and sliders per channel.
// Every change is saved at once and reaches the overlay live; while a slider moves, the newest value is saved one
// request after the other (save-queue.js), so the last one saved is always where the slider stopped.
// The meters of the limiters are drawn by mixer-meters.js. A slider's read-out lets you type the value
// (value-entry.js).
import { saveMerged } from "./save-queue.js";
import { showToast } from "./toast.js";
import { initValueEntry } from "./value-entry.js";

function showError(section, text) {
    const error = section.querySelector("[data-limiter-error]");
    if (error) {
        error.textContent = text;
        error.hidden = text === "";
    }
}

function save(section, changes) {
    saveMerged(section, section.dataset.url, changes, (ok) => {
        if (ok) {
            showError(section, "");
        } else {
            showError(section, "Couldn't save the limiter. Try again.");
            showToast({ kind: "error", title: "Limiter not changed", message: "Check your connection and try again." });
        }
    });
}

function formatValue(slider, value) {
    const digits = Number(slider.dataset.digits || 1);
    return `${value.toFixed(digits)} ${slider.dataset.unit}`.replace("-", "−");
}

function renderSlider(slider) {
    const input = slider.querySelector("[data-setting-input]");
    const value = Number(input.value);
    const text = formatValue(slider, value);
    slider.querySelector("[data-setting-value]").textContent = text;
    input.setAttribute("aria-valuetext", text);
    const min = Number(input.min);
    const max = Number(input.max);
    input.style.setProperty("--range-fill", `${((value - min) / (max - min)) * 100}%`);
    return value;
}

function renderState(section, enabled) {
    // (Shows or hides the limiter's meters in the summary, and lights the slot's power light on the mixer page.)
    section.dataset.enabled = String(enabled);
    section.querySelector("[data-limiter-power]")?.setAttribute("aria-pressed", String(enabled));
    const state = section.querySelector("[data-limiter-state]");
    if (state) {
        state.dataset.state = enabled ? "on" : "off";
        state.textContent = enabled ? "On" : "Bypassed";
    }
}

function initLimiter(section) {
    if (section.dataset.limiterReady !== undefined) {
        return;
    }
    section.dataset.limiterReady = "";
    const bypass = section.querySelector("[data-limiter-bypass]");
    bypass?.addEventListener("change", () => {
        renderState(section, !bypass.checked);
        save(section, { is_bypassed: bypass.checked });
    });
    // The power light of an effect slot (mixer page) switches the bypass as well.
    section.querySelector("[data-limiter-power]")?.addEventListener("click", () => {
        if (bypass) {
            bypass.checked = !bypass.checked;
            bypass.dispatchEvent(new Event("change", { bubbles: true }));
        }
    });
    for (const slider of section.querySelectorAll("[data-setting-slider]")) {
        slider.querySelector("[data-setting-input]").addEventListener("input", () => {
            save(section, { [slider.dataset.field]: renderSlider(slider) });
        });
        initValueEntry(slider.querySelector("[data-setting-value]"));
    }
}

export function initLimiterContent(root) {
    for (const section of root.querySelectorAll("[data-limiter]")) {
        initLimiter(section);
    }
}
