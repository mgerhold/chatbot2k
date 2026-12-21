// Marks an element busy while its own htmx request runs, e.g. the Test buttons of the mixer strips (synthesizing
// the TTS test sentence takes seconds).
//
// Markup: an element with `hx-post` (or another hx verb) and `data-busy-on-request`. While the request runs, it has
// `aria-busy="true"`, so screen readers know it's working and the styles can swap its icon for a spinner. Add
// `hx-disabled-elt="this"` to keep it from being pressed twice.

function setBusy(event, isBusy) {
    const element = event.detail?.elt;
    if (element instanceof Element && element.hasAttribute("data-busy-on-request")) {
        if (isBusy) {
            element.setAttribute("aria-busy", "true");
        } else {
            element.removeAttribute("aria-busy");
        }
    }
}

export function initBusyRequests() {
    document.body.addEventListener("htmx:beforeRequest", (event) => setBusy(event, true));
    // Also after errors and timeouts (htmx sends `afterRequest` for every request that was sent).
    document.body.addEventListener("htmx:afterRequest", (event) => setBusy(event, false));
}
