// The left menu of the admin, moderation and viewer pages (#698; markup: `sidebar_toggle` in
// templates/components/navigation.html): collapsed to a strip of icons, with the names as tooltips, or expanded. The
// choice is remembered per browser (localStorage); templates/base.html applies it before the first paint
// (`data-sidebar="collapsed"` on <html>).

const STORAGE_KEY = "chatbot2k.sidebar";

function isCollapsed() {
    return document.documentElement.dataset.sidebar === "collapsed";
}

/** The toggles' state, and the menu's names as tooltips while only the icons show. */
function render() {
    const collapsed = isCollapsed();
    for (const toggle of document.querySelectorAll("[data-sidebar-toggle]")) {
        toggle.setAttribute("aria-pressed", String(collapsed));
        const label = collapsed ? "Expand the menu" : "Collapse the menu";
        toggle.title = label;
        const text = toggle.querySelector("[data-sidebar-toggle-label]");
        if (text) text.textContent = label;
    }
    for (const item of document.querySelectorAll("[data-app-sidebar] .nav-item")) {
        const label = item.querySelector(".nav-item-label")?.textContent.trim() ?? "";
        if (collapsed) item.title = label;
        else item.removeAttribute("title");
    }
}

function toggle() {
    const collapsed = !isCollapsed();
    if (collapsed) document.documentElement.dataset.sidebar = "collapsed";
    else delete document.documentElement.dataset.sidebar;
    try {
        localStorage.setItem(STORAGE_KEY, collapsed ? "collapsed" : "expanded");
    } catch {
        // Storage can be unavailable: the menu still collapses until the next page.
    }
    render();
}

export function initSidebar() {
    render();
    document.addEventListener("click", (event) => {
        if (event.target.closest?.("[data-sidebar-toggle]")) toggle();
    });
}
