// Admin soundboard library (templates/admin/soundboard.html): search, the "n clips" / "Showing n of m clips." texts,
// the empty states, and resetting the edit sheet when it closes.
//
// Rows are added (upload), replaced (rename) and removed (delete) by htmx; the texts follow automatically.

function update(library) {
    const rows = [...library.querySelectorAll("[data-clip-row]")];
    const query = library.querySelector("[data-clip-search]")?.value.trim().toLowerCase() ?? "";
    let shown = 0;
    for (const row of rows) {
        const matches = query === "" || (row.dataset.search ?? "").includes(query);
        row.hidden = !matches;
        if (matches) {
            shown += 1;
        }
    }
    const total = rows.length;
    const set = (selector, hidden) => {
        for (const element of library.querySelectorAll(selector)) {
            element.hidden = hidden;
        }
    };
    set("[data-library-empty]", total !== 0);
    set("[data-library-controls]", total === 0);
    set("[data-library-table]", shown === 0);
    set("[data-library-no-results]", total === 0 || shown !== 0);
    set("[data-library-summary]", total === 0);

    const count = library.querySelector("[data-clip-count]");
    if (count) {
        count.textContent = `${total} ${total === 1 ? "clip" : "clips"}`;
    }
    const summary = library.querySelector("[data-library-summary]");
    if (summary) {
        summary.textContent =
            shown === total ? `Showing all ${total} ${total === 1 ? "clip" : "clips"}.` : `Showing ${shown} of ${total} clips.`;
    }
}

function initLibrary(library) {
    if (library.dataset.libraryReady) {
        return;
    }
    library.dataset.libraryReady = "";
    library.querySelector("[data-clip-search]")?.addEventListener("input", () => update(library));
    const rows = library.querySelector("#clip-rows");
    if (rows) {
        new MutationObserver(() => update(library)).observe(rows, { childList: true });
    }
    update(library);
}

/** The edit sheet shows "Loading…" again when it closes, so it never shows the previous clip while loading. */
function initClipEditor(editor) {
    if (editor.dataset.editorReady) {
        return;
    }
    editor.dataset.editorReady = "";
    const panel = editor.querySelector("#clip-editor-panel");
    const placeholder = panel.innerHTML;
    editor.addEventListener("close", () => {
        // Nested dialogs (delete confirmation) also fire "close"; only reset for the editor itself.
        if (!editor.open) {
            panel.innerHTML = placeholder;
        }
    });
}

export function initClipLibraryContent(root) {
    for (const library of root.querySelectorAll("[data-clip-library]")) {
        initLibrary(library);
    }
    for (const editor of root.querySelectorAll("[data-clip-editor]")) {
        initClipEditor(editor);
    }
}
