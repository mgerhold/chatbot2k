// The code editor of the scripting language (#634), built on CodeMirror 6: the script editors' code field and the
// read-only code views. A separate bundle (static/js/code_editor.bundle.js), loaded only where code is shown
// (frontend/components/code-editor.js), because CodeMirror is large.
//
// The editor enhances a <textarea> (`mountCodeEditor`): the textarea stays the form's field (hidden, but kept in sync
// both ways), so saving, the live check (script-check.js), the block editor and the unsaved-changes guard work with
// it as before: whoever sets its value dispatches an `input` event, and the editor takes the new code. The editor
// listens for `code-editor:select` (detail: `{ from, to }`, UTF-16 offsets) on the textarea to select a range, and
// for `script-check:result` (the live check's result, frontend/components/script-check.js) to show the problems in
// the code: underlined, with the message on hover (on phones: on a tap, ./code-editor/tap-diagnostics.js) and the
// suggestion as a fix; its analysis feeds completion and hover help (./code-editor/assist.js, with the built-ins from `data-catalogue-url`) and rename (F2,
// ./code-editor/rename.js; it asks for a check with `script-check:run` if the code changed since the last one).
import { closeBrackets, startCompletion } from "@codemirror/autocomplete";
import { history, isolateHistory } from "@codemirror/commands";
import { bracketMatching, indentOnInput, indentUnit } from "@codemirror/language";
import { lintGutter, setDiagnostics } from "@codemirror/lint";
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

import { analysisEffect, assist, hoverHelp } from "./code-editor/assist.js";
import { editorKeymap, viewerKeymap } from "./code-editor/keymap.js";
import { v3 } from "./code-editor/language.js";
import { difference, positionIndex } from "./code-editor/positions.js";
import { renameCommand, renameExtension } from "./code-editor/rename.js";
import { tapDiagnostics } from "./code-editor/tap-diagnostics.js";
import { editorTheme, v3Highlighting } from "./code-editor/theme.js";

const VIEWER_MAX_LINES = 20;
// How long rename waits for the live check of the current code.
const CHECK_TIMEOUT_MS = 8000;

// The catalogue of built-ins (one request per page, shared by the editors).
const catalogues = new Map();

function loadCatalogue(url) {
    if (!catalogues.has(url)) {
        const entry = { value: null };
        entry.promise = fetch(url)
            .then((response) => (response.ok ? response.json() : null))
            .then((value) => {
                entry.value = value;
            })
            .catch(() => {});
        catalogues.set(url, entry);
    }
    return catalogues.get(url);
}
// The line height of the theme (frontend/code-editor/theme.js): larger on phones.
const lineHeight = () => (matchMedia("(max-width: 40rem)").matches ? 24 : 20);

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

    const catalogue = textarea.dataset.catalogueUrl ? loadCatalogue(textarea.dataset.catalogueUrl) : null;
    const actions = {
        save: () => form?.requestSubmit(),
        format: () => form?.querySelector("[data-script-format]")?.click(),
        complete: (target) => startCompletion(target),
        rename: catalogue
            ? renameCommand({
                  getCatalogue: () => catalogue.value,
                  requestCheck: () => requestCheck(),
                  tell: (message) => window.chatbot2k?.showToast({ kind: "info", message }),
              })
            : undefined,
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
                lintGutter(),
                tapDiagnostics,
                ...(catalogue ? [assist(() => catalogue.value), renameExtension] : []),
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

    // The live check's problems, if they belong to the current code (a check of older code is followed by another
    // one; until then the problems shown move along with the edits).
    function showCheckResult(result) {
        if (catalogue && result.analysis) {
            view.dispatch({ effects: analysisEffect(view.state, result.analysis, result.text) });
        }
        if (result.text !== view.state.doc.toString()) {
            return;
        }
        const index = positionIndex(result.text);
        const length = view.state.doc.length;
        const diagnostics = result.diagnostics.map((problem) => {
            const from = Math.min(index(problem.line, problem.column), length);
            const to = Math.min(Math.max(from, index(problem.endLine, problem.endColumn)), length);
            const actions =
                problem.suggestion === null
                    ? []
                    : [
                          {
                              name: problem.suggestion ? `Replace with ${problem.suggestion}` : "Remove",
                              apply: (target, start, end) =>
                                  target.dispatch({ changes: { from: start, to: end, insert: problem.suggestion } }),
                          },
                      ];
            return { from, to, severity: "error", message: problem.message, actions };
        });
        view.dispatch(setDiagnostics(view.state, diagnostics));
    }

    // Runs the live check now; resolves when its result for the current code is in (or after a while).
    function requestCheck() {
        return new Promise((resolve) => {
            const done = () => {
                clearTimeout(timer);
                textarea.removeEventListener("script-check:result", listener);
                resolve();
            };
            const listener = (event) => {
                if (event.detail.text === view.state.doc.toString()) {
                    done();
                }
            };
            const timer = setTimeout(done, CHECK_TIMEOUT_MS);
            textarea.addEventListener("script-check:result", listener);
            textarea.dispatchEvent(new Event("script-check:run"));
        });
    }

    // The textarea's value changed from outside (the block editor, Format, a test filling it in).
    textarea.addEventListener("input", () => {
        if (!syncing) {
            setCode(textarea.value);
        }
    });
    textarea.addEventListener("script-check:result", (event) => showCheckResult(event.detail));
    if (textarea.scriptCheckResult) {
        showCheckResult(textarea.scriptCheckResult);
    }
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

// The analysis of read-only code for its hover help (#697): the live check of the script editors (with the view's
// `data-check-url`, `data-triggers`, `data-script-name`) answers with it in `script[data-script-analysis]`.
async function loadAnalysis(container, source) {
    const body = new FormData();
    body.append("source_code", source);
    body.append("script_name", container.dataset.scriptName ?? "");
    for (const trigger of (container.dataset.triggers ?? "").split(",").filter(Boolean)) {
        body.append("triggers", trigger);
    }
    const response = await fetch(container.dataset.checkUrl, { method: "POST", body });
    if (!response.ok) {
        return null;
    }
    const html = new DOMParser().parseFromString(await response.text(), "text/html");
    const analysis = html.querySelector("script[data-script-analysis]");
    return analysis ? JSON.parse(analysis.textContent) : null;
}

// A read-only code view of `container` (`[data-code-viewer]`): its code is the JSON in `[data-code-viewer-source]`
// (or the text of its fallback <pre>), shown instead of the fallback. At most 20 lines show (`data-code-viewer-lines`:
// another number); longer code scrolls. With `data-catalogue-url` (and `data-check-url`) it has the hover help.
export function mountCodeViewer(container) {
    const fallback = container.querySelector(".code-viewer-fallback");
    if (!fallback) {
        return null;
    }
    const sourceElement = container.querySelector("[data-code-viewer-source]");
    const source = (sourceElement ? JSON.parse(sourceElement.textContent) : fallback.textContent).replace(/\n$/, "");
    const maxLines = Number(container.dataset.codeViewerLines) || VIEWER_MAX_LINES;
    const visibleLines = Math.min(source.split("\n").length, maxLines);
    // The hover help (#697), where the view says where the built-ins and the analysis come from.
    const catalogue = container.dataset.catalogueUrl ? loadCatalogue(container.dataset.catalogueUrl) : null;
    const view = new EditorView({
        state: EditorState.create({
            doc: source,
            extensions: [
                ...commonExtensions(),
                ...(catalogue ? [hoverHelp(() => catalogue.value)] : []),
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
    if (catalogue && container.dataset.checkUrl) {
        loadAnalysis(container, source)
            .then((data) => {
                if (data) {
                    view.dispatch({ effects: analysisEffect(view.state, data, source) });
                }
            })
            .catch(() => {});
    }
    return { view };
}
