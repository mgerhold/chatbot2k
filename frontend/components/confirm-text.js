// Confirmation by typing a text, e.g. the viewer's Twitch name before "Delete everything" on the privacy page.
//
// Markup: a form with `data-confirm-text="<text>"`, an input with `data-confirm-input` and a submit button with
// `data-confirm-submit`. The button is enabled only while the input matches the text (ignoring case and the
// surrounding whitespace). The server checks it again.

function matches(form) {
    const input = form.querySelector("[data-confirm-input]");
    const expected = form.dataset.confirmText ?? "";
    return input !== null && input.value.trim().toLowerCase() === expected.trim().toLowerCase();
}

function update(form) {
    const submit = form.querySelector("[data-confirm-submit]");
    if (submit) {
        submit.disabled = !matches(form);
    }
}

export function initConfirmTexts() {
    for (const form of document.querySelectorAll("form[data-confirm-text]")) {
        update(form);
    }
    document.addEventListener("input", (event) => {
        const form = event.target.closest?.("form[data-confirm-text]");
        if (form) {
            update(form);
        }
    });
    // A dialog with `data-reset-on-close` resets its form; the reset itself happens after this event.
    document.addEventListener("reset", (event) => {
        const form = event.target.closest?.("form[data-confirm-text]");
        if (form) {
            setTimeout(() => update(form));
        }
    });
}
