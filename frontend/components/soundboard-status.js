// Soundboard on/off switch (admin soundboard and overview) and the live status text (public page).
//
// The switch always shows the real state:
// - it switches to the requested state right away. Only if the server takes longer than SYNCING_DELAY_MS, it shows
//   "Syncing…" until the change is done (most changes are done much sooner, and a flash of "Syncing…" would only
//   look like a flicker);
// - if the change fails, it goes back and shows the error (and a toast);
// - changes from elsewhere (the !soundboard chat command, other tabs) arrive via server-sent events.
import { showToast } from "./toast.js";

const RECONNECT_DELAY_MS = 5000;
const SYNCING_DELAY_MS = 600;

// state: "idle", "pending" (sent, shown as the requested state), "syncing" (sent a while ago) or "error".
function setState(input, state, enabled) {
    input.checked = enabled;
    input.setAttribute("aria-busy", String(state === "pending" || state === "syncing"));
    const status = input.closest(".switch")?.querySelector("[data-switch-status]");
    if (!status) {
        return;
    }
    status.dataset.state = state === "idle" || state === "pending" ? (enabled ? "on" : "off") : state;
    status.textContent =
        state === "syncing" ? "Syncing…" : state === "error" ? "Couldn't change it. Try again." : enabled ? "Enabled" : "Disabled";
}

function connect(input) {
    const source = new EventSource(input.dataset.eventsUrl);
    source.onmessage = (event) => {
        try {
            const data = JSON.parse(event.data);
            if (typeof data?.is_enabled === "boolean" && input.getAttribute("aria-busy") !== "true") {
                setState(input, "idle", data.is_enabled);
            }
        } catch {
            // Ignore malformed messages.
        }
    };
    source.onerror = () => {
        source.close();
        setTimeout(() => connect(input), RECONNECT_DELAY_MS);
    };
}

function initSwitch(input) {
    if (input.dataset.switchReady) {
        return;
    }
    input.dataset.switchReady = "";
    setState(input, "idle", input.checked);

    input.addEventListener("change", async () => {
        const requested = input.checked;
        setState(input, "pending", requested);
        const syncingTimer = window.setTimeout(() => setState(input, "syncing", requested), SYNCING_DELAY_MS);
        try {
            const response = await fetch(input.dataset.url, {
                method: "POST",
                headers: { "Content-Type": "application/json", Accept: "application/json" },
                body: JSON.stringify({ is_enabled: requested }),
            });
            if (!response.ok) {
                throw new Error(`HTTP ${response.status}`);
            }
            window.clearTimeout(syncingTimer);
            setState(input, "idle", requested);
        } catch {
            window.clearTimeout(syncingTimer);
            setState(input, "error", !requested);
            showToast({
                kind: "error",
                title: "Soundboard not changed",
                message: `It's still ${requested ? "disabled" : "enabled"}. Check your connection and try again.`,
            });
        }
    });

    if (input.dataset.eventsUrl && "EventSource" in window) {
        connect(input);
    }
}

export function initSoundboardSwitchContent(root) {
    for (const input of root.querySelectorAll("[data-soundboard-switch]")) {
        initSwitch(input);
    }
}

// --- Live status text (public page, Soundboard tab) ---------------------------------------------------------------
// `[data-soundboard-live-status]` shows "Enabled on stream" / "Disabled on stream" and follows the server-sent events;
// `[data-soundboard-disabled-note]` elements are shown while the soundboard is disabled.

function applyLiveStatus(status, enabled) {
    status.dataset.state = enabled ? "on" : "off";
    const text = status.querySelector("[data-soundboard-live-status-text]");
    if (text) {
        text.textContent = enabled ? "Enabled on stream" : "Disabled on stream";
    }
    for (const note of document.querySelectorAll("[data-soundboard-disabled-note]")) {
        note.hidden = enabled;
    }
}

function connectLiveStatus(status) {
    const source = new EventSource(status.dataset.eventsUrl);
    source.onmessage = (event) => {
        try {
            const data = JSON.parse(event.data);
            if (typeof data?.is_enabled === "boolean") {
                applyLiveStatus(status, data.is_enabled);
            }
        } catch {
            // Ignore malformed messages.
        }
    };
    source.onerror = () => {
        source.close();
        setTimeout(() => connectLiveStatus(status), RECONNECT_DELAY_MS);
    };
}

export function initSoundboardLiveStatusContent(root) {
    for (const status of root.querySelectorAll("[data-soundboard-live-status]")) {
        if (status.dataset.liveStatusReady || !status.dataset.eventsUrl || !("EventSource" in window)) {
            continue;
        }
        status.dataset.liveStatusReady = "";
        connectLiveStatus(status);
    }
}
