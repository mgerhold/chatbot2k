// Groups of the admin menu (markup: templates/admin/base.html): an accordion with exactly one group open.
//
// - Clicking a group header opens that group and closes the others; it doesn't navigate. Clicking the open
//   group's header keeps it open.
// - Up/Down move between the headers of one menu, Home/End jump to the first/last header.
// - The sidebar and the "More" sheet stay in sync.
// - The server opens the group of the current page. Pages outside the groups (Overview) mark their menus with
//   `data-nav-groups-remember`: there the group opened last (or the group of the page visited last) is restored
//   from localStorage.

const STORAGE_KEY = "chatbot2k.adminNavGroup";

function rememberGroup(key) {
    try {
        window.localStorage.setItem(STORAGE_KEY, key);
    } catch {
        // Storage can be unavailable (private mode, blocked): the menu works without it.
    }
}

function rememberedGroup() {
    try {
        return window.localStorage.getItem(STORAGE_KEY);
    } catch {
        return null;
    }
}

function openGroup(menu, key) {
    for (const toggle of menu.querySelectorAll("[data-nav-group-toggle]")) {
        const isOpen = toggle.dataset.navGroupToggle === key;
        toggle.setAttribute("aria-expanded", isOpen ? "true" : "false");
        document.getElementById(toggle.getAttribute("aria-controls"))?.toggleAttribute("data-collapsed", !isOpen);
    }
}

function openGroupEverywhere(key) {
    for (const menu of document.querySelectorAll("[data-nav-groups]")) {
        openGroup(menu, key);
    }
}

function hasGroup(menu, key) {
    return [...menu.querySelectorAll("[data-nav-group-toggle]")].some((toggle) => toggle.dataset.navGroupToggle === key);
}

function onKeyDown(event, menu) {
    const toggles = [...menu.querySelectorAll("[data-nav-group-toggle]")];
    const index = toggles.indexOf(event.target);
    if (index === -1) {
        return;
    }
    const target = {
        ArrowDown: toggles[(index + 1) % toggles.length],
        ArrowUp: toggles[(index - 1 + toggles.length) % toggles.length],
        Home: toggles[0],
        End: toggles[toggles.length - 1],
    }[event.key];
    if (target) {
        event.preventDefault();
        target.focus();
    }
}

export function initNavGroups() {
    const menus = document.querySelectorAll("[data-nav-groups]");
    const remembered = rememberedGroup();
    for (const menu of menus) {
        if (menu.hasAttribute("data-nav-groups-remember") && remembered && hasGroup(menu, remembered)) {
            // Before the first paint, without the expand animation.
            for (const panel of menu.querySelectorAll(".nav-group-panel")) {
                panel.style.transition = "none";
            }
            openGroup(menu, remembered);
            requestAnimationFrame(() => {
                requestAnimationFrame(() => {
                    for (const panel of menu.querySelectorAll(".nav-group-panel")) {
                        panel.style.transition = "";
                    }
                });
            });
        } else if (!menu.hasAttribute("data-nav-groups-remember")) {
            const open = menu.querySelector('[data-nav-group-toggle][aria-expanded="true"]');
            if (open) {
                rememberGroup(open.dataset.navGroupToggle);
            }
        }
        menu.addEventListener("click", (event) => {
            const toggle = event.target.closest("[data-nav-group-toggle]");
            if (!toggle) {
                return;
            }
            const key = toggle.dataset.navGroupToggle;
            openGroupEverywhere(key);
            rememberGroup(key);
        });
        menu.addEventListener("keydown", (event) => onKeyDown(event, menu));
    }
}
