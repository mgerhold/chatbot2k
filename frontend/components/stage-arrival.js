// Arriving at an element from a link with its id in the hash (#463: the Audio Mixer's strips link to their layer on
// the Stage page, `/admin/stage#layer-3`): the element is scrolled to the vertical middle of the screen (the browser
// alone would put it at the top) and breathes once (CSS: `[data-arrived]`), so the eye finds it. Only elements marked
// `data-arrival-target` take part. On page load the scrolling jumps (like the browser's own jump to the element, which
// it may do once more when the page has loaded: then it's centered again); on a later change of the hash it's smooth,
// unless motion is reduced. With reduced motion, the highlight doesn't move either.

const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

function arrivalTarget() {
    const id = decodeURIComponent(window.location.hash.slice(1));
    if (!id) {
        return null;
    }
    const element = document.getElementById(id);
    return element?.hasAttribute("data-arrival-target") ? element : null;
}

function arrive(smooth) {
    const element = arrivalTarget();
    if (!element) {
        return;
    }
    element.scrollIntoView({ block: "center", behavior: smooth && !reducedMotion.matches ? "smooth" : "auto" });
    // (Restarts the animation when arriving at the same element again.)
    element.removeAttribute("data-arrived");
    void element.offsetWidth;
    element.setAttribute("data-arrived", "");
    element.addEventListener("animationend", () => element.removeAttribute("data-arrived"), { once: true });
}

export function initStageArrival() {
    if (!document.querySelector("[data-arrival-target]")) {
        return;
    }
    arrive(false);
    window.addEventListener(
        "load",
        () => arrivalTarget()?.scrollIntoView({ block: "center", behavior: "auto" }),
        { once: true },
    );
    window.addEventListener("hashchange", () => arrive(true));
}
