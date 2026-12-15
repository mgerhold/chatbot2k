// Long settings forms (`[data-settings-form]`, General Settings): "Unsaved changes" while the form differs from
// what was loaded, and a warning before leaving the page with unsaved changes. The server replaces the form after
// saving (htmx), which starts over with the saved values.

function snapshot(form) {
    return JSON.stringify([...new FormData(form).entries()]);
}

function initSettingsForm(form) {
    if (form.dataset.settingsReady) {
        return;
    }
    form.dataset.settingsReady = "";
    const status = form.querySelector("[data-settings-status]");
    // After a failed save (inline errors), the entered values are still unsaved.
    const hasErrors = form.querySelector('[aria-invalid="true"]') !== null;
    const saved = hasErrors ? null : snapshot(form);
    const update = () => {
        const dirty = saved === null || snapshot(form) !== saved;
        form.dataset.dirty = dirty ? "true" : "false";
        if (status) {
            status.textContent = dirty ? "Unsaved changes" : "No unsaved changes";
            status.dataset.state = dirty ? "dirty" : "clean";
        }
    };
    form.addEventListener("input", update);
    form.addEventListener("change", update);
    form.addEventListener("submit", () => {
        form.dataset.submitting = "true";
    });
    update();
}

export function initSettingsForms() {
    window.addEventListener("beforeunload", (event) => {
        const form = document.querySelector("[data-settings-form]");
        if (form?.dataset.dirty === "true" && form.dataset.submitting !== "true") {
            event.preventDefault();
        }
    });
}

export function initSettingsFormContent(root) {
    // htmx passes the swapped element itself when it replaces the form (outerHTML).
    const forms = root.matches?.("[data-settings-form]") ? [root] : root.querySelectorAll("[data-settings-form]");
    for (const form of forms) {
        initSettingsForm(form);
    }
}
