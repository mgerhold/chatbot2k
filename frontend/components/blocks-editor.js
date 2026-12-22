// The "Blocks | Code" tabs of the script editors (#436; markup: templates/admin/partials/event_script_editor.html).
//
// The tabs only show on large screens (CSS); on small screens there is only the code field. The block editor itself
// (Blockly, frontend/blocks_editor.js) is a separate bundle that is only loaded when the Blocks tab is opened. The
// last used tab is remembered in the browser.

const VIEW_KEY = "chatbot2k.scriptEditorView";
const LARGE_SCREEN = "(min-width: 64rem)";

const editorModules = new Map();

function loadEditorModule(url) {
    if (!editorModules.has(url)) {
        editorModules.set(url, import(url));
    }
    return editorModules.get(url);
}

function rememberView(view) {
    try {
        localStorage.setItem(VIEW_KEY, view);
    } catch {
        // Private mode: the view just isn't remembered.
    }
}

function rememberedView() {
    try {
        return localStorage.getItem(VIEW_KEY);
    } catch {
        return null;
    }
}

function initBlocksEditor(root) {
    if (root.dataset.blocksReady !== undefined) {
        return;
    }
    root.dataset.blocksReady = "";
    const tabs = [...root.querySelectorAll("[data-blocks-tab]")];
    const panels = {
        blocks: root.querySelector("[data-blocks-panel]"),
        code: root.querySelector("[data-code-panel]"),
    };
    const message = root.querySelector("[data-blocks-message]");
    let controller = null;
    let switching = Promise.resolve();

    function show(view) {
        root.dataset.view = view;
        for (const tab of tabs) {
            const selected = tab.dataset.blocksTab === view;
            tab.setAttribute("aria-selected", String(selected));
            tab.tabIndex = selected ? 0 : -1;
        }
        panels.blocks.hidden = view !== "blocks";
        panels.code.hidden = view !== "code";
    }

    async function openBlocks() {
        message.textContent = "";
        tabs.find((tab) => tab.dataset.blocksTab === "blocks")?.setAttribute("aria-busy", "true");
        try {
            if (!controller) {
                const module = await loadEditorModule(root.dataset.bundleUrl);
                // The workspace needs a visible container to measure.
                show("blocks");
                controller = await module.mountBlocksEditor(root);
            }
            show("blocks");
            const error = await controller.enter();
            if (error) {
                show("code");
                message.textContent = `The code can't be opened as blocks until this is fixed: ${error}`;
                return false;
            }
            return true;
        } catch (error) {
            show("code");
            message.textContent = `The block editor couldn't be loaded: ${error.message}`;
            return false;
        } finally {
            tabs.find((tab) => tab.dataset.blocksTab === "blocks")?.removeAttribute("aria-busy");
        }
    }

    async function select(view) {
        if (view === root.dataset.view) {
            return;
        }
        if (view === "blocks") {
            if (await openBlocks()) {
                rememberView("blocks");
                // The dialog now takes the whole window: bring the tabs and the workspace to its top.
                root.scrollIntoView({ block: "start" });
            }
        } else {
            await controller?.leave();
            message.textContent = "";
            show("code");
            rememberView("code");
        }
    }

    function queue(view) {
        switching = switching.then(() => select(view));
        return switching;
    }

    for (const tab of tabs) {
        tab.addEventListener("click", () => queue(tab.dataset.blocksTab));
        // Arrow keys move between the tabs (WAI-ARIA tabs pattern, with automatic activation).
        tab.addEventListener("keydown", (event) => {
            if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") {
                return;
            }
            event.preventDefault();
            const next = tabs[(tabs.indexOf(tab) + (event.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length];
            next.focus();
            queue(next.dataset.blocksTab);
        });
    }

    const largeScreen = window.matchMedia(LARGE_SCREEN);
    largeScreen.addEventListener("change", () => {
        if (!largeScreen.matches) {
            queue("code");
        }
    });
    show("code");
    // A form that came back with an error in the code (422) shows the code, where the error is.
    const hasCodeError = panels.code.querySelector('[aria-invalid="true"]') !== null;
    if (largeScreen.matches && rememberedView() === "blocks" && !hasCodeError) {
        queue("blocks");
    }
}

export function initBlocksEditorContent(root) {
    for (const editor of root.querySelectorAll("[data-blocks-editor]")) {
        initBlocksEditor(editor);
    }
}
