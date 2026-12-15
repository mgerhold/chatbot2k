// Searchable lists: the admin soundboard library and the public Commands and Soundboard sections.
//
// Markup: a `[data-library]` root (or `[data-clip-library]`) with
// - items `[data-library-item]` / `[data-clip-row]` with a lower-case `data-search` text,
// - a search input `[data-library-search]` / `[data-clip-search]`,
// - optional: `[data-library-count]` ("3 clips"; nouns from `data-noun` / `data-noun-plural` on the root),
//   `[data-library-summary]`, `[data-library-empty]`, `[data-library-no-results]`, `[data-library-controls]`,
//   `[data-library-table]`.
// In the admin soundboard, rows are added (upload), replaced (rename) and removed (delete) by htmx; the texts follow
// automatically. Also resets the clip edit sheet when it closes.

const ITEMS = "[data-library-item], [data-clip-row]";

function nouns(library) {
    const noun = library.dataset.noun ?? "clip";
    return [noun, library.dataset.nounPlural ?? `${noun}s`];
}

function update(library) {
    const rows = [...library.querySelectorAll(ITEMS)];
    const query = library.querySelector("[data-library-search], [data-clip-search]")?.value.trim().toLowerCase() ?? "";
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

    const [singular, plural] = nouns(library);
    const count = library.querySelector("[data-library-count], [data-clip-count]");
    if (count) {
        count.textContent = `${total} ${total === 1 ? singular : plural}`;
    }
    const summary = library.querySelector("[data-library-summary]");
    if (summary) {
        summary.textContent =
            shown === total
                ? `Showing all ${total} ${total === 1 ? singular : plural}.`
                : `Showing ${shown} of ${total} ${plural}.`;
    }
}

function initLibrary(library) {
    if (library.dataset.libraryReady) {
        return;
    }
    library.dataset.libraryReady = "";
    library
        .querySelector("[data-library-search], [data-clip-search]")
        ?.addEventListener("input", () => update(library));
    const rows = library.querySelector("[data-library-items], #clip-rows");
    if (rows) {
        new MutationObserver(() => update(library)).observe(rows, { childList: true });
    }
    update(library);
}

/** The edit sheet shows "Loading…" again when it closes, so it never shows the previous record while loading. */
function initEditor(editor) {
    if (editor.dataset.editorReady) {
        return;
    }
    editor.dataset.editorReady = "";
    const panel = editor.querySelector("[data-editor-panel]");
    const placeholder = panel.innerHTML;
    editor.addEventListener("close", () => {
        // Nested dialogs (delete confirmation) also fire "close"; only reset for the editor itself.
        if (!editor.open) {
            panel.innerHTML = placeholder;
        }
    });
}

export function initLibraryContent(root) {
    for (const library of root.querySelectorAll("[data-library], [data-clip-library]")) {
        initLibrary(library);
    }
    for (const editor of root.querySelectorAll("[data-clip-editor], [data-record-editor]")) {
        initEditor(editor);
    }
}
