// Typed inputs of the new language's block editor (spec §8.1): what type a value block has, as far as the blocks
// show it, and what type an input expects. The dropdowns offer the fields and methods of that type, and a block of
// another type in a typed input is marked. The checker (on saving) has the last word: a type that isn't clear from
// the blocks (e.g. the result of a generic method) is `null`, and nothing is marked then.

// The palette of the open script (`/scripts/v3/blocks/palette`): set by the editor.
let palette = { functions: [], methods: {}, types: { declared: [], generic: {} }, declarations: {}, trigger: null };

export function setPalette(value) {
    palette = value;
}

export function currentPalette() {
    return palette;
}

// Name types accept a string literal (§4.2: "literal typing").
const NAME_TYPES = new Set(["Asset", "Clip", "Template", "Layer"]);

function qualified(library, name) {
    return library ? `${library}.${name}` : name;
}

function withoutOptional(type) {
    return type?.endsWith("?") ? type.slice(0, -1) : type;
}

// The name of a type without its type arguments: "List" of "List<Int>".
export function baseName(type) {
    const text = withoutOptional(type) ?? "";
    const index = text.indexOf("<");
    return index < 0 ? text : text.slice(0, index);
}

function typeArguments(type) {
    const text = withoutOptional(type) ?? "";
    const start = text.indexOf("<");
    if (start < 0) {
        return [];
    }
    const result = [];
    let depth = 0;
    let current = "";
    for (const character of text.slice(start + 1, -1)) {
        if (character === "," && depth === 0) {
            result.push(current.trim());
            current = "";
            continue;
        }
        depth += character === "<" ? 1 : character === ">" ? -1 : 0;
        current += character;
    }
    result.push(current.trim());
    return result;
}

// Whether a type mentions a type parameter of a generic signature (`T`, `K`, `V`).
function isGeneric(type) {
    return /\b[A-Z]\b/u.test(type ?? "");
}

export function declaredType(name) {
    return palette.types.declared.find((type) => type.name === name) ?? null;
}

export function records() {
    return palette.types.declared.filter((type) => type.kind === "record");
}

// The enums with their variants, including `Option` (`Option::Some`/`Option::None`, §4.5) and the script's
// `Trigger` (for patterns).
export function enums() {
    const option = {
        kind: "enum",
        name: "Option",
        variants: [
            { name: "Some", fields: [{ name: "value", type: "T" }] },
            { name: "None", fields: null },
        ],
    };
    const own = palette.types.declared.filter((type) => type.kind === "enum");
    return [...own, option, ...(palette.trigger ? [palette.trigger] : [])];
}

export function enumNamed(name) {
    return enums().find((type) => type.name === name) ?? null;
}

/** The text of a type block (`v3_type`, `v3_type_optional`, `v3_type_bounded`), as the code writes it; `null` if a
 * part is missing. */
export function typeText(block) {
    switch (block?.type) {
        case "v3_type": {
            const name = qualified(block.getFieldValue("LIBRARY"), block.getFieldValue("NAME"));
            const count = block.itemCount_ ?? 0;
            if (count === 0) {
                return name;
            }
            const items = [];
            for (let index = 0; index < count; index += 1) {
                const item = typeText(block.getInputTargetBlock(`ARG${index}`));
                if (item === null) {
                    return null;
                }
                items.push(item);
            }
            return `${name}<${items.join(", ")}>`;
        }
        case "v3_type_optional": {
            const inner = typeText(block.getInputTargetBlock("INNER"));
            return inner === null ? null : `${inner}?`;
        }
        case "v3_type_bounded":
            return block.getFieldValue("BASE");
        default:
            return null;
    }
}

/** The signature of a call block's function: a built-in one, or one of the script's own functions. */
export function callSignature(namespace, name) {
    const builtin = palette.functions.find(
        (candidate) => (candidate.namespace ?? "") === (namespace ?? "") && candidate.name === name,
    );
    if (builtin) {
        return builtin;
    }
    if (!namespace) {
        const own = (palette.declarations.functions ?? []).find((candidate) => candidate.name === name);
        if (own) {
            return { name, parameters: own.parameters, result: own.result };
        }
    }
    return null;
}

/** The methods for a receiver type (all methods, if it isn't known). */
export function methodsFor(type) {
    const base = baseName(type);
    if (base && palette.methods[base]) {
        return palette.methods[base];
    }
    if (base && declaredType(base)) {
        return [];
    }
    return Object.values(palette.methods).flat();
}

export function methodSignature(type, name) {
    return methodsFor(type).find((method) => method.name === name) ?? null;
}

// The type a name has where `block` uses it: a binding of an enclosing block or an earlier statement, a parameter, a
// constant or a store.
function nameType(block, name) {
    for (let current = block; current.getParent(); current = current.getParent()) {
        const parent = current.getParent();
        // `parent` is either the statement before `current` in a stack, or the block that `current` is in.
        const found =
            parent.getNextBlock() === current ? bindingType(parent, name) : enclosingBindingType(parent, current, name);
        if (found !== undefined) {
            return found;
        }
    }
    const declarations = palette.declarations ?? {};
    const constant = (declarations.constants ?? []).find((item) => item.name === name);
    const store = (declarations.stores ?? []).find((item) => item.name === name && !item.perUser);
    return constant?.type ?? store?.type ?? null;
}

// The type of `name` if `statement` (a `let`) binds it; `undefined` if it doesn't.
function bindingType(statement, name) {
    if (statement.type !== "v3_let") {
        return undefined;
    }
    const target = statement.getInputTargetBlock("TARGET");
    if (target?.type !== "v3_pattern_binding" || target.getFieldValue("NAME") !== name) {
        return undefined;
    }
    const declared = statement.getInputTargetBlock("TYPE");
    return declared ? typeText(declared) : staticType(statement.getInputTargetBlock("VALUE"));
}

// The type of `name` if the block `around` binds it for its part `inside`; `undefined` if it doesn't.
function enclosingBindingType(around, inside, name) {
    switch (around.type) {
        case "v3_function":
        case "v3_main":
            for (const row of stackOf(around.getInputTargetBlock("PARAMS"))) {
                if (row.getFieldValue("NAME") === name) {
                    return typeText(row.getInputTargetBlock("TYPE"));
                }
            }
            return undefined;
        case "v3_for": {
            if (around.getFieldValue("FIRST") !== name || inside === around.getInputTargetBlock("ITERABLE")) {
                return undefined;
            }
            const iterable = staticType(around.getInputTargetBlock("ITERABLE"));
            return baseName(iterable) === "List" ? (typeArguments(iterable)[0] ?? null) : null;
        }
        case "v3_lambda":
            return around.parameterNames_?.().includes(name) ? null : undefined;
        case "v3_arm": {
            const pattern = around.getInputTargetBlock("PATTERN");
            if (pattern?.type !== "v3_pattern_variant" || pattern.getFieldValue("ENUM") !== "Trigger") {
                return undefined;
            }
            const binding = pattern.getInputTargetBlock("ARG0");
            if (binding?.type !== "v3_pattern_binding" || binding.getFieldValue("NAME") !== name) {
                return undefined;
            }
            const variant = palette.trigger?.variants.find((item) => item.name === pattern.getFieldValue("VARIANT"));
            return variant?.fields?.[0]?.type ?? null;
        }
        default:
            return undefined;
    }
}

export function stackOf(first) {
    const blocks = [];
    for (let current = first; current; current = current.getNextBlock()) {
        blocks.push(current);
    }
    return blocks;
}

/** The type of a value block as far as the blocks show it; `null` if it isn't clear. `none` for `none`. */
export function staticType(block) {
    switch (block?.type) {
        case "v3_number":
            return block.getFieldValue("KIND") === "Float" ? "Float" : "Int";
        case "v3_text":
        case "v3_text_values":
            return "String";
        case "v3_bool":
        case "v3_compare":
        case "v3_logic":
        case "v3_not":
            return "Bool";
        case "v3_duration":
            return "Duration";
        case "v3_none":
            return "none";
        case "v3_range":
            return "Range";
        case "v3_fulfill":
        case "v3_refund":
            return "Decision";
        case "v3_record_value":
            return qualified(block.getFieldValue("LIBRARY"), block.getFieldValue("NAME"));
        case "v3_variant":
            return block.getFieldValue("ENUM") === "Option"
                ? null
                : qualified(block.getFieldValue("LIBRARY"), block.getFieldValue("ENUM"));
        case "v3_get":
            return nameType(block, block.getFieldValue("NAME"));
        case "v3_field": {
            const target = staticType(block.getInputTargetBlock("TARGET"));
            const field = declaredType(withoutOptional(target))?.fields?.find(
                (item) => item.name === block.getFieldValue("FIELD"),
            );
            if (!field) {
                return null;
            }
            const optional = block.getFieldValue("OPTIONAL") === "TRUE" && !field.type.endsWith("?");
            return optional ? `${field.type}?` : field.type;
        }
        case "v3_call": {
            const result = callSignature(block.getFieldValue("NAMESPACE"), block.getFieldValue("NAME"))?.result;
            return result && !isGeneric(result) ? result : null;
        }
        case "v3_method": {
            const target = staticType(block.getInputTargetBlock("TARGET"));
            const result = target ? methodSignature(target, block.getFieldValue("NAME"))?.result : null;
            return result && !isGeneric(result) ? result : null;
        }
        case "v3_as":
            return typeText(block.getInputTargetBlock("TYPE"));
        case "v3_parse": {
            const type = typeText(block.getInputTargetBlock("TYPE"));
            return type === null ? null : `${type}?`;
        }
        default:
            return null;
    }
}

/** Whether a value of type `actual` fits where `expected` is expected (unknown types always fit). */
export function fits(expected, actual) {
    if (!expected || !actual || isGeneric(expected) || expected === actual) {
        return true;
    }
    if (expected.endsWith("?")) {
        return actual === "none" || fits(expected.slice(0, -1), withoutOptional(actual));
    }
    if (actual === "none" || actual.endsWith("?")) {
        return false;
    }
    if (NAME_TYPES.has(expected) && actual === "String") {
        return true;
    }
    // Generic types: the arguments aren't compared (the blocks rarely show them completely).
    return expected.includes("<") && actual.includes("<") && baseName(expected) === baseName(actual);
}

/** The type the input `name` of `block` expects; `null` if the blocks don't say. */
export function expectedType(block, name) {
    const index = Number(/\d+$/u.exec(name)?.[0] ?? -1);
    switch (block.type) {
        case "v3_if":
        case "v3_while":
        case "v3_not":
        case "v3_logic":
            return name.startsWith("IF") || ["CONDITION", "VALUE", "LEFT", "RIGHT"].includes(name) ? "Bool" : null;
        case "v3_refund":
            return "String";
        case "v3_const":
        case "v3_store":
        case "v3_let":
            return name === "VALUE" ? typeText(block.getInputTargetBlock("TYPE")) : null;
        case "v3_call":
            return (
                callSignature(block.getFieldValue("NAMESPACE"), block.getFieldValue("NAME"))?.parameters[index]
                    ?.type ?? null
            );
        case "v3_method": {
            if (!name.startsWith("ARG")) {
                return null;
            }
            const target = staticType(block.getInputTargetBlock("TARGET"));
            return target ? (methodSignature(target, block.getFieldValue("NAME"))?.parameters[index]?.type ?? null) : null;
        }
        case "v3_record_value": {
            if (!name.startsWith("FIELD")) {
                return null;
            }
            const record = declaredType(qualified(block.getFieldValue("LIBRARY"), block.getFieldValue("NAME")));
            const field = block.recordFields_?.[index]?.name;
            return record?.fields?.find((item) => item.name === field)?.type ?? null;
        }
        case "v3_variant": {
            const variant = enumNamed(block.getFieldValue("ENUM"))?.variants.find(
                (item) => item.name === block.getFieldValue("VARIANT"),
            );
            return name.startsWith("ARG") ? (variant?.fields?.[index]?.type ?? null) : null;
        }
        default:
            return null;
    }
}
