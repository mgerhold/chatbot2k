// The Discord role picker of the role editor (#505, R6; markup: templates/admin/role_editor.html). A button with
// `data-rule-insert` (the id of the picker: a select of the bot's Discord roles, or a text field for the ID while
// Discord isn't reachable) inserts `users.has_discord_role(user, "<id>")` into the rule (`data-rule-target`, a
// textarea) at the cursor (at the end until the rule was focused), joined with `or` if the rule isn't empty there. Roles are written by ID (N1), so renaming
// one in Discord doesn't break the rule; the live check shows each role's current name.

function insertInto(textarea, snippet) {
    // Until the rule was edited, at its end (a textarea's cursor starts at its beginning).
    const start = textarea.dataset.ruleEdited !== undefined ? textarea.selectionStart : textarea.value.length;
    const end = textarea.dataset.ruleEdited !== undefined ? textarea.selectionEnd : start;
    const before = textarea.value.slice(0, start).replace(/\s+$/, "");
    const after = textarea.value.slice(end).replace(/^\s+/, "");
    const joinBefore = !before ? "" : /(\(|\b(and|or|not))$/.test(before) ? " " : " or ";
    const joinAfter = !after ? "" : /^(\)|(and|or)\b)/.test(after) ? " " : " or ";
    const inserted = `${before}${joinBefore}${snippet}`;
    textarea.value = `${inserted}${joinAfter}${after}`;
    textarea.focus();
    textarea.setSelectionRange(inserted.length, inserted.length);
    textarea.dispatchEvent(new Event("input", { bubbles: true }));
}

export function initRoleRuleContent(root) {
    for (const button of root.querySelectorAll("[data-rule-insert]")) {
        if (button.dataset.ruleInsertReady !== undefined) {
            continue;
        }
        button.dataset.ruleInsertReady = "";
        const target = document.getElementById(button.dataset.ruleTarget);
        target?.addEventListener("focus", () => {
            target.dataset.ruleEdited = "";
        });
        button.addEventListener("click", () => {
            const picker = document.getElementById(button.dataset.ruleInsert);
            const textarea = document.getElementById(button.dataset.ruleTarget);
            const roleId = picker?.value.trim() ?? "";
            if (!textarea || !/^[0-9]{17,20}$/.test(roleId)) {
                picker?.focus();
                return;
            }
            insertInto(textarea, `users.has_discord_role(user, "${roleId}")`);
        });
    }
}
