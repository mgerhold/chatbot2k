// Dialogs and sheets built on the native <dialog> element (markup: templates/components/overlays.html).
//
// - `data-dialog-open="<id>"` on a button opens the dialog with that id as a modal.
// - `data-dialog-close` inside a dialog closes it; so does Esc (native) and a click on the backdrop.
// - The server can close all open dialogs by sending the `closeDialogs` trigger (e.g. after a successful save).
// - Focus returns to the element that opened the dialog (native behaviour of showModal()/close()).
// - A dialog with unsaved changes in a `form[data-unsaved-warning]` (e.g. a clip's edit sheet, #475) asks before it
//   closes with its close button, Esc or the backdrop (frontend/components/unsaved-changes.js); `closeDialogs` doesn't.
import { placeToasts } from "./toast.js";
import { confirmDiscard, hasUnsavedChanges } from "./unsaved-changes.js";

function openDialog(dialog) {
    if (!dialog.open) {
        dialog.showModal();
        // Open toasts (e.g. an error that stays until dismissed) go above the dialog's backdrop.
        placeToasts();
    }
    const opener = document.querySelector(`[data-dialog-open="${CSS.escape(dialog.id)}"][aria-expanded]`);
    opener?.setAttribute("aria-expanded", "true");
}

/** Closes a dialog, after asking whether to discard its unsaved changes. */
async function requestClose(dialog) {
    if (hasUnsavedChanges(dialog) && !(await confirmDiscard())) {
        return;
    }
    dialog.close();
}

function onDialogClosed(dialog) {
    for (const opener of document.querySelectorAll(`[data-dialog-open="${CSS.escape(dialog.id)}"][aria-expanded]`)) {
        opener.setAttribute("aria-expanded", "false");
    }
    if (dialog.hasAttribute("data-reset-on-close")) {
        dialog.querySelector("form")?.reset();
        for (const counter of dialog.querySelectorAll("[data-char-count]")) {
            updateCharCount(counter);
        }
    }
}

function updateCharCount(textarea) {
    const output = document.getElementById(textarea.dataset.charCount);
    if (output) {
        const max = textarea.maxLength > 0 ? textarea.maxLength : null;
        output.textContent = max ? `${textarea.value.length} / ${max} characters` : `${textarea.value.length} characters`;
    }
}

// iOS Safari doesn't shrink the layout viewport when the on-screen keyboard opens, so a bottom sheet would end up
// behind the keyboard. Expose the keyboard height as a CSS variable; the sheet styles add it as bottom margin.
function trackKeyboardInset() {
    const viewport = window.visualViewport;
    if (!viewport) {
        return;
    }
    const update = () => {
        const inset = Math.max(0, window.innerHeight - viewport.height - viewport.offsetTop);
        document.documentElement.style.setProperty("--cb-keyboard-inset", `${Math.round(inset)}px`);
    };
    viewport.addEventListener("resize", update);
    viewport.addEventListener("scroll", update);
    update();
}

export function initDialogs() {
    document.addEventListener("click", (event) => {
        const opener = event.target.closest("[data-dialog-open]");
        if (opener) {
            const dialog = document.getElementById(opener.dataset.dialogOpen);
            if (dialog instanceof HTMLDialogElement) {
                event.preventDefault();
                openDialog(dialog);
            }
            return;
        }
        const closer = event.target.closest("[data-dialog-close]");
        if (closer) {
            const dialog = closer.closest("dialog");
            if (dialog) {
                requestClose(dialog);
            }
            return;
        }
        // A click on the backdrop targets the <dialog> element itself (its content is wrapped in a child).
        if (event.target instanceof HTMLDialogElement && event.target.open && event.target.id !== "discard-changes") {
            requestClose(event.target);
        }
    });

    // Esc (#475): a dialog with unsaved changes asks first.
    document.addEventListener(
        "cancel",
        (event) => {
            const dialog = event.target;
            if (dialog instanceof HTMLDialogElement && hasUnsavedChanges(dialog)) {
                event.preventDefault();
                requestClose(dialog);
            }
        },
        true,
    );

    document.addEventListener(
        "close",
        (event) => {
            if (event.target instanceof HTMLDialogElement) {
                onDialogClosed(event.target);
                // Toasts still open inside the closed dialog go back into the page (or the next open dialog).
                placeToasts();
            }
        },
        true,
    );

    document.addEventListener("input", (event) => {
        if (event.target instanceof HTMLTextAreaElement && event.target.dataset.charCount) {
            updateCharCount(event.target);
        }
    });

    document.body.addEventListener("closeDialogs", () => {
        for (const dialog of document.querySelectorAll("dialog[open]")) {
            dialog.close();
        }
    });

    trackKeyboardInset();
}

/** Initialises dialog-related elements inside freshly inserted content. */
export function initDialogContent(root) {
    for (const textarea of root.querySelectorAll("textarea[data-char-count]")) {
        updateCharCount(textarea);
    }
}
