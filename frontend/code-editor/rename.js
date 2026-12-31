// Rename (F2) in the code editor (#634, #663): renames a name the script declares (a function, constant, store,
// signal, import alias, parameter or variable; a record or enum, a field, a variant or a variant's field) everywhere
// it's used, as the checker resolved it (the analysis of ./assist.js: each occurrence knows its symbol, so a local that
// shadows another name isn't mixed up with it).
//
// The analysis must be of the current code: if the code changed since the last check, the editor asks for a check
// first (`requestCheck`) and renames once it's there. A new name that would clash with another one is refused before
// anything changes (`clashProblem`). Names from libraries and other scripts aren't renamed.
import { StateEffect, StateField } from "@codemirror/state";
import { EditorView, showTooltip } from "@codemirror/view";

import { analysisField, typeHead, VALUE_KINDS } from "./assist.js";
import { keywords, contextualKeywords, literalKeywords, operatorKeywords, namespaces } from "./v3-tokens.js";

const VALUE_NAME = /^_?[a-z][a-z0-9]*(_[a-z0-9]+)*$/;
const CONSTANT_NAME = /^[A-Z][A-Z0-9]*(_[A-Z0-9]+)*$/;
const TYPE_NAME = /^[A-Z][A-Za-z0-9]*$/;
const TYPE_KINDS = new Set(["record", "enum"]);
const MEMBER_KINDS = new Set(["field", "variant", "variant field"]);
const RESERVED = new Set([...keywords, ...literalKeywords, ...operatorKeywords]);
const NAMESPACES = new Set(namespaces);
const CONTEXTUAL = new Set(contextualKeywords);

const openRename = StateEffect.define();
const closeRename = StateEffect.define();

// What the name must look like (spec §2.3), or `null` if `name` is fine for a symbol of `kind`.
export function nameProblem(name, kind) {
    if (TYPE_KINDS.has(kind) || kind === "variant") {
        const what = kind === "variant" ? "Variants" : "Type names";
        return TYPE_NAME.test(name) ? null : `${what} are UpperCamelCase, e.g. ${kind === "variant" ? "SlideIn" : "QuestionEntry"}.`;
    }
    if (kind === "constant") {
        return CONSTANT_NAME.test(name) ? null : "Constants are SCREAMING_SNAKE_CASE, e.g. MAX_POINTS.";
    }
    if (!VALUE_NAME.test(name)) {
        return "Names are snake_case: lowercase letters, digits and _, e.g. total_points.";
    }
    if (RESERVED.has(name)) {
        return `\`${name}\` is a keyword.`;
    }
    if (MEMBER_KINDS.has(kind)) {
        return null; // Fields may use the names of namespaces and contextual keywords.
    }
    if (NAMESPACES.has(name)) {
        return `\`${name}\` is a built-in namespace.`;
    }
    if (CONTEXTUAL.has(name) && kind !== "variable" && kind !== "parameter") {
        return `\`${name}\` is a keyword here.`;
    }
    return null;
}

const within = (scope, pos) => !scope || (scope[0] <= pos && pos <= scope[1]);
// Whether scope `a` lies inside scope `b` (`null`: the whole script).
const inside = (a, b) => Boolean(a) && (!b || (b[0] <= a[0] && a[1] <= b[1]));
const sameScope = (a, b) => (!a && !b) || (a && b && a[0] === b[0] && a[1] === b[1]);
const article = (word) => (/^[aeiou]/.test(word) ? "an" : "a");

// Why renaming the symbol `index` to `name` would clash with another name (spec §4.14), or `null`:
// - types: the script's own and imported types and the built-in ones share one namespace;
// - fields, variants and variants' fields: another one of the same record, enum or variant;
// - values: another name in the same scope, or one that would hide the renamed name where it's used (a local of that
//   name around a use) or that the renamed name would hide (a use of that name inside the renamed local's scope),
//   a free built-in such as `log` used in its scope, or a method of the type of a value it's called on by UFCS.
export function clashProblem(analysis, catalogue, index, name) {
    const symbol = analysis.symbols[index];
    if (TYPE_KINDS.has(symbol.kind)) {
        const taken = analysis.types.has(name) || (catalogue?.builtinTypes ?? []).includes(name);
        return taken ? `There is already a type \`${name}\`.` : null;
    }
    if (MEMBER_KINDS.has(symbol.kind)) {
        return symbol.siblings?.includes(name) ? `There is already ${article(symbol.kind)} ${symbol.kind} \`${name}\` there.` : null;
    }
    const uses = (i) => analysis.occurrences.filter(([, , occurrenceSymbol]) => occurrenceSymbol === i);
    const mine = uses(index);
    for (const [i, other] of analysis.symbols.entries()) {
        if (i === index || other.name !== name || !VALUE_KINDS.has(other.kind)) {
            continue;
        }
        if (sameScope(symbol.scope, other.scope)) {
            return `There is already ${article(other.kind)} ${other.kind} \`${name}\` here.`;
        }
        if (inside(other.scope, symbol.scope) && mine.some(([from]) => within(other.scope, from))) {
            return `The ${other.kind} \`${name}\` would hide \`${symbol.name}\` where it's used.`;
        }
        if (inside(symbol.scope, other.scope) && uses(i).some(([from]) => within(symbol.scope, from))) {
            return `\`${symbol.name}\` would hide the ${other.kind} \`${name}\` where that's used.`;
        }
    }
    const free = (catalogue?.functions ?? []).find((f) => f.namespace === null && f.name === name);
    if (free && analysis.calls.some(([from, , , detail]) => detail === free.text && within(symbol.scope, from))) {
        return `\`${symbol.name}\` would hide the built-in \`${name}\` where that's used.`;
    }
    if (symbol.kind === "function") {
        for (const [, , occurrenceSymbol, extra] of analysis.occurrences) {
            const receiver = occurrenceSymbol === index ? extra?.receiver : null;
            if (receiver && (catalogue?.methods[typeHead(receiver)] ?? []).some((m) => m.name === name)) {
                return `\`${receiver}\` has a method \`${name}\`: calls like \`x.${symbol.name}()\` would call it instead.`;
            }
        }
    }
    return null;
}

// The changes that rename the symbol `index` to `name`. `Entry { user }` is short for `Entry { user: user }`: renaming
// the field or the variable writes it out.
function renameChanges(state, analysis, index, name) {
    const symbol = analysis.symbols[index];
    return analysis.occurrences
        .filter(([, , occurrenceSymbol]) => occurrenceSymbol === index)
        .map(([from, to, , extra]) => {
            if (!extra?.shorthand) {
                return { from, to, insert: name };
            }
            const written = state.sliceDoc(from, to);
            return { from, to, insert: symbol.kind === "field" ? `${name}: ${written}` : `${written}: ${name}` };
        });
}

function renameTooltip(view, { pos, symbolIndex, catalogue }) {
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
        const current = view.state.field(analysisField);
        const problem = nameProblem(name, symbol.kind) ?? clashProblem(current, catalogue, symbolIndex, name);
        if (problem) {
            message.textContent = problem;
            return;
        }
        const changes = renameChanges(view.state, current, symbolIndex, name);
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

// The occurrence at `pos`; in `Entry { user }` the variable rather than the field.
function occurrenceAt(analysis, pos) {
    const found = analysis.occurrences.filter(([from, to]) => from <= pos && pos <= to);
    return found.find(([, , index]) => VALUE_KINDS.has(analysis.symbols[index].kind)) ?? found[0] ?? null;
}

// Names from libraries and other scripts aren't renamed (decided in #663): where `lib.name`, `lib.Type::Variant` or
// `scripts.name` at `pos` is defined, as a message, or `null` for other names.
function definedElsewhere(state, analysis, pos) {
    const line = state.doc.lineAt(pos);
    const offset = pos - line.from;
    for (const match of line.text.matchAll(/[A-Za-z_][A-Za-z0-9_]*/g)) {
        if (offset < match.index || offset > match.index + match[0].length) {
            continue;
        }
        const qualifier = /([a-z_][a-z0-9_]*)\s*\.\s*(?:[A-Z][A-Za-z0-9]*\s*::\s*)?$/.exec(line.text.slice(0, match.index));
        if (!qualifier) {
            return null;
        }
        if (qualifier[1] === "scripts") {
            return `\`${match[0]}\` is another script's name: change it in that script's settings.`;
        }
        const alias = analysis.symbols.find((s) => s.kind === "import alias" && s.name === qualifier[1]);
        if (alias) {
            const library = /^import ([a-z_][a-z0-9_]*)/.exec(alias.detail)?.[1] ?? alias.name;
            return `\`${match[0]}\` is defined in the library \`${library}\`; rename it there.`;
        }
        return null;
    }
    return null;
}

// The F2 command. `getCatalogue()`: the built-ins (for the clash check). `requestCheck()`: runs the live check now; resolves when its analysis is in the editor.
// `tell(message)`: shows a message (a toast).
export function renameCommand({ getCatalogue, requestCheck, tell }) {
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
            const elsewhere = definedElsewhere(view.state, analysis, pos);
            if (elsewhere) {
                tell(elsewhere);
                return;
            }
            tell(
                "Put the cursor on a name the script declares (a function, constant, store, signal, parameter, variable, record, enum, field or variant) to rename it.",
            );
            return;
        }
        view.dispatch({ effects: openRename.of({ pos: occurrence[0], symbolIndex: occurrence[2], catalogue: getCatalogue() }) });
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
