// The LIVE badge in the app bar (#96, templates/partials/live_badge.html): keeps the uptime in its tooltip and
// accessible name current. The badge itself comes and goes with the stream (live-reload.js).
const UPDATE_INTERVAL_MS = 30_000;

/** Like `format_uptime` in src/chatbot2k/live_badge.py: "1 h 23 min", "5 min" or "less than a minute". */
export function formatUptime(milliseconds) {
    const minutes = Math.max(0, Math.floor(milliseconds / 60_000));
    const hours = Math.floor(minutes / 60);
    const rest = minutes % 60;
    if (hours > 0) {
        return `${hours} h ${rest} min`;
    }
    return rest > 0 ? `${rest} min` : "less than a minute";
}

function update(badge) {
    const startedAt = Date.parse(badge.dataset.startedAt ?? "");
    if (Number.isNaN(startedAt)) {
        return;
    }
    const uptime = formatUptime(Date.now() - startedAt);
    badge.title = `Live for ${uptime}`;
    badge.setAttribute("aria-label", `Live on Twitch for ${uptime}`);
}

function updateAll(root) {
    for (const badge of root.querySelectorAll("[data-live-badge]")) {
        update(badge);
    }
}

export function initLiveBadgeContent(root) {
    updateAll(root);
}

export function initLiveBadges() {
    window.setInterval(() => updateAll(document), UPDATE_INTERVAL_MS);
}
