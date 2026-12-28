// The block editor of the new scripting language (#491, spec §8; PR 22): a Blockly workspace for the script in the
// code field. Built separately (static/js/blocks_editor_v3.bundle.js) and loaded by the "Blocks | Code" tabs
// (frontend/components/blocks-editor.js) like the editor of the current language; the markup says which bundle.
//
// The code is the truth. Opening the tab asks the server for the blocks of the code; every change of the blocks asks
// it for their code (always canonical) and puts that into the code field. The server also gives the palette: the
// signatures, types and declarations the blocks need, and the trigger-aware toolbox (§8.3). The endpoints are those
// of `v3_router` (src/chatbot2k/routes/admin_visual_scripts.py).
//
// Markup (data attributes of the editor's root, besides those of the tabs):
// - `data-palette-url`, `data-from-code-url`, `data-to-code-url`, `data-missing-arms-url`, `data-when-triggered-url`;
// - `data-trigger-inputs`: a selector of the form's trigger checkboxes (their values are trigger kinds), and/or
//   `data-triggers`: further trigger kinds, comma-separated; `data-may-control-obs="true"` for "may control OBS".
//
// Disabling a trigger regenerates the "when triggered" arms; if the arm of that trigger holds blocks, the editor asks
// first ("The Raid arm contains blocks and will be deleted. Disable anyway?"), and keeps the trigger if the answer is
// no. Empty arms are removed silently (#491, 2026-12-27).
import * as Blockly from "blockly/core";
// The plain messages file (an alias of scripts/build-blocks-editor.mjs), not the larger ESM wrapper.
import English from "blockly-messages-en";
import { registerFieldMultilineInput } from "@blockly/field-multilineinput";

import {
    AdaptivePreviewer,
    defineTheme,
    keepFlyoutOpen,
    OverlayFlyout,
    OverlayFlyoutMetrics,
    token,
    unknownBlockTypes,
} from "./blocks_editor.js";
import { BLOCK_STYLES, editorHooks, refreshBlocks, registerCommentMenu } from "./blocks_v3/blocks.js";
import { expectedType, fits, setPalette, stackOf, staticType, typeText } from "./blocks_v3/types.js";

const SYNC_DELAY_MS = 300;
// The space between the top blocks the server sends (they come without positions).
const TOP_BLOCK_GAP = 32;

let isSetUp = false;
// The editor of the last mounted script editor; disposed when the next one mounts.
let mounted = null;

// Types and patterns have tabs of their own shape, so they look like what fits them: a square tab for types, a point
// for patterns. Values and everything else keep the puzzle tab.
class ShapedConstants extends Blockly.blockRendering.ConstantProvider {
    init() {
        super.init();
        const w = this.TAB_WIDTH;
        const h = this.TAB_HEIGHT;
        const tab = (pathDown, pathUp) => ({ type: this.SHAPES.PUZZLE, width: w, height: h, pathDown, pathUp });
        this.SHAPED_TABS = {
            Type: tab(`h ${-w} v ${h} h ${w}`, `h ${-w} v ${-h} h ${w}`),
            Pattern: tab(`l ${-w} ${h / 2} l ${w} ${h / 2}`, `l ${-w} ${-h / 2} l ${w} ${-h / 2}`),
        };
    }

    shapeFor(connection) {
        const isValue =
            connection.type === Blockly.ConnectionType.INPUT_VALUE ||
            connection.type === Blockly.ConnectionType.OUTPUT_VALUE;
        const check = connection.getCheck();
        if (isValue && check?.length === 1 && this.SHAPED_TABS[check[0]]) {
            return this.SHAPED_TABS[check[0]];
        }
        return super.shapeFor(connection);
    }
}

class ShapedRenderer extends Blockly.thrasos.Renderer {
    makeConstants_() {
        return new ShapedConstants();
    }
}

// The colours of the toolbox's categories (§8.3); the namespaces' categories are actions.
const CATEGORY_STYLES = {
    Declarations: "function",
    Logic: "logic",
    Loops: "control",
    Variables: "variable",
    Math: "math",
    Text: "text",
    Lists: "list",
    Maps: "list",
    "Records & enums": "variable",
    Options: "logic",
    Time: "math",
    Triggers: "event",
    Functions: "function",
    Code: "raw",
};

function styledToolbox(toolbox) {
    return {
        ...toolbox,
        contents: toolbox.contents.map((category) => ({
            ...category,
            categorystyle: `${CATEGORY_STYLES[category.name] ?? "action"}_category`,
        })),
    };
}

function theme() {
    return defineTheme(BLOCK_STYLES);
}

function setUp() {
    if (isSetUp) {
        return;
    }
    Blockly.setLocale(English);
    registerFieldMultilineInput();
    Blockly.blockRendering.register("chatbot2k_v3", ShapedRenderer);
    registerCommentMenu();
    Blockly.ShortcutItems.registerNavigationShortcuts();
    isSetUp = true;
}

async function request(url, body) {
    const response = await fetch(url, {
        method: "POST",
        body: JSON.stringify(body),
        headers: { Accept: "application/json", "Content-Type": "application/json" },
    });
    const data = await response.json().catch(() => ({}));
    return { ok: response.ok, status: response.status, data };
}

async function requestOk(url, body) {
    const { ok, status, data } = await request(url, body);
    if (!ok) {
        throw new Error(data.error ?? `The server answered with status ${status}.`);
    }
    return data;
}

// "A", "A and B", "A, B and C".
function enumeration(names) {
    return names.length < 2 ? (names[0] ?? "") : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`;
}

/** The question before disabling a trigger whose "when triggered" arm holds blocks (#491, 2026-12-27). */
export function disableQuestion(variants) {
    const arms = variants.length === 1 ? `The ${variants[0]} arm contains` : `The ${enumeration(variants)} arms contain`;
    return `${arms} blocks and will be deleted. Disable anyway?`;
}

let disableDialog = null;
let pendingAnswer = null;

function answerDisable(disable) {
    const resolve = pendingAnswer;
    pendingAnswer = null;
    disableDialog?.close();
    resolve?.(disable);
}

function getDisableDialog() {
    if (disableDialog?.isConnected) {
        return disableDialog;
    }
    disableDialog = document.createElement("dialog");
    disableDialog.className = "dialog";
    disableDialog.setAttribute("aria-labelledby", "disable-trigger-title");
    disableDialog.setAttribute("aria-describedby", "disable-trigger-question");
    disableDialog.dataset.testid = "disable-trigger";
    disableDialog.innerHTML = `
        <div>
            <div class="dialog-header">
                <h2 class="dialog-title" id="disable-trigger-title">Disable the trigger?</h2>
            </div>
            <div class="dialog-body flex flex-col gap-4">
                <p class="text-fg-secondary" id="disable-trigger-question"></p>
                <div class="dialog-actions">
                    <button type="button" class="btn btn-secondary" data-disable-answer="keep"><span>Keep the trigger</span></button>
                    <button type="button" class="btn btn-danger" data-disable-answer="disable"><span>Disable anyway</span></button>
                </div>
            </div>
        </div>`;
    disableDialog.addEventListener("click", (event) => {
        const answer = event.target.closest("[data-disable-answer]")?.dataset.disableAnswer;
        if (answer) {
            answerDisable(answer === "disable");
        } else if (event.target === disableDialog) {
            answerDisable(false);
        }
    });
    // Esc keeps the trigger.
    disableDialog.addEventListener("cancel", (event) => {
        event.preventDefault();
        answerDisable(false);
    });
    document.body.append(disableDialog);
    return disableDialog;
}

function askToDisable(variants) {
    const dialog = getDisableDialog();
    pendingAnswer?.(false);
    dialog.querySelector("#disable-trigger-question").textContent = disableQuestion(variants);
    return new Promise((resolve) => {
        pendingAnswer = resolve;
        dialog.showModal();
        dialog.querySelector('[data-disable-answer="keep"]').focus();
    });
}

// What the palette depends on besides the triggers: the script's declarations (their names and signatures, not their
// bodies).
function declarationsKey(workspace) {
    return JSON.stringify(
        workspace.getTopBlocks(false).map((block) => {
            const state = Blockly.serialization.blocks.save(block, { addCoordinates: false, saveIds: false }) ?? {};
            delete state.inputs?.BODY;
            delete state.inputs?.BODY_VALUE;
            return state;
        }),
    );
}

/**
 * Mounts the editor in `root` ([data-blocks-editor]). Returns a controller for the tabs:
 * - `enter()`: shows the code as blocks; resolves to an error message (a sentence) if the code can't be opened as
 *   blocks. The code field is left as it is, so the Code tab stays usable.
 * - `leave()`: writes pending block changes into the code field.
 */
export async function mountBlocksEditor(root) {
    const { paletteUrl, fromCodeUrl, toCodeUrl, missingArmsUrl, whenTriggeredUrl, mediaUrl } = root.dataset;
    const container = root.querySelector("[data-blocks-workspace]");
    const status = root.querySelector("[data-blocks-status]");
    const source = document.getElementById(root.dataset.source);
    const form = source.form;
    setUp();
    mounted?.dispose();

    function triggerInputs() {
        const selector = root.dataset.triggerInputs;
        return selector ? [...(form ?? document).querySelectorAll(selector)] : [];
    }

    function context() {
        const checked = triggerInputs()
            .filter((input) => input.checked)
            .map((input) => input.value);
        const triggers = [...new Set([...checked, ...(root.dataset.triggers ?? "").split(",").filter(Boolean)])];
        return { triggers, mayControlObs: root.dataset.mayControlObs === "true" };
    }

    // The palette is for these triggers and declarations.
    let paletteKey = null;

    async function loadPalette(key) {
        const palette = await requestOk(paletteUrl, { source: source.value, ...context() });
        setPalette(palette);
        paletteKey = key;
        return palette;
    }

    const palette = await loadPalette(null);
    const workspace = Blockly.inject(container, {
        toolbox: styledToolbox(palette.toolbox),
        theme: theme(),
        renderer: "chatbot2k_v3",
        plugins: {
            metricsManager: OverlayFlyoutMetrics,
            flyoutsVerticalToolbox: OverlayFlyout,
            connectionPreviewer: AdaptivePreviewer,
        },
        media: mediaUrl,
        sounds: false,
        comments: true,
        trashcan: true,
        maxTrashcanContents: 0,
        grid: { spacing: 24, length: 2, colour: token("--cb-divider"), snap: true },
        zoom: { controls: true, wheel: true, startScale: 0.9, scaleSpeed: 1.1 },
        move: { scrollbars: true, drag: true, wheel: true },
    });

    function currentKey() {
        return JSON.stringify([context(), declarationsKey(workspace)]);
    }

    async function refreshPalette() {
        const key = currentKey();
        if (key === paletteKey) {
            return;
        }
        const fresh = await loadPalette(key);
        workspace.updateToolbox(styledToolbox(fresh.toolbox));
        refreshBlocks(workspace);
        markTypes();
    }

    const closeFlyout = keepFlyoutOpen(workspace);
    workspace.addChangeListener((event) => {
        if (event.type === Blockly.Events.BLOCK_DRAG) {
            workspace.getInjectionDiv().classList.toggle("blocks-dragging", event.isStart);
        }
    });

    // The code the blocks stand for. When the code field still has it, the blocks are up to date.
    let syncedCode = null;
    // The parts of the server's workspace that Blockly doesn't keep (the comments at the end of the script).
    let workspaceExtra = {};
    let loading = false;
    let timer = null;
    let pending = null;

    // Blocks the server couldn't turn into code are marked (their warning icon) and listed below the workspace.
    let problemBlocks = [];

    function showProblems(problems) {
        for (const block of problemBlocks) {
            if (!block.isDeadOrDying()) {
                block.setWarningText(null, "problem");
            }
        }
        problemBlocks = [];
        status.replaceChildren();
        if (!problems.length) {
            return;
        }
        const list = document.createElement("ul");
        list.className = "blocks-problems";
        for (const problem of problems) {
            const block = problem.blockId ? workspace.getBlockById(problem.blockId) : null;
            if (block) {
                block.setWarningText(problem.message, "problem");
                problemBlocks.push(block);
            }
            const item = document.createElement("li");
            item.textContent = problem.message;
            list.append(item);
        }
        status.append(list);
    }

    // Typed inputs (§8.1): a block whose type doesn't fit its input is marked.
    function markTypes() {
        const warnings = new Map();
        for (const block of workspace.getAllBlocks(false)) {
            for (const input of block.inputList) {
                const child = input.connection?.targetBlock();
                if (!child || input.type !== Blockly.inputs.inputTypes.VALUE) {
                    continue;
                }
                const expected = expectedType(block, input.name);
                const actual = staticType(child);
                if (!fits(expected, actual)) {
                    warnings.set(child.id, `This is ${actual === "none" ? "none" : `a ${actual}`}, but ${expected} is expected here.`);
                }
            }
        }
        for (const block of workspace.getAllBlocks(false)) {
            const warning = warnings.get(block.id) ?? null;
            if ((block.typeWarning_ ?? null) !== warning) {
                block.typeWarning_ = warning;
                block.setWarningText(warning, "type");
            }
        }
    }

    function save() {
        const state = Blockly.serialization.workspaces.save(workspace);
        // The code has the top blocks in the order they stand, from top to bottom.
        state.blocks?.blocks?.sort((a, b) => (a.y ?? 0) - (b.y ?? 0) || (a.x ?? 0) - (b.x ?? 0));
        return { ...state, ...workspaceExtra };
    }

    function loadWorkspace(data) {
        const { endComments, ...blocks } = data ?? {};
        workspaceExtra = endComments ? { endComments } : {};
        const unplaced = (blocks.blocks?.blocks ?? []).filter((block) => block.x === undefined).length;
        loading = true;
        Blockly.Events.disable();
        workspace.setResizesEnabled(false);
        try {
            Blockly.serialization.workspaces.load(blocks, workspace);
            // The server's blocks come without positions: one below the other, in the order of the code.
            if (unplaced) {
                // Their sizes are known once they are rendered.
                Blockly.renderManagement.triggerQueuedRenders(workspace);
                let y = TOP_BLOCK_GAP;
                for (const block of workspace.getTopBlocks(false)) {
                    block.moveTo(new Blockly.utils.Coordinate(TOP_BLOCK_GAP, y));
                    y += block.getHeightWidth().height + TOP_BLOCK_GAP;
                }
            }
            refreshBlocks(workspace);
        } finally {
            workspace.setResizesEnabled(true);
            Blockly.Events.enable();
            loading = false;
        }
        markTypes();
    }

    async function writeCode() {
        timer = null;
        try {
            const { code, problems } = await requestOk(toCodeUrl, { workspace: save() });
            source.value = code;
            source.dispatchEvent(new Event("input", { bubbles: true }));
            syncedCode = code;
            showProblems(problems);
            await refreshPalette();
        } catch (error) {
            showProblems([{ message: error.message }]);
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
        if (event.isUiEvent || loading) {
            return;
        }
        refreshBlocks(workspace);
        markTypes();
        if (workspace.isDragging()) {
            return;
        }
        clearTimeout(timer);
        timer = setTimeout(() => {
            pending = writeCode();
        }, SYNC_DELAY_MS);
    });

    // "Add missing arms" of a `match` (§8.2): the server knows the type of the matched value.
    editorHooks.addMissingArms = async (match) => {
        await flush();
        const { ok, data } = await request(missingArmsUrl, { workspace: save(), blockId: match.id, ...context() });
        if (!ok) {
            showProblems([{ message: data.error ?? "The missing arms couldn't be found." }]);
            return;
        }
        if (match.isDeadOrDying() || !data.arms?.length) {
            return;
        }
        Blockly.Events.setGroup(true);
        const arms = stackOf(match.getInputTargetBlock("ARMS"));
        let connection = arms.length ? arms.at(-1).nextConnection : match.getInput("ARMS").connection;
        for (const arm of data.arms) {
            const created = Blockly.serialization.blocks.append(arm, workspace);
            connection.connect(created.previousConnection);
            connection = created.nextConnection;
        }
        Blockly.Events.setGroup(false);
    };

    // Changing the triggers regenerates the "when triggered" arms, and the toolbox (§8.2, §8.3).
    let applyingTriggers = false;

    async function triggersChanged(input) {
        if (applyingTriggers || root.dataset.view !== "blocks" || syncedCode === null) {
            // The Code tab is open: the blocks come from the code (and the palette is fetched again) when it closes.
            return;
        }
        applyingTriggers = true;
        try {
            await flush();
            const sent = save();
            const { ok, data } = await request(whenTriggeredUrl, { workspace: sent, ...context() });
            if (!ok) {
                showProblems([{ message: data.error ?? "The triggers couldn't be applied to the blocks." }]);
                return;
            }
            const lost = data.dropped.filter((arm) => !arm.empty).map((arm) => arm.variant);
            if (lost.length && !(await askToDisable(lost))) {
                input.checked = !input.checked;
                return;
            }
            await refreshPalette();
            if (JSON.stringify(data.workspace) !== JSON.stringify(sent)) {
                loadWorkspace(data.workspace);
                await writeCode();
            }
        } finally {
            applyingTriggers = false;
        }
    }

    function onFormChange(event) {
        const selector = root.dataset.triggerInputs;
        if (selector && event.target.matches?.(selector)) {
            triggersChanged(event.target);
        }
    }
    (form ?? document).addEventListener("change", onFormChange);

    // Saving and testing send the code field: write pending block changes into it first.
    function onConfirm(event) {
        if (timer === null || root.dataset.view !== "blocks") {
            return;
        }
        event.preventDefault();
        flush().then(() => event.detail.issueRequest(true));
    }
    form?.addEventListener("htmx:confirm", onConfirm);

    const resizeObserver = new ResizeObserver(() => Blockly.svgResize(workspace));
    resizeObserver.observe(container);
    const themeObserver = new MutationObserver(() => workspace.setTheme(theme()));
    themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    mounted = {
        dispose() {
            clearTimeout(timer);
            resizeObserver.disconnect();
            themeObserver.disconnect();
            (form ?? document).removeEventListener("change", onFormChange);
            form?.removeEventListener("htmx:confirm", onConfirm);
            closeFlyout.dispose();
            workspace.dispose();
            mounted = null;
        },
    };

    return {
        async enter() {
            Blockly.svgResize(workspace);
            if (source.value === syncedCode) {
                await refreshPalette();
                return null;
            }
            const { ok, status: code, data } = await request(fromCodeUrl, { source: source.value });
            if (!ok) {
                const first = data.diagnostics?.[0];
                const reason = first ? `line ${first.line}, column ${first.column}: ${first.message}` : `status ${code}`;
                return `The code can't be opened as blocks until this is fixed: ${reason}`;
            }
            const unknown = [...unknownBlockTypes(data.workspace ?? {})];
            if (unknown.length) {
                return (
                    "The code can't be opened as blocks: the block editor doesn't know the block " +
                    `${unknown.join(", ")}. The code is unchanged; edit it in the Code tab.`
                );
            }
            try {
                const fresh = await loadPalette(null);
                workspace.updateToolbox(styledToolbox(fresh.toolbox));
                loadWorkspace(data.workspace);
                paletteKey = currentKey();
            } catch (error) {
                // Nothing half loaded stays behind; the next try starts from the code again.
                workspace.clear();
                syncedCode = null;
                return `The code can't be opened as blocks (${error.message}). The code is unchanged; edit it in the Code tab.`;
            }
            syncedCode = source.value;
            showProblems([]);
            return null;
        },
        leave: flush,
    };
}

// For the e2e tests (src/e2e/test_blocks_editor_v3.py): Blockly as the editor uses it (the same module instance),
// and what the blocks show of types.
export { Blockly, typeText };
