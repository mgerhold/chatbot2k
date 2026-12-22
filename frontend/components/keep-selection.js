// Selects whose options the server replaces out of band (`hx-swap-oob`), e.g. the layer list of the Stage page's
// Elements card when a layer is added, renamed, moved or deleted (#433). Marked with `data-keep-selection`: the option
// that was chosen stays chosen if it is still there (otherwise the first one is).
export function initKeepSelection() {
    document.body.addEventListener("htmx:oobBeforeSwap", (event) => {
        const select = event.detail.target;
        if (!(select instanceof HTMLSelectElement) || !select.hasAttribute("data-keep-selection")) {
            return;
        }
        const options = [...event.detail.fragment.querySelectorAll("option")];
        const chosen = options.find((option) => option.value === select.value);
        if (chosen) {
            for (const option of options) {
                option.toggleAttribute("selected", option === chosen);
            }
        }
    });
}
