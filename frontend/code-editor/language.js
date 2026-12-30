// The scripting language (v3, spec §2) for CodeMirror: highlighting, indentation, comments and brackets (#634).
//
// A small stream tokenizer: it follows the lexer's modes (code, normal strings with nested interpolations, nesting
// block comments) closely enough to colour every token, and keeps the open brackets for the indentation. Keywords,
// operators, duration units, escapes and the names of the built-in namespaces come from ./v3-tokens.js, which is
// generated from the Python lexer (src/chatbot2k/scripting/editor_tokens.py), so the two can't drift apart.
import { StreamLanguage, LanguageSupport } from "@codemirror/language";

import {
    contextualKeywords,
    durationUnits,
    escapes,
    freeFunctions,
    keywords,
    literalKeywords,
    namespaces,
    operatorKeywords,
    punctuation,
} from "./v3-tokens.js";

const KEYWORDS = new Set(keywords);
const OPERATOR_KEYWORDS = new Set(operatorKeywords);
const LITERAL_KEYWORDS = new Set(literalKeywords);
const CONTEXTUAL_KEYWORDS = new Set(contextualKeywords);
const NAMESPACES = new Set(namespaces);
const FREE_FUNCTIONS = new Set(freeFunctions);
const ESCAPES = new Set(escapes);
// Keywords that start declarations (the rest steer control flow).
const DECLARATION_KEYWORDS = new Set(["const", "enum", "export", "function", "import", "let", "mutable", "record"]);

const IDENTIFIER = /^[A-Za-z_][A-Za-z0-9_]*/;
const SCREAMING_SNAKE = /^[A-Z][A-Z0-9]*(_[A-Z0-9]+)+$|^[A-Z][A-Z0-9]+$/;
const UPPER_CAMEL = /^[A-Z]/;
// Digits with `_` separators, an optional fraction; a duration unit follows directly (spec §2.6).
const NUMBER = /^[0-9][0-9_]*(\.[0-9][0-9_]*)?/;
const UNIT = new RegExp(`^(${durationUnits.join("|")})(?![A-Za-z0-9_])`);
const OPENING = { "(": ")", "[": "]", "{": "}" };
const CLOSING = new Set([")", "]", "}"]);

function punctuationToken(lexeme) {
    switch (lexeme) {
        case "(":
        case ")":
            return "paren";
        case "[":
        case "]":
            return "squareBracket";
        case "{":
        case "}":
            return "brace";
        case ",":
        case ";":
            return "separator";
        case ".":
        case "?.":
        case "::":
            return "derefOperator";
        case ":":
            return "punctuation";
        default:
            return "operator";
    }
}

// The tokenizer's state. `stack`: the modes, innermost last: `{ mode: "code", interpolation, depth }` (`depth`: the
// open `{` inside an interpolation) or `{ mode: "string" }`. `comment`: the nesting depth of the block comment the
// tokenizer is in. `brackets`: the open brackets of the code, as the numbers of the lines they were opened on (for the
// indentation). `previous`: the last token that matters for the next one's colour.
function startState() {
    return {
        stack: [{ mode: "code", interpolation: false, depth: 0 }],
        comment: 0,
        brackets: [],
        line: 0,
        previous: "",
        unit: false,
    };
}

function copyState(state) {
    return {
        stack: state.stack.map((frame) => ({ ...frame })),
        comment: state.comment,
        brackets: [...state.brackets],
        line: state.line,
        previous: state.previous,
        unit: state.unit,
    };
}

function blockComment(stream, state) {
    while (!stream.eol()) {
        if (stream.match("/*")) {
            state.comment += 1;
        } else if (stream.match("*/")) {
            state.comment -= 1;
            if (state.comment === 0) {
                break;
            }
        } else {
            stream.next();
        }
    }
    return "blockComment";
}

function stringToken(stream, state) {
    if (stream.eat('"')) {
        state.stack.pop();
        state.previous = "value";
        return "string";
    }
    if (stream.match("{{") || stream.match("}}")) {
        return "escape";
    }
    if (stream.eat("\\")) {
        if (stream.match(/^u\{[0-9a-fA-F]{1,6}\}/)) {
            return "escape";
        }
        const next = stream.next();
        return next !== undefined && ESCAPES.has(next) ? "escape" : "invalid";
    }
    if (stream.eat("{")) {
        state.stack.push({ mode: "code", interpolation: true, depth: 0 });
        state.previous = "";
        return "brace.special";
    }
    if (stream.eat("}")) {
        return "invalid"; // A single `}` must be written `}}`.
    }
    stream.match(/^[^"\\{}]+/);
    return "string";
}

function wordToken(stream, state, word) {
    const previous = state.previous;
    const next = stream.string.slice(stream.pos);
    state.previous = "value";
    if (KEYWORDS.has(word)) {
        state.previous = word;
        return DECLARATION_KEYWORDS.has(word) ? "definitionKeyword" : "controlKeyword";
    }
    if (OPERATOR_KEYWORDS.has(word)) {
        state.previous = word;
        return "operatorKeyword";
    }
    if (LITERAL_KEYWORDS.has(word)) {
        return word === "none" ? "null" : "bool";
    }
    if (previous === "." || previous === "?.") {
        return /^\s*\(/.test(next) ? "propertyName.function" : "propertyName";
    }
    if (CONTEXTUAL_KEYWORDS.has(word)) {
        // `as<T>(x)`, `parse<T>(s)`; `store`/`signal` declarations at the top level; `per` after the `:` of a store.
        const isKeyword =
            ((word === "as" || word === "parse") && /^\s*</.test(next)) ||
            (word === "as" && previous === "import-name") ||
            ((word === "store" || word === "signal") &&
                state.brackets.length === 0 &&
                ["", ";", "}", "export"].includes(previous) &&
                /^\s+[A-Za-z_]/.test(next)) ||
            (word === "per" && previous === ":" && /^\s+[A-Za-z_]/.test(next));
        if (isKeyword) {
            state.previous = word;
            return word === "store" || word === "signal" ? "definitionKeyword" : "keyword";
        }
    }
    if (previous === "import") {
        state.previous = "import-name";
        return "namespace";
    }
    if (NAMESPACES.has(word) && /^\s*\./.test(next)) {
        return "namespace";
    }
    if (previous === "function") {
        return "variableName.function.definition";
    }
    if (UPPER_CAMEL.test(word)) {
        return SCREAMING_SNAKE.test(word) ? "variableName.constant" : "typeName";
    }
    if (/^\s*\(/.test(next)) {
        return FREE_FUNCTIONS.has(word) ? "variableName.function.standard" : "variableName.function";
    }
    return "variableName";
}

function codeToken(stream, state, frame) {
    if (stream.eatSpace()) {
        return null;
    }
    if (state.unit) {
        state.unit = false;
        if (stream.match(UNIT)) {
            return "unit";
        }
    }
    if (stream.match("//")) {
        stream.skipToEnd();
        return "lineComment";
    }
    if (stream.match("/*")) {
        state.comment = 1;
        return blockComment(stream, state);
    }
    if (frame.interpolation && frame.depth === 0) {
        if (stream.match(/^:\?(?=\})/)) {
            return "operator.special";
        }
        if (stream.eat("}")) {
            state.stack.pop();
            return "brace.special";
        }
    }
    if (stream.eat('"')) {
        state.stack.push({ mode: "string" });
        return "string";
    }
    if (stream.eat("'")) {
        stream.match(/^[^']*'?/);
        state.previous = "value";
        return "string";
    }
    if (stream.match(NUMBER)) {
        state.previous = "value";
        state.unit = stream.match(UNIT, false) !== null;
        return "number";
    }
    const word = stream.match(IDENTIFIER);
    if (word) {
        return wordToken(stream, state, word[0]);
    }
    for (const lexeme of punctuation) {
        if (stream.match(lexeme)) {
            if (OPENING[lexeme] !== undefined) {
                state.brackets.push(state.line);
                if (lexeme === "{" && frame.interpolation) {
                    frame.depth += 1;
                }
            } else if (CLOSING.has(lexeme)) {
                state.brackets.pop();
                if (lexeme === "}" && frame.interpolation) {
                    frame.depth -= 1;
                }
            }
            state.previous = lexeme;
            return punctuationToken(lexeme);
        }
    }
    stream.next();
    return "invalid";
}

function token(stream, state) {
    if (stream.sol()) {
        state.line += 1;
        state.unit = false;
        // A string can't contain a line break (an error the live check reports): the next line is code again.
        while (state.stack.length > 1 && state.stack[state.stack.length - 1].mode === "string") {
            state.stack.pop();
        }
    }
    if (state.comment > 0) {
        return blockComment(stream, state);
    }
    const frame = state.stack[state.stack.length - 1];
    return frame.mode === "string" ? stringToken(stream, state) : codeToken(stream, state, frame);
}

function blankLine(state) {
    state.line += 1;
}

// The indentation of a line: one unit per line that opened brackets which are still open, not counting the brackets
// the line closes first (`}` goes back to the level of the line with its `{`).
function indent(state, textAfter, context) {
    if (state.comment > 0) {
        return null;
    }
    const closing = /^[)\]}]+/.exec(textAfter.replace(/\s+/g, ""));
    const open = state.brackets.slice(0, Math.max(0, state.brackets.length - (closing ? closing[0].length : 0)));
    return new Set(open).size * context.unit;
}

export const v3Language = StreamLanguage.define({
    name: "chatbot2k-script",
    startState,
    copyState,
    token,
    blankLine,
    indent,
    languageData: {
        commentTokens: { line: "//", block: { open: "/*", close: "*/" } },
        closeBrackets: { brackets: ["(", "[", "{", '"', "'"] },
        indentOnInput: /^\s*[)\]}]$/,
    },
});

export function v3() {
    return new LanguageSupport(v3Language);
}
