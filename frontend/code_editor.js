// The code editor of the scripting language (#634), built on CodeMirror 6: the script editors' code field and the
// read-only code views. A separate bundle (static/js/code_editor.bundle.js), loaded only where code is shown
// (frontend/components/code-editor.js), because CodeMirror is large.
//
// The editor enhances a <textarea> (`mountCodeEditor`): the textarea stays the form's field (hidden, but kept in sync
// both ways), so saving, the live check (script-check.js), the block editor and the unsaved-changes guard work with
// it as before: whoever sets its value dispatches an `input` event, and the editor takes the new code. The editor
// listens for `code-editor:select` (detail: `{ from, to }`, UTF-16 offsets) on the textarea to select a range.
import { closeBrackets } from "@codemirror/autocomplete";
import { history, isolateHistory } from "@codemirror/commands";
import { bracketMatching, indentOnInput, indentUnit } from "@codemirror/language";
import { highlightSelectionMatches, search } from "@codemirror/search";
import { EditorState } from "@codemirror/state";
import {
    EditorView,
    drawSelection,
    highlightActiveLine,
    highlightActiveLineGutter,
    highlightSpecialChars,
    lineNumbers,
} from "@codemirror/view";

import { editorKeymap, viewerKeymap } from "./code-editor/keymap.js";
import { v3 } from "./code-editor/language.js";
import { editorTheme, v3Highlighting } from "./code-editor/theme.js";

const VIEWER_MAX_LINES = 20;
// The line height of the theme (frontend/code-editor/theme.js): larger on phones.
const lineHeight = () => (matchMedia("(max-width: 40rem)").matches ? 24 : 20);

// The smallest change that turns `before` into `after` (so the cursor and the undo history survive a format or a
// change from the block editor).
function difference(before, after) {
    let start = 0;
    const shorter = Math.min(before.length, after.length);
    while (start < shorter && before[start] === after[start]) {
        start += 1;
    }
    let end = 0;
    while (
        end < shorter - start &&
        before[before.length - 1 - end] === after[after.length - 1 - end]
    ) {
        end += 1;
    }
    return { from: start, to: before.length - end, insert: after.slice(start, after.length - end) };
}

function commonExtensions() {
    return [
        lineNumbers(),
        highlightSpecialChars(),
        drawSelection(),
        v3(),
        v3Highlighting,
        bracketMatching(),
        highlightSelectionMatches(),
        search({ top: true }),
        editorTheme,
    ];
}

// Enhances `textarea` with the code editor. `options.extensions`: more CodeMirror extensions (diagnostics,
// completion, …). Returns the controller: `{ view, setCode(code), select(from, to) }`.
export function mountCodeEditor(textarea, options = {}) {
    const form = textarea.form;
    let syncing = false;

    const actions = {
        save: () => form?.requestSubmit(),
        format: () => form?.querySelector("[data-script-format]")?.click(),
        ...options.actions,
    };
    const label = textarea.id ? document.querySelector(`label[for="${CSS.escape(textarea.id)}"]`) : null;
    const contentAttributes = {
        "aria-label": `${label?.textContent.trim() || "Script"} code`,
        "aria-multiline": "true",
        autocapitalize: "off",
        autocorrect: "off",
        spellcheck: "false",
        // (Already focusable as a contenteditable; explicit for accessibility checkers of the scrolling region.)
        tabindex: "0",
    };
    const describedBy = textarea.getAttribute("aria-describedby");
    if (describedBy) {
        contentAttributes["aria-describedby"] = describedBy;
    }

    const view = new EditorView({
        state: EditorState.create({
            doc: textarea.value,
            extensions: [
                ...commonExtensions(),
                history(),
                highlightActiveLine(),
                highlightActiveLineGutter(),
                indentOnInput(),
                indentUnit.of("    "),
                EditorState.tabSize.of(4),
                closeBrackets(),
                editorKeymap(actions),
                EditorView.contentAttributes.of(contentAttributes),
                EditorView.updateListener.of((update) => {
                    if (!update.docChanged || syncing) {
                        return;
                    }
                    syncing = true;
                    try {
                        textarea.value = update.state.doc.toString();
                        textarea.dispatchEvent(new Event("input", { bubbles: true }));
                    } finally {
                        syncing = false;
                    }
                }),
                ...(options.extensions ?? []),
            ],
        }),
    });
    view.dom.classList.add("code-editor");
    view.dom.dataset.testid = "code-editor";

    function setCode(code) {
        const current = view.state.doc.toString();
        if (code === current) {
            return;
        }
        syncing = true;
        try {
            // Its own step in the undo history (Format, a change from the block editor), never merged with typing.
            view.dispatch({ changes: difference(current, code), annotations: isolateHistory.of("full") });
        } finally {
            syncing = false;
        }
    }

    function select(from, to) {
        const length = view.state.doc.length;
        const anchor = Math.min(Math.max(0, from), length);
        const head = Math.min(Math.max(anchor, to), length);
        view.dispatch({ selection: { anchor, head }, effects: EditorView.scrollIntoView(anchor, { y: "center" }) });
        view.focus();
    }

    // The textarea's value changed from outside (the block editor, Format, a test filling it in).
    textarea.addEventListener("input", () => {
        if (!syncing) {
            setCode(textarea.value);
        }
    });
    textarea.addEventListener("code-editor:select", (event) => {
        event.preventDefault();
        select(event.detail.from, event.detail.to);
    });
    // The field's label focuses the editor. (The field itself isn't redirected: a test filling it in focuses it.)
    label?.addEventListener("click", (event) => {
        event.preventDefault();
        view.focus();
    });
    // Problems found (script-check.js sets `aria-invalid` on the field): the editor's border shows it.
    const mirrorInvalid = () => {
        const invalid = textarea.getAttribute("aria-invalid") === "true";
        view.dom.classList.toggle("code-editor-invalid", invalid);
        view.contentDOM.setAttribute("aria-invalid", String(invalid));
    };
    new MutationObserver(mirrorInvalid).observe(textarea, { attributes: true, attributeFilter: ["aria-invalid"] });
    mirrorInvalid();

    textarea.classList.add("code-editor-source");
    textarea.tabIndex = -1;
    textarea.setAttribute("aria-hidden", "true");
    textarea.after(view.dom);
    return { view, setCode, select };
}

// A read-only code view of `container` (`[data-code-viewer]`): its code is the JSON in `[data-code-viewer-source]`
// (or the text of its fallback <pre>), shown instead of the fallback. At most 20 lines show; longer code scrolls.
export function mountCodeViewer(container) {
    const fallback = container.querySelector(".code-viewer-fallback");
    if (!fallback) {
        return null;
    }
    const sourceElement = container.querySelector("[data-code-viewer-source]");
    const source = (sourceElement ? JSON.parse(sourceElement.textContent) : fallback.textContent).replace(/\n$/, "");
    const visibleLines = Math.min(source.split("\n").length, VIEWER_MAX_LINES);
    const view = new EditorView({
        state: EditorState.create({
            doc: source,
            extensions: [
                ...commonExtensions(),
                viewerKeymap(),
                EditorState.readOnly.of(true),
                EditorView.editable.of(false),
                EditorView.contentAttributes.of({
                    "aria-label": fallback.getAttribute("aria-label") ?? "Source code",
                    tabindex: "0",
                }),
            ],
        }),
    });
    view.dom.classList.add("code-viewer-editor");
    view.dom.style.maxHeight = `${visibleLines * lineHeight() + 16 + 2}px`;
    fallback.replaceWith(view.dom);
    return { view };
}
