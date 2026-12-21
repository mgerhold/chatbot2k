// Mute switches of the audio mixer (admin overview; they post `{is_muted}` to the channel's URL). The volume sliders are volume controls (clip-player.js), and
// the test buttons post with htmx.
//
// A switch shows the requested state right away. If saving fails, it goes back and shows the error (and a toast).
import { showToast } from "./toast.js";

function setState(input, state, muted) {
    input.checked = muted;
    input.setAttribute("aria-busy", String(state === "pending"));
    const status = input.closest(".switch")?.querySelector("[data-switch-status]");
    if (!status) {
        return;
    }
    status.dataset.state = state === "error" ? "error" : muted ? "on" : "off";
    status.textContent = state === "error" ? "Couldn't change it. Try again." : muted ? "Muted" : "Not muted";
}

function initMuteSwitch(input) {
    if (input.dataset.mixerReady) {
        return;
    }
    input.dataset.mixerReady = "";
    input.addEventListener("change", async () => {
        const requested = input.checked;
        setState(input, "pending", requested);
        try {
            const response = await fetch(input.dataset.url, {
                method: "POST",
                headers: { "Content-Type": "application/json", Accept: "application/json" },
                body: JSON.stringify({ is_muted: requested }),
            });
            if (!response.ok) {
                throw new Error(`HTTP ${response.status}`);
            }
            setState(input, "idle", requested);
        } catch {
            setState(input, "error", !requested);
            showToast({
                kind: "error",
                title: "Mute not changed",
                message: "Check your connection and try again.",
            });
        }
    });
}

export function initMixerContent(root) {
    for (const input of root.querySelectorAll("[data-mixer-mute]")) {
        initMuteSwitch(input);
    }
}
