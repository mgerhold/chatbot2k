// Soundboard on/off switch (admin soundboard and overview) and the live status text (public page).
//
// The switch always shows the real state:
// - it switches to the requested state right away. Only if the server takes longer than SYNCING_DELAY_MS, it shows
//   "Syncing…" until the change is done (most changes are done much sooner, and a flash of "Syncing…" would only
//   look like a flicker);
// - if the change fails, it goes back and shows the error (and a toast);
// - changes from elsewhere (the !soundboard chat command, other tabs) arrive via server-sent events.
//
// While its own change is pending, the switch doesn't apply the events (the echo of its own change would make it
// flicker), but remembers the last one. Once the server has answered, that last event wins (#453): the server sends
// the events in the order it applies the changes, so the last one is its latest state, whether it is the echo of the
// switch's own change or a change from elsewhere. Without an event, the switch shows the result of its own change.
// (The server puts the echo on the event streams before it answers the POST: the `is_soundboard_enabled` setter in
// src/chatbot2k/globals.py.)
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

// The last event that arrived while the switch's own change was pending (per switch).
const pendingEvents = new WeakMap();

/** Takes the last event that arrived while the switch's own change was pending, if any. */
function takePendingEvent(input) {
    const enabled = pendingEvents.get(input);
    pendingEvents.delete(input);
    return enabled;
}

function connect(input) {
    const source = new EventSource(input.dataset.eventsUrl);
    source.onmessage = (event) => {
        try {
            const data = JSON.parse(event.data);
            if (typeof data?.is_enabled !== "boolean") {
                return;
            }
            if (input.getAttribute("aria-busy") === "true") {
                pendingEvents.set(input, data.is_enabled);
            } else {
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
        pendingEvents.delete(input);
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
            setState(input, "idle", takePendingEvent(input) ?? requested);
        } catch {
            window.clearTimeout(syncingTimer);
            // An event that arrived meanwhile is the server's real state; otherwise nothing changed.
            const enabled = takePendingEvent(input) ?? !requested;
            setState(input, "error", enabled);
            showToast({
                kind: "error",
                title: "Soundboard not changed",
                message: `It's ${enabled === requested ? "" : "still "}${enabled ? "enabled" : "disabled"}. Check your connection and try again.`,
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
