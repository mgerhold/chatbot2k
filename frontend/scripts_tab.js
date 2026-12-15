// Read-only code viewers for the Scripts section of the public page (templates/partials/script_card.html).
// Built separately (static/js/scripts_tab.bundle.js) and only loaded there, because CodeMirror is large.
//
// Each `[data-code-viewer]` contains the source as JSON (`[data-code-viewer-source]`) and a plain <pre> that is shown
// until (or if) CodeMirror loads. Cards replaced by htmx (after "Refresh") get a new viewer via `htmx:load`.
import { EditorState } from "@codemirror/state";
import {
    EditorView,
    keymap,
    highlightSpecialChars,
    drawSelection,
    lineNumbers,
} from "@codemirror/view";
import { defaultKeymap } from "@codemirror/commands";
import { searchKeymap, highlightSelectionMatches } from "@codemirror/search";
import { foldGutter, syntaxHighlighting, bracketMatching, foldKeymap } from "@codemirror/language";
import { oneDarkHighlightStyle } from "@codemirror/theme-one-dark";
import { javascript } from "@codemirror/lang-javascript";

const MAX_VISIBLE_LINES = 20;

// Colours from the design tokens (frontend/styles/tokens.css), so the viewer looks like the rest of the page.
const theme = EditorView.theme(
    {
        "&": {
            backgroundColor: "var(--cb-background)",
            color: "var(--cb-fg)",
            fontSize: "var(--text-small)",
            borderRadius: "var(--radius-sm)",
        },
        "&.cm-focused": { outline: "2px solid var(--cb-focus)", outlineOffset: "2px" },
        // A thin scrollbar in the theme's colours (browsers otherwise draw a thick grey bar below long lines).
        ".cm-scroller": {
            fontFamily: "var(--font-mono)",
            lineHeight: "20px",
            scrollbarWidth: "thin",
            scrollbarColor: "var(--cb-divider) transparent",
        },
        ".cm-content": { padding: "12px 0" },
        ".cm-gutters": {
            backgroundColor: "var(--cb-background)",
            color: "var(--cb-fg-muted)",
            border: "none",
        },
        ".cm-selectionBackground, &.cm-focused .cm-selectionBackground": {
            backgroundColor: "color-mix(in srgb, var(--cb-accent) 30%, transparent)",
        },
        ".cm-selectionMatch": { backgroundColor: "color-mix(in srgb, var(--cb-accent) 18%, transparent)" },
    },
    { dark: true },
);

function createViewer(container) {
    if (container.dataset.viewerReady) {
        return;
    }
    const sourceElement = container.querySelector("[data-code-viewer-source]");
    const fallback = container.querySelector(".code-viewer-fallback");
    if (!sourceElement || !fallback) {
        return;
    }
    container.dataset.viewerReady = "";

    // A trailing newline would show as an extra, empty line.
    const source = JSON.parse(sourceElement.textContent).replace(/\n$/, "");
    const visibleLines = Math.min(source.split("\n").length, MAX_VISIBLE_LINES);
    const view = new EditorView({
        state: EditorState.create({
            doc: source,
            extensions: [
                lineNumbers(),
                foldGutter(),
                highlightSpecialChars(),
                drawSelection(),
                syntaxHighlighting(oneDarkHighlightStyle),
                bracketMatching(),
                highlightSelectionMatches(),
                keymap.of([...defaultKeymap, ...searchKeymap, ...foldKeymap]),
                javascript(),
                theme,
                EditorState.readOnly.of(true),
                EditorView.editable.of(false),
                EditorView.contentAttributes.of({
                    "aria-label": fallback.getAttribute("aria-label") ?? "Source code",
                    tabindex: "0",
                }),
            ],
        }),
    });
    // At most 20 lines are shown; longer scripts scroll inside the viewer.
    view.dom.style.maxHeight = `${visibleLines * 20 + 24}px`;
    view.scrollDOM.style.overflow = "auto";
    fallback.replaceWith(view.dom);
}

function initViewers(root) {
    for (const container of root.querySelectorAll("[data-code-viewer]")) {
        createViewer(container);
    }
}

initViewers(document);
document.addEventListener("htmx:load", (event) => initViewers(event.target));
