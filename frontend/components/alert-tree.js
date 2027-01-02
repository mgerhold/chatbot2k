// The structure tree of the alert editor (#678, markup: templates/admin/partials/alert_editor.html):
//
// - Rows with children collapse and expand; which ones are collapsed is remembered per alert in localStorage. The
//   branch of the selected row is always expanded.
// - Rows are dragged to reorder them among the rows of the same `data-reorder` group (variants, the elements of one
//   group of one variant, the audio of one variant); Alt+↑/↓ on a row's name does the same by keyboard. Elements are
//   listed front to back, so dropping above an element puts it in front (later in the drawing order).
// - "+" opens a menu next to its button; 🗑 opens the shared confirmation, filled from the button's `data-remove-*`.
//   For an element or audio item of a variant the preview doesn't show, 🗑 first selects the item (so the canvas
//   shows its variant) and waits for that preview: the items that start after it keep their current start times.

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
    htmx.ajax("POST", state.operation_url.replace("OPERATION", op), {
        target: "#alert-editor",
        swap: "outerHTML",
        values: { base_revision: String(state.revision), ...values },
    });
}

/**
 * Moves `source` before or after `target` (as shown in the tree). Both have the same `data-reorder` group; the
 * positions sent are in the list after the moved row is taken out (as the operations expect).
 */
function move(source, target, below) {
    const from = Number(source.dataset.position);
    const to = Number(target.dataset.position);
    const kind = source.dataset.kind;
    // Elements are shown front to back, the reverse of their drawing order.
    const after = kind === "element" ? !below : below;
    let position = after ? to + 1 : to;
    if (from < position) position -= 1;
    if (position === from) return;
    if (kind === "variant") {
        post("move_variant", { variant: source.dataset.treeRow, position: String(position) });
    } else if (kind === "audio") {
        post("reorder_audio", { variant: source.dataset.variant, sound: source.dataset.treeRow, position: String(position) });
    } else if (kind === "element") {
        post("reorder_element", {
            variant: source.dataset.variant,
            element: source.dataset.treeRow,
            parent: source.dataset.parent || "",
            position: String(position),
        });
    }
}

function clearDropMarks(tree) {
    for (const row of tree.querySelectorAll(".is-drop-above, .is-drop-below")) {
        row.classList.remove("is-drop-above", "is-drop-below");
    }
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
    const targetOf = (event) => {
        const row = event.target.closest?.("[data-reorder]");
        if (!dragged || !row || row === dragged || row.dataset.reorder !== dragged.dataset.reorder) return null;
        return row;
    };
    const isBelow = (event, row) => {
        const rect = row.getBoundingClientRect();
        return event.clientY > rect.top + rect.height / 2;
    };
    tree.addEventListener("dragover", (event) => {
        const row = targetOf(event);
        clearDropMarks(tree);
        if (!row) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = "move";
        row.classList.add(isBelow(event, row) ? "is-drop-below" : "is-drop-above");
    });
    tree.addEventListener("drop", (event) => {
        const row = targetOf(event);
        clearDropMarks(tree);
        if (!row) return;
        event.preventDefault();
        move(dragged, row, isBelow(event, row));
    });
    // The keyboard: Alt+↑/↓ on a row's name moves it past its neighbor in the same group.
    tree.addEventListener("keydown", (event) => {
        if (!event.altKey || (event.key !== "ArrowUp" && event.key !== "ArrowDown")) return;
        const row = event.target.closest?.("[data-reorder]");
        if (!row) return;
        const group = rows(tree).filter((other) => other.dataset.reorder === row.dataset.reorder);
        const index = group.indexOf(row);
        const neighbor = group[index + (event.key === "ArrowUp" ? -1 : 1)];
        event.preventDefault();
        if (neighbor) move(row, neighbor, event.key === "ArrowDown");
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
    await htmx.ajax("GET", url, { target: "#alert-editor", swap: "outerHTML settle:0ms" });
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
    document.addEventListener("submit", (event) => {
        const form = event.target.closest?.("[data-remove-form]");
        if (!form) return;
        event.preventDefault();
        // Sent with htmx, so the editor is swapped (and alert-editor.js adds the elements' current starts).
        htmx.ajax("POST", form.action, { source: form, target: "#alert-editor", swap: "outerHTML" });
    });
}

/** Runs for the page and for every swap of the editor. */
export function initAlertTreeContent(root) {
    const trees = root.matches?.("[data-alert-tree]") ? [root] : [...(root.querySelectorAll?.("[data-alert-tree]") ?? [])];
    if (!trees.length) return;
    listen();
    for (const tree of trees) initTree(tree);
}
