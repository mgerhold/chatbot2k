// Secret fields (#430), e.g. the overlay URL with its key on the Stage page: the field shows `data-masked-value` until
// its toggle (`data-secret-toggle="<id>"`) is pressed, and then `data-secret-value`. Copy buttons copy the secret
// value without revealing it (copy-text.js). A reload, or a new value from the server, starts masked again.

function toggleFor(field) {
    return document.querySelector(`[data-secret-toggle="${CSS.escape(field.id)}"]`);
}

export function isSecretRevealed(field) {
    return field.value === field.dataset.secretValue;
}

export function setSecretRevealed(field, revealed) {
    field.value = revealed ? field.dataset.secretValue : field.dataset.maskedValue;
    const toggle = toggleFor(field);
    if (!toggle) {
        return;
    }
    // Both labels stay in the layout (one invisible), so the button keeps its width.
    toggle.querySelector('[data-secret-label="reveal"]')?.classList.toggle("invisible", revealed);
    toggle.querySelector('[data-secret-label="hide"]')?.classList.toggle("invisible", !revealed);
}

export function initSecretToggles() {
    document.addEventListener("click", (event) => {
        const toggle = event.target.closest("[data-secret-toggle]");
        const field = toggle && document.getElementById(toggle.dataset.secretToggle);
        if (field && "secretValue" in field.dataset) {
            event.preventDefault();
            setSecretRevealed(field, !isSecretRevealed(field));
        }
    });
}
