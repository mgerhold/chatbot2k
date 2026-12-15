// Entry point of the frontend bundle (built to static/js/app.bundle.js by `npm run build:js`).
//
// htmx conventions (server side: src/chatbot2k/utils/htmx.py):
// - 2xx/3xx responses are swapped as usual; 204 means "nothing to swap".
// - 422 responses are swapped too: they carry the form again, with inline errors and the user's input.
// - Other 4xx/5xx responses are not swapped. The server sends an error toast via `HX-Trigger`; if it doesn't,
//   a generic error toast is shown here, so failures are never silent.
import htmx from "htmx.org";

import { initClipPlayerContent, initClipPlayers } from "./components/clip-player.js";
import { initCommandNameChecks, initCommandNameContent } from "./components/command-name.js";
import { initDialogContent, initDialogs } from "./components/dialog.js";
import { initFileInputs } from "./components/file-input.js";
import { initLibraryContent } from "./components/library.js";
import { initReviewQueueContent, initReviewQueues } from "./components/review-queue.js";
import { initSoundboardLiveStatusContent, initSoundboardSwitchContent } from "./components/soundboard-status.js";
import { showInitialToasts, showToast } from "./components/toast.js";

window.htmx = htmx;

htmx.config.responseHandling = [
    { code: "204", swap: false },
    { code: "[23]..", swap: true },
    { code: "422", swap: true },
    { code: "[45]..", swap: false, error: true },
    { code: "...", swap: false },
];
// Our own styles show loading states; don't inject htmx's default indicator CSS.
htmx.config.includeIndicatorStyles = false;
// Don't keep whole pages in localStorage (they can contain personal data).
htmx.config.historyCacheSize = 0;

function hasServerToast(xhr) {
    const trigger = xhr?.getResponseHeader("HX-Trigger");
    return Boolean(trigger && trigger.includes('"toast"'));
}

/** Updates every notification count badge on the page (app bar bell and viewer navigation). */
function setNotificationCounts(unread, total) {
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

window.chatbot2k = { showToast, setNotificationCounts };

document.addEventListener("DOMContentLoaded", () => {
    initDialogs();
    initClipPlayers();
    initFileInputs();
    initReviewQueues();
    initCommandNameChecks();

    document.body.addEventListener("toast", (event) => showToast(event.detail));

    document.body.addEventListener("htmx:responseError", (event) => {
        if (!hasServerToast(event.detail.xhr)) {
            showToast({ kind: "error", message: `The server answered with status ${event.detail.xhr.status}.` });
        }
    });
    document.body.addEventListener("htmx:sendError", () => {
        showToast({ kind: "error", message: "Couldn't reach the server. Check your connection and try again." });
    });

    showInitialToasts();
});

// Runs for the initial page and for every piece of content htmx inserts.
htmx.onLoad((root) => {
    initDialogContent(root);
    initClipPlayerContent(root);
    initReviewQueueContent(root);
    initCommandNameContent(root);
    initLibraryContent(root);
    initSoundboardSwitchContent(root);
    initSoundboardLiveStatusContent(root);
});
