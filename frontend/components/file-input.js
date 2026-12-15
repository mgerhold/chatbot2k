// File upload fields (markup: `file_upload` in templates/components/forms.html).
//
// Shows the chosen file name, rejects files that are too large before uploading, and shows the upload progress
// while htmx sends the form.

function formatMegabytes(bytes) {
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function setError(field, message) {
    const error = field.querySelector("[data-file-error]");
    const control = field.querySelector(".file-input");
    const input = field.querySelector('input[type="file"]');
    if (message) {
        error.hidden = false;
        error.querySelector("[data-file-error-text]").textContent = message;
        control?.setAttribute("data-state", "error");
        input?.setAttribute("aria-invalid", "true");
        input?.setCustomValidity(message);
    } else {
        error.hidden = true;
        control?.removeAttribute("data-state");
        input?.removeAttribute("aria-invalid");
        input?.setCustomValidity("");
    }
}

function onFileChosen(input) {
    const field = input.closest("[data-file-field]");
    if (!field) {
        return;
    }
    const name = field.querySelector("[data-file-name]");
    const file = input.files?.[0];
    name.textContent = file ? file.name : name.dataset.placeholder;

    const maxBytes = Number(input.dataset.maxBytes || 0);
    if (file && maxBytes > 0 && file.size > maxBytes) {
        setError(field, `File larger than ${formatMegabytes(maxBytes)} (${formatMegabytes(file.size)}).`);
    } else {
        setError(field, null);
    }
}

export function initFileInputs() {
    document.addEventListener("change", (event) => {
        if (event.target instanceof HTMLInputElement && event.target.type === "file") {
            onFileChosen(event.target);
        }
    });

    // htmx sends forms with XMLHttpRequest, which reports the upload progress.
    // "Cancel upload" (only visible while the form is sent) aborts the request.
    document.addEventListener("click", (event) => {
        const cancel = event.target.closest("[data-upload-cancel]");
        const form = cancel?.closest("form");
        if (form && window.htmx) {
            window.htmx.trigger(form, "htmx:abort");
        }
    });

    document.body.addEventListener("htmx:xhr:progress", (event) => {
        const form = event.target.closest?.("form") ?? event.target;
        const progress = form?.querySelector?.("[data-upload-progress]");
        if (!progress || !event.detail.lengthComputable) {
            return;
        }
        progress.hidden = false;
        progress.value = Math.round((event.detail.loaded / event.detail.total) * 100);
        const label = form.querySelector("[data-upload-progress-label]");
        if (label) {
            label.hidden = false;
            label.textContent = `Uploading… ${progress.value}%`;
        }
    });

    document.body.addEventListener("htmx:afterRequest", (event) => {
        const form = event.target.closest?.("form") ?? event.target;
        for (const element of form?.querySelectorAll?.("[data-upload-progress], [data-upload-progress-label]") ?? []) {
            element.hidden = true;
        }
    });
}
