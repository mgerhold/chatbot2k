/** Updates every notification count badge on the page (app bar bell and viewer navigation). */
export function setNotificationCounts(unread, total) {
    for (const badge of document.querySelectorAll("[data-notification-badge]")) {
        const count = unread > 0 ? unread : total;
        badge.hidden = count === 0;
        badge.textContent = String(count);
        badge.classList.toggle("count-badge-muted", unread === 0);
    }
    for (const label of document.querySelectorAll("[data-notification-label]")) {
        label.setAttribute(
            "aria-label",
            unread > 0 ? `Notifications, ${unread} unread` : `Notifications, ${total} total`,
        );
    }
}
