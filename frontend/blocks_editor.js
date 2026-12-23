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

// Pastel block colours (from the design tokens of the dark theme); the block texts are dark (see blocks-editor.css).
const BLOCK_COLOURS = {
    control: "#ca9bff",
    logic: "#e0bdff",
    variable: "#f7ce8b",
    math: "#afcbff",
    text: "#a8e9bd",
    event: "#ffaca7",
    action: "#8fdcc4",
    function: "#c9d8ff",
    list: "#f3c1e4",
    comment: "#d1c7df",
    raw: "#b4a9c4",
};
// The same hues, a little deeper, for the light theme: the blocks stand out from the light workspace, and the dark
// block texts keep a contrast of at least 4.5:1.
const LIGHT_BLOCK_COLOURS = {
    control: "#b98cf2",
    logic: "#d0aef6",
    variable: "#efbb66",
    math: "#93b5f4",
    text: "#80d39c",
    event: "#f6938e",
    action: "#6dcbae",
    function: "#adbef1",
    list: "#e9a6d5",
    comment: "#c3b7d3",
    raw: "#a497b6",
};

function isLightTheme() {
    return document.documentElement.dataset.theme === "light";
}

function token(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function theme() {
    const blockStyles = {};
    const categoryStyles = {};
    for (const [name, colour] of Object.entries(isLightTheme() ? LIGHT_BLOCK_COLOURS : BLOCK_COLOURS)) {
        blockStyles[`${name}_blocks`] = { colourPrimary: colour };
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
            scrollbarColour: token("--cb-divider"),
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

// Blocks whose inputs grow: lists (`[a, b, c]`), calls of other scripts and variadic functions (`min(1, 2, 3)`).
// Their shape is their extra state ({itemCount}); inputs are added and removed from the context menu. The palette
// says per block type how the inputs are named and labelled (`item_blocks()` in visual_scripts/palette.py).
let itemSpecs = {};

// The fields of the blocks that define names: the variable dropdowns offer them (`field_cb_variable`).
const DEFINING_FIELDS = {
    cb_let: ["NAME"],
    cb_let_typed: ["NAME"],
    cb_store: ["NAME"],
    cb_comprehension: ["NAME"],
    cb_fold: ["ACC", "NAME"],
    cb_sort: ["A", "B"],
};
// The fields of events, with the kinds of events that fill them (`field_cb_event_field`; from the palette).
let eventFields = [];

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
        const { prefix, min, labels } = this.spec_();
        // Inputs that go away leave their blocks on the workspace (unplugged), so nothing is lost.
        while (this.itemCount_ > Math.max(count, min)) {
            const name = `${prefix}${this.itemCount_ - 1}`;
            this.getInput(name)?.connection?.targetBlock()?.unplug();
            this.removeInput(name);
            this.itemCount_ -= 1;
        }
        while (this.itemCount_ < count) {
            const index = this.itemCount_;
            this.appendValueInput(`${prefix}${index}`).appendField(index === 0 ? labels[0] : labels[1]);
            this.itemCount_ += 1;
        }
    },
    changeItemCount_(count) {
        const before = JSON.stringify(this.saveExtraState());
        Blockly.Events.setGroup(true);
        this.setItemCount_(count);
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
        media: mediaUrl,
        sounds: false,
        trashcan: false,
        grid: { spacing: 24, length: 2, colour: token("--cb-divider"), snap: true },
        // The wheel scrolls; Ctrl (or ⌘) + wheel zooms, in small steps.
        zoom: { controls: true, wheel: true, startScale: 0.9, scaleSpeed: 1.1 },
        move: { scrollbars: true, drag: true, wheel: true },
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
            syncedCode = source.value;
            showProblems([]);
            return null;
        },
        leave: flush,
    };
}
