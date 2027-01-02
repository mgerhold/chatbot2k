// Dropping files to upload them, shared by the alert editor's structure tree (#680, alert-tree.js) and the Assets
// page (#694, asset-upload.js): accepting a dropped file (with a highlight while a file is dragged over the target),
// putting it into an upload form's file input, and making an asset name from its file name.

/** Whether a drag carries files (and not, e.g., a row of the structure tree or selected text). */
function hasFiles(event) {
    return [...(event.dataTransfer?.types ?? [])].includes("Files");
}

/**
 * Accepts files dropped on `target` (an element or the document). While files are dragged over it, `highlight()` (the
 * element to highlight, or null) gets the class `is-file-over`. `onDrop(files, event)` gets the dropped files.
 */
export function acceptFileDrops(target, { highlight = () => target, onDrop }) {
    const setOver = (over) => highlight()?.classList.toggle("is-file-over", over);
    target.addEventListener("dragover", (event) => {
        if (!hasFiles(event)) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = "copy";
        setOver(true);
    });
    target.addEventListener("dragleave", (event) => {
        // Moving between the target's children isn't leaving it (leaving the window has no related target).
        if (!target.contains(event.relatedTarget)) setOver(false);
    });
    target.addEventListener("drop", (event) => {
        if (!hasFiles(event)) return;
        event.preventDefault();
        setOver(false);
        onDrop(event.dataTransfer.files, event);
    });
}

/** Puts `file` into the file input (or empties it for null) and tells the page it changed. */
export function putFile(input, file) {
    const transfer = new DataTransfer();
    if (file) transfer.items.add(file);
    input.files = transfer.files;
    input.dispatchEvent(new Event("change", { bubbles: true }));
}

/** An asset name from a file name: lowercase letters, digits, '-' and '_' (the server checks it, too). */
export function assetName(fileName, maxLength) {
    const stem = fileName.replace(/\.[^.]*$/, "").toLowerCase();
    return stem
        .replace(/[^a-z0-9_-]+/g, "_")
        .replace(/^[^a-z0-9]+/, "")
        .replace(/_+$/, "")
        .slice(0, maxLength);
}

/** Fills the name field with a name made from `file`'s name, unless a name was typed there. */
export function fillAssetName(nameInput, file) {
    if (!file || (nameInput.value && nameInput.dataset.auto !== nameInput.value)) return;
    nameInput.value = assetName(file.name, Number(nameInput.maxLength) > 0 ? nameInput.maxLength : 40);
    nameInput.dataset.auto = nameInput.value;
}
