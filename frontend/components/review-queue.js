// Review queue of the admin Pending Clips page (templates/admin/pending_clips.html).
//
// - Name check: while typing, a name that's already a command shows "A command with this name already exists!",
//   offers the next free name ("Use !bonk2") and blocks Approve. The server checks again when approving.
// - Focused review: shows one clip at a time ("Clip 2 of 4", Previous / Next). When a clip is approved or rejected,
//   its card disappears and the next clip takes its place.
// - Counts: the server sends `pendingClipsChanged` ({count, approvedCommand}) after every review; this updates the
//   badges in the navigation and the "n waiting" label.
import { stopClipsIn } from "./clip-player.js";

const MODE_STORAGE_KEY = "chatbot2k:review-mode";

let existingCommands = null;

function getExistingCommands() {
    if (existingCommands === null) {
        const data = document.getElementById("existing-commands");
        existingCommands = new Set(data ? JSON.parse(data.textContent) : []);
    }
    return existingCommands;
}

function normalize(name) {
    return name.trim().replace(/^!/, "").trim();
}

/** Same rules as `next_free_command_name()` in src/chatbot2k/utils/command_names.py. */
export function nextFreeCommandName(name, taken) {
    const stem = name.replace(/\d+$/, "") || name;
    const digits = name.slice(stem.length);
    let number = digits && stem !== name ? Number(digits) + 1 : 2;
    while (taken.has(`${stem}${number}`.toLowerCase())) {
        number += 1;
    }
    return `${stem}${number}`;
}

function checkName(input) {
    const form = input.closest("[data-approve-form]");
    if (!form) {
        return;
    }
    const name = normalize(input.value);
    const taken = getExistingCommands();
    const isTaken = name !== "" && taken.has(name.toLowerCase());

    if (isTaken) {
        input.dataset.state = "warning";
    } else {
        delete input.dataset.state;
    }
    const warning = form.querySelector("[data-name-warning]");
    if (warning) {
        warning.hidden = !isTaken;
    }
    const suggestionWrapper = form.querySelector("[data-name-suggestion-wrapper]");
    const suggestion = form.querySelector("[data-name-suggestion]");
    if (suggestionWrapper && suggestion) {
        suggestionWrapper.hidden = !isTaken;
        if (isTaken) {
            const free = nextFreeCommandName(name, taken);
            suggestion.dataset.name = free;
            suggestion.querySelector("[data-name-suggestion-text]").textContent = free;
        }
    }
    const approve = form.querySelector("[data-approve-button]");
    if (approve) {
        approve.disabled = name === "" || isTaken;
    }
}

function checkAllNames(root = document) {
    for (const input of root.querySelectorAll("[data-command-name-input]")) {
        checkName(input);
    }
}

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
    document.addEventListener("input", (event) => {
        if (event.target instanceof HTMLInputElement && event.target.matches("[data-command-name-input]")) {
            checkName(event.target);
        }
    });
    document.addEventListener("click", (event) => {
        const suggestion = event.target.closest("[data-name-suggestion]");
        if (!suggestion) {
            return;
        }
        const input = suggestion.closest("[data-approve-form]")?.querySelector("[data-command-name-input]");
        if (input && suggestion.dataset.name) {
            input.value = suggestion.dataset.name;
            checkName(input);
            input.focus();
        }
    });
    document.body.addEventListener("pendingClipsChanged", (event) => {
        const { count, approvedCommand } = event.detail ?? {};
        if (typeof count === "number") {
            setPendingClipsCount(count);
        }
        if (approvedCommand) {
            // Another clip can't take this name anymore.
            getExistingCommands().add(String(approvedCommand).toLowerCase());
            checkAllNames();
        }
    });
}

/** Initialises queues and name checks inside freshly inserted content. */
export function initReviewQueueContent(root) {
    for (const queue of root.querySelectorAll("[data-review-queue]")) {
        initQueue(queue);
    }
    checkAllNames(root);
}
