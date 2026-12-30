// Problems on phones (#663): the underlines' messages show in hover tooltips, which need a pointer. A tap (touch or
// pen) on underlined code shows the problems there in a tooltip below it, with their fixes, like hovering does. It
// closes when the code changes, the cursor leaves the underlined range, or a tap lands elsewhere.
import { forEachDiagnostic } from "@codemirror/lint";
import { StateEffect, StateField } from "@codemirror/state";
import { EditorView, showTooltip } from "@codemirror/view";

const tapped = StateEffect.define();

// The problems around `pos`, with the range they cover together.
function problemsAt(state, pos) {
    const problems = [];
    forEachDiagnostic(state, (diagnostic, from, to) => {
        if (from <= pos && pos <= to) {
            problems.push({ diagnostic, from, to });
        }
    });
    if (!problems.length) {
        return null;
    }
    return {
        problems,
        from: Math.min(...problems.map((problem) => problem.from)),
        to: Math.max(...problems.map((problem) => problem.to)),
    };
}

function tooltipContent(view, problems) {
    const dom = document.createElement("ul");
    dom.className = "cm-tooltip-lint cm-tap-diagnostics";
    for (const { diagnostic, from, to } of problems) {
        const item = document.createElement("li");
        item.className = `cm-diagnostic cm-diagnostic-${diagnostic.severity}`;
        const text = document.createElement("span");
        text.className = "cm-diagnosticText";
        text.textContent = diagnostic.message;
        item.append(text);
        for (const action of diagnostic.actions ?? []) {
            const button = document.createElement("button");
            button.type = "button";
            button.className = "cm-diagnosticAction";
            button.textContent = action.name;
            button.addEventListener("click", (event) => {
                event.preventDefault();
                view.dispatch({ effects: tapped.of(null) });
                action.apply(view, from, to);
            });
            item.append(button);
        }
        dom.append(item);
    }
    return dom;
}

const tapField = StateField.define({
    create: () => null,
    update(value, transaction) {
        for (const effect of transaction.effects) {
            if (effect.is(tapped)) {
                return effect.value === null ? null : problemsAt(transaction.state, effect.value);
            }
        }
        if (!value || transaction.docChanged) {
            return null;
        }
        const head = transaction.state.selection.main.head;
        return head < value.from || head > value.to ? null : value;
    },
    provide: (field) =>
        showTooltip.compute([field], (state) => {
            const value = state.field(field);
            if (!value) {
                return null;
            }
            return { pos: value.from, above: false, create: (view) => ({ dom: tooltipContent(view, value.problems) }) };
        }),
});

export const tapDiagnostics = [
    tapField,
    EditorView.baseTheme({
        ".cm-tap-diagnostics": { margin: "0", padding: "0", listStyle: "none", maxWidth: "min(32rem, calc(100vw - 2rem))" },
    }),
    EditorView.domEventHandlers({
        pointerup(event, view) {
            if (event.pointerType !== "touch" && event.pointerType !== "pen") {
                return false;
            }
            const pos = view.posAtCoords({ x: event.clientX, y: event.clientY });
            view.dispatch({ effects: tapped.of(pos) });
            return false;
        },
    }),
];
