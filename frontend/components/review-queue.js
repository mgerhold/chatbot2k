// Review queue of the admin Pending Clips page (templates/admin/pending_clips.html).
//
// - The name check ("A command with this name already exists!", "Use !bonk2") is in command-name.js.
// - Focused review: shows one clip at a time ("Clip 2 of 4", Previous / Next). When a clip is approved or rejected,
//   its card disappears and the next clip takes its place.
// - Counts: the server sends `pendingClipsChanged` ({count}) after every review; this updates the badges in the
//   navigation and the "n waiting" label.
import { stopClipsIn } from "./clip-player.js";

const MODE_STORAGE_KEY = "chatbot2k:review-mode";

// --- Focused review ---------------------------------------------------------------------------------------------

const queueState = new WeakMap();

function items(queue) {
    return [...queue.querySelectorAll("[data-review-list] > [data-review-item]")];
}

function renderQueue(queue) {
    const state = queueState.get(queue);
    const all = items(queue);
    const focused = state.mode === "focus";
    state.index = Math.max(0, Math.min(state.index, all.length - 1));

    queue.dataset.mode = state.mode;
    all.forEach((item, index) => {
        const hidden = focused && index !== state.index;
        if (hidden && !item.hidden) {
            stopClipsIn(item);
        }
        item.hidden = hidden;
    });

    const toggle = queue.querySelector("[data-review-mode-toggle]");
    toggle.textContent = focused ? "Back to list" : "Focus review";
    toggle.setAttribute("aria-pressed", String(focused));

    const position = queue.querySelector("[data-review-position]");
    position.hidden = !focused;
    position.textContent = `Clip ${Math.min(state.index + 1, all.length)} of ${all.length}`;
    for (const element of queue.querySelectorAll("[data-review-list-only]")) {
        element.hidden = focused;
    }
    for (const element of queue.querySelectorAll("[data-review-focus-only]")) {
        element.hidden = !focused;
    }
    queue.querySelector("[data-review-previous]").disabled = state.index === 0;
    queue.querySelector("[data-review-next]").disabled = state.index >= all.length - 1;
}

function move(queue, delta) {
    const state = queueState.get(queue);
    state.index += delta;
    renderQueue(queue);
    const current = items(queue)[state.index];
    current?.querySelector("[data-command-name-input]")?.focus({ preventScroll: true });
    queue.scrollIntoView({ block: "nearest" });
}

function initQueue(queue) {
    if (queueState.has(queue)) {
        return;
    }
    let storedMode = null;
    try {
        storedMode = sessionStorage.getItem(MODE_STORAGE_KEY);
    } catch {
        // Storage can be unavailable (e.g. private mode); the list view is the default anyway.
    }
    queueState.set(queue, { mode: storedMode === "focus" ? "focus" : "list", index: 0 });

    queue.querySelector("[data-review-mode-toggle]").addEventListener("click", () => {
        const state = queueState.get(queue);
        state.mode = state.mode === "focus" ? "list" : "focus";
        try {
            sessionStorage.setItem(MODE_STORAGE_KEY, state.mode);
        } catch {
            // See above.
        }
        renderQueue(queue);
    });
    queue.querySelector("[data-review-previous]").addEventListener("click", () => move(queue, -1));
    queue.querySelector("[data-review-next]").addEventListener("click", () => move(queue, 1));

    // Cards disappear (approved/rejected) or are replaced (approving failed): keep the position, so the next clip
    // takes the place of a reviewed one.
    new MutationObserver(() => renderQueue(queue)).observe(queue.querySelector("[data-review-list]"), {
        childList: true,
    });
    renderQueue(queue);
}

// --- Counts -----------------------------------------------------------------------------------------------------

function setPendingClipsCount(count) {
    for (const element of document.querySelectorAll("[data-pending-clips-count]")) {
        element.textContent = String(count);
    }
    for (const badge of document.querySelectorAll("[data-pending-clips-badge], [data-pending-clips-waiting]")) {
        badge.hidden = count === 0;
    }
}

export function initReviewQueues() {
    document.body.addEventListener("pendingClipsChanged", (event) => {
        const { count } = event.detail ?? {};
        if (typeof count === "number") {
            setPendingClipsCount(count);
        }
    });
}

/** Initialises queues inside freshly inserted content. */
export function initReviewQueueContent(root) {
    for (const queue of root.querySelectorAll("[data-review-queue]")) {
        initQueue(queue);
    }
}
