// The run mode and lane of a script editor (#342, #494; templates/components/script_editor.html, `run_settings`):
// Parallel runs are in no lane, so with Parallel the lane field is hidden and disabled (it isn't sent); Queue and
// Drop if busy need a lane, so the field is shown and required. The run mode's help text follows the chosen mode.
// Delegated, so it works for editors htmx swaps in (e.g. a form that came back with errors).

function update(select) {
    const settings = select.closest("[data-run-settings]");
    const field = settings?.querySelector("[data-lane-field]");
    const input = field?.querySelector("input");
    if (!field || !input) {
        return;
    }
    const hasLane = select.value !== "parallel";
    field.hidden = !hasLane;
    input.disabled = !hasLane;
    input.required = hasLane;

    const help = document.getElementById(`${select.id}-help`);
    const texts = JSON.parse(select.dataset.runModeHelp || "{}");
    if (help && texts[select.value]) {
        help.textContent = texts[select.value];
    }
}

export function initRunSettings() {
    document.addEventListener("change", (event) => {
        const select = event.target.closest?.("select[data-run-mode]");
        if (select) {
            update(select);
        }
    });
}
