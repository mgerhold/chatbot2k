// The alert editor's layout (#698; markup: templates/admin/partials/alert_editor.html, styles: `.alert-workspace`).
//
// - Columns: the structure on the left, the preview in the middle, the inspector on the right (from 1024 px).
// - Tabs: the preview and the tabs "Structure | Inspector". Selecting something (in the tree, on the canvas or in the
//   timeline) or adding something in the tree's "+" menus switches to "Inspector".
//
// The layout chosen with the toggle in the editor's header is remembered per browser. Until one is chosen, the width
// of the window decides (columns from 1280 px) and follows when it changes. templates/admin/alert_editor.html sets
// `data-alert-layout` on <html> before the first paint; the tab is `data-alert-tab` on <html>. Both outlast the
// editor's swaps, so only the ARIA attributes of the swapped markup are updated here.

const STORAGE_KEY = "chatbot2k.alertLayout";
const WIDE = "(min-width: 80rem)";
const LAYOUTS = ["columns", "tabs"];

function chosenLayout() {
    try {
        const layout = localStorage.getItem(STORAGE_KEY);
        return LAYOUTS.includes(layout) ? layout : null;
    } catch {
        return null;
    }
}

function automaticLayout() {
    return window.matchMedia(WIDE).matches ? "columns" : "tabs";
}

function currentTab() {
    return document.documentElement.dataset.alertTab === "inspector" ? "inspector" : "structure";
}

/** The ARIA state of the toggle and the tabs; the tabs are only tabs while they show. */
function render() {
    const layout = document.documentElement.dataset.alertLayout;
    for (const button of document.querySelectorAll("[data-alert-layout-choice]")) {
        button.setAttribute("aria-pressed", String(button.dataset.alertLayoutChoice === layout));
    }
    const tab = currentTab();
    for (const button of document.querySelectorAll("[data-alert-tab-choice]")) {
        const selected = button.dataset.alertTabChoice === tab;
        button.setAttribute("aria-selected", String(selected));
        button.tabIndex = selected ? 0 : -1;
    }
    const tabs = document.querySelector("[data-alert-tabs]");
    const asTabs = Boolean(tabs && tabs.offsetParent !== null);
    for (const panel of document.querySelectorAll(".alert-workspace-panel")) {
        if (asTabs) panel.setAttribute("role", "tabpanel");
        else panel.removeAttribute("role");
    }
}

function setLayout(layout, remember) {
    document.documentElement.dataset.alertLayout = layout;
    if (remember) {
        try {
            localStorage.setItem(STORAGE_KEY, layout);
        } catch {
            // Storage can be unavailable: the layout still changes until the next page.
        }
    }
    render();
}

function setTab(tab, focus = false) {
    if (tab === "inspector") document.documentElement.dataset.alertTab = "inspector";
    else delete document.documentElement.dataset.alertTab;
    render();
    if (focus) document.querySelector(`[data-alert-tab-choice="${tab}"]`)?.focus();
}

/** After selecting something: the inspector shows it (in the tabs layout, its tab opens). */
export function showInspector() {
    if (currentTab() !== "inspector") setTab("inspector");
}

export function initAlertLayout() {
    document.addEventListener("click", (event) => {
        const choice = event.target.closest?.("[data-alert-layout-choice]");
        if (choice) {
            setLayout(choice.dataset.alertLayoutChoice, true);
            return;
        }
        const tab = event.target.closest?.("[data-alert-tab-choice]");
        if (tab) {
            setTab(tab.dataset.alertTabChoice);
            return;
        }
        // A row of the tree in another variant loads the editor; the inspector shows what it selects.
        if (event.target.closest?.("[data-alert-tree] .alert-tree-name")) showInspector();
    });
    // Adding something in a row's "+" menu selects what it adds.
    document.addEventListener("submit", (event) => {
        if (event.target.closest?.("[data-alert-tree] [data-tree-menu]")) showInspector();
    });
    document.addEventListener("keydown", (event) => {
        const tab = event.target.closest?.("[data-alert-tab-choice]");
        if (!tab || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
        event.preventDefault();
        const next = { ArrowLeft: "structure", Home: "structure", ArrowRight: "inspector", End: "inspector" }[event.key];
        setTab(next, true);
    });
    window.matchMedia(WIDE).addEventListener("change", () => {
        if (document.querySelector("[data-alert-tabs]") && !chosenLayout()) setLayout(automaticLayout(), false);
    });
    window.matchMedia("(min-width: 64rem)").addEventListener("change", render);
    // The page and every swap of the editor.
    document.addEventListener("htmx:load", (event) => {
        if (event.target.querySelector?.("[data-alert-tabs]") || event.target.id === "alert-editor") render();
    });
    render();
}
