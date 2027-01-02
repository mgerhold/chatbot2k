// The blocks of the new scripting language (spec §8.2): one Blockly block type per construct, in the JSON shapes of
// the server (src/chatbot2k/scripting/blocks/model.py). The server turns code into these blocks and back; the blocks
// here only show and edit them. A block keeps everything of its extra state that it doesn't show (comments at the
// end of a body, empty lines, how a record was written), so nothing of the code is lost.
//
// Shapes:
// - Value blocks have an output of the check "Value", statements connect with "Statement"; types ("Type") and
//   patterns ("Pattern") only fit their own inputs, rows of declarations (parameters, fields, variants, arms) only
//   their own lists.
// - Adaptive blocks (calls, `if`, `match`, blocks) are values in inputs and statements in stacks (§8.1, #474).
// - A body is a stack (`NAME`) and a value slot for the trailing value (`NAME_VALUE`). The slot shows where a body
//   gives a value (functions with a result, `if` and `match` used as values, lambdas) or when it has one.
// - Numbered inputs (arguments, list items, …) grow with ⊕/⊖ and the context menu; `if` gets its `else if`/`else`
//   branches from the context menu.
import * as Blockly from "blockly/core";
import { FieldMultilineInput } from "@blockly/field-multilineinput";

import { AdaptiveDragStrategy, BUTTON_SIZE, buttonImage } from "./common.js";
import { FieldChoice, FieldFlag, FieldName, FieldShown } from "./fields.js";
import {
    callSignature,
    currentPalette,
    enumNamed,
    enums,
    methodsFor,
    records,
    declaredType,
    expectedType,
    stackOf,
    staticType,
} from "./types.js";

const VALUE = "Value";
const STATEMENT = "Statement";
const TYPE = "Type";
const PATTERN = "Pattern";
const LET_CONDITION = "LetCondition";
const ROWS = { parameter: "ParameterRow", field: "FieldRow", variant: "VariantRow", arm: "Arm" };

// What the blocks ask the editor for (frontend/blocks_editor_v3.js sets them): "add missing arms" of a `match`.
export const editorHooks = { addMissingArms: async () => {} };

// The block styles of the theme (`defineTheme` of frontend/blocks_v3/common.js): the current editor's design tokens.
export const BLOCK_STYLES = [
    "control",
    "logic",
    "variable",
    "math",
    "text",
    "event",
    "action",
    "function",
    "list",
    "comment",
    "raw",
];

/** Changes the shape of `block` (`change()`), as one undoable step. */
function changeShape(block, change) {
    const before = JSON.stringify(block.saveExtraState());
    const group = Blockly.Events.getGroup();
    if (!group) {
        Blockly.Events.setGroup(true);
    }
    change();
    const after = JSON.stringify(block.saveExtraState());
    if (before !== after) {
        const BlockChange = Blockly.Events.get(Blockly.Events.BLOCK_CHANGE);
        Blockly.Events.fire(new BlockChange(block, "mutation", null, before, after));
    }
    if (!group) {
        Blockly.Events.setGroup(false);
    }
}

/** Shows or hides an input (or a field) of `block`; the block is drawn again, so the blocks in it get their places. */
function show(block, part, visible) {
    if (!part || part.isVisible() === visible) {
        return;
    }
    part.setVisible(visible);
    if (block.rendered) {
        block.queueRender();
    }
}

function unplug(block, name) {
    const target = block.getInput(name)?.connection?.targetBlock();
    if (target && !target.isShadow()) {
        target.unplug();
    }
}

/** Sets the number of numbered items of `block` (`block.itemCount_`): `names(index)` are the inputs of an item,
 * `make(index)` appends them. They go before the first of `before` that exists; items that go away leave their blocks
 * on the workspace (unplugged), so nothing is lost. */
function setItems(block, count, { names, make, before = ["END", "BUTTONS"] }) {
    while (block.itemCount_ > count) {
        const index = block.itemCount_ - 1;
        for (const name of names(index)) {
            unplug(block, name);
            block.removeInput(name, true);
        }
        block.itemCount_ -= 1;
    }
    while (block.itemCount_ < count) {
        const index = block.itemCount_;
        make(index);
        const anchor = before.find((name) => block.getInput(name));
        if (anchor) {
            for (const name of names(index)) {
                block.moveInputBefore(name, anchor);
            }
        }
        block.itemCount_ += 1;
    }
}

/** The methods of a block with numbered items whose count is `key` in the extra state: `make(index)` appends the
 * inputs of an item (named `names(index)`). */
function itemsShape(key, names, make, { save = (count) => count } = {}) {
    return {
        setCount_(count) {
            setItems(this, count, { names, make: (index) => make.call(this, index) });
            updateButtons(this);
            this.relabel_?.();
        },
        shapeState_() {
            return { [key]: save(this.itemCount_) };
        },
        loadShape_(state) {
            this.setCount_(Number(state[key]) || 0);
        },
    };
}

const argumentNames = (index) => [`ARG${index}`];

/** Sets the label of each numbered input `ARG<i>` to `labelOf(index)`. */
function labelArguments(block, labelOf) {
    for (let index = 0; index < block.itemCount_; index += 1) {
        const input = block.getInput(`ARG${index}`);
        const wanted = labelOf(index);
        const field = input.fieldRow[0];
        if (field && field.getValue() !== wanted) {
            field.setValue(wanted);
        } else if (!field && wanted) {
            input.appendField(label(wanted));
        }
    }
}

/** ⊖/⊕ buttons at the end of `block` that remove and add an item (`block.setCount_(n)`). */
function addButtons(block, noun) {
    const click = (change) => () => {
        if (!block.isInFlyout && block.isEditable()) {
            changeShape(block, () => block.setCount_(block.itemCount_ + change));
        }
    };
    const button = (withPlus, label, change) =>
        new Blockly.FieldImage(buttonImage(withPlus), BUTTON_SIZE, BUTTON_SIZE, label, click(change));
    block
        .appendDummyInput("BUTTONS")
        .appendField(button(false, `Remove the last ${noun}`, -1), "REMOVE_ITEM")
        .appendField(button(true, `Add ${noun}`, 1), "ADD_ITEM");
}

function updateButtons(block) {
    show(block, block.getField("REMOVE_ITEM"), block.itemCount_ > (block.minItems_ ?? 0));
}

function itemMenu(block, noun) {
    return [
        { text: `Add ${noun}`, enabled: true, callback: () => changeShape(block, () => block.setCount_(block.itemCount_ + 1)) },
        {
            text: `Remove the last ${noun}`,
            enabled: block.itemCount_ > (block.minItems_ ?? 0),
            callback: () => changeShape(block, () => block.setCount_(block.itemCount_ - 1)),
        },
    ];
}

// Comments (§8.2 "comment: attached to the next block") are the block's comment icon: the comments before it, as
// the code has them (`// …`, `/* … */`). Unchanged, they are saved exactly as they came; edited, each line becomes a
// line comment unless it is one already.
function commentsFromText(text, old) {
    const comments = [];
    let open = null;
    for (const line of text.split("\n")) {
        if (open !== null) {
            open += `\n${line}`;
            if (line.includes("*/")) {
                comments.push(open);
                open = null;
            }
            continue;
        }
        const trimmed = line.trim();
        if (!trimmed) {
            continue;
        }
        if (trimmed.startsWith("/*") && !trimmed.includes("*/")) {
            open = trimmed;
        } else {
            comments.push(trimmed.startsWith("//") || trimmed.startsWith("/*") ? trimmed : `// ${trimmed}`);
        }
    }
    if (open !== null) {
        comments.push(`${open} */`);
    }
    return comments.map((comment, index) => ({ text: comment, blank: index === 0 && Boolean(old?.[0]?.blank) }));
}

const baseMixin = {
    saveExtraState() {
        const state = { ...this.extra_, ...(this.shapeState_?.() ?? {}) };
        const layout = this.layoutState_();
        if (layout) {
            state.layout = layout;
        } else {
            delete state.layout;
        }
        if (this.isStatement_) {
            state.statement = true;
        } else {
            delete state.statement;
        }
        for (const [key, value] of Object.entries(state)) {
            if (value === null || value === undefined) {
                delete state[key];
            }
        }
        return Object.keys(state).length ? state : null;
    },

    loadExtraState(state) {
        this.extra_ = state && typeof state === "object" ? structuredClone(state) : {};
        this.loadShape_?.(this.extra_);
        if (this.def_.adaptive) {
            this.setStatement_(this.extra_.statement === true);
        }
        const comments = (this.extra_.layout?.before ?? []).map((comment) => comment.text).join("\n");
        this.commentShown_ = comments;
        if (comments && this.canComment_()) {
            this.setCommentText(comments);
        }
    },

    canComment_() {
        return this.def_.comments === true || (this.def_.adaptive === true && this.isStatement_);
    },

    layoutState_() {
        const layout = { ...(this.extra_.layout ?? {}) };
        if (this.canComment_()) {
            const text = this.getCommentText() ?? "";
            if (!text.trim()) {
                delete layout.before;
            } else if (text !== this.commentShown_) {
                layout.before = commentsFromText(text, layout.before);
            }
        }
        return Object.keys(layout).length ? layout : null;
    },

    customContextMenu(options) {
        if (!this.isInFlyout && this.def_.menu) {
            options.push(...this.def_.menu.call(this));
        }
    },

    onchange(event) {
        if (
            event.type === Blockly.Events.BLOCK_CHANGE &&
            event.blockId === this.id &&
            event.element === "field" &&
            !this.isInFlyout &&
            Blockly.Events.getRecordUndo() &&
            this.def_.fieldChanged
        ) {
            Blockly.Events.setGroup(event.group || true);
            this.def_.fieldChanged.call(this, event.name);
            Blockly.Events.setGroup(false);
        }
    },

    labelChanged_() {
        this.refresh_?.();
    },

    /** The bodies' value slots show where a value is wanted, or when they hold one. */
    updateValueSlots_() {
        for (const name of this.bodies_ ?? []) {
            const input = this.getInput(`${name}_VALUE`);
            show(this, input, Boolean(input?.connection?.isConnected() || this.def_.wantsValue?.call(this, name)));
        }
    },

    appendBody_(name, label) {
        this.appendStatementInput(name).setCheck(STATEMENT).appendField(label);
        this.appendValueInput(`${name}_VALUE`).setCheck(VALUE).appendField("result").setVisible(false);
        this.bodies_ = [...(this.bodies_ ?? []), name];
    },
};

const adaptiveMixin = {
    setConnections_(output, stack) {
        if (output && !this.outputConnection) {
            this.setOutput(true, VALUE);
        } else if (!output && this.outputConnection) {
            this.setOutput(false);
        }
        if (stack && !this.previousConnection) {
            this.setPreviousStatement(true, STATEMENT);
            this.setNextStatement(true, STATEMENT);
        } else if (!stack && this.previousConnection) {
            this.setPreviousStatement(false);
            this.setNextStatement(false);
        }
    },
    setStatement_(statement) {
        this.isStatement_ = statement;
        this.setConnections_(!statement, statement);
        this.showSemicolon_(statement);
        this.updateValueSlots_();
    },
    // A call that is a statement ends with `;` (block-like ones don't).
    showSemicolon_(statement) {
        show(this, this.getField("SEMICOLON"), statement);
    },
};

function connect(block, kind) {
    const [shape, check] = kind.split(":");
    switch (shape) {
        case "statement":
            block.setPreviousStatement(true, STATEMENT);
            block.setNextStatement(true, STATEMENT);
            break;
        case "row":
            block.setPreviousStatement(true, check);
            block.setNextStatement(true, check);
            break;
        case "value":
            block.setOutput(true, VALUE);
            break;
        case "type":
            block.setOutput(true, TYPE);
            break;
        case "pattern":
            block.setOutput(true, PATTERN);
            break;
        case "condition":
            block.setOutput(true, LET_CONDITION);
            break;
        default:
            // Declarations stand on their own.
            break;
    }
}

/** Defines the block `type`: `def.init` builds it (`this` is the block), `def.kind` gives its connections. */
function define(type, def) {
    Blockly.Blocks[type] = {
        ...baseMixin,
        ...(def.adaptive ? adaptiveMixin : {}),
        ...def.methods,
        def_: def,
        init() {
            this.extra_ = {};
            this.itemCount_ = 0;
            this.isStatement_ = false;
            this.setStyle(`${def.style}_blocks`);
            this.setInputsInline(true);
            def.init.call(this);
            if (def.adaptive) {
                this.adapting_ = false;
                this.setConnections_(true, false);
                this.setDragStrategy?.(new AdaptiveDragStrategy(this));
            } else {
                connect(this, def.kind ?? "value");
            }
            this.setTooltip(def.tooltip ?? "");
        },
    };
}

// Fields.

const text = (value = "") => new Blockly.FieldTextInput(value);
const name = (naming, value = "") => new FieldName(value, naming);
const flag = (value = false) => new Blockly.FieldCheckbox(value);
const label = (value) => new Blockly.FieldLabel(value);
const hidden = (value = "") => new FieldShown(value, (shown) => shown);

// The "export" checkbox only shows in libraries (scripts without triggers), unless it's checked.
function exportField(block) {
    block.appendDummyInput("EXPORT").appendField(flag(false), "EXPORTED").appendField("export");
    block.updateExport_ = () => {
        const visible = currentPalette().triggers?.length === 0 || block.getFieldValue("EXPORTED") === "TRUE";
        show(block, block.getInput("EXPORT"), visible);
    };
    block.updateExport_();
}

// Names in scope (the dropdown of `get` blocks, §8.2 "dropdown of names in scope").
function patternNames(pattern, found) {
    if (!pattern) {
        return;
    }
    if (pattern.type === "v3_pattern_binding") {
        found.push(pattern.getFieldValue("NAME"));
    }
    for (const input of pattern.inputList) {
        patternNames(input.connection?.targetBlock(), found);
    }
}

function topLevelNames(workspace) {
    const names = [];
    for (const top of workspace?.getTopBlocks(false) ?? []) {
        if (["v3_const", "v3_store", "v3_signal", "v3_function"].includes(top.type)) {
            names.push(top.getFieldValue("NAME"));
        } else if (top.type === "v3_import") {
            names.push(top.getFieldValue("ALIAS") || top.getFieldValue("LIBRARY"));
        }
    }
    return names;
}

/** The names `block` can use: bindings before it and around it, then the script's top-level names. */
export function namesInScope(block) {
    const names = [];
    for (let current = block; current?.getParent(); current = current.getParent()) {
        const parent = current.getParent();
        if (parent.getNextBlock() === current) {
            if (parent.type === "v3_let") {
                patternNames(parent.getInputTargetBlock("TARGET"), names);
            }
            continue;
        }
        switch (parent.type) {
            case "v3_function":
            case "v3_main":
                for (const row of stackOf(parent.getInputTargetBlock("PARAMS"))) {
                    names.push(row.getFieldValue("NAME"));
                }
                break;
            case "v3_for":
                names.push(parent.getFieldValue("FIRST"), parent.getFieldValue("SECOND"));
                break;
            case "v3_arm":
                patternNames(parent.getInputTargetBlock("PATTERN"), names);
                break;
            case "v3_lambda":
                names.push(...parent.parameterNames_());
                break;
            case "v3_if":
                for (const input of parent.inputList) {
                    const condition = input.connection?.targetBlock();
                    if (condition?.type === "v3_let_condition") {
                        patternNames(condition.getInputTargetBlock("PATTERN"), names);
                    }
                }
                break;
            default:
                break;
        }
    }
    const workspace = block.workspace?.isFlyout ? block.workspace.targetWorkspace : block.workspace;
    return [...names, ...topLevelNames(workspace)].filter(Boolean);
}

function typeNames() {
    const types = currentPalette().types;
    return [...new Set(types.names ?? [])];
}

// Declarations.

define("v3_import", {
    style: "function",
    kind: "declaration",
    comments: true,
    tooltip: "Uses a library: its exported items are written `alias.item`.",
    init() {
        this.appendDummyInput()
            .appendField("import")
            .appendField(name("snake", "library"), "LIBRARY")
            .appendField("as")
            .appendField(name("snake"), "ALIAS");
    },
});

function functionInit(block, isMain) {
    const head = block.appendDummyInput("HEAD").appendField("function");
    if (isMain) {
        head.appendField("main");
    } else {
        head.appendField(name("snake", "do_something"), "NAME");
    }
    exportField(block);
    block.appendStatementInput("PARAMS").setCheck(ROWS.parameter).appendField("parameters");
    block.appendValueInput("RESULT").setCheck(TYPE).appendField("result type");
    block.appendBody_("BODY", "do");
}

const functionDef = (isMain) => ({
    style: "function",
    kind: "declaration",
    comments: true,
    tooltip: isMain
        ? "Where the script starts. Its parameters are the trigger and the command's arguments."
        : "A function of the script.",
    init() {
        functionInit(this, isMain);
    },
    wantsValue() {
        return this.getInput("RESULT").connection.isConnected();
    },
    menu() {
        if (!isMain) {
            return [];
        }
        const first = this.getInputTargetBlock("PARAMS");
        const usesTrigger =
            first?.getFieldValue("NAME") === "trigger" &&
            first.getInputTargetBlock("TYPE")?.getFieldValue("NAME") === "Trigger";
        return [
            {
                text: usesTrigger ? "Don't use the trigger" : "Use the trigger",
                enabled: true,
                callback: () => toggleTriggerParameter(this, usesTrigger ? first : null),
            },
        ];
    },
});

// §8.2 `main`: the toggle "use trigger" adds or removes the parameter `trigger: Trigger`.
function toggleTriggerParameter(main, existing) {
    Blockly.Events.setGroup(true);
    if (existing) {
        existing.unplug(true);
        existing.dispose(false);
    } else {
        const row = Blockly.serialization.blocks.append(
            {
                type: "v3_parameter",
                fields: { NAME: "trigger", MUTABLE: false },
                inputs: { TYPE: { block: { type: "v3_type", fields: { LIBRARY: "", NAME: "Trigger" } } } },
            },
            main.workspace,
        );
        main.getInput("PARAMS").connection.connect(row.previousConnection);
    }
    Blockly.Events.setGroup(false);
}

define("v3_function", functionDef(false));
define("v3_main", functionDef(true));

define("v3_parameter", {
    style: "function",
    kind: `row:${ROWS.parameter}`,
    init() {
        this.appendDummyInput()
            .appendField(flag(false), "MUTABLE")
            .appendField("mutable")
            .appendField(name("snake", "value"), "NAME")
            .appendField(":");
        this.appendValueInput("TYPE").setCheck(TYPE);
    },
});

define("v3_field_declaration", {
    style: "function",
    kind: `row:${ROWS.field}`,
    comments: true,
    init() {
        this.appendDummyInput().appendField(name("snake", "name"), "NAME").appendField(":");
        this.appendValueInput("TYPE").setCheck(TYPE);
    },
});

define("v3_record", {
    style: "function",
    kind: "declaration",
    comments: true,
    tooltip: "A record: a value made of named fields.",
    init() {
        this.appendDummyInput().appendField("record").appendField(name("pascal", "Entry"), "NAME");
        exportField(this);
        this.appendStatementInput("FIELDS").setCheck(ROWS.field).appendField("fields");
    },
});

define("v3_variant_declaration", {
    style: "function",
    kind: `row:${ROWS.variant}`,
    comments: true,
    init() {
        this.appendDummyInput().appendField(name("pascal", "Variant"), "NAME");
        this.appendStatementInput("FIELDS").setCheck(ROWS.field).appendField("with");
    },
});

define("v3_enum", {
    style: "function",
    kind: "declaration",
    comments: true,
    tooltip: "An enum: a value that is one of its variants.",
    init() {
        this.appendDummyInput().appendField("enum").appendField(name("pascal", "Kind"), "NAME");
        exportField(this);
        this.appendStatementInput("VARIANTS").setCheck(ROWS.variant).appendField("variants");
    },
});

define("v3_const", {
    style: "function",
    kind: "declaration",
    comments: true,
    tooltip: "A constant: a value computed when the script is saved.",
    init() {
        this.appendDummyInput().appendField("const").appendField(name("screaming", "LIMIT"), "NAME").appendField(":");
        this.appendValueInput("TYPE").setCheck(TYPE);
        this.appendValueInput("VALUE").setCheck(VALUE).appendField("=");
        exportField(this);
    },
});

define("v3_store", {
    style: "function",
    kind: "declaration",
    comments: true,
    tooltip: "A store: a value that is kept between runs. Per user, it holds one value for every user.",
    init() {
        this.appendDummyInput()
            .appendField("store")
            .appendField(name("snake", "count"), "NAME")
            .appendField(":")
            .appendField(flag(false), "PER_USER")
            .appendField("per user");
        this.appendValueInput("TYPE").setCheck(TYPE);
        this.appendValueInput("VALUE").setCheck(VALUE).appendField("=");
        exportField(this);
    },
});

define("v3_signal", {
    style: "function",
    kind: "declaration",
    comments: true,
    tooltip: "A signal that scripts can send and wait for.",
    init() {
        this.appendDummyInput().appendField("signal").appendField(name("snake", "done"), "NAME");
        exportField(this);
    },
});

// Types (the type picker, §8.2).

define("v3_type", {
    style: "comment",
    kind: "type",
    tooltip: "A type. List, Map and Option take the types of their items.",
    init() {
        this.appendDummyInput("HEAD")
            .appendField(hidden(), "LIBRARY")
            .appendField(new FieldChoice("Int", typeNames), "NAME");
        this.appendDummyInput("END").appendField(">").setVisible(false);
    },
    methods: {
        ...itemsShape(
            "argCount",
            argumentNames,
            function (index) {
                this.appendValueInput(`ARG${index}`).setCheck(TYPE).appendField(index ? "," : "<");
            },
            { save: (count) => count || null },
        ),
        relabel_() {
            show(this, this.getInput("END"), this.itemCount_ > 0);
        },
    },
    fieldChanged(field) {
        if (field === "NAME") {
            const count = currentPalette().types.generic?.[this.getFieldValue("NAME")] ?? 0;
            changeShape(this, () => this.setCount_(count));
        }
    },
});

define("v3_type_optional", {
    style: "comment",
    kind: "type",
    tooltip: "An optional type: a value or none.",
    init() {
        this.appendValueInput("INNER").setCheck(TYPE);
        this.appendDummyInput().appendField("?");
    },
});

define("v3_type_bounded", {
    style: "comment",
    kind: "type",
    tooltip: "A number in a range (only for main's parameters).",
    init() {
        this.appendDummyInput()
            .appendField(hidden("Int"), "BASE")
            .appendField("(")
            .appendField(text("1"), "LOW")
            .appendField(new FieldFlag("..=", "..<"), "INCLUSIVE")
            .appendField(text("10"), "HIGH")
            .appendField(")");
    },
});

// Statements.

define("v3_let", {
    style: "variable",
    kind: "statement",
    comments: true,
    tooltip: "Gives a value a name. Mutable names can be changed with “set”.",
    init() {
        this.appendDummyInput().appendField("let").appendField(flag(false), "MUTABLE").appendField("mutable");
        this.appendValueInput("TARGET").setCheck(PATTERN);
        this.appendValueInput("TYPE").setCheck(TYPE).appendField(":");
        this.appendValueInput("VALUE").setCheck(VALUE).appendField("=");
        this.appendDummyInput("SHADOWS").appendField(label("(shadows an earlier name)")).setVisible(false);
    },
    methods: {
        // §8.2: a name that shadows an earlier one is marked in the block.
        updateShadowing_() {
            const target = this.getInputTargetBlock("TARGET");
            const bound = target?.type === "v3_pattern_binding" ? target.getFieldValue("NAME") : null;
            const shadows = bound !== null && namesInScope(this).includes(bound);
            show(this, this.getInput("SHADOWS"), shadows);
        },
    },
});

const ASSIGNMENTS = ["=", "+=", "-=", "*=", "/=", "%="];

define("v3_set", {
    style: "variable",
    kind: "statement",
    comments: true,
    tooltip: "Changes a mutable name, a store or an item of one.",
    init() {
        this.appendValueInput("PLACE").setCheck(VALUE).appendField("set");
        this.appendValueInput("VALUE")
            .setCheck(VALUE)
            .appendField(new Blockly.FieldDropdown(ASSIGNMENTS.map((op) => [op, op])), "OP");
    },
});

define("v3_for", {
    style: "control",
    kind: "statement",
    comments: true,
    tooltip: "Repeats the body for every item of a list, every key and value of a map, or every number of a range.",
    init() {
        this.appendDummyInput()
            .appendField("for each")
            .appendField(name("snake", "item"), "FIRST")
            .appendField(",")
            .appendField(name("snake"), "SECOND");
        this.appendValueInput("ITERABLE").setCheck(VALUE).appendField("in");
        this.appendBody_("BODY", "do");
    },
});

define("v3_while", {
    style: "control",
    kind: "statement",
    comments: true,
    tooltip: "Repeats the body while the condition is true.",
    init() {
        this.appendValueInput("CONDITION").setCheck(VALUE).appendField("while");
        this.appendBody_("BODY", "do");
    },
});

for (const [type, word, tooltip] of [
    ["v3_break", "break", "Leaves the loop."],
    ["v3_continue", "continue", "Goes on with the next round of the loop."],
]) {
    define(type, {
        style: "control",
        kind: "statement",
        comments: true,
        tooltip,
        init() {
            this.appendDummyInput().appendField(word);
        },
    });
}

define("v3_return", {
    style: "function",
    kind: "statement",
    comments: true,
    tooltip: "Leaves the function, with its result if it has one.",
    init() {
        this.appendValueInput("VALUE").setCheck(VALUE).appendField("return");
    },
});

define("v3_spawn", {
    style: "function",
    kind: "statement",
    comments: true,
    tooltip: "Starts a call without waiting for it.",
    init() {
        this.appendValueInput("CALL").setCheck(VALUE).appendField("spawn");
    },
});

define("v3_raw_statement", {
    style: "raw",
    kind: "statement",
    comments: true,
    tooltip: "Code as typed: statements, or a declaration on its own.",
    init() {
        this.appendDummyInput().appendField("code").appendField(new FieldMultilineInput(""), "CODE");
    },
});

define("v3_raw_expression", {
    style: "raw",
    tooltip: "A value as typed code.",
    init() {
        this.appendDummyInput().appendField(new FieldMultilineInput(""), "CODE");
    },
});

// Literals.

define("v3_number", {
    style: "math",
    tooltip: "A number: a whole number (Int) or one with a fraction (Float).",
    init() {
        this.appendDummyInput()
            .appendField(text("0"), "NUM")
            .appendField(new Blockly.FieldDropdown([["Int", "Int"], ["Float", "Float"]]), "KIND");
    },
});

define("v3_duration", {
    style: "math",
    tooltip: "A duration.",
    init() {
        const units = [["ms", "ms"], ["s", "s"], ["m", "m"], ["h", "h"]];
        this.appendDummyInput().appendField(text("1"), "AMOUNT").appendField(new Blockly.FieldDropdown(units), "UNIT");
    },
});

define("v3_bool", {
    style: "logic",
    init() {
        this.appendDummyInput().appendField(new FieldFlag("true", "false"), "BOOL");
    },
});

define("v3_none", {
    style: "logic",
    tooltip: "No value (for an optional type).",
    init() {
        this.appendDummyInput().appendField("none");
    },
});

// The assets' dropdown options (#704): their names, storing their IDs; `value` stays an option even if no asset has it.
function assetOptions(value) {
    const options = (currentPalette().assets ?? []).map((asset) => [asset.name, asset.id]);
    if (!options.some(([, id]) => id === value)) {
        options.unshift([value ? `${value} (missing)` : "(choose an asset)", value]);
    }
    return options;
}

define("v3_text", {
    style: "text",
    tooltip: "A text. Raw texts keep backslashes and braces as they are.",
    init() {
        this.appendDummyInput("MAIN")
            .appendField("“")
            .appendField(text(""), "TEXT")
            .appendField("”")
            .appendField(flag(false), "RAW")
            .appendField("raw");
    },
    methods: {
        /** In an input that expects an `Asset`, the text is a dropdown of the assets (#704): it shows their names and
         * stores their IDs, as the code does. Elsewhere it's a text field again. */
        refresh_() {
            const target = this.outputConnection?.targetConnection;
            const parent = target?.getSourceBlock();
            const input = target?.getParentInput();
            const expected = parent && input ? expectedType(parent, input.name) : null;
            const wantsAsset = expected?.replace(/\?$/u, "") === "Asset";
            const field = this.getField("TEXT");
            const isDropdown = field instanceof Blockly.FieldDropdown;
            if (wantsAsset === isDropdown || !field) {
                return;
            }
            const value = field.getValue() ?? "";
            const main = this.getInput("MAIN");
            const index = main.fieldRow.indexOf(field);
            main.removeField("TEXT");
            if (wantsAsset) {
                const first = currentPalette().assets?.[0]?.id;
                const fresh = new Blockly.FieldDropdown(() => assetOptions(this.getFieldValue("TEXT") ?? value));
                main.insertFieldAt(index, fresh, "TEXT");
                fresh.setValue(value);
                if (!value && first) {
                    this.setFieldValue(first, "TEXT");
                }
            } else {
                main.insertFieldAt(index, text(value), "TEXT");
            }
            this.getField("RAW")?.setVisible(!wantsAsset);
            main.fieldRow.find((item) => item.getText?.() === "raw")?.setVisible(!wantsAsset);
            if (this.rendered) {
                this.queueRender();
            }
        },
    },
});

define("v3_text_values", {
    style: "text",
    tooltip: "A text with values in it. “:?” shows a value as the code would write it.",
    init() {
        this.parts_ = [];
        this.appendDummyInput("HEAD").appendField("“");
        this.appendDummyInput("END").appendField("”");
    },
    methods: {
        setParts_(parts) {
            let kept = 0;
            while (kept < this.parts_.length && kept < parts.length && this.parts_[kept] === parts[kept]) {
                kept += 1;
            }
            while (this.parts_.length > kept) {
                const index = this.parts_.length - 1;
                if (this.parts_[index] === "value") {
                    unplug(this, `PART${index}`);
                    this.removeInput(`PART${index}`);
                } else {
                    this.removeInput(`TEXT${index}`);
                }
                this.parts_.pop();
            }
            for (let index = kept; index < parts.length; index += 1) {
                if (parts[index] === "value") {
                    this.appendValueInput(`PART${index}`)
                        .setCheck(VALUE)
                        .appendField(flag(false), `DEBUG${index}`)
                        .appendField(":?");
                    this.moveInputBefore(`PART${index}`, "END");
                } else {
                    this.appendDummyInput(`TEXT${index}`).appendField(text(""), `PART${index}`);
                    this.moveInputBefore(`TEXT${index}`, "END");
                }
                this.parts_.push(parts[index]);
            }
        },
        shapeState_() {
            return { parts: [...this.parts_] };
        },
        loadShape_(state) {
            this.setParts_(Array.isArray(state.parts) ? state.parts.map((kind) => (kind === "value" ? "value" : "text")) : []);
        },
    },
    menu() {
        const change = (parts) => () => changeShape(this, () => this.setParts_(parts));
        return [
            { text: "Add text", enabled: true, callback: change([...this.parts_, "text"]) },
            { text: "Add value", enabled: true, callback: change([...this.parts_, "value"]) },
            { text: "Remove the last part", enabled: this.parts_.length > 0, callback: change(this.parts_.slice(0, -1)) },
        ];
    },
});

// Names, fields, items.

define("v3_get", {
    style: "variable",
    tooltip: "The value of a name: a variable, parameter, constant, store or signal.",
    init() {
        this.appendDummyInput().appendField(new FieldChoice("name", namesInScope), "NAME");
    },
});

function fieldChoices(block) {
    const target = staticType(block.getInputTargetBlock("TARGET"));
    const record = target ? declaredType(target.replace(/\?$/u, "")) : null;
    if (record?.fields) {
        return record.fields.map((field) => field.name);
    }
    return [...new Set(records().flatMap((type) => type.fields.map((field) => field.name)))].sort();
}

define("v3_field", {
    style: "variable",
    tooltip: "A field of a record. With “?.”, an optional record gives none instead.",
    init() {
        this.appendValueInput("TARGET").setCheck(VALUE);
        this.appendDummyInput()
            .appendField(new FieldFlag("?.", "."), "OPTIONAL")
            .appendField(new FieldChoice("name", fieldChoices), "FIELD");
    },
});

define("v3_item_at", {
    style: "list",
    tooltip: "An item of a list (by its index) or of a map or per-user store (by its key).",
    init() {
        this.appendValueInput("TARGET").setCheck(VALUE);
        this.appendValueInput("INDEX").setCheck(VALUE).appendField("[");
        this.appendDummyInput().appendField("]");
    },
});

// Calls (§8.1 "generated blocks": the argument slots come from the signature).

function parameterLabel(parameter, index) {
    const optional = parameter.default !== null && parameter.default !== undefined;
    return `${index ? ", " : ""}${parameter.name}${optional ? " (optional)" : ""}:`;
}

// `grow`: the block gets a slot for every parameter of its function (calls; a method's signature depends on the
// receiver, which may not be known yet).
function argumentsMethods(signatureOf, grow) {
    return {
        ...itemsShape("argCount", argumentNames, function (index) {
            this.appendValueInput(`ARG${index}`).setCheck(VALUE);
        }),
        relabel_() {
            const parameters = signatureOf.call(this)?.parameters ?? [];
            this.minItems_ = parameters.length;
            // A function with a known signature has a slot per parameter; others (e.g. of libraries) get ⊕/⊖.
            show(this, this.getInput("BUTTONS"), !signatureOf.call(this));
            labelArguments(this, (index) =>
                parameters[index] ? parameterLabel(parameters[index], index) : index ? "," : "",
            );
            updateButtons(this);
        },
        refresh_() {
            // The name shows the namespace, which may have been set after it.
            const name = this.getField("NAME");
            if (name && name.getText() !== this.shownName_) {
                this.shownName_ = name.getText();
                name.forceRerender();
            }
            const signature = signatureOf.call(this);
            if (grow) {
                this.setCount_(Math.max(this.itemCount_, signature?.parameters.length ?? 0));
            } else {
                this.relabel_();
            }
            this.setTooltip(signature?.text ?? this.def_.tooltip ?? "");
        },
    };
}

function namespacePrefix(field) {
    const namespace = field.getSourceBlock()?.getFieldValue("NAMESPACE");
    return namespace ? `${namespace}.` : "";
}

function callSignatureOf() {
    return callSignature(this.getFieldValue("NAMESPACE"), this.getFieldValue("NAME"));
}

define("v3_call", {
    style: "action",
    adaptive: true,
    init() {
        this.appendDummyInput("HEAD")
            .appendField(new FieldShown(""), "NAMESPACE")
            .appendField(new FieldShown("", (shown, field) => `${namespacePrefix(field)}${shown}(`), "NAME");
        this.getField("NAMESPACE").setVisible(false);
        this.appendDummyInput("END").appendField(")").appendField(";", "SEMICOLON");
        addButtons(this, "argument");
        this.getField("SEMICOLON").setVisible(false);
    },
    methods: argumentsMethods(callSignatureOf, true),
    menu() {
        return callSignatureOf.call(this) ? [] : itemMenu(this, "argument");
    },
});

function methodSignatureOf() {
    const methods = methodsFor(staticType(this.getInputTargetBlock("TARGET")));
    return methods.find((method) => method.name === this.getFieldValue("NAME")) ?? null;
}

define("v3_method", {
    style: "action",
    adaptive: true,
    tooltip: "A method of the value.",
    init() {
        this.appendValueInput("TARGET").setCheck(VALUE);
        this.appendDummyInput("HEAD")
            .appendField(new FieldFlag("?.", "."), "OPTIONAL")
            .appendField(
                new FieldChoice("length", (block) => [
                    ...new Set(methodsFor(staticType(block.getInputTargetBlock("TARGET"))).map((method) => method.name)),
                ]),
                "NAME",
            )
            .appendField("(");
        this.appendDummyInput("END").appendField(")").appendField(";", "SEMICOLON");
        addButtons(this, "argument");
        this.getField("SEMICOLON").setVisible(false);
    },
    methods: argumentsMethods(methodSignatureOf, false),
    fieldChanged(field) {
        if (field === "NAME") {
            const count = methodSignatureOf.call(this)?.parameters.length ?? this.itemCount_;
            changeShape(this, () => this.setCount_(count));
        }
    },
    menu() {
        return itemMenu(this, "argument");
    },
});

// Control flow.

/** Whether the value of `block` (an `if`, `match` or block in value form) is used: it isn't a statement, and where it
 * is the trailing value of a body, that body gives a value (e.g. not the last `if` of a function without a result). */
function valueUsed(block) {
    if (block.isStatement_) {
        return false;
    }
    const parent = block.getParent();
    const body = /^(.*)_VALUE$/u.exec(parent?.getInputWithBlock(block)?.name ?? "")?.[1];
    if (body && parent.bodies_?.includes(body)) {
        return Boolean(parent.def_.wantsValue?.call(parent, body));
    }
    return true;
}

function wantsValueAsValue() {
    return valueUsed(this);
}

define("v3_block", {
    style: "control",
    adaptive: true,
    tooltip: "A block of statements with its own names; as a value, its result.",
    init() {
        this.appendBody_("BODY", "block");
    },
    wantsValue: wantsValueAsValue,
});

define("v3_if", {
    style: "control",
    adaptive: true,
    tooltip: "Runs a branch if its condition is true (or its pattern matches). As a value, the branch's result.",
    init() {
        this.elseIfCount_ = 0;
        this.hasElse_ = false;
        this.appendValueInput("IF0").setCheck([VALUE, LET_CONDITION]).appendField("if");
        this.appendBody_("DO0", "then");
    },
    wantsValue: wantsValueAsValue,
    methods: {
        setShape_(elseIfCount, hasElse) {
            while (this.elseIfCount_ > elseIfCount) {
                const index = this.elseIfCount_;
                for (const input of [`IF${index}`, `DO${index}`, `DO${index}_VALUE`]) {
                    unplug(this, input);
                    this.removeInput(input);
                }
                this.bodies_ = this.bodies_.filter((body) => body !== `DO${index}`);
                this.elseIfCount_ -= 1;
            }
            while (this.elseIfCount_ < elseIfCount) {
                const index = this.elseIfCount_ + 1;
                this.appendValueInput(`IF${index}`).setCheck([VALUE, LET_CONDITION]).appendField("else if");
                this.appendBody_(`DO${index}`, "then");
                if (this.getInput("ELSE")) {
                    for (const input of [`IF${index}`, `DO${index}`, `DO${index}_VALUE`]) {
                        this.moveInputBefore(input, "ELSE");
                    }
                }
                this.elseIfCount_ = index;
            }
            if (hasElse && !this.hasElse_) {
                this.appendBody_("ELSE", "else");
            } else if (!hasElse && this.hasElse_) {
                unplug(this, "ELSE");
                unplug(this, "ELSE_VALUE");
                this.removeInput("ELSE");
                this.removeInput("ELSE_VALUE");
                this.bodies_ = this.bodies_.filter((body) => body !== "ELSE");
            }
            this.hasElse_ = hasElse;
            this.updateValueSlots_();
        },
        shapeState_() {
            return { elseIfCount: this.elseIfCount_, hasElse: this.hasElse_ };
        },
        loadShape_(state) {
            this.setShape_(Math.max(0, Number(state.elseIfCount) || 0), state.hasElse === true);
        },
    },
    menu() {
        const change = (elseIfCount, hasElse) => () => changeShape(this, () => this.setShape_(elseIfCount, hasElse));
        return [
            { text: "Add “else if”", enabled: true, callback: change(this.elseIfCount_ + 1, this.hasElse_) },
            {
                text: "Remove the last “else if”",
                enabled: this.elseIfCount_ > 0,
                callback: change(this.elseIfCount_ - 1, this.hasElse_),
            },
            {
                text: this.hasElse_ ? "Remove “else”" : "Add “else”",
                enabled: true,
                callback: change(this.elseIfCount_, !this.hasElse_),
            },
        ];
    },
});

define("v3_let_condition", {
    style: "control",
    kind: "condition",
    tooltip: "“if let”: the branch runs if the value matches the pattern, with its names.",
    init() {
        this.appendValueInput("PATTERN").setCheck(PATTERN).appendField("let");
        this.appendValueInput("VALUE").setCheck(VALUE).appendField("=");
    },
});

define("v3_match", {
    style: "control",
    adaptive: true,
    tooltip: "Runs the first arm whose pattern matches the value. “Add missing arms” adds one per uncovered variant.",
    init() {
        this.appendValueInput("SCRUTINEE").setCheck(VALUE).appendField("match");
        this.appendStatementInput("ARMS").setCheck(ROWS.arm);
    },
    methods: {
        updateValueSlots_() {
            baseMixin.updateValueSlots_.call(this);
            for (const arm of stackOf(this.getInputTargetBlock("ARMS"))) {
                arm.updateValueSlots_();
            }
        },
    },
    menu() {
        return [{ text: "Add missing arms", enabled: true, callback: () => editorHooks.addMissingArms(this) }];
    },
});

define("v3_when_triggered", {
    style: "event",
    adaptive: true,
    tooltip:
        "One arm per trigger of the script. Its arms follow the script's triggers: enabling a trigger adds its arm, " +
        "disabling one removes it.",
    init() {
        this.appendDummyInput()
            .appendField("when triggered")
            .appendField(new FieldShown("trigger", (shown) => `(${shown})`), "NAME");
        this.appendStatementInput("ARMS").setCheck(ROWS.arm);
    },
    methods: {
        updateValueSlots_() {
            for (const arm of stackOf(this.getInputTargetBlock("ARMS"))) {
                arm.updateValueSlots_();
            }
        },
    },
    menu() {
        return [{ text: "Add missing arms", enabled: true, callback: () => editorHooks.addMissingArms(this) }];
    },
});

// Arms and lambdas have either a value (`VALUE`) or a block of statements (`BODY`, with its value slot).
function setBlockBody(block, isBlock) {
    const hasBlock = Boolean(block.getInput("BODY"));
    if (isBlock && !hasBlock) {
        unplug(block, "VALUE");
        block.removeInput("VALUE");
        block.appendBody_("BODY", "=>");
    } else if (!isBlock && hasBlock) {
        for (const input of ["BODY", "BODY_VALUE"]) {
            unplug(block, input);
            block.removeInput(input);
        }
        block.bodies_ = [];
        block.appendValueInput("VALUE").setCheck(VALUE).appendField("=>");
    }
    block.updateValueSlots_();
}

function blockBodyMenu(block) {
    const isBlock = Boolean(block.getInput("BODY"));
    return {
        text: isBlock ? "Use a single value" : "Use a block of statements",
        enabled: true,
        callback: () => changeShape(block, () => setBlockBody(block, !isBlock)),
    };
}

define("v3_arm", {
    style: "control",
    kind: `row:${ROWS.arm}`,
    comments: true,
    init() {
        this.appendValueInput("PATTERN").setCheck(PATTERN);
        this.appendValueInput("VALUE").setCheck(VALUE).appendField("=>");
    },
    // A block arm gives a value where its `match` is a value.
    wantsValue() {
        const match = this.getSurroundParent();
        return Boolean(match && valueUsed(match));
    },
    methods: {
        shapeState_() {
            return { block: this.getInput("BODY") ? true : null };
        },
        loadShape_(state) {
            setBlockBody(this, state.block === true);
        },
    },
    menu() {
        return [blockBodyMenu(this)];
    },
});

// Operators.

const OPERATORS = {
    v3_arithmetic: ["+", "-", "*", "/", "%"],
    v3_compare: ["==", "!=", "<", "<=", ">", ">="],
    v3_logic: ["and", "or"],
    v3_default: ["??"],
    v3_range: ["..<", "..="],
};
const OPERATOR_STYLES = { v3_arithmetic: "math", v3_compare: "logic", v3_logic: "logic", v3_default: "logic", v3_range: "math" };

for (const [type, operators] of Object.entries(OPERATORS)) {
    define(type, {
        style: OPERATOR_STYLES[type],
        init() {
            this.appendValueInput("LEFT").setCheck(VALUE);
            this.appendValueInput("RIGHT")
                .setCheck(VALUE)
                .appendField(new Blockly.FieldDropdown(operators.map((op) => [op, op])), "OP");
        },
    });
}

define("v3_not", {
    style: "logic",
    init() {
        this.appendValueInput("VALUE").setCheck(VALUE).appendField("not");
    },
});

define("v3_negate", {
    style: "math",
    init() {
        this.appendValueInput("VALUE").setCheck(VALUE).appendField("−");
    },
});

// Enums and records (dropdowns from the palette's types).

function variantMethods(inputCheck) {
    return {
        ...itemsShape(
            "argCount",
            argumentNames,
            function (index) {
                this.appendValueInput(`ARG${index}`).setCheck(inputCheck);
            },
            { save: (count) => count || null },
        ),
        variant_() {
            return (
                enumNamed(this.getFieldValue("ENUM"))?.variants.find(
                    (variant) => variant.name === this.getFieldValue("VARIANT"),
                ) ?? null
            );
        },
        relabel_() {
            const fields = this.variant_()?.fields ?? [];
            labelArguments(this, (index) =>
                fields[index] ? `${index ? ", " : "("}${fields[index].name}:` : index ? "," : "(",
            );
            show(this, this.getInput("END"), this.itemCount_ > 0);
        },
        refresh_() {
            this.relabel_();
        },
    };
}

function variantInit(block) {
    block
        .appendDummyInput("HEAD")
        .appendField(new FieldShown("", (library) => (library ? `${library}.` : "")), "LIBRARY")
        .appendField(
            new FieldChoice("Kind", () => enums().map((type) => type.name)),
            "ENUM",
        )
        .appendField("::")
        .appendField(
            new FieldChoice("Variant", (self) =>
                (enumNamed(self.getFieldValue("ENUM"))?.variants ?? []).map((variant) => variant.name),
            ),
            "VARIANT",
        );
    block.appendDummyInput("END").appendField(")").setVisible(false);
}

function variantChanged(field) {
    if (field === "ENUM") {
        const first = enumNamed(this.getFieldValue("ENUM"))?.variants[0];
        if (first && first.name !== this.getFieldValue("VARIANT")) {
            this.setFieldValue(first.name, "VARIANT");
            return;
        }
    }
    if (field === "ENUM" || field === "VARIANT") {
        const fields = this.variant_()?.fields;
        changeShape(this, () => this.setCount_(fields?.length ?? 0));
    }
}

define("v3_variant", {
    style: "variable",
    tooltip: "A variant of an enum, with the values of its fields.",
    init() {
        variantInit(this);
    },
    methods: variantMethods(VALUE),
    fieldChanged: variantChanged,
});

define("v3_fulfill", {
    style: "event",
    tooltip: "The redemption is fulfilled (the viewer keeps paying the points).",
    init() {
        this.appendDummyInput().appendField("fulfill");
    },
});

define("v3_refund", {
    style: "event",
    tooltip: "The redemption is refunded, with a reason.",
    init() {
        this.appendValueInput("REASON").setCheck(VALUE).appendField("refund, because");
    },
});

define("v3_record_value", {
    style: "variable",
    tooltip: "A record value. “copy of” takes the other fields from another record.",
    init() {
        this.recordFields_ = [];
        this.hasBase_ = false;
        this.appendDummyInput("HEAD")
            .appendField(new FieldShown("", (library) => (library ? `${library}.` : "")), "LIBRARY")
            .appendField(new FieldChoice("Entry", () => records().map((type) => type.name)), "NAME")
            .appendField("{");
        this.appendDummyInput("END").appendField("}");
    },
    methods: {
        setFields_(fields, hasBase) {
            const values = new Map();
            this.recordFields_.forEach((field, index) => {
                const target = this.getInputTargetBlock(`FIELD${index}`);
                if (target) {
                    values.set(field.name, target);
                    target.unplug();
                }
                this.removeInput(`FIELD${index}`, true);
            });
            this.recordFields_ = fields;
            fields.forEach((field, index) => {
                const input = field.shorthand
                    ? this.appendDummyInput(`FIELD${index}`).appendField(`${field.name},`)
                    : this.appendValueInput(`FIELD${index}`).setCheck(VALUE).appendField(`${field.name}:`);
                this.moveInputBefore(`FIELD${index}`, this.getInput("BASE") ? "BASE" : "END");
                const value = values.get(field.name);
                if (value && input.connection) {
                    input.connection.connect(value.outputConnection);
                }
            });
            if (hasBase && !this.getInput("BASE")) {
                this.appendValueInput("BASE").setCheck(VALUE).appendField("copy of");
                this.moveInputBefore("BASE", "END");
            } else if (!hasBase && this.getInput("BASE")) {
                unplug(this, "BASE");
                this.removeInput("BASE");
            }
            this.hasBase_ = hasBase;
        },
        shapeState_() {
            return { fields: this.recordFields_.map((field) => ({ ...field })), base: this.hasBase_ || null };
        },
        loadShape_(state) {
            const fields = Array.isArray(state.fields)
                ? state.fields.map((field) => ({ name: String(field?.name ?? ""), shorthand: field?.shorthand === true }))
                : [];
            this.setFields_(fields, state.base === true);
        },
    },
    // "the record block's fields come from the chosen type" (§8.2).
    fieldChanged(field) {
        if (field !== "NAME") {
            return;
        }
        const record = declaredType(this.getFieldValue("NAME"));
        if (record?.fields) {
            const fields = record.fields.map((item) => ({ name: item.name, shorthand: false }));
            changeShape(this, () => this.setFields_(fields, this.hasBase_));
        }
    },
    menu() {
        return [
            {
                text: this.hasBase_ ? "Don't copy another record" : "Copy the other fields from another record",
                enabled: true,
                callback: () => changeShape(this, () => this.setFields_(this.recordFields_, !this.hasBase_)),
            },
        ];
    },
});

// Lists, maps and lambdas.

define("v3_list", {
    style: "list",
    tooltip: "A list of values.",
    init() {
        this.appendDummyInput("HEAD").appendField("[");
        this.appendDummyInput("END").appendField("]");
        addButtons(this, "item");
    },
    methods: itemsShape(
        "itemCount",
        (index) => [`ITEM${index}`],
        function (index) {
            this.appendValueInput(`ITEM${index}`).setCheck(VALUE).appendField(index ? "," : "");
        },
    ),
    menu() {
        return itemMenu(this, "item");
    },
});

define("v3_map", {
    style: "list",
    tooltip: "A map from keys to values.",
    init() {
        this.appendDummyInput("HEAD").appendField("map [");
        this.appendDummyInput("END").appendField("]");
        addButtons(this, "entry");
    },
    methods: itemsShape(
        "itemCount",
        (index) => [`KEY${index}`, `VALUE${index}`],
        function (index) {
            this.appendValueInput(`KEY${index}`).setCheck(VALUE).appendField(index ? "," : "");
            this.appendValueInput(`VALUE${index}`).setCheck(VALUE).appendField(":");
        },
    ),
    menu() {
        return itemMenu(this, "entry");
    },
});

define("v3_lambda", {
    style: "list",
    tooltip: "A function value for a built-in like map or filter: its parameters and its result.",
    init() {
        this.appendDummyInput("HEAD").appendField("|");
        this.appendDummyInput("END").appendField("|");
        addButtons(this, "parameter");
        this.appendValueInput("VALUE").setCheck(VALUE).appendField("=>");
    },
    wantsValue() {
        return true;
    },
    methods: {
        parameterNames_() {
            const names = [];
            for (let index = 0; index < this.itemCount_; index += 1) {
                names.push(this.getFieldValue(`P${index}`));
            }
            return names;
        },
        setCount_(count, names = []) {
            setItems(this, count, {
                names: (index) => [`PARAM${index}`],
                make: (index) =>
                    this.appendDummyInput(`PARAM${index}`)
                        .appendField(index ? "," : "")
                        .appendField(name("snake", names[index] ?? `x${index || ""}`), `P${index}`),
            });
            updateButtons(this);
        },
        shapeState_() {
            return { parameters: this.parameterNames_(), block: this.getInput("BODY") ? true : null };
        },
        loadShape_(state) {
            const names = Array.isArray(state.parameters) ? state.parameters.map(String) : [];
            this.setCount_(0);
            this.setCount_(names.length, names);
            setBlockBody(this, state.block === true);
        },
    },
    menu() {
        return [...itemMenu(this, "parameter"), blockBodyMenu(this)];
    },
});

for (const [type, word, tooltip] of [
    ["v3_as", "convert", "Converts a value to another type (as<T>)."],
    ["v3_parse", "parse", "Reads a value of a type from a text (parse<T>); none if the text isn't one."],
]) {
    define(type, {
        style: type === "v3_as" ? "math" : "text",
        tooltip,
        init() {
            this.appendValueInput("TYPE").setCheck(TYPE).appendField(word).appendField("to");
            this.appendValueInput("VALUE").setCheck(VALUE).appendField(":");
        },
    });
}

// Patterns (§8.2 "pattern family").

define("v3_pattern_wildcard", {
    style: "logic",
    kind: "pattern",
    tooltip: "Matches anything.",
    init() {
        this.appendDummyInput().appendField("_");
    },
});

define("v3_pattern_binding", {
    style: "logic",
    kind: "pattern",
    tooltip: "Matches anything and gives it a name.",
    init() {
        this.appendDummyInput().appendField(name("snake", "value"), "NAME");
    },
});

define("v3_pattern_variant", {
    style: "logic",
    kind: "pattern",
    tooltip: "Matches a variant of an enum, with patterns for its fields.",
    init() {
        variantInit(this);
    },
    methods: variantMethods(PATTERN),
    fieldChanged: variantChanged,
});

define("v3_pattern_int", {
    style: "logic",
    kind: "pattern",
    init() {
        this.appendDummyInput().appendField(text("0"), "VALUE");
    },
});

define("v3_pattern_text", {
    style: "logic",
    kind: "pattern",
    init() {
        this.appendDummyInput()
            .appendField("“")
            .appendField(text(""), "TEXT")
            .appendField("”")
            .appendField(flag(false), "RAW")
            .appendField("raw");
    },
});

define("v3_pattern_bool", {
    style: "logic",
    kind: "pattern",
    init() {
        this.appendDummyInput().appendField(new FieldFlag("true", "false"), "BOOL");
    },
});

define("v3_pattern_range", {
    style: "logic",
    kind: "pattern",
    tooltip: "Matches the whole numbers in a range.",
    init() {
        this.appendDummyInput()
            .appendField(text("1"), "LOW")
            .appendField(new FieldFlag("..=", "..<"), "INCLUSIVE")
            .appendField(text("10"), "HIGH");
    },
});

define("v3_pattern_alternative", {
    style: "logic",
    kind: "pattern",
    tooltip: "Matches if one of the patterns matches.",
    init() {
        this.minItems_ = 2;
        this.appendDummyInput("END");
        addButtons(this, "alternative");
    },
    methods: itemsShape(
        "itemCount",
        (index) => [`ITEM${index}`],
        function (index) {
            this.appendValueInput(`ITEM${index}`).setCheck(PATTERN).appendField(index ? "|" : "");
        },
    ),
    menu() {
        return itemMenu(this, "alternative");
    },
});

// Comments only on the blocks whose comments the code keeps (declarations, statements, rows and arms).
export function registerCommentMenu() {
    const registry = Blockly.ContextMenuRegistry.registry;
    if (registry.getItem("blockComment")) {
        registry.unregister("blockComment");
    }
    const commentType = Blockly.icons.CommentIcon.TYPE;
    registry.register({
        id: "blockComment",
        weight: 2,
        scopeType: Blockly.ContextMenuRegistry.ScopeType.BLOCK,
        displayText(scope) {
            return scope.block.hasIcon(commentType) ? Blockly.Msg.REMOVE_COMMENT : Blockly.Msg.ADD_COMMENT;
        },
        preconditionFn(scope) {
            const block = scope.block;
            const possible =
                block && !block.isInFlyout && block.isEditable() && !block.isCollapsed() && block.canComment_?.();
            return possible ? "enabled" : "hidden";
        },
        callback(scope) {
            const block = scope.block;
            block.setCommentText(block.hasIcon(commentType) ? null : "");
        },
    });
}

/** After blocks were loaded or changed: the parts that depend on the other blocks (labels from signatures, value
 * slots, the "export" checkboxes, shadowing marks). */
export function refreshBlocks(workspace) {
    for (const block of workspace.getAllBlocks(false)) {
        block.refresh_?.();
        block.updateValueSlots_?.();
        block.updateExport_?.();
        block.updateShadowing_?.();
    }
}
