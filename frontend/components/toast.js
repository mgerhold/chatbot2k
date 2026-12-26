// Toasts: short messages that float over the content (region in base.html, styles in components.css).
//
// The server sends them with an `HX-Trigger: {"toast": {"kind": "...", "message": "..."}}` header (see
// src/chatbot2k/utils/htmx.py); htmx turns that into a `toast` event. Scripts can call `showToast()` directly.

const DEFAULT_TITLES = {
    success: "Done",
    info: "Note",
    warning: "Warning",
    error: "Something went wrong",
};

const ICONS = {
    success: "check",
    info: "alert",
    warning: "alert",
    error: "alert",
};

// How long a toast stays. Errors stay until dismissed (#312), because the user has to read what went wrong.
const DURATIONS_MS = {
    success: 5000,
    info: 5000,
    warning: 8000,
    error: null,
};

// A modal dialog (editor sheet) makes the rest of the page inert and covers it with its backdrop. On desktop, the
// toasts go into a region inside the topmost open dialog instead, so they can be seen and dismissed (#312). On phones,
// that region would cover the sheet's buttons at the bottom, so the toasts stay where they are.
const DESKTOP_QUERY = "(min-width: 64rem)";

function topmostModalDialog() {
    // A nested dialog (e.g. a delete confirmation inside an editor) comes after its parent in document order.
    const dialogs = [...document.querySelectorAll("dialog[open]")].filter((dialog) => dialog.matches(":modal"));
    return dialogs.at(-1) ?? null;
}

function currentRegion() {
    const pageRegion = document.getElementById("toast-region");
    const dialog = window.matchMedia(DESKTOP_QUERY).matches ? topmostModalDialog() : null;
    if (!pageRegion || !dialog) {
        return pageRegion;
    }
    let region = dialog.querySelector(":scope > .toast-region");
    if (!region) {
        region = document.createElement("div");
        region.className = "toast-region";
        region.setAttribute("aria-live", "polite");
        region.setAttribute("aria-relevant", "additions");
        dialog.append(region);
    }
    return region;
}

/** Moves the open toasts to where new toasts go: into the topmost open dialog, or back into the page when it closes
 * (e.g. an error that stays until dismissed). */
export function placeToasts() {
    const target = currentRegion();
    if (!target) {
        return;
    }
    for (const region of document.querySelectorAll(".toast-region")) {
        if (region !== target) {
            target.append(...region.querySelectorAll(":scope > .toast:not([data-leaving])"));
        }
    }
}

function icon(name) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("class", "icon");
    svg.setAttribute("aria-hidden", "true");
    const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
    use.setAttribute("href", `/static/icons.svg#${name}`);
    svg.append(use);
    return svg;
}

function dismiss(toast, reason = "dismissed") {
    if (toast.dataset.leaving !== undefined) {
        return;
    }
    toast.dataset.leaving = "";
    toast.dispatchEvent(new CustomEvent("toastclose", { detail: { reason } }));
    const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    window.setTimeout(() => toast.remove(), reducedMotion ? 0 : 200);
}

/**
 * Shows a toast.
 * @param {{kind?: "success"|"info"|"warning"|"error", title?: string, message?: string,
 *          action?: {label: string, onClick: () => void}, onClose?: (reason: "action"|"dismissed") => void}} options
 *   `action`: a button in the toast (e.g. "Undo"); clicking it closes the toast. `onClose` runs once when the toast
 *   closes, with "action" if the action button closed it.
 */
export function showToast({ kind = "info", title, message, action, onClose } = {}) {
    const region = currentRegion();
    if (!region) {
        return;
    }
    if (!(kind in DEFAULT_TITLES)) {
        kind = "info";
    }

    const toast = document.createElement("div");
    toast.className = `toast toast-${kind}`;
    // Errors interrupt screen readers; everything else waits politely (the region itself is aria-live="polite").
    toast.setAttribute("role", kind === "error" ? "alert" : "status");

    const body = document.createElement("div");
    body.className = "toast-body";
    const titleElement = document.createElement("div");
    titleElement.className = "toast-title";
    titleElement.textContent = title || DEFAULT_TITLES[kind];
    body.append(titleElement);
    if (message) {
        const messageElement = document.createElement("div");
        messageElement.className = "toast-message";
        messageElement.textContent = message;
        body.append(messageElement);
    }

    const close = document.createElement("button");
    close.type = "button";
    close.className = "btn btn-ghost btn-icon-only";
    close.setAttribute("aria-label", "Dismiss");
    close.append(icon("x"));
    close.addEventListener("click", () => dismiss(toast));

    toast.append(icon(ICONS[kind]), body);
    if (action) {
        const actionButton = document.createElement("button");
        actionButton.type = "button";
        actionButton.className = "btn btn-secondary toast-action";
        actionButton.textContent = action.label;
        actionButton.addEventListener("click", () => {
            action.onClick();
            dismiss(toast, "action");
        });
        toast.append(actionButton);
    }
    toast.append(close);
    if (onClose) {
        toast.addEventListener("toastclose", (event) => onClose(event.detail.reason), { once: true });
    }
    region.append(toast);

    if (DURATIONS_MS[kind] === null) {
        return toast;
    }
    // Pause the timer while the user hovers or focuses the toast, so it doesn't vanish while being read.
    let timer = null;
    const start = () => {
        timer = window.setTimeout(() => dismiss(toast), DURATIONS_MS[kind]);
    };
    const stop = () => window.clearTimeout(timer);
    toast.addEventListener("mouseenter", stop);
    toast.addEventListener("mouseleave", start);
    toast.addEventListener("focusin", stop);
    toast.addEventListener("focusout", start);
    start();
    return toast;
}

// A toast for the next page (after `HX-Redirect`, see `redirect_with_toast` in src/chatbot2k/utils/htmx.py).
const NEXT_PAGE_KEY = "chatbot2k.toastAfterRedirect";

/** Keeps `toast` for the next page: it is shown there by `showInitialToasts()`. */
export function showToastAfterRedirect(toast) {
    try {
        // Only the toast's own fields (htmx adds the element that got the response to an event's detail).
        const { kind, title, message } = toast;
        sessionStorage.setItem(NEXT_PAGE_KEY, JSON.stringify({ kind, title, message }));
    } catch {
        // Private mode: the toast is shown right away instead.
        showToast(toast);
    }
}

function takeNextPageToast() {
    try {
        const stored = sessionStorage.getItem(NEXT_PAGE_KEY);
        sessionStorage.removeItem(NEXT_PAGE_KEY);
        return stored ? JSON.parse(stored) : null;
    } catch {
        return null;
    }
}

/** Shows the toasts that the server put into the page (e.g. after a redirect without htmx), and the one that the
 * previous page kept for this one. */
export function showInitialToasts() {
    const nextPageToast = takeNextPageToast();
    if (nextPageToast) {
        showToast(nextPageToast);
    }
    for (const element of document.querySelectorAll("script[data-initial-toasts]")) {
        try {
            for (const toast of JSON.parse(element.textContent || "[]")) {
                showToast(toast);
            }
        } catch {
            // Ignore malformed data, it must never break the page.
        }
        element.remove();
    }
}
