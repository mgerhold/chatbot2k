// Loads the code editor (#634, frontend/code_editor.js) where the page has code: a script's code field
// (`textarea[data-code-editor]`) or a read-only code view (`[data-code-viewer][data-code-editor]`). The attribute's
// value is the bundle's URL (`asset_url('js/code_editor.bundle.js')`). Until (or if) the bundle loads, the plain
// field or <pre> stays.
//
// Ctrl+S (Cmd+S) in a form with a code editor saves it, wherever the focus is in the form.
let editorModule = null;

function loadEditorModule(url) {
    editorModule ??= import(url);
    return editorModule;
}

function initSaveShortcut(form) {
    if (!form || form.dataset.saveShortcutReady !== undefined) {
        return;
    }
    form.dataset.saveShortcutReady = "";
    form.addEventListener("keydown", (event) => {
        // `defaultPrevented`: the code editor saved already (its own Ctrl+S).
        if (!event.defaultPrevented && (event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === "s") {
            event.preventDefault();
            form.requestSubmit();
        }
    });
}

async function mount(element) {
    if (element.dataset.codeEditorReady !== undefined) {
        return;
    }
    element.dataset.codeEditorReady = "";
    try {
        const module = await loadEditorModule(element.dataset.codeEditor);
        if (element instanceof HTMLTextAreaElement) {
            initSaveShortcut(element.form);
            module.mountCodeEditor(element);
        } else {
            module.mountCodeViewer(element);
        }
    } catch (error) {
        // The plain field still works.
        console.error("The code editor couldn't be loaded:", error);
    }
}

export function initCodeEditorContent(root) {
    const elements = root.matches?.("[data-code-editor]") ? [root] : [];
    elements.push(...root.querySelectorAll("[data-code-editor]"));
    for (const element of elements) {
        mount(element);
    }
}
