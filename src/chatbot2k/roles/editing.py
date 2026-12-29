"""Editing roles on the roles page (#505, R6): what the page shows about each role, where a role is used, and the
checks before saving or deleting one.

- **The roles as the page sees them** (`load_roles`): each role's rule checked against the current `Role` enum, the
  roles it uses (N3), why it isn't trusted on its own, and whether it is trusted (decision 16, transitively).
- **Where a role is used** (`role_usages`): command audiences (built-in commands, the quote submitters, and the
  commands made in chat or on the soundboard page, R7), permission grants, the rules of other roles, the uses that
  find a built-in role by its key (the Moderators role for `PERMISSION moderator;` and the new language's "moderator"
  permission setting), and the saved new-language scripts that mention `Role::X` (found by the caller,
  `script_versions.scripts_using_role`).
- **Saving** (`check_role_form`): the key is an UpperCamelCase name other than `Broadcaster`, unique, and can't change
  while the role is in use (N6); the rule checks cleanly, makes no cycle (N3), and doesn't make a role that holds a
  permission untrusted (draft 3.2). The display name can always change.
- **Deleting** is refused while the role is in use (N6). The broadcaster isn't a row, so it can't be deleted.

After a change the caller reloads the roles (`RoleService.reload`), which drops the cached results.
"""

import re
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from typing import Final
from typing import Optional
from typing import final

from pydantic import ValidationError

from chatbot2k.database.engine import Database
from chatbot2k.roles.audiences import AudienceKind
from chatbot2k.roles.audiences import BuiltinCommand
from chatbot2k.roles.audiences import BuiltinRole
from chatbot2k.roles.audiences import user_command_of_key
from chatbot2k.scripting.checker.names import NameKind
from chatbot2k.scripting.checker.names import fits
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.rules import BROADCASTER
from chatbot2k.scripting.rules import RoleKey
from chatbot2k.scripting.rules import Roles
from chatbot2k.scripting.rules import RuleCheck
from chatbot2k.scripting.rules import check_rule
from chatbot2k.scripting.rules import cycle_diagnostic
from chatbot2k.scripting.rules import find_cycle
from chatbot2k.scripting.rules import role_enum
from chatbot2k.scripting.rules import trusted_roles
from chatbot2k.scripting_engine.types.ast import Script as ScriptAst
from chatbot2k.scripting_engine.types.ast import ScriptPermission

MAX_KEY_LENGTH: Final = 40
MAX_NAME_LENGTH: Final = 50
MAX_DESCRIPTION_LENGTH: Final = 300
MAX_RULE_LENGTH: Final = 2_000
# The rule a new role starts with: only its hand-picked members (N2).
NEW_ROLE_RULE: Final = "users.hand_picked(user)"

_HAS_ERRORS: Final = "its rule has errors"
# `users.has_discord_role(user, "<id>")`: the Discord role IDs a rule mentions (N1), to show their names.
_DISCORD_ROLE: Final = re.compile(r"users\s*\.\s*has_discord_role\s*\([^,()]*,\s*\"([^\"]*)\"")

# How the built-in commands are called on the page (`CommandAudience.command_key`).
_COMMAND_LABELS: Final = {
    BuiltinCommand.COMMAND: "!command",
    BuiltinCommand.DICTIONARY: "!dict",
    BuiltinCommand.GIVEAWAY: "!giveaway",
    BuiltinCommand.GIVEAWAY_ENTER: "the giveaway entry",
    BuiltinCommand.QUOTE: "!quote",
    BuiltinCommand.SOUNDBOARD: "!soundboard on/off",
    BuiltinCommand.TTS: "!tts",
    BuiltinCommand.QUOTE_ADD: "!quote add (who may add quotes)",
}


@final
@dataclass(frozen=True, kw_only=True)
class RoleEntry:
    """A role as the roles page shows it."""

    id: int
    key: str
    name: str
    description: str
    rule_source: str
    revision: int
    # The rule's check against the current roles; `None` if the key can't be used (e.g. after a manual edit).
    check: Optional[RuleCheck]
    depends_on: frozenset[int]
    # Why the rule isn't trusted on its own.
    untrusted: tuple[str, ...]
    is_trusted: bool
    members: int

    @property
    def has_errors(self) -> bool:
        return self.check is None or not self.check.is_valid


@final
@dataclass(frozen=True)
class RoleTable:
    """All roles, with the generated `Role` enum."""

    entries: list[RoleEntry]
    enum: Roles

    def entry(self, role_id: int) -> Optional[RoleEntry]:
        return next((entry for entry in self.entries if entry.id == role_id), None)

    def key_of(self, role_id: int) -> str:
        entry: Final = self.entry(role_id)
        return str(role_id) if entry is None else entry.key


def _is_usable_key(key: str) -> bool:
    return key != BROADCASTER and fits(key, NameKind.TYPE)


def load_roles(database: Database) -> RoleTable:
    """The roles with their checked rules and trust (see the module's description)."""
    rows: Final = [role for role in database.get_roles() if role.id is not None]
    usable: Final = [role for role in rows if _is_usable_key(role.key)]
    enum: Final = role_enum([RoleKey(role.id, role.key) for role in usable if role.id is not None])
    members: Final[dict[int, int]] = {}
    for member in database.get_role_members():
        members[member.role_id] = members.get(member.role_id, 0) + 1
    checks: Final[dict[int, Optional[RuleCheck]]] = {}
    for role in rows:
        if role.id is not None:
            checks[role.id] = check_rule(role.rule_source, enum) if _is_usable_key(role.key) else None
    untrusted: Final = {role_id: _untrusted_of(check) for role_id, check in checks.items()}
    dependencies: Final = {role_id: _depends_on(check, enum) for role_id, check in checks.items()}
    trusted: Final = trusted_roles(untrusted, dependencies)
    entries: Final = [
        RoleEntry(
            id=role.id,
            key=role.key,
            name=role.name,
            description=role.description,
            rule_source=role.rule_source,
            revision=role.revision,
            check=checks[role.id],
            depends_on=dependencies[role.id],
            untrusted=untrusted[role.id],
            is_trusted=role.id in trusted,
            members=members.get(role.id, 0),
        )
        for role in rows
        if role.id is not None
    ]
    return RoleTable(entries=entries, enum=enum)


def _untrusted_of(check: Optional[RuleCheck]) -> tuple[str, ...]:
    return (_HAS_ERRORS,) if check is None or not check.is_valid else check.untrusted


def _depends_on(check: Optional[RuleCheck], enum: Roles) -> frozenset[int]:
    return frozenset() if check is None or not check.is_valid else check.depends_on(enum)


# Where roles are used.


def role_usages(
    database: Database,
    table: RoleTable,
    *,
    scripts_using_role: Callable[[str], Sequence[str]] = lambda _key: (),
) -> dict[int, list[str]]:
    """What uses each role (role ID → descriptions, e.g. "the command !tts"); roles in no list aren't used.
    `scripts_using_role` names the saved scripts whose code mentions the role with a key (`Role::<key>`)."""
    usages: Final[dict[int, list[str]]] = {}

    def use(role_id: Optional[int], what: str) -> None:
        if role_id is not None:
            usages.setdefault(role_id, []).append(what)

    for audience in database.get_command_audiences():
        if audience.kind == AudienceKind.ROLE.value:
            use(audience.role_id, f"who may use {_command_label(audience.command_key)}")
    for grant in database.get_permission_grants():
        use(grant.role_id, f"the permission {grant.permission_key}")
    for entry in table.entries:
        for dependency in sorted(entry.depends_on):
            if dependency != entry.id:
                use(dependency, f"the rule of the role {entry.key}")
    moderators: Final = table.enum.ids.get(BuiltinRole.MODERATORS.value)
    for script in database.get_scripts():
        if _script_permission(script.language_version, script.permission, script.script_json) == "moderator":
            use(moderators, f"the permission of the script {script.name} (moderators)")
    for entry in table.entries:
        for name in scripts_using_role(entry.key):
            use(entry.id, f"the script {name} (Role::{entry.key})")
    return usages


def _command_label(command_key: str) -> str:
    user_command: Final = user_command_of_key(command_key)
    if user_command is not None:
        return f"!{user_command}"
    return next((label for key, label in _COMMAND_LABELS.items() if key.value == command_key), command_key)


def _script_permission(language_version: int, permission: str, script_json: str) -> Optional[str]:
    """A script's permission: the new language's setting, or the old language's `PERMISSION` declaration."""
    if language_version >= 3:  # noqa: PLR2004 (the new language)
        return permission
    try:
        declared: Final = ScriptAst.model_validate_json(script_json).permission
    except ValidationError:
        return None
    return declared.value if declared is ScriptPermission.MODERATOR else None


# Checking a rule.


@final
@dataclass(frozen=True, kw_only=True)
class RuleReport:
    """The live check of a rule while it is edited, and the rule part of saving."""

    check: RuleCheck
    # The checker's problems, and a cycle (N3).
    diagnostics: tuple[Diagnostic, ...]
    # Whether the role would be trusted, and why not (its own rule, and the roles it uses that aren't).
    is_trusted: bool
    untrusted: tuple[str, ...]
    # The permissions that refuse the rule: their role would no longer be trusted (draft 3.2).
    refused_grants: tuple[str, ...]
    # The Discord role IDs the rule mentions (N1), to show their current names.
    discord_role_ids: tuple[str, ...] = field(default=())

    @property
    def is_valid(self) -> bool:
        return not self.diagnostics and not self.refused_grants


def check_role_rule(
    database: Database, table: RoleTable, *, role_id: Optional[int], key: str, source: str
) -> RuleReport:
    """Checks the rule of the role `role_id` (`None`: a new role) with the key `key` (as it would be saved)."""
    edited_id: Final = role_id if role_id is not None else max((entry.id for entry in table.entries), default=0) + 1
    others: Final = [entry for entry in table.entries if entry.id != edited_id and entry.check is not None]
    keys: Final = [RoleKey(entry.id, entry.key) for entry in others]
    if _is_usable_key(key) and all(entry.key != key for entry in others):
        keys.append(RoleKey(edited_id, key))
    enum: Final = role_enum(keys)
    check: Final = check_rule(source, enum)
    diagnostics: list[Diagnostic] = list(check.diagnostics)
    depends_on: Final = _depends_on(check, enum)
    dependencies: Final = {entry.id: entry.depends_on for entry in table.entries if entry.id != edited_id}
    if check.is_valid:
        cycle = find_cycle(edited_id, depends_on, dependencies)
        if cycle is not None:
            diagnostics.append(cycle_diagnostic(cycle, check, enum))
    untrusted: Final = {entry.id: entry.untrusted for entry in table.entries if entry.id != edited_id}
    own: Final = _untrusted_of(check) if not diagnostics else (_HAS_ERRORS,)
    untrusted[edited_id] = own
    dependencies[edited_id] = depends_on
    trusted_after: Final = trusted_roles(untrusted, dependencies)
    via_roles: Final = tuple(
        f"it uses the role {table.key_of(dependency)}, which isn't trusted"
        for dependency in sorted(depends_on)
        if dependency not in trusted_after and dependency != edited_id
    )
    trusted_before: Final = {entry.id for entry in table.entries if entry.is_trusted}
    refused: Final = tuple(
        f"{grant.permission_key} (held by {table.key_of(grant.role_id)})"
        for grant in database.get_permission_grants()
        if grant.role_id in trusted_before and grant.role_id not in trusted_after
    )
    return RuleReport(
        check=check,
        diagnostics=tuple(diagnostics),
        is_trusted=edited_id in trusted_after,
        untrusted=own + via_roles if own != (_HAS_ERRORS,) else own,
        refused_grants=refused,
        discord_role_ids=tuple(dict.fromkeys(match.strip() for match in _DISCORD_ROLE.findall(source))),
    )


def refused_grants_message(refused: Iterable[str]) -> str:
    return (
        "Only trusted roles can hold permissions, and with this rule these would lose theirs: "
        + ", ".join(refused)
        + ". Grant the permissions to another role first."
    )


# Saving.


@final
@dataclass(frozen=True, kw_only=True)
class RoleForm:
    key: str
    name: str
    description: str
    rule_source: str
    # The revision the editor started from (`None` for a new role).
    revision: Optional[int] = None


@final
@dataclass(frozen=True, kw_only=True)
class FormCheck:
    # Inline errors by field ("key", "name", "description", "rule_source", "form").
    errors: Mapping[str, str]
    report: Optional[RuleReport]

    @property
    def is_valid(self) -> bool:
        return not self.errors


def in_use_message(what: str, usages: Iterable[str]) -> str:
    return f"{what} while the role is in use: " + "; ".join(usages) + "."


def check_role_form(
    database: Database,
    table: RoleTable,
    usages: Mapping[int, list[str]],
    form: RoleForm,
    *,
    role_id: Optional[int],
) -> FormCheck:
    """The inline errors of saving `form` as the role `role_id` (`None`: a new role)."""
    errors: Final[dict[str, str]] = {}
    current: Final = None if role_id is None else table.entry(role_id)
    if role_id is not None and current is None:
        errors["form"] = "This role doesn't exist anymore."
        return FormCheck(errors=errors, report=None)
    if current is not None and form.revision is not None and form.revision != current.revision:
        errors["form"] = "Someone changed this role meanwhile. Reload the page to see the changes, then edit again."
    if not form.name:
        errors["name"] = "Enter a name."
    elif len(form.name) > MAX_NAME_LENGTH:
        errors["name"] = f"Use at most {MAX_NAME_LENGTH} characters."
    if len(form.description) > MAX_DESCRIPTION_LENGTH:
        errors["description"] = f"Use at most {MAX_DESCRIPTION_LENGTH} characters."
    key_error: Final = _key_error(table, form.key, current)
    if key_error is not None:
        errors["key"] = key_error
    elif current is not None and form.key != current.key and usages.get(current.id):
        errors["key"] = in_use_message("The key can't change", usages[current.id])
    report: Optional[RuleReport] = None
    if not form.rule_source.strip():
        errors["rule_source"] = "Enter a rule, e.g. users.hand_picked(user)."
    elif len(form.rule_source) > MAX_RULE_LENGTH:
        errors["rule_source"] = f"Use at most {MAX_RULE_LENGTH} characters."
    else:
        report = check_role_rule(database, table, role_id=role_id, key=form.key, source=form.rule_source)
        if report.diagnostics:
            count = len(report.diagnostics)
            errors["rule_source"] = f"{count} problem{'' if count == 1 else 's'} in the rule (see below)."
        elif report.refused_grants:
            errors["rule_source"] = refused_grants_message(report.refused_grants)
    return FormCheck(errors=errors, report=report)


def _key_error(table: RoleTable, key: str, current: Optional[RoleEntry]) -> Optional[str]:
    if not key:
        return "Enter a key, e.g. Regulars."
    if len(key) > MAX_KEY_LENGTH:
        return f"Use at most {MAX_KEY_LENGTH} characters."
    if key == BROADCASTER:
        return "Broadcaster is the built-in role. Choose another key."
    if not fits(key, NameKind.TYPE):
        return "Use letters and digits, starting with an uppercase letter, e.g. Regulars or TrustedHelpers."
    if any(entry.key == key and (current is None or entry.id != current.id) for entry in table.entries):
        return f"There is already a role with the key {key}."
    return None
