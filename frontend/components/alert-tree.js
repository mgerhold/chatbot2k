// The structure tree of the alert editor (#678, markup: templates/admin/partials/alert_editor.html):
//
// - Selecting a row of the selected variant shows it at once and loads only the inspector (#696); another variant's
//   rows load the editor.
// - Rows with children collapse and expand; which ones are collapsed is remembered per alert in localStorage. The
//   branch of the selected row is always expanded.
// - Rows are dragged to reorder them among the rows of the same `data-reorder` group (variants, the elements of one
//   group of one variant, the audio of one variant); Alt+↑/↓ on a row's name does the same by keyboard. Elements are
//   listed front to back, so dropping above an element puts it in front (later in the drawing order).
// - Groups (#699): an element dropped onto a group's row goes inside the group (the row is highlighted; between rows,
//   a line shows where it goes), and dropped next to an element of another group (or of the top level) it goes into
//   that group. Alt+→ puts it into the group just above it, Alt+← takes it out of its group. The server keeps it
//   where it is on the overlay.
// - "+" opens a menu next to its button; 🗑 opens the shared confirmation, filled from the button's `data-remove-*`.
//   For an element or audio item of a variant the preview doesn't show, 🗑 first selects the item (so the canvas
//   shows its variant) and waits for that preview: the items that start after it keep their current start times.
// - A file dropped on the tree (or chosen with "Upload a file…" in a variant's "+" menu) opens the upload dialog
//   (#680) with the file, a name made from its file name, what kind of file it is, and the variant it's added to:
//   the variant of the row it was dropped on, else the selected one.

import { selectInEditor } from "./alert-editor.js";
import { editorRequest } from "./alert-requests.js";

const STORAGE_PREFIX = "alert-tree-collapsed:";

function storageKey(tree) {
    return STORAGE_PREFIX + tree.dataset.alertTree;
}

function loadCollapsed(tree) {
    try {
        const value = JSON.parse(localStorage.getItem(storageKey(tree)) || "[]");
        return new Set(Array.isArray(value) ? value : []);
    } catch {
        return new Set();
    }
}

function saveCollapsed(tree, collapsed) {
    try {
        localStorage.setItem(storageKey(tree), JSON.stringify([...collapsed]));
    } catch {
        // Storage can be full or switched off: collapsing then lasts until the next swap.
    }
}

function rows(tree) {
    return [...tree.querySelectorAll("[data-tree-row]")];
}

function ancestorsOf(row) {
    return (row.dataset.ancestors || "").split(" ").filter(Boolean);
}

/** Shows and hides the rows for the collapsed set and updates the toggles. */
function applyCollapsed(tree, collapsed) {
    for (const row of rows(tree)) {
        row.hidden = ancestorsOf(row).some((id) => collapsed.has(id));
        const toggle = row.querySelector("[data-tree-toggle]");
        if (toggle) {
            const expanded = !collapsed.has(row.dataset.treeRow);
            toggle.setAttribute("aria-expanded", String(expanded));
            const name = row.querySelector(".alert-tree-name")?.textContent ?? "";
            toggle.querySelector(".sr-only").textContent = `${expanded ? "Collapse" : "Expand"} ${name}`;
        }
    }
}

function editorState() {
    const node = document.getElementById("alert-editor-state");
    return node ? JSON.parse(node.textContent) : null;
}

function post(op, values) {
    const state = editorState();
    if (!state) return;
    editorRequest("POST", state.operation_url.replace("OPERATION", op), { base_revision: String(state.revision), ...values });
}

/** The element rows of one variant that are in `parent` (a group's ID; "": the top level). */
function childRows(tree, variant, parent) {
    return rows(tree).filter(
        (row) => row.dataset.kind === "element" && row.dataset.variant === variant && (row.dataset.parent || "") === parent,
    );
}

function postElementMove(source, parent, position) {
    if (parent === (source.dataset.parent || "") && position === Number(source.dataset.position)) return;
    post("reorder_element", {
        variant: source.dataset.variant,
        element: source.dataset.treeRow,
        parent,
        position: String(position),
    });
}

/**
 * Moves `source` before or after `target` (as shown in the tree). Variants and audio items stay in their list;
 * elements go into the group of `target` (#699). The positions sent are in the list after the moved row is taken out
 * (as the operations expect).
 */
function move(source, target, below) {
    const kind = source.dataset.kind;
    const parent = target.dataset.parent || "";
    const from = Number(source.dataset.position);
    const to = Number(target.dataset.position);
    // Elements are shown front to back, the reverse of their drawing order.
    const after = kind === "element" ? !below : below;
    let position = after ? to + 1 : to;
    const sameList = kind !== "element" || parent === (source.dataset.parent || "");
    if (sameList && from < position) position -= 1;
    if (kind === "element") {
        postElementMove(source, parent, position);
        return;
    }
    if (position === from) return;
    if (kind === "variant") {
        post("move_variant", { variant: source.dataset.treeRow, position: String(position) });
    } else if (kind === "audio") {
        post("reorder_audio", { variant: source.dataset.variant, sound: source.dataset.treeRow, position: String(position) });
    }
}

/** Puts the element of `source` into the group of `group`: in front of its elements, or (`back`) behind them. */
function moveInto(tree, source, group, back = false) {
    const others = childRows(tree, source.dataset.variant, group.dataset.treeRow).filter((row) => row !== source);
    postElementMove(source, group.dataset.treeRow, back ? 0 : others.length);
}

/** Takes the element of `source` out of its group: just behind the group, in the group's group. */
function moveOut(tree, source) {
    const group = rows(tree).find(
        (row) =>
            row.dataset.kind === "element" &&
            row.dataset.variant === source.dataset.variant &&
            row.dataset.treeRow === source.dataset.parent,
    );
    if (!group) return;
    postElementMove(source, group.dataset.parent || "", Number(group.dataset.position));
}

const DROP_CLASSES = ["is-drop-above", "is-drop-below", "is-drop-into"];

function clearDropMarks(tree) {
    for (const row of tree.querySelectorAll(".is-drop-above, .is-drop-below, .is-drop-into")) {
        row.classList.remove(...DROP_CLASSES);
    }
}

function isCollapsed(row) {
    return row.querySelector("[data-tree-toggle]")?.getAttribute("aria-expanded") === "false";
}

function initDragging(tree) {
    let dragged = null;
    tree.addEventListener("dragstart", (event) => {
        const row = event.target.closest?.("[data-reorder]");
        if (!row) return;
        dragged = row;
        row.classList.add("is-dragging");
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData("text/plain", row.dataset.treeRow);
    });
    tree.addEventListener("dragend", () => {
        dragged?.classList.remove("is-dragging");
        dragged = null;
        clearDropMarks(tree);
    });
    // Where a drop goes: above or below a row of the same list, or (elements, #699) above or below any element of the
    // variant (into its group), or into a group (the middle of its row).
    const dropOf = (event) => {
        const row = event.target.closest?.("[data-reorder]");
        if (!dragged || !row || row === dragged) return null;
        const rect = row.getBoundingClientRect();
        const offset = (event.clientY - rect.top) / rect.height;
        if (dragged.dataset.kind !== "element") {
            if (row.dataset.reorder !== dragged.dataset.reorder) return null;
            return { row, where: offset > 0.5 ? "below" : "above" };
        }
        if (row.dataset.kind !== "element" || row.dataset.variant !== dragged.dataset.variant) return null;
        // Not into itself or one of its own groups.
        if (ancestorsOf(row).includes(dragged.dataset.treeRow)) return null;
        if (row.hasAttribute("data-group")) {
            // Below an expanded group's row are its elements: dropping there puts the element inside.
            const canBeBelow = isCollapsed(row) || !childRows(tree, row.dataset.variant, row.dataset.treeRow).length;
            if (offset < 0.25) return { row, where: "above" };
            if (offset > 0.75 && canBeBelow) return { row, where: "below" };
            return { row, where: "into" };
        }
        return { row, where: offset > 0.5 ? "below" : "above" };
    };
    tree.addEventListener("dragover", (event) => {
        const drop = dropOf(event);
        clearDropMarks(tree);
        if (!drop) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = "move";
        drop.row.classList.add(`is-drop-${drop.where}`);
    });
    tree.addEventListener("drop", (event) => {
        const drop = dropOf(event);
        clearDropMarks(tree);
        if (!drop) return;
        event.preventDefault();
        if (drop.where === "into") moveInto(tree, dragged, drop.row);
        else move(dragged, drop.row, drop.where === "below");
    });
    // The keyboard: Alt+↑/↓ on a row's name moves it past its neighbor in the same list; for elements, Alt+→ puts it
    // into the group above it and Alt+← takes it out of its group (#699).
    tree.addEventListener("keydown", (event) => {
        if (!event.altKey) return;
        const row = event.target.closest?.("[data-reorder]");
        if (!row) return;
        const group = rows(tree).filter((other) => other.dataset.reorder === row.dataset.reorder);
        const index = group.indexOf(row);
        if (event.key === "ArrowUp" || event.key === "ArrowDown") {
            const neighbor = group[index + (event.key === "ArrowUp" ? -1 : 1)];
            event.preventDefault();
            if (neighbor) move(row, neighbor, event.key === "ArrowDown");
        } else if (row.dataset.kind === "element" && event.key === "ArrowRight") {
            event.preventDefault();
            const above = group[index - 1];
            if (above?.hasAttribute("data-group")) moveInto(tree, row, above, true);
        } else if (row.dataset.kind === "element" && event.key === "ArrowLeft") {
            event.preventDefault();
            if (row.dataset.parent) moveOut(tree, row);
        }
    });
}

const FONT_EXTENSIONS = new Set(["ttf", "otf", "woff", "woff2"]);

/** What kind of asset a file becomes, from its type and name (the server checks its contents). */
function fileKind(file) {
    const extension = (file.name.split(".").pop() || "").toLowerCase();
    if (file.type === "image/gif" || extension === "gif") return "gif";
    if (file.type.startsWith("image/")) return "image";
    if (file.type.startsWith("video/")) return "video";
    if (file.type.startsWith("audio/")) return "sound";
    if (file.type.startsWith("font/") || FONT_EXTENSIONS.has(extension)) return "font";
    return null;
}

const KIND_TEXTS = {
    image: "An image: it becomes an image element.",
    gif: "A GIF: it becomes a GIF element.",
    video: "A video: it becomes a video element.",
    sound: "A sound: it becomes a sound of the variant.",
    font: "A font: texts can use it (it isn't added to the variant).",
};

/** An asset name from a file name: lowercase letters, digits, '-' and '_' (the server checks it, too). */
function assetName(fileName, maxLength) {
    const stem = fileName.replace(/\.[^.]*$/, "").toLowerCase();
    return stem
        .replace(/[^a-z0-9_-]+/g, "_")
        .replace(/^[^a-z0-9]+/, "")
        .replace(/_+$/, "")
        .slice(0, maxLength);
}

/** Fills the upload dialog for `files` (or none: the file is chosen there) and the variant, and opens it. */
function openUpload(variant, variantLabel, files = null) {
    const dialog = document.getElementById("alert-upload-dialog");
    if (!dialog) return;
    const form = dialog.querySelector("[data-alert-upload-form]");
    form.reset();
    dialog.querySelector("#alert-upload-feedback").replaceChildren();
    form.querySelector("[data-upload-variant]").value = variant;
    form.querySelector("[data-upload-add-label]").textContent = `Add it to the variant “${variantLabel}”`;
    const input = form.querySelector('input[type="file"]');
    if (files?.length) {
        const transfer = new DataTransfer();
        transfer.items.add(files[0]);
        input.files = transfer.files;
    }
    input.dispatchEvent(new Event("change", { bubbles: true }));
    if (!dialog.open) dialog.showModal();
    (files?.length ? form.querySelector('[name="name"]') : input).focus();
}

/** The chosen file changed: its kind, and a name unless one was typed. */
function onUploadFileChosen(form) {
    const input = form.querySelector('input[type="file"]');
    const file = input.files?.[0] ?? null;
    const kind = file ? fileKind(file) : null;
    form.querySelector("[data-upload-kind]").textContent = file
        ? (KIND_TEXTS[kind] ?? "This kind of file can't be used.")
        : "An image, GIF, video, sound or font.";
    const add = form.querySelector("[data-upload-add]");
    add.disabled = kind === "font";
    const name = form.querySelector('[name="name"]');
    if (file && (!name.value || name.dataset.auto === name.value)) {
        name.value = assetName(file.name, Number(name.maxLength) > 0 ? name.maxLength : 40);
        name.dataset.auto = name.value;
    }
}

function initDropping(tree) {
    const hasFiles = (event) => [...(event.dataTransfer?.types ?? [])].includes("Files");
    tree.addEventListener("dragover", (event) => {
        if (!hasFiles(event)) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = "copy";
        tree.classList.add("is-file-over");
    });
    tree.addEventListener("dragleave", (event) => {
        if (!tree.contains(event.relatedTarget)) tree.classList.remove("is-file-over");
    });
    tree.addEventListener("drop", (event) => {
        if (!hasFiles(event)) return;
        event.preventDefault();
        tree.classList.remove("is-file-over");
        const row = event.target.closest?.("[data-variant]");
        const variant = row?.dataset.variant || tree.dataset.currentVariant;
        const variantRow = tree.querySelector(`[data-kind="variant"][data-tree-row="${CSS.escape(variant)}"]`);
        const label = variantRow?.querySelector(".alert-tree-name")?.textContent || tree.dataset.currentVariantLabel;
        openUpload(variant, label, event.dataTransfer.files);
    });
}

function initTree(tree) {
    const collapsed = loadCollapsed(tree);
    // The selected row's branch stays open.
    const selected = tree.querySelector(".alert-tree-row.is-selected");
    if (selected) {
        for (const id of ancestorsOf(selected)) collapsed.delete(id);
    }
    applyCollapsed(tree, collapsed);
    tree.addEventListener("click", (event) => {
        const toggle = event.target.closest("[data-tree-toggle]");
        if (!toggle) return;
        const id = toggle.closest("[data-tree-row]").dataset.treeRow;
        if (collapsed.has(id)) collapsed.delete(id);
        else collapsed.add(id);
        saveCollapsed(tree, collapsed);
        applyCollapsed(tree, collapsed);
    });
    initDragging(tree);
    initDropping(tree);
    for (const menu of tree.querySelectorAll("[data-tree-menu]")) {
        menu.addEventListener("toggle", (event) => {
            if (event.newState === "open") placeMenu(menu);
        });
    }
}

/** Puts a "+" menu below its button, inside the window. */
function placeMenu(menu) {
    const opener = document.querySelector(`[popovertarget="${CSS.escape(menu.id)}"]`);
    if (!opener) return;
    const rect = opener.getBoundingClientRect();
    const width = menu.offsetWidth;
    const height = menu.offsetHeight;
    const left = Math.max(8, Math.min(rect.right - width, window.innerWidth - width - 8));
    const below = rect.bottom + 4;
    const top = below + height > window.innerHeight - 8 ? Math.max(8, rect.top - height - 4) : below;
    menu.style.left = `${left}px`;
    menu.style.top = `${top}px`;
    menu.style.right = "auto";
}

/** Fills the confirmation from the 🗑 button that opens it (before dialog.js opens it). */
function fillRemoveDialog(opener) {
    const dialog = document.getElementById("alert-remove-dialog");
    if (!dialog) return;
    const form = dialog.querySelector("[data-remove-form]");
    dialog.querySelector(".dialog-title").textContent = opener.dataset.removeTitle;
    dialog.querySelector("[data-remove-body]").textContent = opener.dataset.removeBody;
    form.action = form.dataset.url.replace("OPERATION", opener.dataset.removeOp);
    for (const field of form.querySelectorAll("[data-remove-field]")) {
        const key = "remove" + field.dataset.removeField[0].toUpperCase() + field.dataset.removeField.slice(1);
        field.value = opener.dataset[key] ?? "";
    }
}

function alertPreview() {
    return document.querySelector("[data-alert-preview]")?.alertPreview ?? null;
}

/** Whether the preview shows this variant at the draft's current revision, with nothing left to run. */
function previewShows(variant) {
    const preview = alertPreview();
    const state = editorState();
    if (!preview || !state) return true;
    return (
        state.variant === variant &&
        preview.data?.variant?.id === variant &&
        preview.data.revision === state.revision &&
        !preview.isBusy()
    );
}

/** Selects the item (its variant goes on the canvas), waits for that preview, then opens the confirmation. */
async function selectThenConfirm(variant, item, field) {
    const state = editorState();
    if (!state) return;
    const url = `${state.editor_url}?variant=${encodeURIComponent(variant)}&element=${encodeURIComponent(item)}`;
    await editorRequest("GET", url, {}, "outerHTML settle:0ms");
    const preview = alertPreview();
    // Until the preview has run for the current draft and selection (its run starts after a short delay; at most
    // 20 s). If the test event can't play the variant, the confirmation opens anyway, without the start times.
    const ran = () => {
        const current = editorState();
        return current?.variant === variant && preview.data?.revision === current.revision && !preview.isBusy();
    };
    for (let tries = 0; preview && tries < 200 && !ran(); tries += 1) {
        await preview.idle();
        if (!ran()) await new Promise((resolve) => setTimeout(resolve, 100));
    }
    const selector = `[data-remove-op][data-remove-variant="${CSS.escape(variant)}"][data-remove-${field}="${CSS.escape(item)}"]`;
    const button = document.querySelector(selector);
    const dialog = document.getElementById("alert-remove-dialog");
    if (!button || !dialog) return;
    fillRemoveDialog(button);
    if (!dialog.open) dialog.showModal();
}

let listening = false;

function listen() {
    if (listening) return;
    listening = true;
    document.addEventListener(
        "click",
        (event) => {
            const opener = event.target.closest?.("[data-remove-op]");
            if (!opener) return;
            opener.closest("[popover]")?.hidePopover();
            const item = opener.dataset.removeElement || opener.dataset.removeSound;
            if (item && !previewShows(opener.dataset.removeVariant)) {
                // Items that start after the removed one keep their current start times (#683), which only the
                // preview of its variant knows: select it first (the canvas switches to its variant), then ask.
                event.preventDefault();
                event.stopPropagation();
                selectThenConfirm(opener.dataset.removeVariant, item, opener.dataset.removeElement ? "element" : "sound");
                return;
            }
            fillRemoveDialog(opener);
        },
        true,
    );
    // A row of the selected variant: selected at once, and only the inspector is loaded (#696).
    document.addEventListener("click", (event) => {
        const link = event.target.closest?.("[data-alert-tree] [data-select-item]");
        if (!link || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        const tree = link.closest("[data-alert-tree]");
        if (selectInEditor(tree.dataset.currentVariant, link.dataset.selectItem)) event.preventDefault();
    });
    document.addEventListener("click", (event) => {
        const opener = event.target.closest?.("[data-upload-open]");
        if (!opener) return;
        opener.closest("[popover]")?.hidePopover();
        openUpload(opener.dataset.variant, opener.dataset.variantLabel);
    });
    // A select whose options explain themselves (#697): the chosen option's meaning in its help text.
    document.addEventListener("change", (event) => {
        const select = event.target.closest?.("select[data-option-help]");
        const help = select && document.getElementById(select.dataset.optionHelp);
        if (help) help.textContent = select.selectedOptions[0]?.dataset.description ?? "";
    });
    document.addEventListener("change", (event) => {
        const form = event.target.closest?.("[data-alert-upload-form]");
        if (form && event.target.matches('input[type="file"]')) onUploadFileChosen(form);
    });
    document.addEventListener("submit", (event) => {
        const form = event.target.closest?.("[data-remove-form]");
        if (!form) return;
        event.preventDefault();
        // Sent with htmx, so the editor is swapped (and alert-editor.js adds the elements' current starts).
        editorRequest("POST", form.action, Object.fromEntries(new FormData(form)));
    });
}

/** Runs for the page and for every swap of the editor. */
export function initAlertTreeContent(root) {
    const trees = root.matches?.("[data-alert-tree]") ? [root] : [...(root.querySelectorAll?.("[data-alert-tree]") ?? [])];
    if (!trees.length) return;
    listen();
    for (const tree of trees) initTree(tree);
}
