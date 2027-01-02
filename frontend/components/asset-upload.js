// The Assets page's upload (markup: templates/admin/assets.html, `[data-asset-drop]` around the page's content):
//
// - A file dropped anywhere on the page (#694) goes into the upload form, with a name made from its file name unless
//   one was typed; the name field gets the focus, and the user checks it and clicks "Upload". Only the first of several
//   files is used, and a short note says so. While a file is dragged over the page, the page is highlighted.
// - A file chosen with the file picker gets a name the same way.
// - `[data-upload-reset]` buttons in the feedback (the "Cancel" and "Use it" of an upload of a file that already exists,
//   #700) empty the form; "Cancel" also removes the feedback.
//
// The drop and naming code is shared with the alert editor (file-drop.js).

import { acceptFileDrops, fillAssetName, putFile } from "./file-drop.js";

function uploadForm() {
    return document.querySelector("[data-asset-drop] [data-asset-upload-form]");
}

function showNote(form, text) {
    const note = form.querySelector("[data-drop-note]");
    if (!note) return;
    note.textContent = text;
    note.hidden = !text;
}

function onDrop(files) {
    const form = uploadForm();
    if (!form || !files.length) return;
    putFile(form.querySelector('input[type="file"]'), files[0]);
    const ignored = files.length - 1;
    if (ignored > 0) {
        showNote(
            form,
            `Only the first file (${files[0].name}) was used; the other ${ignored === 1 ? "file was" : `${ignored} files were`} ignored.`,
        );
    }
    const name = form.querySelector('[name="name"]');
    name.focus();
    name.select();
}

function resetForm(form, { keepFeedback }) {
    form.reset();
    for (const input of form.querySelectorAll('input[type="file"]')) {
        input.dispatchEvent(new Event("change", { bubbles: true }));
    }
    if (!keepFeedback) form.querySelector("#asset-upload-feedback")?.replaceChildren();
}

let listening = false;

/** Runs for the page and for every piece of content htmx inserts; only the Assets page has `[data-asset-drop]`. */
export function initAssetUploadContent(root) {
    if (listening || !root.querySelector?.("[data-asset-drop]")) return;
    listening = true;
    acceptFileDrops(document, {
        highlight: () => document.querySelector("[data-asset-drop]"),
        onDrop,
    });
    document.addEventListener("change", (event) => {
        const form = event.target.closest?.("[data-asset-upload-form]");
        if (!form || !event.target.matches('input[type="file"]')) return;
        const file = event.target.files?.[0] ?? null;
        // A new file: the note and the feedback about the last one no longer apply.
        showNote(form, "");
        if (file) form.querySelector("#asset-upload-feedback")?.replaceChildren();
        fillAssetName(form.querySelector('[name="name"]'), file);
    });
    document.addEventListener("click", (event) => {
        const button = event.target.closest?.("[data-upload-reset]");
        const form = button?.closest("[data-asset-upload-form]");
        if (!form) return;
        // "Use it" opens the existing asset (htmx, from the button in the feedback), so its feedback stays until then.
        resetForm(form, { keepFeedback: button.hasAttribute("hx-get") });
    });
}
