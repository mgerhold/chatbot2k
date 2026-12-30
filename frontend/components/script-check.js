// The live check and the Format action of a new-language script in the script editors (#491, spec §7.1, §2.2;
// markup: `script_code_editor` with `v3` in templates/components/script_editor.html; server:
// src/chatbot2k/routes/admin_scripts_v3.py).
//
// While the code is typed (and when the triggers, the permission or "may control OBS" change), the code is checked as
// saving would check it, and the problems replace those below the code ([data-script-diagnostics]). Each problem's
// position is a button that selects its place in the code; the code editor (#634) underlines them too. Format (the header's button, or Shift+Alt+F in the code)
// replaces the code with the canonical printer's; saving never reformats.
//
// Markup (data attributes of the editor's root, `[data-script-check]`): `data-check-url`, `data-format-url`,
// `data-script-name` (the saved script's name, empty while adding), and the triggers as the block editor reads them:
// `data-triggers` (trigger kinds, comma-separated) and `data-trigger-inputs` (a selector of the form's trigger
// checkboxes). The form's `permission` field and `input[data-may-control-obs]` checkbox are the settings.
// `data-check-fields` (optional, comma-separated): more form fields sent along and checked again when they change
// (e.g. the role editor's `role_id` and `key`, #505).
import { showToast } from "./toast.js";

const CHECK_DELAY_MS = 500;

// The index (UTF-16) in `text` of a line and column (both from 1; columns count code points, like the server's).
function indexOf(text, line, column) {
    let index = 0;
    for (let current = 1; current < line; current += 1) {
        const next = text.indexOf("\n", index);
        if (next < 0) {
            return text.length;
        }
        index = next + 1;
    }
    for (let current = 1; current < column && index < text.length && text[index] !== "\n"; current += 1) {
        index += text.codePointAt(index) > 0xffff ? 2 : 1;
    }
    return index;
}

function initScriptCheck(root) {
    if (root.dataset.scriptCheckReady !== undefined) {
        return;
    }
    root.dataset.scriptCheckReady = "";
    const source = document.getElementById(root.dataset.source);
    const form = source?.form;
    const list = root.querySelector("[data-script-diagnostics]");
    if (!source || !form || !list) {
        return;
    }
    const obs = () => form.querySelector("input[data-may-control-obs]");
    const extraFields = (root.dataset.checkFields ?? "").split(",").filter(Boolean);
    let timer = null;
    let controller = null;

    function triggers() {
        const selector = root.dataset.triggerInputs;
        const checked = selector
            ? [...form.querySelectorAll(selector)].filter((input) => input.checked).map((input) => input.value)
            : [];
        return [...checked, ...(root.dataset.triggers ?? "").split(",").filter(Boolean)];
    }

    async function check() {
        clearTimeout(timer);
        timer = null;
        controller?.abort();
        controller = new AbortController();
        const body = new FormData();
        body.append("source_code", source.value);
        body.append("script_name", root.dataset.scriptName ?? "");
        for (const trigger of triggers()) {
            body.append("triggers", trigger);
        }
        body.append("permission", form.elements.namedItem("permission")?.value ?? "viewer");
        if (obs()?.checked) {
            body.append("may_control_obs", "on");
        }
        for (const name of extraFields) {
            body.append(name, form.elements.namedItem(name)?.value ?? "");
        }
        const checked = source.value;
        try {
            const response = await fetch(root.dataset.checkUrl, { method: "POST", body, signal: controller.signal });
            if (!response.ok) {
                return;
            }
            list.innerHTML = await response.text();
            publish(checked);
            const hasProblems = list.querySelector(".field-message-error") !== null;
            if (hasProblems) {
                source.setAttribute("aria-invalid", "true");
            } else {
                source.removeAttribute("aria-invalid");
            }
        } catch (error) {
            if (error.name !== "AbortError") {
                // The check is a help: the server checks again when saving.
                list.textContent = "";
            }
        }
    }

    // The result for the code editor (#634, frontend/code_editor.js): the checked code, its problems with their
    // positions (from the list's buttons) and the analysis for completion and hover help (if the code parses), as the `script-check:result` event on the code field and as its
    // `scriptCheckResult` (for an editor that starts later).
    function publish(checked) {
        const diagnostics = [...list.querySelectorAll("[data-diagnostic-line]")].map((button) => ({
            line: Number(button.dataset.diagnosticLine),
            column: Number(button.dataset.diagnosticColumn),
            endLine: Number(button.dataset.diagnosticEndLine),
            endColumn: Number(button.dataset.diagnosticEndColumn),
            code: button.dataset.diagnosticCode ?? null,
            message: button.closest("li")?.querySelector("[data-diagnostic-message]")?.textContent ?? "",
            suggestion: button.dataset.diagnosticSuggestion ?? null,
        }));
        const analysis = list.querySelector("script[data-script-analysis]");
        const result = { text: checked, diagnostics, analysis: analysis ? JSON.parse(analysis.textContent) : null };
        source.scriptCheckResult = result;
        source.dispatchEvent(new CustomEvent("script-check:result", { detail: result }));
    }

    function checkSoon() {
        clearTimeout(timer);
        timer = setTimeout(check, CHECK_DELAY_MS);
    }

    async function format() {
        const body = new FormData();
        body.append("source_code", source.value);
        try {
            const response = await fetch(root.dataset.formatUrl, { method: "POST", body });
            const data = await response.json();
            if (!response.ok) {
                showToast({ kind: "warning", message: data.error ?? "The code couldn't be formatted." });
                return;
            }
            if (data.code !== source.value) {
                source.value = data.code;
                source.dispatchEvent(new Event("input", { bubbles: true }));
            }
        } catch {
            showToast({ kind: "error", message: "The code couldn't be formatted. Check your connection." });
        }
    }

    function select(button) {
        const text = source.value;
        const start = indexOf(text, Number(button.dataset.diagnosticLine), Number(button.dataset.diagnosticColumn));
        const end = indexOf(text, Number(button.dataset.diagnosticEndLine), Number(button.dataset.diagnosticEndColumn));
        if (root.dataset.view === "blocks") {
            root.querySelector('[data-blocks-tab="code"]')?.click();
        }
        // The code editor (#634, frontend/code_editor.js) selects it, if it's there.
        const selectEvent = new CustomEvent("code-editor:select", {
            cancelable: true,
            detail: { from: start, to: Math.max(start, end) },
        });
        if (!source.dispatchEvent(selectEvent)) {
            return;
        }
        source.focus();
        source.setSelectionRange(start, Math.max(start, end));
        // Scroll the line into view (a third from the top).
        const lineHeight = parseFloat(getComputedStyle(source).lineHeight) || 20;
        const line = text.slice(0, start).split("\n").length;
        source.scrollTop = Math.max(0, (line - 1) * lineHeight - source.clientHeight / 3);
    }

    source.addEventListener("input", checkSoon);
    // The code editor needs the result for its current code now (rename, #634).
    source.addEventListener("script-check:run", () => check());
    source.addEventListener("keydown", (event) => {
        if (event.shiftKey && event.altKey && event.code === "KeyF") {
            event.preventDefault();
            format();
        }
    });
    form.addEventListener("change", (event) => {
        const target = event.target;
        if (target === obs()) {
            // The block editor's toolbox offers `obs.*` only with the setting.
            root.dataset.mayControlObs = String(target.checked);
        }
        const selector = root.dataset.triggerInputs;
        if (
            target === obs() ||
            target.name === "permission" ||
            extraFields.includes(target.name) ||
            (selector && target.matches?.(selector))
        ) {
            check();
        }
    });
    form.querySelector("[data-script-format]")?.addEventListener("click", format);
    list.addEventListener("click", (event) => {
        const button = event.target.closest?.("[data-diagnostic-line]");
        if (button) {
            select(button);
        }
    });
    // A form that came back with its problems (422) shows them already; otherwise check the code now.
    if (!list.textContent.trim()) {
        check();
    } else {
        publish(source.value);
    }
}

export function initScriptCheckContent(root) {
    for (const editor of root.querySelectorAll("[data-script-check]")) {
        initScriptCheck(editor);
    }
}
