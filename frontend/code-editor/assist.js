// Completion and hover help of the code editor (#634), fed by the live check (frontend/components/script-check.js):
// with each check, the server analyzes the code (src/chatbot2k/scripting/assist.py: its names with their scopes and
// types, the types of expressions, what each call calls, the records and enums) and the editor keeps the latest
// analysis, mapped through the edits made since (code that doesn't parse can't be analyzed: the last analysis that
// worked is used then). The built-ins (namespaces, functions, methods with their signatures) come once from the
// catalogue (`data-catalogue-url`).
//
// Completion offers, depending on what's before the cursor:
// - `namespace.`: the namespace's functions; `alias.` (an import): the library's exported names;
// - `value.` / `value?.`: the fields of its record type and the methods of its type;
// - `Enum::`: the enum's variants;
// - in a string literal that is an argument of a name type (`Asset`, `Clip`, `Template`, `Layer`): the names that
//   exist; assets by their names, inserting their IDs (#704: scripts refer to assets by ID, e.g. `sound.play("…")`);
// - elsewhere: the names in scope at the cursor, the namespaces, free built-ins, types and keywords.
// Built-ins come with their descriptions (src/chatbot2k/scripting/catalogue/descriptions.py, #663): beside the
// completion list, and in the hover help with their flags, where they may be called and an example.
import { autocompletion, closeCompletion, startCompletion, acceptCompletion, moveCompletionSelection } from "@codemirror/autocomplete";
import { syntaxTree } from "@codemirror/language";
import { ChangeSet, Prec, StateEffect, StateField } from "@codemirror/state";
import { hoverTooltip, keymap } from "@codemirror/view";

import { difference, positionIndex } from "./positions.js";

// --- The analysis, kept in the editor's state ---

export const setAnalysis = StateEffect.define();

// The server's analysis (positions as `[line, column]` of `text`) as offsets into `text`.
function fromServer(data, text) {
    const index = positionIndex(text);
    const span = ([line, column, endLine, endColumn]) => [index(line, column), index(endLine, endColumn)];
    return {
        symbols: data.symbols.map((symbol) => ({
            ...symbol,
            scope: symbol.scope ? span(symbol.scope) : null,
        })),
        // `extra` (optional): `{ shorthand }` for `Entry { user }`, `{ receiver }` (its type) for `x.f()` by UFCS.
        occurrences: data.occurrences.map(([l, c, el, ec, symbol, extra]) => [...span([l, c, el, ec]), symbol, extra ?? null]),
        expressions: data.expressions.map(([l, c, el, ec, type]) => [...span([l, c, el, ec]), type]),
        calls: data.calls.map(([l, c, el, ec, kind, detail]) => [...span([l, c, el, ec]), kind, detail]),
        types: new Map(data.types.map((type) => [type.name, type])),
        libraries: data.libraries ?? {},
        scripts: data.scripts ?? [],
        names: data.names ?? {},
        // `{ id, name, kind }` of each asset (#704).
        assets: data.assets ?? [],
        fresh: true,
    };
}

function mapAnalysis(analysis, changes) {
    const range = (from, to) => [changes.mapPos(from, 1), changes.mapPos(to, -1)];
    return {
        ...analysis,
        symbols: analysis.symbols.map((symbol) => ({
            ...symbol,
            scope: symbol.scope ? [changes.mapPos(symbol.scope[0], -1), changes.mapPos(symbol.scope[1], 1)] : null,
        })),
        occurrences: analysis.occurrences.map(([from, to, symbol, extra]) => [...range(from, to), symbol, extra]),
        expressions: analysis.expressions.map(([from, to, type]) => [changes.mapPos(from, 1), changes.mapPos(to, -1), type]),
        calls: analysis.calls.map(([from, to, kind, detail]) => [...range(from, to), kind, detail]),
        fresh: false,
    };
}

export const analysisField = StateField.define({
    create: () => null,
    update(value, transaction) {
        for (const effect of transaction.effects) {
            if (effect.is(setAnalysis)) {
                return effect.value;
            }
        }
        return value && transaction.docChanged ? mapAnalysis(value, transaction.changes) : value;
    },
});

// The analysis `data` of the code `text` (what was checked), for the editor's current code.
export function analysisEffect(state, data, text) {
    let analysis = fromServer(data, text);
    const current = state.doc.toString();
    if (current !== text) {
        // The changes from the analyzed code to the current one (`state.changes` would take them as changes of the
        // current document).
        analysis = mapAnalysis(analysis, ChangeSet.of(difference(text, current), text.length));
    }
    return setAnalysis.of(analysis);
}

// --- Types and members ---

const NAMESPACE_KIND = "namespace";

// The name of a type's methods (catalogue.methods) and its record or enum name.
function typeHead(type) {
    if (!type) {
        return null;
    }
    if (type.endsWith("?")) {
        return "Option";
    }
    const generic = /^([A-Za-z_.]+)</.exec(type);
    return generic ? generic[1] : type;
}

function members(catalogue, analysis, type, optional) {
    let receiver = type;
    if (optional && receiver?.endsWith("?")) {
        receiver = receiver.slice(0, -1);
    }
    const head = typeHead(receiver);
    const options = [];
    const declared = analysis?.types.get(head);
    if (declared?.kind === "record") {
        for (const field of declared.fields) {
            options.push({ label: field.name, type: "property", detail: field.type });
        }
    }
    for (const method of catalogue?.methods[head] ?? []) {
        options.push({ label: method.name, type: "method", detail: method.text, apply: `${method.name}(`, info: docInfo(method) });
    }
    return options;
}

// --- Completion ---

const KEYWORD_OPTIONS = (catalogue) => (catalogue?.keywords ?? []).map((word) => ({ label: word, type: "keyword" }));
const SYMBOL_TYPES = {
    function: "function",
    constant: "constant",
    store: "variable",
    signal: "variable",
    "import alias": NAMESPACE_KIND,
    parameter: "variable",
    variable: "variable",
};

// The kinds of symbols that are values (the others are the script's types, their fields and variants).
export const VALUE_KINDS = new Set(Object.keys(SYMBOL_TYPES));

// The names visible at `pos`: top-level names everywhere, locals inside their scope (the innermost wins).
function namesInScope(analysis, pos) {
    const found = new Map();
    for (const symbol of analysis?.symbols ?? []) {
        if (!VALUE_KINDS.has(symbol.kind)) {
            continue;
        }
        if (symbol.scope && !(symbol.scope[0] <= pos && pos <= symbol.scope[1])) {
            continue;
        }
        const size = symbol.scope ? symbol.scope[1] - symbol.scope[0] : Infinity;
        const earlier = found.get(symbol.name);
        if (!earlier || size < earlier.size) {
            found.set(symbol.name, { symbol, size });
        }
    }
    return [...found.values()].map(({ symbol }) => ({
        label: symbol.name,
        type: SYMBOL_TYPES[symbol.kind] ?? "variable",
        detail: symbol.detail,
        boost: symbol.scope ? 2 : 1,
    }));
}

function namespaceOptions(catalogue, namespace) {
    return (catalogue?.functions ?? [])
        .filter((f) => f.namespace === namespace && f.available)
        .map((f) => ({ label: f.name, type: "function", detail: f.text, apply: `${f.name}(`, info: docInfo(f) }));
}

// The call around `pos` (its callee as written, e.g. `overlay.show_image`, and the argument's index), if `pos` is
// inside an argument list: scans back over balanced brackets and strings on the text before it.
function enclosingCall(text) {
    let depth = 0;
    let argument = 0;
    for (let i = text.length - 1; i >= 0; i -= 1) {
        const char = text[i];
        if (char === ")" || char === "]" || char === "}") {
            depth += 1;
        } else if (char === "(" || char === "[" || char === "{") {
            if (depth === 0) {
                if (char !== "(") {
                    return null;
                }
                const callee = /([A-Za-z_][A-Za-z0-9_]*(?:\s*\.\s*[A-Za-z_][A-Za-z0-9_]*)*)\s*$/.exec(text.slice(0, i));
                return callee ? { callee: callee[1].replace(/\s+/g, ""), argument } : null;
            }
            depth -= 1;
        } else if (char === "," && depth === 0) {
            argument += 1;
        } else if (char === ";" && depth === 0) {
            return null;
        }
    }
    return null;
}

function nameLiteralOptions(catalogue, analysis, textBefore) {
    const call = enclosingCall(textBefore);
    if (!call) {
        return null;
    }
    const parts = call.callee.split(".");
    let parameters = null;
    if (parts.length === 2) {
        parameters = catalogue?.functions.find((f) => f.namespace === parts[0] && f.name === parts[1])?.parameters;
    }
    if (!parameters) {
        // A method (`x.m("…")`): any method of that name with a name type there.
        const name = parts[parts.length - 1];
        for (const methods of Object.values(catalogue?.methods ?? {})) {
            const method = methods.find((m) => m.name === name);
            if (method) {
                parameters = method.parameters;
                break;
            }
        }
    }
    const type = parameters?.[call.argument]?.type?.replace(/\?$/, "");
    if (!type || !(catalogue?.nameTypes ?? []).includes(type)) {
        return null;
    }
    if (type === "Asset") {
        // Offered by name, inserted as the ID (#704).
        return (analysis?.assets ?? []).map((asset) => ({
            label: asset.name,
            type: "text",
            detail: `${asset.kind} · ${asset.id}`,
            apply: asset.id,
        }));
    }
    return (analysis?.names[type] ?? []).map((name) => ({ label: name, type: "text", detail: type }));
}

// An asset ID in a string literal at `offset` of `text` (a line): `[from, to, id]` (offsets of the literal), or null.
function assetIdAt(text, offset) {
    for (const match of text.matchAll(/(["'])(as_[a-z0-9]{1,16})\1/g)) {
        if (offset >= match.index && offset < match.index + match[0].length) {
            return [match.index, match.index + match[0].length, match[2]];
        }
    }
    return null;
}

function isInString(state, pos) {
    const node = syntaxTree(state).resolveInner(pos, -1);
    return /string/i.test(node.name) && !/special/.test(node.name);
}

function completionSource(getCatalogue) {
    return (context) => {
        const catalogue = getCatalogue();
        const { state, pos } = context;
        const analysis = state.field(analysisField, false);
        const line = state.doc.lineAt(pos);
        const before = line.text.slice(0, pos - line.from);

        if (isInString(state, pos)) {
            const opened = /["']([^"'{}]*)$/.exec(before);
            if (!opened) {
                return null;
            }
            const textBefore = state.sliceDoc(Math.max(0, pos - 2000), pos - opened[1].length - 1);
            const options = nameLiteralOptions(catalogue, analysis, textBefore);
            return options?.length ? { from: pos - opened[1].length, options, validFor: /^[^"'{}]*$/ } : null;
        }

        const word = context.matchBefore(/[A-Za-z_][A-Za-z0-9_]*$/);
        const from = word ? word.from : pos;
        const prefix = before.slice(0, before.length - (pos - from));

        const variant = /([A-Za-z_][A-Za-z0-9_.]*)\s*::\s*$/.exec(prefix);
        if (variant) {
            const enumName = variant[1];
            const declared = analysis?.types.get(enumName) ?? analysis?.types.get(enumName.split(".").pop());
            if (declared?.kind !== "enum") {
                return null;
            }
            const options = declared.variants.map((v) => ({
                label: v.name,
                type: "enum",
                detail: v.fields ? `(${v.fields.map((f) => `${f.name}: ${f.type}`).join(", ")})` : undefined,
            }));
            return { from, options, validFor: /^[A-Za-z0-9_]*$/ };
        }

        const member = /(\?)?\.\s*$/.exec(prefix);
        if (member) {
            const dot = from - (prefix.length - member.index);
            const receiver = /([A-Za-z_][A-Za-z0-9_]*)\s*$/.exec(prefix.slice(0, member.index));
            if (receiver && (catalogue?.namespaces ?? []).includes(receiver[1])) {
                const options =
                    receiver[1] === "scripts"
                        ? [
                              ...namespaceOptions(catalogue, "scripts"),
                              ...(analysis?.scripts ?? []).map((name) => ({ label: name, type: "function", apply: `${name}(` })),
                          ]
                        : namespaceOptions(catalogue, receiver[1]);
                return { from, options, validFor: /^[A-Za-z0-9_]*$/ };
            }
            const library = receiver ? analysis?.libraries[receiver[1]] : null;
            if (library) {
                return { from, options: library, validFor: /^[A-Za-z0-9_]*$/ };
            }
            // The receiver's type: the longest typed expression that ends at the dot.
            let type = null;
            let longest = -1;
            for (const [start, end, expressionType] of analysis?.expressions ?? []) {
                if (end === dot && end - start > longest) {
                    longest = end - start;
                    type = expressionType;
                }
            }
            if (!type && receiver) {
                const symbol = namesInScope(analysis, dot).find((option) => option.label === receiver[1]);
                type = analysis?.symbols.find((s) => s.name === receiver[1] && s.detail === symbol?.detail)?.type;
            }
            const options = members(catalogue, analysis, type, Boolean(member[1]));
            return options.length ? { from, options, validFor: /^[A-Za-z0-9_]*$/ } : null;
        }

        if (!word && !context.explicit) {
            return null;
        }
        const options = [
            ...namesInScope(analysis, pos),
            ...(catalogue?.namespaces ?? []).map((name) => ({ label: name, type: NAMESPACE_KIND })),
            ...(catalogue?.functions ?? [])
                .filter((f) => f.namespace === null)
                .map((f) => ({ label: f.name, type: "function", detail: f.text, apply: `${f.name}(`, info: docInfo(f) })),
            ...[...(analysis?.types.keys() ?? []), ...(catalogue?.builtinTypes ?? [])]
                .filter((name, index, all) => !name.includes(".") && all.indexOf(name) === index)
                .map((name) => ({ label: name, type: "type", boost: -1 })),
            ...KEYWORD_OPTIONS(catalogue),
        ];
        return { from, options, validFor: /^[A-Za-z0-9_]*$/ };
    };
}

// --- Hover help ---

function smallest(items, pos) {
    let best = null;
    for (const item of items) {
        if (item[0] <= pos && pos < item[1] && (!best || item[1] - item[0] < best[1] - best[0])) {
            best = item;
        }
    }
    return best;
}

// Text of the catalogue's descriptions (#663) into `element`: plain text with `code` in backticks.
function appendRichText(element, text) {
    text.split(/(`[^`]+`)/).forEach((part) => {
        if (part.length > 2 && part.startsWith("`") && part.endsWith("`")) {
            const code = document.createElement("code");
            code.textContent = part.slice(1, -1);
            element.append(code);
        } else if (part) {
            element.append(part);
        }
    });
}

// `lines`: plain texts, `{ rich }` (a description with `code`) or `{ example }` (a line of code).
function appendLines(dom, lines) {
    for (const line of lines) {
        const element = document.createElement(line.example ? "pre" : "p");
        if (line.example) {
            element.className = "cm-hover-example";
            element.textContent = line.example;
        } else if (line.rich) {
            appendRichText(element, line.rich);
        } else {
            element.textContent = line;
        }
        dom.append(element);
    }
}

function hoverContent(title, lines) {
    const dom = document.createElement("div");
    dom.className = "cm-hover-help";
    const code = document.createElement("code");
    code.textContent = title;
    dom.append(code);
    appendLines(dom, lines);
    return dom;
}

const capitalized = (text) => text.replace(/^./, (c) => c.toUpperCase());

// What the hover help and completion say about a built-in function or method of the catalogue: its description,
// flags (waits, effect), where it may be called, an example.
function docLines(entry) {
    if (!entry) {
        return [];
    }
    const lines = [];
    if (entry.description) {
        lines.push({ rich: entry.description });
    }
    if (entry.flags?.length) {
        lines.push(capitalized(entry.flags.join(", ")) + ".");
    }
    lines.push(...(entry.notes ?? []));
    if (entry.example) {
        lines.push({ example: entry.example });
    }
    return lines;
}

// The completion option's side panel: the built-in's documentation.
function docInfo(entry) {
    if (!entry?.description) {
        return undefined;
    }
    return () => {
        const dom = document.createElement("div");
        dom.className = "cm-hover-help cm-completion-doc";
        appendLines(dom, docLines(entry));
        return dom;
    };
}

// The catalogue's built-in function or method whose signature text is `text`.
function catalogueEntry(catalogue, text) {
    const builtin = catalogue?.functions.find((f) => f.text === text);
    if (builtin) {
        return builtin;
    }
    for (const methods of Object.values(catalogue?.methods ?? {})) {
        const method = methods.find((m) => m.text === text);
        if (method) {
            return method;
        }
    }
    return null;
}

function builtinNotes(catalogue, text) {
    return docLines(catalogueEntry(catalogue, text));
}

function hoverSource(getCatalogue) {
    return hoverTooltip((view, pos) => {
        const catalogue = getCatalogue();
        const analysis = view.state.field(analysisField, false);
        const make = (from, to, title, lines = []) => ({
            pos: from,
            end: to,
            above: true,
            create: () => ({ dom: hoverContent(title, lines) }),
        });
        // An asset ID (#704): the asset's name and kind.
        const idLine = view.state.doc.lineAt(pos);
        const found = analysis ? assetIdAt(idLine.text, pos - idLine.from) : null;
        if (found) {
            const asset = analysis.assets.find((item) => item.id === found[2]);
            const [from, to] = [idLine.from + found[0], idLine.from + found[1]];
            return asset
                ? make(from, to, asset.name, [`${asset.kind} asset`, `ID ${asset.id}`])
                : make(from, to, found[2], ["No asset has this ID (any more)."]);
        }
        if (analysis) {
            const call = smallest(analysis.calls, pos);
            if (call) {
                return make(call[0], call[1], call[3], builtinNotes(catalogue, call[3]));
            }
            const occurrence = smallest(analysis.occurrences, pos);
            if (occurrence) {
                const symbol = analysis.symbols[occurrence[2]];
                const declared = symbol.kind === "record" || symbol.kind === "enum" ? analysis.types.get(symbol.name) : null;
                return make(occurrence[0], occurrence[1], symbol.detail, [capitalized(symbol.kind), ...(declared ? [typeSummary(declared)] : [])]);
            }
            const expression = smallest(analysis.expressions, pos);
            if (expression) {
                const declared = analysis.types.get(typeHead(expression[2]));
                return make(expression[0], expression[1], expression[2], declared ? [typeSummary(declared)] : []);
            }
        }
        // A built-in by its name (also before the first analysis): `namespace.function`.
        const line = view.state.doc.lineAt(pos);
        const offset = pos - line.from;
        const words = [...line.text.matchAll(/([a-z_][a-z0-9_]*)\s*\.\s*([a-z_][a-z0-9_]*)/g)];
        for (const match of words) {
            const start = match.index + match[0].length - match[2].length;
            if (offset >= start && offset < start + match[2].length) {
                const builtin = catalogue?.functions.find((f) => f.namespace === match[1] && f.name === match[2]);
                if (builtin) {
                    return make(line.from + start, line.from + start + match[2].length, builtin.text, builtinNotes(catalogue, builtin.text));
                }
            }
        }
        // A type by its name.
        const word = /[A-Za-z_][A-Za-z0-9_]*/g;
        for (const match of line.text.matchAll(word)) {
            if (offset >= match.index && offset < match.index + match[0].length) {
                const declared = analysis?.types.get(match[0]);
                if (declared) {
                    return make(line.from + match.index, line.from + match.index + match[0].length, `${declared.kind} ${declared.name}`, [typeSummary(declared)]);
                }
            }
        }
        return null;
    });
}

function typeSummary(type) {
    if (type.kind === "record") {
        return `{ ${type.fields.map((f) => `${f.name}: ${f.type}`).join(", ")} }`;
    }
    return type.variants
        .map((v) => (v.fields ? `${v.name}(${v.fields.map((f) => `${f.name}: ${f.type}`).join(", ")})` : v.name))
        .join(" | ");
}

// --- The extension ---

// `getCatalogue()`: the catalogue, once loaded (`null` before).
export function assist(getCatalogue) {
    return [
        analysisField,
        autocompletion({ override: [completionSource(getCatalogue)], defaultKeymap: false, icons: true }),
        // The completion list's own keys while it's open (Ctrl+Space opens it: the editor's keymap).
        Prec.highest(
            keymap.of([
                { key: "ArrowDown", run: moveCompletionSelection(true) },
                { key: "ArrowUp", run: moveCompletionSelection(false) },
                { key: "PageDown", run: moveCompletionSelection(true, "page") },
                { key: "PageUp", run: moveCompletionSelection(false, "page") },
                { key: "Enter", run: acceptCompletion },
                { key: "Escape", run: closeCompletion },
            ]),
        ),
        hoverSource(getCatalogue),
    ];
}

// The hover help alone (#697), for read-only code views: types and documentation, without completion.
export function hoverHelp(getCatalogue) {
    return [analysisField, hoverSource(getCatalogue)];
}

export { startCompletion, typeHead };
