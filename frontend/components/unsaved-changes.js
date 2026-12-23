// Warns before leaving a page with unsaved changes in a form with [data-unsaved-warning] (e.g. the script editor
// page, #436; the browser asks whether to leave).
//
// A change of one of the form's fields makes it dirty, except in [data-unsaved-ignore] (e.g. the test fields). A form
// that came back with errors (422) is rendered with data-dirty="true": its changes are still unsaved. The server's
// `changesSaved` event (CHANGES_SAVED_EVENT in src/chatbot2k/utils/htmx.py) marks the forms as saved and removes their
// old error messages; it also comes before a redirect (after adding or deleting), so leaving doesn't warn.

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
            message.remove();
        }
        for (const field of form.querySelectorAll('[aria-invalid="true"]')) {
            field.removeAttribute("aria-invalid");
        }
        for (const alert of form.querySelectorAll('[data-testid="script-compile-error"]')) {
            alert.remove();
        }
    }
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
