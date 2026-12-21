// Typing a value instead of dragging (mixer page: the input gain and the fader of a strip, the limiter's settings).
// The read-out of a range input is a button (`data-value-entry`, `data-value-entry-for`: the range input's id);
// clicking it puts a text field in its place. Enter or leaving the field takes the value, Escape keeps the old one.
// By default the value is clamped to the range's min/max and rounded to its step; a control can bring its own
// conversion instead (the fader: dB to a position on its taper). The result is set on the range input with an
// `input` event, so the range's own handler draws and saves it as if it had been dragged there.
// Parses "3", "+3", "-3.5", "−3.5" (Unicode minus), "3,5" or "3 dB" (with the read-out's unit). null: not a number.
export function parseValue(text, unit) {
    let value = text.trim().replace(/[−–]/g, "-").replace(",", ".");
    if (unit && value.toLowerCase().endsWith(unit.toLowerCase())) {
        value = value.slice(0, -unit.length).trim();
    }
    if (!/^[+-]?(\d+\.?\d*|\.\d+)$/.test(value)) {
        return null;
    }
    return Number(value);
}

// Clamps to [min, max] and rounds to the nearest step counted from min (like the range input itself).
export function snapValue(value, min, max, step) {
    const snapped = min + Math.round((value - min) / step) * step;
    // (toFixed: 0.1 + 0.2 and the like; no step here has more than a few decimals.)
    return Number(Math.min(max, Math.max(min, snapped)).toFixed(6));
}

function formatBound(value) {
    return String(value).replace("-", "−");
}

let nextId = 0;

// The default conversion: a number in the range's unit, clamped and rounded to its step.
function rangeConversion(button, range) {
    const unit = button.dataset.valueEntryUnit || "";
    const min = Number(range.min);
    const max = Number(range.max);
    const step = Number(range.step) || 1;
    return {
        text: () => range.value,
        parse: (text) => {
            const value = parseValue(text, unit);
            return value === null ? null : snapValue(value, min, max, step);
        },
        hint: `A number from ${formatBound(min)} to ${formatBound(max)} ${unit}.`,
    };
}

function openEntry(button, range, conversion) {
    const field = document.createElement("input");
    field.type = "text";
    // (No inputmode="decimal": the iPhone's decimal pad has no minus sign, and the fader takes "off".)
    field.autocomplete = "off";
    field.className = `value-entry-field ${button.className.replace("value-entry", "")}`.trim();
    field.value = conversion.text();
    field.setAttribute("aria-label", button.dataset.valueEntryLabel || "");
    const hint = document.createElement("span");
    hint.className = "sr-only";
    hint.id = `value-entry-hint-${nextId++}`;
    hint.textContent = conversion.hint;
    field.setAttribute("aria-describedby", hint.id);

    let closed = false;
    const close = (refocus) => {
        closed = true;
        field.remove();
        hint.remove();
        button.hidden = false;
        if (refocus) {
            button.focus();
        }
    };
    const commit = () => {
        const value = conversion.parse(field.value);
        if (value === null) {
            return false;
        }
        range.value = String(value);
        range.dispatchEvent(new Event("input", { bubbles: true }));
        return true;
    };
    field.addEventListener("keydown", (event) => {
        if (event.key === "Enter") {
            event.preventDefault();
            if (commit()) {
                close(true);
            } else {
                // Invalid: stay in the field so it can be corrected; Escape gives up.
                field.setAttribute("aria-invalid", "true");
                hint.textContent = `Not a valid value. ${conversion.hint}`;
            }
        } else if (event.key === "Escape") {
            // (Also keeps an open popover from closing: Escape here only ends the typing.)
            event.preventDefault();
            event.stopPropagation();
            close(true);
        }
    });
    field.addEventListener("input", () => field.removeAttribute("aria-invalid"));
    field.addEventListener("blur", () => {
        if (!closed) {
            // Leaving the field takes a valid value; an invalid one is dropped and the old value stays.
            commit();
            close(false);
        }
    });

    button.hidden = true;
    button.after(field, hint);
    field.focus();
    field.select();
}

// `conversion` (optional): `text()`, what the field starts with; `parse(text)`, the range input's new value or null
// if the text isn't valid; `hint`, what can be typed (for screen readers).
export function initValueEntry(button, conversion = null) {
    if (button.dataset.valueEntryReady !== undefined) {
        return;
    }
    button.dataset.valueEntryReady = "";
    button.addEventListener("click", () => {
        const range = document.getElementById(button.dataset.valueEntryFor);
        if (range) {
            openEntry(button, range, conversion ?? rangeConversion(button, range));
        }
    });
}
