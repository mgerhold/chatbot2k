// Live check of command names in forms (approving a pending clip, renaming or uploading a soundboard clip).
//
// Markup:
//   <form data-name-form>
//     <input data-command-name-input [data-original-name="bonk"]>   the original name is allowed (renaming)
//     <p data-name-warning hidden>…already exists…</p>
//     <div data-name-suggestion-wrapper hidden>
//       <button data-name-suggestion>Use !<span data-name-suggestion-text></span></button>
//     </div>
//     <button data-name-submit>                                     disabled while the name is empty or taken
//   </form>
//
// The taken names come from <script type="application/json" id="existing-commands">. The server keeps them up to
// date with the `commandNamesChanged` event ({added, removed}). It checks the name again when the form is sent.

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
    const form = input.closest("[data-name-form]");
    if (!form) {
        return;
    }
    const name = normalize(input.value);
    const original = (input.dataset.originalName ?? "").toLowerCase();
    const taken = getExistingCommands();
    const isTaken = name !== "" && name.toLowerCase() !== original && taken.has(name.toLowerCase());

    if (isTaken) {
        input.dataset.state = "warning";
    } else if (input.dataset.state === "warning") {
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
    for (const submit of form.querySelectorAll("[data-name-submit]")) {
        submit.disabled = isTaken;
    }
}

function checkAllNames(root = document) {
    for (const input of root.querySelectorAll("[data-command-name-input]")) {
        checkName(input);
    }
}

export function initCommandNameChecks() {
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
        const input = suggestion.closest("[data-name-form]")?.querySelector("[data-command-name-input]");
        if (input && suggestion.dataset.name) {
            input.value = suggestion.dataset.name;
            checkName(input);
            input.focus();
        }
    });
    document.body.addEventListener("commandNamesChanged", (event) => {
        const { added = [], removed = [] } = event.detail ?? {};
        const taken = getExistingCommands();
        for (const name of removed) {
            taken.delete(String(name).toLowerCase());
        }
        for (const name of added) {
            taken.add(String(name).toLowerCase());
        }
        checkAllNames();
    });
}

/** Checks the names in freshly inserted content (e.g. a form that came back with an error). */
export function initCommandNameContent(root) {
    checkAllNames(root);
}
