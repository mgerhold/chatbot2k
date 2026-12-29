// Rename (F2) in the code editor (#634): renames a name the script declares (a function, constant, store, signal,
// import alias, parameter or variable) everywhere it's used, as the checker resolved it (the analysis of
// ./assist.js: each occurrence knows its symbol, so a local that shadows another name isn't mixed up with it).
//
// The analysis must be of the current code: if the code changed since the last check, the editor asks for a check
// first (`requestCheck`) and renames once it's there. Records, enums, their fields and variants aren't renamed yet.
import { StateEffect, StateField } from "@codemirror/state";
import { EditorView, showTooltip } from "@codemirror/view";

import { analysisField } from "./assist.js";
import { keywords, contextualKeywords, literalKeywords, operatorKeywords, namespaces } from "./v3-tokens.js";

const VALUE_NAME = /^_?[a-z][a-z0-9]*(_[a-z0-9]+)*$/;
const CONSTANT_NAME = /^[A-Z][A-Z0-9]*(_[A-Z0-9]+)*$/;
const RESERVED = new Set([...keywords, ...literalKeywords, ...operatorKeywords]);
const NAMESPACES = new Set(namespaces);
const CONTEXTUAL = new Set(contextualKeywords);

const openRename = StateEffect.define();
const closeRename = StateEffect.define();

// What the name must look like (spec §2.3), or `null` if `name` is fine for a symbol of `kind`.
export function nameProblem(name, kind) {
    if (kind === "constant") {
        return CONSTANT_NAME.test(name) ? null : "Constants are SCREAMING_SNAKE_CASE, e.g. MAX_POINTS.";
    }
    if (!VALUE_NAME.test(name)) {
        return "Names are snake_case: lowercase letters, digits and _, e.g. total_points.";
    }
    if (RESERVED.has(name)) {
        return `\`${name}\` is a keyword.`;
    }
    if (NAMESPACES.has(name)) {
        return `\`${name}\` is a built-in namespace.`;
    }
    if (CONTEXTUAL.has(name) && kind !== "variable" && kind !== "parameter") {
        return `\`${name}\` is a keyword here.`;
    }
    return null;
}

function renameTooltip(view, { pos, symbolIndex }) {
    const analysis = view.state.field(analysisField);
    const symbol = analysis.symbols[symbolIndex];
    const dom = document.createElement("form");
    dom.className = "cm-rename";
    const label = document.createElement("label");
    label.textContent = `Rename ${symbol.kind} ${symbol.name}`;
    const input = document.createElement("input");
    input.className = "cm-textfield";
    input.value = symbol.name;
    input.setAttribute("autocomplete", "off");
    input.setAttribute("autocapitalize", "off");
    input.spellcheck = false;
    label.append(input);
    const message = document.createElement("p");
    message.className = "cm-rename-message";
    message.setAttribute("role", "alert");
    dom.append(label, message);

    const close = () => {
        view.dispatch({ effects: closeRename.of(null) });
        view.focus();
    };
    dom.addEventListener("submit", (event) => {
        event.preventDefault();
        const name = input.value.trim();
        if (name === symbol.name) {
            close();
            return;
        }
        const problem = nameProblem(name, symbol.kind);
        if (problem) {
            message.textContent = problem;
            return;
        }
        const current = view.state.field(analysisField);
        const changes = current.occurrences
            .filter(([, , index]) => index === symbolIndex)
            .map(([from, to]) => ({ from, to, insert: name }));
        view.dispatch({ changes, effects: closeRename.of(null), userEvent: "rename" });
        view.focus();
    });
    input.addEventListener("keydown", (event) => {
        if (event.key === "Escape") {
            event.preventDefault();
            close();
        }
    });
    input.addEventListener("blur", () => {
        // Clicking elsewhere cancels (not the form's own parts).
        setTimeout(() => {
            if (!dom.contains(document.activeElement)) {
                view.dispatch({ effects: closeRename.of(null) });
            }
        }, 0);
    });
    return {
        dom,
        mount() {
            input.focus();
            input.select();
        },
    };
}

const renameField = StateField.define({
    create: () => null,
    update(value, transaction) {
        for (const effect of transaction.effects) {
            if (effect.is(openRename)) {
                return effect.value;
            }
            if (effect.is(closeRename)) {
                return null;
            }
        }
        if (value && transaction.docChanged) {
            return null; // The code changed: the occurrences may be out of date.
        }
        return value;
    },
    provide: (field) =>
        showTooltip.compute([field], (state) => {
            const value = state.field(field);
            if (!value) {
                return null;
            }
            return { pos: value.pos, above: false, create: (view) => renameTooltip(view, value) };
        }),
});

function occurrenceAt(analysis, pos) {
    return analysis.occurrences.find(([from, to]) => from <= pos && pos <= to) ?? null;
}

// The F2 command. `requestCheck()`: runs the live check now; resolves when its analysis is in the editor.
// `tell(message)`: shows a message (a toast).
export function renameCommand({ requestCheck, tell }) {
    return async (view) => {
        let analysis = view.state.field(analysisField, false);
        const pos = view.state.selection.main.head;
        if (!analysis?.fresh) {
            await requestCheck();
            analysis = view.state.field(analysisField, false);
            if (!analysis?.fresh || view.state.selection.main.head !== pos) {
                tell("The code can't be checked right now (fix the syntax errors first), so names can't be renamed.");
                return;
            }
        }
        const occurrence = occurrenceAt(analysis, pos);
        if (!occurrence) {
            tell("Put the cursor on a name the script declares (a function, constant, store, signal, parameter or variable) to rename it.");
            return;
        }
        view.dispatch({ effects: openRename.of({ pos: occurrence[0], symbolIndex: occurrence[2] }) });
    };
}

export const renameExtension = [
    renameField,
    EditorView.baseTheme({
        ".cm-rename": { display: "flex", flexDirection: "column", gap: "6px", padding: "8px" },
        ".cm-rename label": { display: "flex", flexDirection: "column", gap: "4px" },
        ".cm-rename-message:empty": { display: "none" },
        ".cm-rename-message": { color: "var(--cb-danger)", maxWidth: "20rem" },
    }),
];
