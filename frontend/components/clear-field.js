// Clear buttons: `data-clear-target="<id>"` empties the input with that id, e.g. the "No limit" buttons next to the
// limits of a reward (#468), so a limit can be switched off without clearing a number input by hand (fiddly on
// phones). The input's `input` and `change` events fire as if it was cleared by hand (the form becomes dirty), and the
// input gets the focus.

export function initClearButtons() {
    document.addEventListener("click", (event) => {
        const button = event.target.closest("[data-clear-target]");
        const target = button && document.getElementById(button.dataset.clearTarget);
        if (!target) {
            return;
        }
        event.preventDefault();
        if (target.value !== "") {
            target.value = "";
            target.dispatchEvent(new Event("input", { bubbles: true }));
            target.dispatchEvent(new Event("change", { bubbles: true }));
        }
        target.focus();
    });
}
