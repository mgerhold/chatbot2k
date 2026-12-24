// Warns before leaving a page with unsaved changes in a form with [data-unsaved-warning] (e.g. the script editor
// page, #436; the browser asks whether to leave).
//
// A change of one of the form's fields makes it dirty, except in [data-unsaved-ignore] (e.g. the test fields). A form
// that came back with errors (422) is rendered with data-dirty="true": its changes are still unsaved. The server's
// `changesSaved` event (CHANGES_SAVED_EVENT in src/chatbot2k/utils/htmx.py) marks the forms as saved and removes their
// old error messages; it also comes before a redirect (after adding or deleting), so leaving doesn't warn.
//
// Sheets (#475): closing a dialog with such a form with unsaved changes (its close button, Esc, a click on the
// backdrop) asks first whether to discard them (frontend/components/dialog.js calls `confirmDiscard`). The server's
// `closeDialogs` trigger (e.g. after deleting the record) closes it without asking.

const FORMS = "form[data-unsaved-warning]";

function markDirty(event) {
    if (event.target.closest?.("[data-unsaved-ignore]")) {
        return;
    }
    event.currentTarget.dataset.dirty = "true";
}

function markSaved() {
    for (const form of document.querySelectorAll(FORMS)) {
        form.dataset.dirty = "false";
        // The saved values were valid: the errors of an earlier attempt are out of date.
        for (const message of form.querySelectorAll(".field-message-error:not([data-blocks-message])")) {
            if (message.matches("[data-file-error]")) {
                // (A file field's message stays, hidden: frontend/components/file-input.js shows it again.)
                message.hidden = true;
            } else {
                message.remove();
            }
        }
        for (const field of form.querySelectorAll('[aria-invalid="true"]')) {
            field.removeAttribute("aria-invalid");
        }
        for (const alert of form.querySelectorAll('[data-testid="script-compile-error"]')) {
            alert.remove();
        }
    }
}

/** Whether `root` (e.g. a sheet) contains a form with unsaved changes. */
export function hasUnsavedChanges(root) {
    return Boolean(root.querySelector(`${FORMS}[data-dirty="true"]`));
}

let discardDialog = null;
// The answer of the open question (`resolve` of `confirmDiscard`'s promise).
let pendingAnswer = null;

/** Answers the open question and closes it. (Not on the dialog's `close` event: a dialog closed just before it was
 * opened again would fire that late, and answer the new question.) */
function answerDiscard(discard) {
    const resolve = pendingAnswer;
    pendingAnswer = null;
    discardDialog?.close();
    resolve?.(discard);
}

function getDiscardDialog() {
    if (discardDialog) {
        return discardDialog;
    }
    discardDialog = document.createElement("dialog");
    discardDialog.id = "discard-changes";
    discardDialog.className = "dialog";
    discardDialog.setAttribute("aria-labelledby", "discard-changes-title");
    discardDialog.dataset.testid = "discard-changes";
    discardDialog.innerHTML = `
        <div>
            <div class="dialog-header">
                <h2 class="dialog-title" id="discard-changes-title">Discard unsaved changes?</h2>
            </div>
            <div class="dialog-body flex flex-col gap-4">
                <p class="text-fg-secondary">Your changes haven't been saved. Closing discards them.</p>
                <div class="dialog-actions">
                    <button type="button" class="btn btn-secondary" data-discard-answer="keep"><span>Keep editing</span></button>
                    <button type="button" class="btn btn-danger" data-discard-answer="discard"><span>Discard changes</span></button>
                </div>
            </div>
        </div>`;
    discardDialog.addEventListener("click", (event) => {
        const button = event.target.closest?.("[data-discard-answer]");
        if (button) {
            answerDiscard(button.dataset.discardAnswer === "discard");
        } else if (event.target === discardDialog) {
            // (The backdrop: keep editing.)
            answerDiscard(false);
        }
    });
    // Esc: keep editing.
    discardDialog.addEventListener("cancel", (event) => {
        event.preventDefault();
        answerDiscard(false);
    });
    document.body.append(discardDialog);
    return discardDialog;
}

/** Asks whether to discard the unsaved changes; resolves to `true` to discard them. */
export function confirmDiscard() {
    if (pendingAnswer) {
        // (Already asked.)
        return Promise.resolve(false);
    }
    const dialog = getDiscardDialog();
    return new Promise((resolve) => {
        pendingAnswer = resolve;
        dialog.showModal();
        dialog.querySelector('[data-discard-answer="keep"]')?.focus();
    });
}

export function initUnsavedChanges() {
    window.addEventListener("beforeunload", (event) => {
        if (document.querySelector(`${FORMS}[data-dirty="true"]`)) {
            event.preventDefault();
        }
    });
    document.body.addEventListener("changesSaved", markSaved);
}

export function initUnsavedChangesContent(root) {
    const forms = root.matches?.(FORMS) ? [root] : root.querySelectorAll(FORMS);
    for (const form of forms) {
        if (form.dataset.unsavedReady !== undefined) {
            continue;
        }
        form.dataset.unsavedReady = "";
        form.addEventListener("input", markDirty);
        form.addEventListener("change", markDirty);
    }
}
