// Entry point of the frontend bundle (built to static/js/app.bundle.js by `npm run build:js`).
//
// htmx conventions (server side: src/chatbot2k/utils/htmx.py):
// - 2xx/3xx responses are swapped as usual; 204 means "nothing to swap".
// - 422 responses are swapped too: they carry the form again, with inline errors and the user's input.
// - Other 4xx/5xx responses are not swapped. The server sends an error toast via `HX-Trigger`; if it doesn't,
//   a generic error toast is shown here, so failures are never silent.
import htmx from "htmx.org";

import { initAlertEditorContent } from "./components/alert-editor.js";
import { initAlertLayout } from "./components/alert-layout.js";
import { initAlertRequests } from "./components/alert-requests.js";
import { initAlertTreeContent } from "./components/alert-tree.js";
import { initAssetUploadContent } from "./components/asset-upload.js";
import { initBlocksEditorContent } from "./components/blocks-editor.js";
import { initBroadcastPreviewContent } from "./components/broadcast-preview.js";
import { initBusyRequests } from "./components/busy-request.js";
import { initClearButtons } from "./components/clear-field.js";
import { initClipPlayerContent, initClipPlayers } from "./components/clip-player.js";
import { initCodeEditorContent } from "./components/code-editor.js";
import { initCommandNameChecks, initCommandNameContent } from "./components/command-name.js";
import { initConfirmTexts } from "./components/confirm-text.js";
import { initCopyButtons } from "./components/copy-text.js";
import { initDialogContent, initDialogs } from "./components/dialog.js";
import { initEffectsContent } from "./components/effects.js";
import { initFileInputs } from "./components/file-input.js";
import { initKeepSelection } from "./components/keep-selection.js";
import { initLibraryContent } from "./components/library.js";
import { initLiveBadgeContent, initLiveBadges } from "./components/live-badge.js";
import { initLiveReloads } from "./components/live-reload.js";
import { initMixerDeskContent } from "./components/mixer-desk.js";
import { initMixerMetersContent } from "./components/mixer-meters.js";
import { initNavGroups } from "./components/nav-groups.js";
import { setNotificationCounts } from "./components/notification-counts.js";
import { initNotificationsContent } from "./components/notifications.js";
import { initPlacementEditorContent } from "./components/placement-editor.js";
import { initReviewQueueContent, initReviewQueues } from "./components/review-queue.js";
import { initRoleRuleContent } from "./components/role-rule.js";
import { initRunSettings } from "./components/run-settings.js";
import { initScriptCheckContent } from "./components/script-check.js";
import { initSecretToggles } from "./components/secret-field.js";
import { initSettingsFormContent, initSettingsForms } from "./components/settings-form.js";
import { initSidebar } from "./components/sidebar.js";
import { initSoundboardLiveStatusContent, initSoundboardSwitchContent } from "./components/soundboard-status.js";
import { initStageArrival } from "./components/stage-arrival.js";
import { showInitialToasts, showToast, showToastAfterRedirect } from "./components/toast.js";
import { initTwitchLookupContent } from "./components/twitch-lookup.js";
import { initUnsavedChanges, initUnsavedChangesContent } from "./components/unsaved-changes.js";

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

window.chatbot2k = { showToast, setNotificationCounts };

document.addEventListener("DOMContentLoaded", () => {
    initDialogs();
    initNavGroups();
    initConfirmTexts();
    initSecretToggles();
    initClearButtons();
    initCopyButtons();
    initClipPlayers();
    initFileInputs();
    initReviewQueues();
    initCommandNameChecks();
    initSettingsForms();
    initUnsavedChanges();
    initLiveReloads();
    initLiveBadges();
    initBusyRequests();
    initKeepSelection();
    initRunSettings();
    initStageArrival();
    initAlertRequests();
    initSidebar();
    initAlertLayout();

    document.body.addEventListener("toast", (event) => showToast(event.detail));
    document.body.addEventListener("toastAfterRedirect", (event) => showToastAfterRedirect(event.detail));

    document.body.addEventListener("htmx:responseError", (event) => {
        if (!hasServerToast(event.detail.xhr)) {
            showToast({ kind: "error", message: `The server answered with status ${event.detail.xhr.status}.` });
        }
    });
    // A form came back with inline errors (422): move focus to the first invalid field, so keyboard and screen
    // reader users land on the problem (the button they pressed was replaced along with the form).
    document.body.addEventListener("htmx:afterSettle", (event) => {
        if (event.detail.xhr?.status !== 422) {
            return;
        }
        const target = event.detail.target;
        const root = target?.isConnected ? target : (target?.id && document.getElementById(target.id)) || document;
        // (Not the hidden field behind a code editor: the editor itself is marked too.)
        root.querySelector('[aria-invalid="true"]:not(.code-editor-source)')?.focus({ preventScroll: false });
    });
    document.body.addEventListener("htmx:sendError", () => {
        showToast({ kind: "error", message: "Couldn't reach the server. Check your connection and try again." });
    });

    // "Go back" on the error page: only offered when the visitor came from one of our pages.
    const cameFromHere = document.referrer && new URL(document.referrer).origin === window.location.origin;
    for (const back of document.querySelectorAll("[data-history-back]")) {
        back.hidden = !cameFromHere;
        back.addEventListener("click", () => window.history.back());
    }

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
    initMixerDeskContent(root);
    initMixerMetersContent(root);
    initEffectsContent(root);
    initLiveBadgeContent(root);
    initSoundboardLiveStatusContent(root);
    initNotificationsContent(root);
    initSettingsFormContent(root);
    initBroadcastPreviewContent(root);
    initTwitchLookupContent(root);
    initPlacementEditorContent(root);
    initUnsavedChangesContent(root);
    initBlocksEditorContent(root);
    initCodeEditorContent(root);
    initScriptCheckContent(root);
    initRoleRuleContent(root);
    initAlertEditorContent(root);
    initAlertTreeContent(root);
    initAssetUploadContent(root);
});
