// Soundboard on/off switch (admin soundboard). The switch always shows the real state:
// - while a change is sent, it shows "Syncing…";
// - if the change fails, it goes back and shows the error (and a toast);
// - changes from elsewhere (the !soundboard chat command, other tabs) arrive via server-sent events.
import { showToast } from "./toast.js";

const RECONNECT_DELAY_MS = 5000;

function setState(input, state, enabled) {
    input.checked = enabled;
    input.setAttribute("aria-busy", String(state === "syncing"));
    const status = input.closest(".switch")?.querySelector("[data-switch-status]");
    if (!status) {
        return;
    }
    status.dataset.state = state === "idle" ? (enabled ? "on" : "off") : state;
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
        setState(input, "syncing", requested);
        try {
            const response = await fetch(input.dataset.url, {
                method: "POST",
                headers: { "Content-Type": "application/json", Accept: "application/json" },
                body: JSON.stringify({ is_enabled: requested }),
            });
            if (!response.ok) {
                throw new Error(`HTTP ${response.status}`);
            }
            setState(input, "idle", requested);
        } catch {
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
