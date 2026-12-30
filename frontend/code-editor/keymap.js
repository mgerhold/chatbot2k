// The keyboard shortcuts of the code editor: exactly the table the maintainer decided in #634 (2026-12-29), plus the
// keys every text field has (arrows, Home/End, Enter, Backspace, Ctrl+A, …: CodeMirror's `standardKeymap`).
//
// | Keys              | Action                                  |
// |-------------------|-----------------------------------------|
// | Tab / Shift+Tab   | indent / outdent                        |
// | Ctrl+/            | comment / uncomment                     |
// | Ctrl+Z            | undo                                    |
// | Ctrl+Shift+Z      | redo (not Ctrl+Y)                       |
// | Ctrl+F            | find (Escape closes the find bar)       |
// | Ctrl+S            | save (the form's submit)                |
// | Shift+Alt+F       | format (the canonical printer)          |
// | Alt+↑ / Alt+↓     | move line up / down                     |
// | Ctrl+D            | duplicate line (not VS Code's next match)|
// | Ctrl+Y            | delete line                             |
// | Ctrl+Space        | complete                                |
// | F2                | rename                                  |
//
// "Ctrl" is Cmd on macOS (CodeMirror's `Mod`), except Ctrl+Space. Escape, then Tab, leaves the editor (Tab indents
// otherwise), as CodeMirror recommends for keyboard users.
import {
    copyLineDown,
    deleteLine,
    indentLess,
    indentMore,
    moveLineDown,
    moveLineUp,
    redo,
    standardKeymap,
    temporarilySetTabFocusMode,
    toggleComment,
    undo,
} from "@codemirror/commands";
import { closeSearchPanel, openSearchPanel } from "@codemirror/search";
import { keymap } from "@codemirror/view";

// `actions`: the editor's own commands, `(view) => boolean`: `save`, `format`, `complete`, `rename` (left out where
// the editor has none, e.g. read-only).
export function editorKeymap(actions = {}) {
    const action = (name) => (view) => {
        const run = actions[name];
        if (!run) {
            return false;
        }
        run(view);
        return true;
    };
    return keymap.of([
        { key: "Tab", run: indentMore, shift: indentLess, preventDefault: true },
        { key: "Mod-/", run: toggleComment, preventDefault: true },
        { key: "Mod-z", run: undo, preventDefault: true },
        { key: "Mod-Shift-z", run: redo, preventDefault: true },
        { key: "Mod-f", run: openSearchPanel, scope: "editor search-panel", preventDefault: true },
        { key: "Escape", run: closeSearchPanel, scope: "editor search-panel" },
        { key: "Mod-s", run: action("save"), preventDefault: true },
        { key: "Shift-Alt-f", run: action("format"), preventDefault: true },
        { key: "Alt-ArrowUp", run: moveLineUp, preventDefault: true },
        { key: "Alt-ArrowDown", run: moveLineDown, preventDefault: true },
        { key: "Mod-d", run: copyLineDown, preventDefault: true },
        { key: "Mod-y", run: deleteLine, preventDefault: true },
        { key: "Ctrl-Space", run: action("complete"), preventDefault: true },
        { key: "F2", run: action("rename"), preventDefault: true },
        { key: "Escape", run: temporarilySetTabFocusMode },
        ...standardKeymap,
    ]);
}

// The read-only viewer: find, and the keys that move the cursor and select.
export function viewerKeymap() {
    return keymap.of([
        { key: "Mod-f", run: openSearchPanel, scope: "editor search-panel", preventDefault: true },
        { key: "Escape", run: closeSearchPanel, scope: "editor search-panel" },
        ...standardKeymap,
    ]);
}
