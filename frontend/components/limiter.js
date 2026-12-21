// The limiters of the audio mixer (#386, admin overview): a bypass switch and sliders per channel. Every change is
// saved at once and reaches the overlay live; while a slider moves, the newest value is saved one request after the
// other (like the volume faders, see clip-player.js), so the last one saved is always where the slider stopped.
// The meters of the limiters are drawn by mixer-meters.js.
import { showToast } from "./toast.js";

// The pause between two saves while a slider moves.
const CONTINUOUS_SAVE_INTERVAL_MS = 80;

// Per limiter section: whether a save is running, and the changes still to be saved (merged).
const pendingSaves = new WeakMap();

function showError(section, text) {
    const error = section.querySelector("[data-limiter-error]");
    if (error) {
        error.textContent = text;
        error.hidden = text === "";
    }
}

async function post(section, changes) {
    const response = await fetch(section.dataset.url, {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify(changes),
    });
    if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
    }
}

function save(section, changes) {
    let state = pendingSaves.get(section);
    if (!state) {
        state = { busy: false, next: null };
        pendingSaves.set(section, state);
    }
    state.next = { ...(state.next || {}), ...changes };
    if (state.busy) {
        return;
    }
    state.busy = true;
    (async () => {
        while (state.next !== null) {
            const next = state.next;
            state.next = null;
            try {
                await post(section, next);
                showError(section, "");
            } catch {
                showError(section, "Couldn't save the limiter. Try again.");
                showToast({ kind: "error", title: "Limiter not changed", message: "Check your connection and try again." });
            }
            await new Promise((resolve) => window.setTimeout(resolve, CONTINUOUS_SAVE_INTERVAL_MS));
        }
        state.busy = false;
    })();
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
    // (Shows or hides the limiter's meters in the summary.)
    section.dataset.enabled = String(enabled);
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
    for (const slider of section.querySelectorAll("[data-setting-slider]")) {
        slider.querySelector("[data-setting-input]").addEventListener("input", () => {
            save(section, { [slider.dataset.field]: renderSlider(slider) });
        });
    }
}

export function initLimiterContent(root) {
    for (const section of root.querySelectorAll("[data-limiter]")) {
        initLimiter(section);
    }
}
