// The "Blocks | Code" tabs of the script editors (#436; markup: templates/admin/partials/event_script_editor.html,
// on the script editor page).
//
// The tabs only show on large screens (CSS); on small screens there is only the code field. The block editor itself
// (Blockly, frontend/blocks_editor.js) is a separate bundle that is only loaded when the Blocks tab is opened. The
// last used tab is remembered per user on the server (`data-view-url`); the page says which one it was
// (`data-initial-view`).

const LARGE_SCREEN = "(min-width: 64rem)";
// The tab switched to on this page (an editor form that comes back with errors opens with it).
let lastView = null;

const editorModules = new Map();

function loadEditorModule(url) {
    if (!editorModules.has(url)) {
        editorModules.set(url, import(url));
    }
    return editorModules.get(url);
}

function rememberView(root, view) {
    const body = new FormData();
    body.append("view", view);
    // Only a preference: if it isn't saved, the next page opens with the other tab.
    fetch(root.dataset.viewUrl, { method: "POST", body }).catch(() => {});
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

    // `remember`: the user chose the tab (the server remembers it for the next editor page); not when the page opens
    // with the tab used last, or when the screen got too small for the blocks.
    async function select(view, remember) {
        if (view === root.dataset.view) {
            return;
        }
        if (view === "blocks") {
            if (await openBlocks()) {
                lastView = "blocks";
                if (remember) {
                    rememberView(root, "blocks");
                }
            }
        } else {
            await controller?.leave();
            message.textContent = "";
            show("code");
            lastView = "code";
            if (remember) {
                rememberView(root, "code");
            }
        }
    }

    function queue(view, { remember = true } = {}) {
        switching = switching.then(() => select(view, remember));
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
            queue("code", { remember: false });
        }
    });
    show("code");
    // A form that came back with an error in the code (422) shows the code, where the error is.
    const hasCodeError = panels.code.querySelector('[aria-invalid="true"]') !== null;
    const view = lastView ?? root.dataset.initialView;
    if (largeScreen.matches && view === "blocks" && !hasCodeError) {
        queue("blocks", { remember: false });
    }
}

export function initBlocksEditorContent(root) {
    for (const editor of root.querySelectorAll("[data-blocks-editor]")) {
        initBlocksEditor(editor);
    }
}
