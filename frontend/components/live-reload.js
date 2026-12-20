// Live parts of a page (marked with data-live-reload), e.g. the moderators' TTS queue and the lists of recent
// redemptions: they reload their content (htmx: hx-trigger="live-reload") whenever the server says that something
// changed (server-sent events from data-events-url). Whenever the connection opens (also after a dropped connection),
// they reload once: changes between rendering the page and connecting would be missed otherwise.
//
// With data-announce-new, the items that appear (marked with data-redemption-id and data-announcement) are announced
// politely to screen readers; changes of items that were there before aren't, to keep the noise down.
const RECONNECT_DELAY_MS = 3000;

function reload(element) {
    window.htmx.trigger(element, "live-reload");
}

function connect(element) {
    if (!element.isConnected) {
        return;
    }
    const source = new EventSource(element.dataset.eventsUrl);
    source.onopen = () => reload(element);
    source.onmessage = () => reload(element);
    source.onerror = () => {
        source.close();
        setTimeout(() => connect(element), RECONNECT_DELAY_MS);
    };
}

function itemIds(element) {
    return new Set([...element.querySelectorAll("[data-redemption-id]")].map((item) => item.dataset.redemptionId));
}

function announceNewItems(element) {
    const region = document.createElement("p");
    region.className = "sr-only";
    region.setAttribute("role", "status");
    region.dataset.testid = "live-announcement";
    element.after(region);
    let known = itemIds(element);
    element.addEventListener("htmx:afterSwap", (event) => {
        if (event.target !== element) {
            return;
        }
        const added = [...element.querySelectorAll("[data-redemption-id]")].filter(
            (item) => !known.has(item.dataset.redemptionId),
        );
        known = itemIds(element);
        if (added.length > 0) {
            region.textContent = added.map((item) => item.dataset.announcement).join(". ");
        }
    });
}

export function initLiveReloads() {
    for (const element of document.querySelectorAll("[data-live-reload]")) {
        if (element.dataset.liveReloadReady || !element.dataset.eventsUrl || !("EventSource" in window)) {
            continue;
        }
        element.dataset.liveReloadReady = "";
        if ("announceNew" in element.dataset) {
            announceNewItems(element);
        }
        connect(element);
    }
}
