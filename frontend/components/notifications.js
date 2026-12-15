// Viewer notifications (templates/viewer/notifications.html).
//
// - "Mark as read/unread" and "Mark all as read" are htmx forms; the server sends back the changed card / list.
// - Deleting hides the card at once and shows an "Undo" toast. The deletion is only sent when the toast closes
//   without "Undo" (or when the page is left), so undoing needs nothing from the server.
// - After every change, the counts (badges, "Mark all as read", empty state) are recomputed from the cards on the
//   page, which always show all of the viewer's notifications.
// - Times ("3 hours ago") are kept current; the full date and time is in the `title`.
import { setNotificationCounts } from "./notification-counts.js";
import { showToast } from "./toast.js";

const RELATIVE_TIME_UPDATE_MS = 60_000;
const relativeTimeFormat = new Intl.RelativeTimeFormat("en", { numeric: "auto" });
const UNITS = [
    ["year", 365 * 24 * 3600],
    ["month", 30 * 24 * 3600],
    ["week", 7 * 24 * 3600],
    ["day", 24 * 3600],
    ["hour", 3600],
    ["minute", 60],
];

// Deletions waiting for their "Undo" toast to close: URL → send function.
const pendingDeletions = new Map();

function formatRelative(date) {
    const seconds = (date.getTime() - Date.now()) / 1000;
    for (const [unit, size] of UNITS) {
        if (Math.abs(seconds) >= size) {
            return relativeTimeFormat.format(Math.round(seconds / size), unit);
        }
    }
    return "just now";
}

function updateRelativeTimes(root) {
    for (const time of root.querySelectorAll("time[data-relative-time]")) {
        const date = new Date(time.getAttribute("datetime"));
        if (!Number.isNaN(date.getTime())) {
            time.textContent = formatRelative(date);
        }
    }
}

function refresh(page) {
    const cards = [...page.querySelectorAll("[data-notification]")].filter((card) => !card.hidden);
    const unread = cards.filter((card) => card.dataset.read === "false").length;
    setNotificationCounts(unread, cards.length);
    const markAll = page.querySelector("[data-mark-all-form]");
    if (markAll) {
        markAll.hidden = unread === 0;
    }
    const items = page.querySelector("[data-notification-items]");
    if (items) {
        items.hidden = cards.length === 0;
    }
    const empty = page.querySelector("[data-notifications-empty]");
    if (empty) {
        empty.hidden = cards.length !== 0;
    }
}

function sendDeletion(url) {
    return fetch(url, { method: "POST", headers: { "HX-Request": "true" }, keepalive: true });
}

function deleteWithUndo(page, form) {
    const card = form.closest("[data-notification]");
    if (!card) {
        return;
    }
    const url = form.action;
    const restore = () => {
        card.hidden = false;
        refresh(page);
    };
    card.hidden = true;
    refresh(page);
    // Focus would otherwise be lost with the hidden card.
    page.querySelector("h1")?.setAttribute("tabindex", "-1");
    page.querySelector("h1")?.focus();

    pendingDeletions.set(url, () => sendDeletion(url));
    showToast({
        kind: "info",
        title: "Notification deleted",
        action: { label: "Undo", onClick: restore },
        onClose: async (reason) => {
            if (!pendingDeletions.delete(url) || reason === "action") {
                return;
            }
            try {
                const response = await sendDeletion(url);
                if (!response.ok && response.status !== 404) {
                    throw new Error(`HTTP ${response.status}`);
                }
                card.remove();
            } catch {
                restore();
                showToast({ kind: "error", message: "The notification couldn't be deleted. Try again." });
            }
        },
    });
}

function initPage(page) {
    if (page.dataset.notificationsReady) {
        return;
    }
    page.dataset.notificationsReady = "";
    page.addEventListener("submit", (event) => {
        const form = event.target.closest("form[data-notification-delete]");
        if (form) {
            event.preventDefault();
            deleteWithUndo(page, form);
        }
    });
    new MutationObserver(() => refresh(page)).observe(page, { childList: true, subtree: true });
    updateRelativeTimes(page);
    window.setInterval(() => updateRelativeTimes(page), RELATIVE_TIME_UPDATE_MS);
    refresh(page);
}

export function initNotificationsContent(root) {
    for (const page of root.querySelectorAll("[data-notifications-page]")) {
        initPage(page);
    }
    updateRelativeTimes(root);
}

// Deletions that are still waiting for their toast are sent when the page is left.
window.addEventListener("pagehide", () => {
    for (const url of pendingDeletions.keys()) {
        navigator.sendBeacon(url);
    }
    pendingDeletions.clear();
});
