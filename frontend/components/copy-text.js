// Copy buttons: `data-copy-target="<id>"` copies the value (or text) of the element with that id, e.g. the overlay URL
// on the Stage page, and says so in a toast. Where the clipboard isn't available (e.g. not a secure context), the text
// is selected instead, so it can be copied by hand. A secret field (secret-field.js) copies its secret value, also while
// it's masked; to select it by hand, it has to be revealed first.
import { setSecretRevealed } from "./secret-field.js";
import { showToast } from "./toast.js";

async function copy(target) {
    const isSecret = "secretValue" in target.dataset;
    const text = isSecret ? target.dataset.secretValue : "value" in target ? target.value : target.textContent;
    try {
        await navigator.clipboard.writeText(text);
        showToast({ kind: "success", message: "Copied." });
    } catch {
        if (typeof target.select === "function") {
            if (isSecret) {
                setSecretRevealed(target, true);
            }
            target.focus();
            target.select();
        }
        showToast({ kind: "info", message: "Couldn't copy: the text is selected, press Ctrl+C (or ⌘C)." });
    }
}

export function initCopyButtons() {
    document.addEventListener("click", (event) => {
        const button = event.target.closest("[data-copy-target]");
        const target = button && document.getElementById(button.dataset.copyTarget);
        if (target) {
            event.preventDefault();
            copy(target);
        }
    });
}
