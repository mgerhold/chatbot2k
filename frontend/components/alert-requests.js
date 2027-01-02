// The requests that swap the alert editor (`#alert-editor`, templates/admin/partials/alert_editor.html) run one at a
// time (#695). Two at once broke the editor: a field's change (sent when it loses focus) and the click that took the
// focus away (a row in the tree, "Add condition") went out together. The first answer replaced the editor, and the
// second one was swapped into the editor that was no longer on the page, taking the preview card (which is kept
// across swaps, `hx-preserve`) with it.
//
// So while one of these requests runs, the next ones wait in a queue, with the values they had when they were made.
// A waiting operation is sent with the draft's revision of the editor that is on the page when it goes out (the
// answer before it moved the revision on), so it applies on top of the change before it instead of conflicting.
//
// - `editorRequest(verb, url, values, swap, target)`: queues a request from the editor's scripts; resolves once its answer is
//   swapped in (or refused).
// - The editor's own forms and links (htmx attributes) are queued the same way.
import htmx from "htmx.org";

const EDITOR_ID = "alert-editor";
// Selecting another item of the same variant swaps only the inspector (#696).
const TARGET_IDS = new Set([EDITOR_ID, "alert-inspector"]);

const queue = [];
let running = false;
// Set while a queued request is handed to htmx, so that it isn't queued again.
let releasing = false;

function isEditor(target) {
    return TARGET_IDS.has(target?.id);
}

function currentRevision() {
    return document.getElementById(EDITOR_ID)?.dataset.revision ?? null;
}

/** A request's form data as htmx.ajax's values (names that appear more than once keep all their values). */
function valuesOf(formData) {
    const values = {};
    for (const [name, value] of formData.entries()) {
        if (typeof value !== "string") continue;
        if (name in values) values[name] = [].concat(values[name], value);
        else values[name] = value;
    }
    return values;
}

function release() {
    if (running || !queue.length) return;
    const next = queue.shift();
    const values = { ...next.values };
    const revision = currentRevision();
    if ("base_revision" in values && revision !== null) values.base_revision = revision;
    releasing = true;
    let request;
    try {
        request = htmx.ajax(next.verb, next.url, { target: next.target, swap: next.swap, values });
    } finally {
        releasing = false;
    }
    Promise.resolve(request)
        .catch(() => {})
        .then(() => {
            next.resolve();
            // (A request that htmx didn't send has no answer that releases the next one.)
            release();
        });
}

/**
 * Queues a request that swaps the editor (`target`: a selector, resolved when it goes out); resolves once it is
 * answered.
 */
export function editorRequest(verb, url, values = {}, swap = "outerHTML", target = `#${EDITOR_ID}`) {
    return new Promise((resolve) => {
        queue.push({ verb, url, values, swap, target, resolve });
        release();
    });
}

let listening = false;

export function initAlertRequests() {
    if (listening) return;
    listening = true;
    document.addEventListener("htmx:configRequest", (event) => {
        const detail = event.detail;
        if (releasing || !isEditor(detail.target) || (!running && !queue.length)) return;
        event.preventDefault();
        const swap = detail.elt?.closest?.("[hx-swap]")?.getAttribute("hx-swap") || "outerHTML";
        queue.push({
            verb: detail.verb,
            url: detail.path,
            values: valuesOf(detail.formData),
            swap,
            target: `#${detail.target.id}`,
            resolve: () => {},
        });
    });
    document.addEventListener("htmx:beforeSend", (event) => {
        if (!isEditor(event.detail.target)) return;
        running = true;
        // (The answer's events go to the element that made the request, which the swap may have taken off the page;
        // the request's own end comes after the swap either way.)
        event.detail.xhr.addEventListener("loadend", () => {
            running = false;
            release();
        });
    });
}
