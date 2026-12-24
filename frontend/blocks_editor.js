// The "Blocks" tab of the script editors (#436): a Blockly workspace for the script in the code field.
// Built separately (static/js/blocks_editor.bundle.js) and only loaded when the Blocks tab is opened
// (frontend/components/blocks-editor.js), because Blockly is large.
//
// The code is the truth. Opening the tab asks the server for the blocks of the code (it uses the real parser); every
// change of the blocks asks the server for their code and puts it into the code field, which is what is saved and
// tested. The block types and the toolbox come from the server too (generated from the typed built-in functions).
import * as Blockly from "blockly/core";
// The plain messages file (an alias of scripts/build-blocks-editor.mjs), not the larger ESM wrapper.
import English from "blockly-messages-en";
import { registerFieldMultilineInput } from "@blockly/field-multilineinput";

const SYNC_DELAY_MS = 300;

let palettePromise = null;
let isSetUp = false;
// The editor of the last mounted script editor; disposed when the next one mounts (the editor's form is replaced
// when saving finds problems).
let mounted = null;

// The colours of the block categories: CSS custom properties of the design tokens (`--cb-block-<name>`, in
// frontend/styles/blocks-editor.css), so they follow the page's theme. They are the accents (#474): a block is the
// surface colour tinted with its category's colour (`--cb-block-tint`), with an edge in that colour, like the app's
// cards; the block texts have the page's text colour.
const BLOCK_CATEGORIES = [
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

function token(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

// A colour as [r, g, b], from "#rrggbb", "#rgb" or "rgb(r, g, b)" (the forms custom properties come in).
function channels(colour) {
    const hex = /^#([\da-f]{3}|[\da-f]{6})$/iu.exec(colour);
    if (hex) {
        const digits = hex[1].length === 3 ? [...hex[1]].map((digit) => digit + digit).join("") : hex[1];
        return [0, 2, 4].map((index) => parseInt(digits.slice(index, index + 2), 16));
    }
    const numbers = colour.match(/[\d.]+/gu)?.slice(0, 3).map(Number);
    return numbers?.length === 3 ? numbers : [0, 0, 0];
}

// `weight` of `colour` and the rest of `base`, as "#rrggbb" (Blockly doesn't read CSS colour functions).
function mix(colour, base, weight) {
    const a = channels(colour);
    const b = channels(base);
    return `#${a
        .map((value, index) => Math.round(value * weight + b[index] * (1 - weight)))
        .map((value) => value.toString(16).padStart(2, "0"))
        .join("")}`;
}

function theme() {
    const blockStyles = {};
    const categoryStyles = {};
    const surface = token("--cb-surface");
    const tint = parseFloat(token("--cb-block-tint")) / 100 || 0.2;
    for (const name of BLOCK_CATEGORIES) {
        const colour = token(`--cb-block-${name}`);
        blockStyles[`${name}_blocks`] = {
            colourPrimary: mix(colour, surface, tint),
            // The empty values in the inputs of blocks from the toolbox (shadow blocks).
            colourSecondary: mix(colour, surface, tint / 2),
            // The edge.
            colourTertiary: colour,
        };
        categoryStyles[`${name}_category`] = { colour };
    }
    return Blockly.Theme.defineTheme("chatbot2k", {
        name: "chatbot2k",
        base: Blockly.Themes.Classic,
        blockStyles,
        categoryStyles,
        componentStyles: {
            workspaceBackgroundColour: token("--cb-background"),
            toolboxBackgroundColour: token("--cb-surface"),
            toolboxForegroundColour: token("--cb-fg"),
            flyoutBackgroundColour: token("--cb-raised"),
            flyoutForegroundColour: token("--cb-fg"),
            flyoutOpacity: 1,
            scrollbarColour: token("--cb-border"),
            scrollbarOpacity: 1,
            insertionMarkerColour: token("--cb-fg"),
            insertionMarkerOpacity: 0.3,
            cursorColour: token("--cb-focus"),
            selectedGlowColour: token("--cb-focus"),
        },
        fontStyle: { family: '"Inter Variable", ui-sans-serif, system-ui, sans-serif', weight: "600", size: 11 },
        startHats: false,
    });
}

// Value connections show their type by their shape: a point for bool, a round tab for number, a square one for
// string. Untyped ones (variables, `+`, raw code, …) keep the puzzle tab and fit everywhere.
class TypedConstants extends Blockly.blockRendering.ConstantProvider {
    init() {
        super.init();
        const w = this.TAB_WIDTH;
        const h = this.TAB_HEIGHT;
        const tab = (pathDown, pathUp) => ({ type: this.SHAPES.PUZZLE, width: w, height: h, pathDown, pathUp });
        const bulge = w * 1.33;
        this.TYPED_TABS = {
            Boolean: tab(`l ${-w} ${h / 2} l ${w} ${h / 2}`, `l ${-w} ${-h / 2} l ${w} ${-h / 2}`),
            Number: tab(`c ${-bulge} 0 ${-bulge} ${h} 0 ${h}`, `c ${-bulge} 0 ${-bulge} ${-h} 0 ${-h}`),
            String: tab(`h ${-w} v ${h} h ${w}`, `h ${-w} v ${-h} h ${w}`),
        };
    }

    shapeFor(connection) {
        const isValue =
            connection.type === Blockly.ConnectionType.INPUT_VALUE ||
            connection.type === Blockly.ConnectionType.OUTPUT_VALUE;
        const check = connection.getCheck();
        if (isValue && check?.length === 1 && this.TYPED_TABS[check[0]]) {
            return this.TYPED_TABS[check[0]];
        }
        return super.shapeFor(connection);
    }
}

class TypedRenderer extends Blockly.thrasos.Renderer {
    makeConstants_() {
        return new TypedConstants();
    }
}

// The tooltip and help link of `cb_if` (from the palette).
let ifTexts = { tooltip: "", helpUrl: "" };

// `IF` with any number of `ELSE IF` branches and an optional `ELSE`. Its shape is its extra state
// ({elseIfCount, hasElse}); branches are added and removed from its context menu (also by keyboard).
const ifBlock = {
    init() {
        this.elseIfCount_ = 0;
        this.hasElse_ = false;
        this.appendValueInput("IF0").setCheck("Boolean").appendField("if");
        this.appendStatementInput("DO0").appendField("then");
        this.setPreviousStatement(true);
        this.setNextStatement(true);
        this.setStyle("control_blocks");
        this.setTooltip(ifTexts.tooltip);
        this.setHelpUrl(ifTexts.helpUrl);
    },
    saveExtraState() {
        return { elseIfCount: this.elseIfCount_, hasElse: this.hasElse_ };
    },
    loadExtraState(state) {
        this.setShape_(Math.max(0, Number(state?.elseIfCount) || 0), Boolean(state?.hasElse));
    },
    setShape_(elseIfCount, hasElse) {
        // Branches that go away leave their blocks on the workspace (unplugged), so nothing is lost.
        const unplug = (name) => this.getInput(name)?.connection?.targetBlock()?.unplug();
        while (this.elseIfCount_ > elseIfCount) {
            const index = this.elseIfCount_;
            unplug(`IF${index}`);
            unplug(`DO${index}`);
            this.removeInput(`IF${index}`);
            this.removeInput(`DO${index}`);
            this.elseIfCount_ -= 1;
        }
        while (this.elseIfCount_ < elseIfCount) {
            const index = this.elseIfCount_ + 1;
            this.appendValueInput(`IF${index}`).setCheck("Boolean").appendField("else if");
            this.appendStatementInput(`DO${index}`).appendField("then");
            if (this.getInput("ELSE")) {
                this.moveInputBefore(`IF${index}`, "ELSE");
                this.moveInputBefore(`DO${index}`, "ELSE");
            }
            this.elseIfCount_ = index;
        }
        if (hasElse && !this.hasElse_) {
            this.appendStatementInput("ELSE").appendField("else");
        } else if (!hasElse && this.hasElse_) {
            unplug("ELSE");
            this.removeInput("ELSE");
        }
        this.hasElse_ = hasElse;
    },
    changeShape_(elseIfCount, hasElse) {
        const before = JSON.stringify(this.saveExtraState());
        Blockly.Events.setGroup(true);
        this.setShape_(elseIfCount, hasElse);
        const after = JSON.stringify(this.saveExtraState());
        const BlockChange = Blockly.Events.get(Blockly.Events.BLOCK_CHANGE);
        Blockly.Events.fire(new BlockChange(this, "mutation", null, before, after));
        Blockly.Events.setGroup(false);
    },
    customContextMenu(options) {
        if (this.isInFlyout) {
            return;
        }
        options.push(
            {
                text: "Add “else if”",
                enabled: true,
                callback: () => this.changeShape_(this.elseIfCount_ + 1, this.hasElse_),
            },
            {
                text: "Remove last “else if”",
                enabled: this.elseIfCount_ > 0,
                callback: () => this.changeShape_(this.elseIfCount_ - 1, this.hasElse_),
            },
            {
                text: this.hasElse_ ? "Remove “else”" : "Add “else”",
                enabled: true,
                callback: () => this.changeShape_(this.elseIfCount_, !this.hasElse_),
            },
        );
    },
};

// Blocks whose inputs grow: lists (`[a, b, c]`), calls of other scripts, variadic functions (`min(1, 2, 3)`) and
// joined texts (`a + b + c`, #479). Their shape is their extra state ({itemCount}); inputs are added and removed from
// the context menu, and with ⊕/⊖ buttons on blocks whose spec says `buttons`. The palette says per block type how the
// inputs are named, labelled and checked, and the empty value of new inputs (`item_blocks()` in
// visual_scripts/palette.py).
let itemSpecs = {};

// The input with the ⊕/⊖ buttons, and their fields.
const ITEM_BUTTONS_INPUT = "ITEM_BUTTONS";
const ADD_ITEM_FIELD = "ADD_ITEM";
const REMOVE_ITEM_FIELD = "REMOVE_ITEM";
const BUTTON_SIZE = 16;

// A round button with a plus or a minus as an SVG data URL (Blockly draws images, not text, as clickable fields).
function buttonImage(withPlus) {
    const colour = token("--cb-fg") || "#888888";
    const vertical = withPlus ? '<path d="M8 4.5v7"/>' : "";
    const svg =
        `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" stroke="${colour}" ` +
        `stroke-width="1.5" stroke-linecap="round"><circle cx="8" cy="8" r="6.75"/><path d="M4.5 8h7"/>${vertical}</svg>`;
    return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
}

// The fields of the blocks that define names: the variable dropdowns offer them (`field_cb_variable`).
const DEFINING_FIELDS = {
    cb_let: ["NAME"],
    cb_let_typed: ["NAME"],
    cb_store: ["NAME"],
    cb_store_typed: ["NAME"],
    cb_comprehension: ["NAME"],
    cb_fold: ["ACC", "NAME"],
    cb_sort: ["A", "B"],
};
// The fields of events, with the kinds of events that fill them (`field_cb_event_field`; from the palette).
let eventFields = [];

// The label with the name of a built-in function, and the input with its closing parenthesis (`function_label()` in
// visual_scripts/palette.py).
const FUNCTION_NAME_FIELD = "FUNCTION";
const FUNCTION_END_INPUT = "END";

// A function's block shows the name as the code writes it (#466): the block's `data` has it when it isn't the usual
// one, e.g. the flat `chat_send(…)` or the quoted `'upper'(…)`.
function showWrittenName(block) {
    const field = block.getField(FUNCTION_NAME_FIELD);
    if (!field || typeof block.data !== "string" || !block.data) {
        return;
    }
    const text = String(field.getValue());
    const suffix = text.slice(text.indexOf("("));
    field.setValue(`${block.data}${suffix}`);
}

// The workspace a block belongs to: for a block in the toolbox, the one it would be dragged onto.
function mainWorkspace(block) {
    const workspace = block?.workspace;
    return workspace?.isFlyout ? workspace.targetWorkspace : workspace;
}

// The names of the variables, parameters, stores, loop variables, … the script's blocks define. Scopes aren't
// considered: the check of the code tells if a name isn't defined where it's used.
function definedNames(block) {
    const names = new Set();
    for (const other of mainWorkspace(block)?.getAllBlocks(false) ?? []) {
        for (const field of DEFINING_FIELDS[other.type] ?? []) {
            names.add(other.getFieldValue(field));
        }
        if (other.type === "cb_function") {
            // The parameters of a function (#331): `name: string, amount: number`.
            for (const parameter of String(other.getFieldValue("PARAMS") ?? "").split(",")) {
                names.add(parameter.split(":")[0].trim());
            }
        }
        if (other.type === "cb_params") {
            for (const name of String(other.getFieldValue("NAMES") ?? "").split(/[\s,]+/)) {
                names.add(name);
            }
        }
    }
    return names;
}

// The fields of the events the script's form has checked (all fields, if none is checked).
function eventFieldNames(block) {
    const form = mainWorkspace(block)?.getInjectionDiv()?.closest("form");
    const kinds = new Set(
        [...(form?.querySelectorAll('input[name="event_kinds"]:checked') ?? [])].map((input) => input.value),
    );
    return new Set(
        eventFields
            .filter((field) => kinds.size === 0 || field.kinds.some((kind) => kinds.has(kind)))
            .map((field) => field.name),
    );
}

// A dropdown of names (`namesOf(block)`) that keeps any name the code has, also one that isn't offered (e.g. a
// variable that a raw code block defines, or a field of another kind of event).
class FieldNameDropdown extends Blockly.FieldDropdown {
    constructor(value, namesOf) {
        let field = null;
        super(() => field?.menu() ?? [[value, value]]);
        field = this;
        this.namesOf = namesOf;
    }

    menu() {
        const value = this.getValue();
        const names = this.namesOf(this.getSourceBlock());
        names.delete("");
        if (value) {
            names.add(value);
        }
        return [...names].sort((a, b) => a.localeCompare(b)).map((name) => [name, name]);
    }

    doClassValidation_(newValue) {
        return typeof newValue === "string" && newValue !== "" ? newValue : null;
    }
}

class FieldVariable extends FieldNameDropdown {
    static fromJson(options) {
        return new FieldVariable(options.text ?? "name", definedNames);
    }
}

class FieldEventField extends FieldNameDropdown {
    static fromJson(options) {
        return new FieldEventField(options.text ?? "user", eventFieldNames);
    }
}

const itemsMixin = {
    spec_() {
        return itemSpecs[this.type] ?? { prefix: "ITEM", min: 0, labels: ["", ","], noun: "item" };
    },
    saveExtraState() {
        return { itemCount: this.itemCount_ };
    },
    loadExtraState(state) {
        this.setItemCount_(Math.max(this.spec_().min, Number(state?.itemCount) || 0));
    },
    setItemCount_(count) {
        const { prefix, min, labels, check, shadow, keyField, keyInput } = this.spec_();
        // Inputs that go away leave their blocks on the workspace (unplugged), so nothing is lost.
        while (this.itemCount_ > Math.max(count, min)) {
            const index = this.itemCount_ - 1;
            for (const name of [`${prefix}${index}`, ...(keyInput ? [`${keyInput}${index}`] : [])]) {
                // An empty value (a shadow block) goes with its input.
                const target = this.getInput(name)?.connection?.targetBlock();
                if (target && !target.isShadow()) {
                    target.unplug();
                }
                this.removeInput(name);
            }
            this.itemCount_ -= 1;
        }
        while (this.itemCount_ < count) {
            const index = this.itemCount_;
            const label = index === 0 ? labels[0] : labels[1];
            const names = [];
            if (keyInput) {
                // A map's entry: the key, then the value (`[ □ : □ , □ : □ ]`).
                this.appendValueInput(`${keyInput}${index}`).appendField(label);
                names.push(`${keyInput}${index}`);
            }
            const input = this.appendValueInput(`${prefix}${index}`);
            if (keyInput) {
                input.appendField(":");
            } else if (keyField) {
                // A record's field: its name, then the value (`Entry { name: □ , score: □ }`).
                input.appendField(label).appendField(new Blockly.FieldTextInput("name"), `${keyField}${index}`);
                input.appendField(":");
            } else {
                input.appendField(label);
            }
            names.push(`${prefix}${index}`);
            if (check) {
                input.setCheck(check);
            }
            // A new input of a block in the workspace starts with an empty value (loaded blocks bring their own).
            if (shadow && !this.isInFlyout && this.addingItems_) {
                input.connection.setShadowState(shadow);
            }
            // Before the closing parenthesis of a function (`min( numbers □ , □ )`) and before the ⊕/⊖ buttons.
            for (const next of [FUNCTION_END_INPUT, ITEM_BUTTONS_INPUT]) {
                if (this.getInput(next)) {
                    for (const name of names) {
                        this.moveInputBefore(name, next);
                    }
                    break;
                }
            }
            this.itemCount_ += 1;
        }
        this.updateItemButtons_();
    },
    // ⊕ adds an input, ⊖ removes the last one (not shown when the block has as few inputs as it may).
    updateItemButtons_() {
        const { min, noun, buttons } = this.spec_();
        if (!buttons) {
            return;
        }
        if (!this.getInput(ITEM_BUTTONS_INPUT)) {
            const click = (change) => () => {
                if (!this.isInFlyout) {
                    this.changeItemCount_(this.itemCount_ + change);
                }
            };
            const button = (withPlus, label, change) =>
                new Blockly.FieldImage(buttonImage(withPlus), BUTTON_SIZE, BUTTON_SIZE, label, click(change));
            this.appendDummyInput(ITEM_BUTTONS_INPUT)
                .appendField(button(false, `Remove the last ${noun}`, -1), REMOVE_ITEM_FIELD)
                .appendField(button(true, `Add ${noun}`, 1), ADD_ITEM_FIELD);
        }
        this.getField(REMOVE_ITEM_FIELD)?.setVisible(this.itemCount_ > min);
    },
    changeItemCount_(count) {
        const before = JSON.stringify(this.saveExtraState());
        Blockly.Events.setGroup(true);
        this.addingItems_ = true;
        try {
            this.setItemCount_(count);
        } finally {
            this.addingItems_ = false;
        }
        const after = JSON.stringify(this.saveExtraState());
        const BlockChange = Blockly.Events.get(Blockly.Events.BLOCK_CHANGE);
        Blockly.Events.fire(new BlockChange(this, "mutation", null, before, after));
        Blockly.Events.setGroup(false);
    },
    customContextMenu(options) {
        if (this.isInFlyout) {
            return;
        }
        const { min, noun } = this.spec_();
        options.push(
            { text: `Add ${noun}`, enabled: true, callback: () => this.changeItemCount_(this.itemCount_ + 1) },
            {
                text: `Remove last ${noun}`,
                enabled: this.itemCount_ > min,
                callback: () => this.changeItemCount_(this.itemCount_ - 1),
            },
        );
    },
};

function itemsInit() {
    // The inputs from the block's definition (e.g. the first parameter of `min`) count as items.
    this.itemCount_ = this.spec_().min;
    this.addingItems_ = false;
    this.updateItemButtons_();
}

// The label with the closing parenthesis of a function's block (`function_label()` in visual_scripts/palette.py).
const FUNCTION_CLOSE_FIELD = "CLOSE";

// One block per function with a result (#474): a value block in an input (`f(x)`), a statement block in a stack
// (`f(x);`). The palette defines it as a value block; its extra state `{statement: true}` makes it a statement. While it
// is dragged, it has the connections of both (`AdaptiveDragStrategy`), and becomes what fits where it is dropped.
const adaptiveMixin = {
    saveExtraState() {
        return this.isStatement_ ? { statement: true } : null;
    },
    loadExtraState(state) {
        this.setStatement_(Boolean(state?.statement));
    },
    // `output`: the connection of a value; `stack`: those of a statement (above and below).
    setConnections_(output, stack) {
        if (output && !this.outputConnection) {
            this.setOutput(true, this.outputCheck_);
        } else if (!output && this.outputConnection) {
            this.setOutput(false);
        }
        if (stack && !this.previousConnection) {
            this.setPreviousStatement(true);
            this.setNextStatement(true);
        } else if (!stack && this.previousConnection) {
            this.setPreviousStatement(false);
            this.setNextStatement(false);
        }
    },
    setStatement_(statement) {
        this.isStatement_ = statement;
        this.setConnections_(!statement, statement);
        this.showSemicolon_(statement);
    },
    // The `;` shows which it is: at the end of the last label of a function (`f(x);`, `f();`), and as a label of its
    // own on the calls of scripts (`call !greet with … ;`).
    showSemicolon_(statement) {
        const label = this.getField(FUNCTION_CLOSE_FIELD) ?? this.getField(FUNCTION_NAME_FIELD);
        if (label) {
            const text = String(label.getValue()).replace(/;$/u, "");
            label.setValue(statement ? `${text};` : text);
        } else if (statement && !this.getInput(FUNCTION_END_INPUT)) {
            this.appendDummyInput(FUNCTION_END_INPUT).appendField(";");
        } else if (!statement && this.getInput(FUNCTION_END_INPUT)) {
            this.removeInput(FUNCTION_END_INPUT);
        }
    },
};

function adaptiveInit() {
    this.isStatement_ = false;
    this.adapting_ = false;
    this.outputCheck_ = this.outputConnection?.getCheck() ?? null;
    this.setDragStrategy?.(new AdaptiveDragStrategy(this));
}

// Blocks whose inputs grow and that are adaptive: variadic functions (`min(1, 2, 3)`) and the calls of other scripts.
const itemsAdaptiveMixin = {
    ...itemsMixin,
    ...adaptiveMixin,
    saveExtraState() {
        return { ...itemsMixin.saveExtraState.call(this), ...adaptiveMixin.saveExtraState.call(this) };
    },
    loadExtraState(state) {
        itemsMixin.loadExtraState.call(this, state);
        adaptiveMixin.loadExtraState.call(this, state);
    },
};

function itemsAdaptiveInit() {
    itemsInit.call(this);
    adaptiveInit.call(this);
}

// The place a dragged block would go is shown by a copy of it there (an insertion marker). An adaptive block's copy has
// the form the block gets at that place (#474), and the dragged block's `;` shows it too.
class AdaptivePreviewer extends Blockly.InsertionMarkerPreviewer {
    // Whether the dragged adaptive block would become a statement (null: it isn't adaptive, or stays what it is).
    static formAt(draggedConn) {
        if (!draggedConn.getSourceBlock().adapting_) {
            return null;
        }
        switch (draggedConn.type) {
            case Blockly.ConnectionType.OUTPUT_VALUE:
                return false;
            case Blockly.ConnectionType.PREVIOUS_STATEMENT:
            case Blockly.ConnectionType.NEXT_STATEMENT:
                return true;
            default:
                return null;
        }
    }

    previewConnection(draggedConn, staticConn) {
        this.markerStatement_ = AdaptivePreviewer.formAt(draggedConn);
        super.previewConnection(draggedConn, staticConn);
        this.showForm_(draggedConn);
    }

    previewReplacement(draggedConn, staticConn, replacedBlock) {
        this.markerStatement_ = AdaptivePreviewer.formAt(draggedConn);
        super.previewReplacement(draggedConn, staticConn, replacedBlock);
        this.showForm_(draggedConn);
    }

    // After the preview (which hides the last one first).
    showForm_(draggedConn) {
        const block = draggedConn.getSourceBlock();
        if (block.adapting_) {
            block.showSemicolon_(this.markerStatement_ ?? block.isStatement_);
            this.adaptingBlock_ = block;
        }
    }

    hidePreview() {
        super.hidePreview();
        if (this.adaptingBlock_ && !this.adaptingBlock_.isDeadOrDying()) {
            this.adaptingBlock_.showSemicolon_(this.adaptingBlock_.isStatement_);
        }
        this.adaptingBlock_ = null;
    }

    serializeBlockToInsertionMarker(block) {
        const json = super.serializeBlockToInsertionMarker(block);
        if (block.adapting_) {
            const statement = this.markerStatement_ ?? block.isStatement_;
            json.extraState = { ...json.extraState, statement };
        }
        return json;
    }

    // The copy of an adaptive block has fewer connections than the dragged block: they are matched by their kind (or
    // the name of their input).
    getMatchingConnection(orig, marker, origConn) {
        if (!orig.adapting_) {
            return super.getMatchingConnection(orig, marker, origConn);
        }
        for (const kind of ["outputConnection", "previousConnection", "nextConnection"]) {
            if (origConn === orig[kind]) {
                return marker[kind] ?? null;
            }
        }
        const input = orig.inputList.find((candidate) => candidate.connection === origConn);
        return (input && marker.getInput(input.name)?.connection) ?? null;
    }
}

// While an adaptive block is dragged, it has the connections of a value and of a statement: Blockly offers the nearest
// place that fits either, and the block becomes what that place needs when it is dropped there. Dropped anywhere else,
// it stays what it was. A statement with blocks below it can't become a value.
class AdaptiveDragStrategy extends Blockly.dragging.BlockDragStrategy {
    startDrag(event) {
        const dragged = super.startDrag(event);
        // From the toolbox: the new block on the workspace is dragged, with its own strategy.
        if (dragged !== this.block) {
            return dragged;
        }
        const block = this.block;
        this.startStatement = block.isStatement_;
        this.adapting = true;
        block.adapting_ = true;
        block.setConnections_(!block.getNextBlock(), true);
        // Connections don't move while their block is dragged: the new ones get their place at the start of the drag,
        // like the others (the drag adds how far the block has moved).
        Blockly.renderManagement.triggerQueuedRenders();
        for (const connection of block.getConnections_(false)) {
            connection.moveToOffset(this.startLoc);
        }
        this.cacheAllConnectionPairs();
        return dragged;
    }

    endDrag(event, disposition) {
        if (this.adapting && disposition !== Blockly.DragDisposition.DELETE) {
            const block = this.block;
            const local = this.connectionCandidate?.local;
            let statement = block.isStatement_;
            if (local && local === block.outputConnection) {
                statement = false;
            } else if (local && (local === block.previousConnection || local === block.nextConnection)) {
                statement = true;
            }
            // Before the connection is made: the connections that aren't needed go (none of them is connected).
            block.adapting_ = false;
            block.setStatement_(statement);
        }
        this.adapting = false;
        super.endDrag(event, disposition);
    }

    revertDrag() {
        super.revertDrag();
        if (this.adapting) {
            this.adapting = false;
            this.block.adapting_ = false;
            this.block.setStatement_(this.startStatement);
        }
    }
}

// "Show in toolbox": opens the category of the block's type and points at the block there.
function categoryOf(toolbox, type) {
    return toolbox?.getToolboxItems().find((item) => {
        const contents = typeof item.getContents === "function" ? item.getContents() : null;
        return Array.isArray(contents) && contents.some((entry) => entry.type === type);
    });
}

function showInToolbox(block) {
    const toolbox = block.workspace.getToolbox();
    const category = categoryOf(toolbox, block.type);
    if (!category) {
        return;
    }
    toolbox.setSelectedItem(category);
    const flyoutWorkspace = toolbox.getFlyout()?.getWorkspace();
    const target = flyoutWorkspace?.getTopBlocks(true).find((candidate) => candidate.type === block.type);
    if (!target) {
        return;
    }
    // Focusing it scrolls the flyout to it (and lets keyboard users go on from there).
    Blockly.getFocusManager().focusNode(target);
    target.addSelect();
    setTimeout(() => target.removeSelect(), 1500);
}

const showInToolboxItem = {
    id: "cb_show_in_toolbox",
    scopeType: Blockly.ContextMenuRegistry.ScopeType.BLOCK,
    displayText: "Show in toolbox",
    weight: 210,
    preconditionFn(scope) {
        const block = scope.block;
        if (!block || block.isInFlyout) {
            return "hidden";
        }
        return categoryOf(block.workspace.getToolbox(), block.type) ? "enabled" : "hidden";
    },
    callback(scope) {
        showInToolbox(scope.block);
    },
};

// Tooltips with syntax highlighting: the lines with types (signatures like "tts.say(text: string) → nothing", type
// notes like "→ number") get the token colours of the code viewer (One Dark, see blocks-editor.css); other lines,
// e.g. the description, stay plain text.
const TYPE_WORDS = new Set(["string", "number", "bool", "list", "nothing", "any", "value", "T"]);
const KEYWORDS = new Set(["and", "or", "not"]);
const TOKEN = /('(?:[^'\\]|\\.)*'|\d+(?:\.\d+)?|[A-Za-z_][\w.]*|\s+|.)/gu;

function tokenClass(text, next) {
    if (text.startsWith("'")) {
        return "string";
    }
    if (/^\d/u.test(text)) {
        return "number";
    }
    if (/^[A-Za-z_]/u.test(text)) {
        if (next === "(") {
            return "function";
        }
        if (TYPE_WORDS.has(text)) {
            return "type";
        }
        return KEYWORDS.has(text) ? "keyword" : "name";
    }
    return /^\s+$/u.test(text) ? null : "operator";
}

function highlightedLine(line) {
    const element = document.createElement("div");
    if (!line.includes("→")) {
        element.textContent = line;
        return element;
    }
    element.className = "blocks-tooltip-code";
    const tokens = line.match(TOKEN) ?? [];
    tokens.forEach((text, index) => {
        const kind = tokenClass(text, tokens[index + 1]);
        if (!kind) {
            element.append(text);
            return;
        }
        const span = document.createElement("span");
        span.className = `blocks-token-${kind}`;
        span.textContent = text;
        element.append(span);
    });
    return element;
}

function renderTooltip(div, element) {
    const text = Blockly.Tooltip.getTooltipOfObject(element);
    div.replaceChildren(...text.split("\n").map(highlightedLine));
}

// The toolbox's flyout lies over the workspace, also when it doesn't close by itself (`keepFlyoutOpen`): Blockly would
// put the workspace beside it, which moves all blocks when a category opens.
class OverlayFlyoutMetrics extends Blockly.MetricsManager {
    getFlyoutMetrics(own) {
        const metrics = super.getFlyoutMetrics(own);
        return own ? metrics : { ...metrics, width: 0, height: 0 };
    }
}

// While a block is dragged, the flyout fades out and lets the block through to the workspace below it (it's no place
// to drop blocks; the toolbox still deletes them).
class OverlayFlyout extends Blockly.VerticalFlyout {
    getClientRect() {
        return null;
    }
}

// An opened toolbox category stays open while blocks are taken from it (#466); it closes with its close button, a click
// on the category, or Esc. Returns the close button (with `dispose()`).
function keepFlyoutOpen(workspace) {
    const toolbox = workspace.getToolbox();
    const flyout = toolbox?.getFlyout();
    if (!toolbox || !flyout) {
        return { dispose() {} };
    }
    flyout.setAutoClose(false);

    const button = document.createElement("button");
    button.type = "button";
    button.className = "blocks-flyout-close";
    button.hidden = true;
    button.setAttribute("aria-label", "Close the category");
    button.title = "Close the category (Esc)";
    button.innerHTML =
        '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true" fill="none" stroke="currentColor" ' +
        'stroke-width="2" stroke-linecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg>';
    workspace.getInjectionDiv().append(button);

    function close() {
        // Keyboard focus in the flyout (or on the button) goes back to the category. First: focusing a category that
        // isn't selected would open it again.
        const item = toolbox.getSelectedItem();
        const focusWasInFlyout = flyout.getWorkspace().getSvgGroup()?.contains(document.activeElement);
        if (item && (focusWasInFlyout || document.activeElement === button)) {
            Blockly.getFocusManager().focusNode(item);
        }
        toolbox.clearSelection();
    }

    function place() {
        button.hidden = !flyout.isVisible();
        if (button.hidden) {
            return;
        }
        // At the flyout's top right corner, beside the category's name (the first item of the flyout).
        button.style.left = `${toolbox.getWidth() + flyout.getWidth() - 42}px`;
    }

    button.addEventListener("click", close);
    workspace.addChangeListener((event) => {
        if (event.type === Blockly.Events.TOOLBOX_ITEM_SELECT || event.type === Blockly.Events.VIEWPORT_CHANGE) {
            place();
        }
    });
    // Esc closes the category, unless it closes a menu or an editor first (Blockly does that).
    const root = workspace.getInjectionDiv();
    function onKeyDown(event) {
        if (event.key !== "Escape" || !flyout.isVisible()) {
            return;
        }
        if (Blockly.WidgetDiv.isVisible() || Blockly.DropDownDiv.isVisible()) {
            return;
        }
        close();
    }
    root.addEventListener("keydown", onKeyDown, true);
    return {
        dispose() {
            root.removeEventListener("keydown", onKeyDown, true);
            button.remove();
        },
    };
}

async function setUp(paletteUrl) {
    palettePromise ??= fetch(paletteUrl, { headers: { Accept: "application/json" } }).then((response) => {
        if (!response.ok) {
            throw new Error(`The block palette couldn't be loaded (${response.status}).`);
        }
        return response.json();
    });
    const palette = await palettePromise;
    if (!isSetUp) {
        Blockly.setLocale(English);
        registerFieldMultilineInput();
        itemSpecs = palette.items ?? {};
        eventFields = palette.eventFields ?? [];
        Blockly.fieldRegistry.register("field_cb_variable", FieldVariable);
        Blockly.fieldRegistry.register("field_cb_event_field", FieldEventField);
        Blockly.Extensions.registerMutator("cb_items", itemsMixin, itemsInit);
        Blockly.Extensions.registerMutator("cb_adaptive", adaptiveMixin, adaptiveInit);
        Blockly.Extensions.registerMutator("cb_items_adaptive", itemsAdaptiveMixin, itemsAdaptiveInit);
        Blockly.common.defineBlocksWithJsonArray(palette.blocks);
        ifTexts = palette.ifBlock ?? ifTexts;
        Blockly.Blocks.cb_if = ifBlock;
        Blockly.blockRendering.register("chatbot2k", TypedRenderer);
        Blockly.ContextMenuRegistry.registry.register(showInToolboxItem);
        Blockly.Tooltip.setCustomTooltip(renderTooltip);
        // Keyboard navigation and screen reader announcements are part of Blockly's core (and on by default) since
        // v13; the shortcuts that jump between stacks and through the toolbox and flyout aren't.
        Blockly.ShortcutItems.registerNavigationShortcuts();
        isSetUp = true;
    }
    return palette;
}

async function postForm(url, fields) {
    const body = new FormData();
    for (const [key, value] of Object.entries(fields)) {
        body.append(key, value);
    }
    const response = await fetch(url, { method: "POST", body, headers: { Accept: "application/json" } });
    const data = await response.json().catch(() => ({}));
    return { ok: response.ok, data };
}

async function postJson(url, value) {
    const response = await fetch(url, {
        method: "POST",
        body: JSON.stringify(value),
        headers: { Accept: "application/json", "Content-Type": "application/json" },
    });
    if (!response.ok) {
        throw new Error(`The server answered with status ${response.status}.`);
    }
    return response.json();
}

// The block types in a workspace (as Blockly saves it) that the editor has no definition for.
function unknownBlockTypes(value, found = new Set()) {
    if (Array.isArray(value)) {
        for (const item of value) {
            unknownBlockTypes(item, found);
        }
    } else if (value && typeof value === "object") {
        if (typeof value.type === "string" && !Blockly.Blocks[value.type]) {
            found.add(value.type);
        }
        for (const item of Object.values(value)) {
            unknownBlockTypes(item, found);
        }
    }
    return found;
}

/**
 * Mounts the editor in `root` ([data-blocks-editor]). Returns a controller for the tabs:
 * - `enter()`: shows the code as blocks; resolves to an error message (a sentence) if the code can't be opened as
 *   blocks. The code field is left as it is, so the Code tab stays usable.
 * - `leave()`: writes pending block changes into the code field.
 */
export async function mountBlocksEditor(root) {
    const { paletteUrl, fromCodeUrl, toCodeUrl, mediaUrl } = root.dataset;
    const container = root.querySelector("[data-blocks-workspace]");
    const status = root.querySelector("[data-blocks-status]");
    const source = document.getElementById(root.dataset.source);
    const form = source.form;
    const palette = await setUp(paletteUrl);
    mounted?.dispose();

    const workspace = Blockly.inject(container, {
        toolbox: palette.toolbox,
        theme: theme(),
        renderer: "chatbot2k",
        plugins: {
            metricsManager: OverlayFlyoutMetrics,
            flyoutsVerticalToolbox: OverlayFlyout,
            connectionPreviewer: AdaptivePreviewer,
        },
        media: mediaUrl,
        sounds: false,
        // The trash can (#474) only shows while a block is dragged (blocks-editor.css), and keeps nothing: undo brings
        // deleted blocks back.
        trashcan: true,
        maxTrashcanContents: 0,
        grid: { spacing: 24, length: 2, colour: token("--cb-divider"), snap: true },
        // The wheel scrolls; Ctrl (or ⌘) + wheel zooms, in small steps.
        zoom: { controls: true, wheel: true, startScale: 0.9, scaleSpeed: 1.1 },
        move: { scrollbars: true, drag: true, wheel: true },
    });

    const closeFlyout = keepFlyoutOpen(workspace);
    // While a block is dragged: the open category fades out, and the trash can shows (blocks-editor.css).
    workspace.addChangeListener((event) => {
        if (event.type === Blockly.Events.BLOCK_DRAG) {
            workspace.getInjectionDiv().classList.toggle("blocks-dragging", event.isStart);
        }
    });
    // Pasted and duplicated blocks keep how their function's name was written.
    workspace.addChangeListener((event) => {
        if (event.type === Blockly.Events.BLOCK_CREATE) {
            for (const id of event.ids ?? []) {
                const block = workspace.getBlockById(id);
                if (block) {
                    showWrittenName(block);
                }
            }
        }
    });

    // The code the blocks stand for. When the code field still has it, the blocks are up to date.
    let syncedCode = null;
    let timer = null;
    let pending = null;

    function showProblems(problems) {
        status.replaceChildren();
        if (!problems.length) {
            return;
        }
        const list = document.createElement("ul");
        list.className = "blocks-problems";
        for (const problem of problems) {
            const item = document.createElement("li");
            item.textContent = problem;
            list.append(item);
        }
        status.append(list);
    }

    async function writeCode() {
        timer = null;
        const state = Blockly.serialization.workspaces.save(workspace);
        try {
            const { code, problems } = await postJson(toCodeUrl, state);
            source.value = code;
            source.dispatchEvent(new Event("input", { bubbles: true }));
            syncedCode = code;
            showProblems(problems);
        } catch (error) {
            showProblems([error.message]);
        }
    }

    function flush() {
        if (timer !== null) {
            clearTimeout(timer);
            pending = writeCode();
        }
        return pending ?? Promise.resolve();
    }

    workspace.addChangeListener((event) => {
        if (event.isUiEvent || workspace.isDragging()) {
            return;
        }
        clearTimeout(timer);
        timer = setTimeout(() => {
            pending = writeCode();
        }, SYNC_DELAY_MS);
    });

    // Saving and testing send the code field: write pending block changes into it first.
    form?.addEventListener("htmx:confirm", (event) => {
        if (timer === null || root.dataset.view !== "blocks") {
            return;
        }
        event.preventDefault();
        flush().then(() => event.detail.issueRequest(true));
    });
    // Saving sends the blocks too, if they stand for the code: the server keeps where they are (the stacks, the
    // collapsed blocks) for the next time they are opened.
    form?.addEventListener("htmx:configRequest", (event) => {
        if (event.detail.elt !== form || syncedCode === null || source.value !== syncedCode) {
            return;
        }
        const state = JSON.stringify(Blockly.serialization.workspaces.save(workspace));
        if (event.detail.formData) {
            event.detail.formData.set("blocks_layout", state);
        } else {
            event.detail.parameters.blocks_layout = state;
        }
    });

    const resizeObserver = new ResizeObserver(() => Blockly.svgResize(workspace));
    resizeObserver.observe(container);
    // The colours follow the page's theme.
    const themeObserver = new MutationObserver(() => workspace.setTheme(theme()));
    themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    mounted = {
        dispose() {
            clearTimeout(timer);
            resizeObserver.disconnect();
            themeObserver.disconnect();
            closeFlyout.dispose();
            workspace.dispose();
            mounted = null;
        },
    };

    return {
        async enter() {
            Blockly.svgResize(workspace);
            if (source.value === syncedCode) {
                return null;
            }
            const { ok, data } = await postForm(fromCodeUrl, {
                source_code: source.value,
                layout: root.dataset.blocksLayout ?? "",
            });
            if (!ok) {
                const reason = data.error ?? "it couldn't be read";
                return `The code can't be opened as blocks until this is fixed: ${reason}`;
            }
            // The server makes only blocks of the palette (#454); should one be missing anyway, Blockly would refuse
            // the whole workspace with a cryptic message.
            const unknown = [...unknownBlockTypes(data.workspace ?? {})];
            if (unknown.length) {
                return (
                    "The code can't be opened as blocks: the block editor doesn't know the block " +
                    `${unknown.join(", ")}. The code is unchanged; edit it in the Code tab.`
                );
            }
            // Large scripts load much faster without resizing the workspace after each block.
            Blockly.Events.disable();
            workspace.setResizesEnabled(false);
            try {
                Blockly.serialization.workspaces.load(data.workspace ?? {}, workspace);
            } catch (error) {
                // Nothing half loaded stays behind; the next try starts from the code again.
                workspace.clear();
                syncedCode = null;
                return (
                    `The code can't be opened as blocks (${error.message}). ` +
                    "The code is unchanged; edit it in the Code tab."
                );
            } finally {
                workspace.setResizesEnabled(true);
                Blockly.Events.enable();
            }
            for (const block of workspace.getAllBlocks(false)) {
                showWrittenName(block);
            }
            syncedCode = source.value;
            showProblems([]);
            return null;
        },
        leave: flush,
    };
}

// For the e2e tests (src/e2e/test_visual_scripts.py): Blockly as the editor uses it (the same module instance).
export { Blockly };
