// The fields of the new language's blocks (frontend/blocks_editor_v3.js): names with naming help, flags as
// dropdowns, dropdowns whose choices come from the palette or the script, and labels that are saved.
import * as Blockly from "blockly/core";

// The words of a name as typed: "Show Card", "show-card", "showCard" and "show_card" all are ["show", "card"].
function words(text) {
    return text
        .replace(/([a-z\d])([A-Z])/gu, "$1 $2")
        .split(/[^A-Za-z\d]+/u)
        .filter(Boolean);
}

function leadingUnderscores(text) {
    return /^\s*(_*)/u.exec(text)[1];
}

// Naming help (spec §8.1): a name field converts what was typed to the case its names need (§2.3).
export const NAMING = {
    snake: (text) =>
        leadingUnderscores(text) +
        words(text)
            .map((word) => word.toLowerCase())
            .join("_"),
    pascal: (text) =>
        leadingUnderscores(text) +
        words(text)
            .map((word) => word[0].toUpperCase() + word.slice(1))
            .join(""),
    screaming: (text) =>
        leadingUnderscores(text) +
        words(text)
            .map((word) => word.toUpperCase())
            .join("_"),
};

/** A name: when the user finishes editing it, it's converted to the case of `naming` (a key of `NAMING`). Names
 * loaded from the code are left as they are (a wrong case is the checker's error, and opening the blocks never
 * changes the code). */
export class FieldName extends Blockly.FieldTextInput {
    constructor(value, naming) {
        super(value);
        this.naming_ = naming;
    }

    onFinishEditing_(value) {
        super.onFinishEditing_?.(value);
        const text = String(value ?? "");
        const converted = text.trim() ? NAMING[this.naming_](text) : text;
        if (converted && converted !== text) {
            this.setValue(converted);
        }
    }
}

/** A flag as a dropdown with a label per value (e.g. `..=` and `..<`); saved as `true`/`false`, like the server
 * writes it. */
export class FieldFlag extends Blockly.FieldDropdown {
    constructor(trueLabel, falseLabel) {
        super([
            [trueLabel, "TRUE"],
            [falseLabel, "FALSE"],
        ]);
    }

    doClassValidation_(value) {
        if (value === true || value === "TRUE") {
            return "TRUE";
        }
        return value === false || value === "FALSE" ? "FALSE" : null;
    }

    saveState() {
        return this.getValue() === "TRUE";
    }
}

/** A dropdown whose choices `choicesOf(block)` gives (a list of values, or of [label, value]); it keeps the value
 * the code has, also one that isn't offered (e.g. a field of a record that isn't known). */
export class FieldChoice extends Blockly.FieldDropdown {
    constructor(value, choicesOf) {
        let field = null;
        super(() => field?.choices_() ?? [[value || " ", value]]);
        field = this;
        this.choicesOf_ = choicesOf;
    }

    choices_() {
        const value = String(this.getValue() ?? "");
        const options = [];
        const seen = new Set();
        for (const choice of this.choicesOf_(this.getSourceBlock()) ?? []) {
            const [label, option] = Array.isArray(choice) ? choice : [choice, choice];
            if (!seen.has(option)) {
                seen.add(option);
                options.push([label || " ", option]);
            }
        }
        if (!seen.has(value)) {
            options.unshift([value || " ", value]);
        }
        return options;
    }

    doClassValidation_(value) {
        return typeof value === "string" ? value : null;
    }

    doValueUpdate_(value) {
        super.doValueUpdate_(value);
        this.getSourceBlock()?.labelChanged_?.(this.name);
    }
}

/** A label that is saved with the block (a name the block was made for, e.g. a call's function); `show(value)` is
 * the text it shows (`show(value, field)`). Setting it tells the block (`labelChanged_`), so it can follow (e.g. the parameter names). */
export class FieldShown extends Blockly.FieldLabelSerializable {
    constructor(value, show = (text) => text) {
        super(value);
        this.show_ = show;
    }

    getText_() {
        return this.show_(String(this.getValue() ?? ""), this);
    }

    doValueUpdate_(value) {
        super.doValueUpdate_(value);
        this.getSourceBlock()?.labelChanged_?.(this.name);
    }
}
