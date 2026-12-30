// The look of the code editor (#634): the site's design tokens (frontend/styles/tokens.css), so it follows the light
// and dark theme by itself (the tokens switch with `data-theme`).
import { HighlightStyle, syntaxHighlighting } from "@codemirror/language";
import { EditorView } from "@codemirror/view";
import { tags } from "@lezer/highlight";

export const editorTheme = EditorView.theme({
    "&": {
        backgroundColor: "var(--cb-background)",
        color: "var(--cb-fg)",
        fontSize: "var(--text-small)",
    },
    // (Set here: CodeMirror's own focus outline would win over the site's CSS.)
    "&.cm-focused": { outline: "2px solid var(--cb-focus)", outlineOffset: "0" },
    ".cm-scroller": {
        fontFamily: "var(--font-mono)",
        lineHeight: "20px",
        scrollbarWidth: "thin",
        scrollbarColor: "var(--cb-divider) transparent",
    },
    ".cm-content": { padding: "8px 0", caretColor: "var(--cb-fg)" },
    ".cm-line": { padding: "0 12px 0 6px" },
    ".cm-cursor, .cm-dropCursor": { borderLeftColor: "var(--cb-fg)" },
    // The cursor blinks forever, also when CodeMirror's inline animation styles apply before the focus does (else a
    // one-time animation would turn endless on focus: waiting for animations to finish, e.g. in tests, never ends).
    ".cm-cursorLayer": { animationIterationCount: "infinite" },
    ".cm-gutters": {
        backgroundColor: "var(--cb-background)",
        color: "var(--cb-fg-muted)",
        border: "none",
        borderRight: "1px solid var(--cb-divider)",
    },
    ".cm-lineNumbers .cm-gutterElement": { padding: "0 8px 0 10px", minWidth: "32px" },
    ".cm-activeLine": { backgroundColor: "color-mix(in srgb, var(--cb-raised) 55%, transparent)" },
    ".cm-activeLineGutter": { backgroundColor: "transparent", color: "var(--cb-fg)" },
    ".cm-selectionBackground, &.cm-focused > .cm-scroller > .cm-selectionLayer .cm-selectionBackground, ::selection": {
        backgroundColor: "color-mix(in srgb, var(--cb-accent) 30%, transparent) !important",
    },
    ".cm-selectionMatch": { backgroundColor: "color-mix(in srgb, var(--cb-accent) 16%, transparent)" },
    "&.cm-focused .cm-matchingBracket": {
        backgroundColor: "color-mix(in srgb, var(--cb-accent) 22%, transparent)",
        outline: "1px solid color-mix(in srgb, var(--cb-accent) 60%, transparent)",
    },
    "&.cm-focused .cm-nonmatchingBracket": { backgroundColor: "var(--cb-danger-surface)" },
    ".cm-searchMatch": {
        backgroundColor: "color-mix(in srgb, var(--cb-warning) 25%, transparent)",
        outline: "1px solid color-mix(in srgb, var(--cb-warning) 60%, transparent)",
    },
    ".cm-searchMatch.cm-searchMatch-selected": { backgroundColor: "color-mix(in srgb, var(--cb-warning) 45%, transparent)" },
    // The find panel: the site's fields and buttons.
    ".cm-panels": { backgroundColor: "var(--cb-surface)", color: "var(--cb-fg)" },
    ".cm-panels.cm-panels-top": { borderBottom: "1px solid var(--cb-divider)" },
    ".cm-panels.cm-panels-bottom": { borderTop: "1px solid var(--cb-divider)" },
    ".cm-panel.cm-search": { padding: "8px 36px 8px 8px", fontFamily: "var(--font-sans)", fontSize: "var(--text-small)" },
    ".cm-panel.cm-search input, .cm-panel.cm-search button, .cm-panel.cm-search label": {
        margin: "2px 4px 2px 0",
        fontSize: "var(--text-small)",
    },
    ".cm-panel.cm-search [name=close]": { color: "var(--cb-fg-muted)", fontSize: "20px", padding: "0 8px" },
    ".cm-textfield": {
        minHeight: "32px",
        padding: "4px 8px",
        border: "1px solid var(--cb-border)",
        borderRadius: "var(--radius-sm)",
        backgroundColor: "var(--cb-background)",
        color: "var(--cb-fg)",
    },
    ".cm-textfield:focus-visible": { outline: "2px solid var(--cb-focus)", outlineOffset: "0" },
    ".cm-button": {
        minHeight: "32px",
        padding: "4px 10px",
        border: "1px solid var(--cb-border)",
        borderRadius: "var(--radius-sm)",
        backgroundImage: "none",
        backgroundColor: "var(--cb-raised)",
        color: "var(--cb-fg)",
    },
    ".cm-button:focus-visible": { outline: "2px solid var(--cb-focus)", outlineOffset: "0" },
    // Tooltips (problems, completion, hover help).
    ".cm-tooltip": {
        border: "1px solid var(--cb-divider)",
        borderRadius: "var(--radius-sm)",
        backgroundColor: "var(--cb-raised)",
        color: "var(--cb-fg)",
        fontFamily: "var(--font-sans)",
        fontSize: "var(--text-small)",
        maxWidth: "min(36rem, calc(100vw - 24px))",
    },
    // Problems of the live check: a wavy underline (a point marker where a problem has no width), a gutter marker,
    // and the message with its fix in a tooltip.
    ".cm-lintRange-error": {
        backgroundImage: "none",
        textDecoration: "underline wavy var(--cb-danger)",
        textDecorationSkipInk: "none",
        textUnderlineOffset: "3px",
    },
    ".cm-lintPoint-error:after": { borderBottomColor: "var(--cb-danger)" },
    ".cm-gutter-lint": { width: "12px" },
    ".cm-gutter-lint .cm-gutterElement": { padding: "0 0 0 4px" },
    ".cm-lint-marker": { width: "8px", height: "8px", marginTop: "6px" },
    ".cm-lint-marker-error": { content: "none", borderRadius: "50%", backgroundColor: "var(--cb-danger)" },
    ".cm-tooltip-lint": { padding: "0" },
    ".cm-diagnostic": { padding: "6px 10px", whiteSpace: "pre-line" },
    ".cm-diagnostic-error": { borderLeft: "4px solid var(--cb-danger)" },
    ".cm-diagnosticAction": {
        display: "block",
        marginTop: "6px",
        marginLeft: "0",
        padding: "2px 10px",
        border: "1px solid var(--cb-border)",
        borderRadius: "var(--radius-sm)",
        backgroundColor: "var(--cb-surface)",
        color: "var(--cb-fg)",
        font: "inherit",
    },
    ".cm-diagnosticAction:focus-visible": { outline: "2px solid var(--cb-focus)" },
    // Completion: the list, the selected option, each option's kind and detail.
    ".cm-tooltip.cm-tooltip-autocomplete > ul": { fontFamily: "var(--font-mono)", maxHeight: "16em" },
    ".cm-tooltip.cm-tooltip-autocomplete > ul > li": { padding: "2px 8px", lineHeight: "20px" },
    ".cm-tooltip-autocomplete ul li[aria-selected]": {
        backgroundColor: "color-mix(in srgb, var(--cb-accent) 28%, transparent)",
        color: "var(--cb-fg)",
    },
    ".cm-completionMatchedText": { textDecoration: "none", color: "var(--cb-accent)", fontWeight: "600" },
    ".cm-completionDetail": { marginLeft: "12px", color: "var(--cb-fg-muted)", fontStyle: "normal" },
    ".cm-completionIcon": { color: "var(--cb-fg-muted)", opacity: "1" },
    // Hover help: the signature or type, then notes.
    ".cm-hover-help": {
        display: "flex",
        flexDirection: "column",
        gap: "4px",
        padding: "6px 10px",
        maxWidth: "min(32rem, calc(100vw - 2rem))",
    },
    ".cm-hover-help code": { fontFamily: "var(--font-mono)", whiteSpace: "pre-wrap", overflowWrap: "anywhere" },
    ".cm-hover-help p": { margin: "0", color: "var(--cb-fg-secondary)" },
    ".cm-hover-help p code": { color: "var(--cb-fg)" },
    ".cm-hover-help .cm-hover-example": {
        margin: "0",
        fontFamily: "var(--font-mono)",
        whiteSpace: "pre-wrap",
        overflowWrap: "anywhere",
        color: "var(--cb-fg)",
    },
    ".cm-tooltip.cm-completionInfo": { padding: "0" },
    // Phones: 16px text, so iOS doesn't zoom in when the editor gets the focus.
    "@media (max-width: 40rem)": {
        "&": { fontSize: "16px" },
        ".cm-scroller": { lineHeight: "24px" },
    },
});

// The colours of the tokens: one hue per kind, from the semantic tokens (readable on both themes' backgrounds).
export const highlightStyle = HighlightStyle.define([
    { tag: [tags.controlKeyword, tags.definitionKeyword, tags.keyword, tags.operatorKeyword], color: "var(--cb-accent)" },
    { tag: [tags.string], color: "var(--cb-success)" },
    { tag: [tags.escape, tags.special(tags.brace), tags.special(tags.operator)], color: "var(--cb-accent-hover)" },
    { tag: [tags.number, tags.unit, tags.bool, tags.null], color: "var(--cb-warning)" },
    { tag: [tags.constant(tags.variableName)], color: "var(--cb-warning)" },
    { tag: [tags.typeName], color: "var(--cb-info)" },
    { tag: [tags.namespace], color: "var(--cb-info)", fontStyle: "italic" },
    { tag: [tags.lineComment, tags.blockComment], color: "var(--cb-fg-muted)", fontStyle: "italic" },
    { tag: [tags.function(tags.variableName), tags.function(tags.propertyName)], color: "var(--cb-fg)", fontWeight: "600" },
    { tag: [tags.definition(tags.function(tags.variableName))], color: "var(--cb-fg)", fontWeight: "700" },
    { tag: [tags.operator, tags.derefOperator, tags.punctuation, tags.separator], color: "var(--cb-fg-secondary)" },
    { tag: [tags.invalid], color: "var(--cb-danger)", textDecoration: "underline wavy" },
    // (A class of its own, so names are elements: for hover help and tests.)
    { tag: [tags.variableName, tags.propertyName], color: "var(--cb-fg)" },
]);

export const v3Highlighting = syntaxHighlighting(highlightStyle);
