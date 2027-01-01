// The parts of the block editor (frontend/blocks_editor_v3.js, #491) that don't depend on the language's blocks: the
// theme, adaptive blocks (a value or a statement, whichever fits where they are dropped) and the toolbox's flyout. They
// came from the block editor of the old language (#436), removed with PR 25 of #491.
import * as Blockly from "blockly/core";

export function token(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

// A color as [r, g, b], from "#rrggbb", "#rgb" or "rgb(r, g, b)" (the forms custom properties come in).
function channels(color) {
    const hex = /^#([\da-f]{3}|[\da-f]{6})$/iu.exec(color);
    if (hex) {
        const digits = hex[1].length === 3 ? [...hex[1]].map((digit) => digit + digit).join("") : hex[1];
        return [0, 2, 4].map((index) => parseInt(digits.slice(index, index + 2), 16));
    }
    const numbers = color.match(/[\d.]+/gu)?.slice(0, 3).map(Number);
    return numbers?.length === 3 ? numbers : [0, 0, 0];
}

// `weight` of `color` and the rest of `base`, as "#rrggbb" (Blockly doesn't read CSS color functions).
function mix(color, base, weight) {
    const a = channels(color);
    const b = channels(base);
    return `#${a
        .map((value, index) => Math.round(value * weight + b[index] * (1 - weight)))
        .map((value) => value.toString(16).padStart(2, "0"))
        .join("")}`;
}

// The theme with a block style (`<name>_blocks`) and a category style (`<name>_category`) per name of `categories`.
// The colors are CSS custom properties of the design tokens (`--cb-block-<name>`, in frontend/styles/blocks-editor.css),
// so they follow the page's theme: a block is the surface color tinted with its category's color (`--cb-block-tint`),
// with an edge in that color, like the app's cards.
export function defineTheme(categories) {
    const blockStyles = {};
    const categoryStyles = {};
    const surface = token("--cb-surface");
    const tint = parseFloat(token("--cb-block-tint")) / 100 || 0.2;
    for (const name of categories) {
        const color = token(`--cb-block-${name}`);
        blockStyles[`${name}_blocks`] = {
            colourPrimary: mix(color, surface, tint),
            // The empty values in the inputs of blocks from the toolbox (shadow blocks).
            colourSecondary: mix(color, surface, tint / 2),
            // The edge.
            colourTertiary: color,
        };
        // (Blockly names the option `colour`.)
        categoryStyles[`${name}_category`] = { colour: color };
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

export const BUTTON_SIZE = 16;

// A round button with a plus or a minus as an SVG data URL (Blockly draws images, not text, as clickable fields).
export function buttonImage(withPlus) {
    const color = token("--cb-fg") || "#888888";
    const vertical = withPlus ? '<path d="M8 4.5v7"/>' : "";
    const svg =
        `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" stroke="${color}" ` +
        `stroke-width="1.5" stroke-linecap="round"><circle cx="8" cy="8" r="6.75"/><path d="M4.5 8h7"/>${vertical}</svg>`;
    return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
}

// The place a dragged block would go is shown by a copy of it there (an insertion marker). An adaptive block's copy has
// the form the block gets at that place (#474), and the dragged block's `;` shows it too.
export class AdaptivePreviewer extends Blockly.InsertionMarkerPreviewer {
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
export class AdaptiveDragStrategy extends Blockly.dragging.BlockDragStrategy {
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

// The toolbox's flyout lies over the workspace, also when it doesn't close by itself (`keepFlyoutOpen`): Blockly would
// put the workspace beside it, which moves all blocks when a category opens.
export class OverlayFlyoutMetrics extends Blockly.MetricsManager {
    getFlyoutMetrics(own) {
        const metrics = super.getFlyoutMetrics(own);
        return own ? metrics : { ...metrics, width: 0, height: 0 };
    }
}

// While a block is dragged, the flyout fades out and lets the block through to the workspace below it (it's no place
// to drop blocks; the toolbox still deletes them).
export class OverlayFlyout extends Blockly.VerticalFlyout {
    getClientRect() {
        return null;
    }
}

// An opened toolbox category stays open while blocks are taken from it (#466); it closes with its close button, a click
// on the category, or Esc. Returns the close button (with `dispose()`).
export function keepFlyoutOpen(workspace) {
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

// The block types in a workspace (as Blockly saves it) that the editor has no definition for.
export function unknownBlockTypes(value, found = new Set()) {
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
