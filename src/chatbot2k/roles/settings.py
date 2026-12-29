"""The settings of the permission system that the broadcaster changes (#505, R7): who may use each chat command, and
which role holds each named permission.

- **Audiences** (the Chat Commands page, and the soundboard clip editor): no restriction, one role or the broadcaster
  only (decision 4), for the built-in commands, `!quote add` (the quote submitters) and the commands made in chat or
  on the soundboard page. Any role can be chosen, except one whose rule is the same for everyone (`constant_roles`,
  #630: it means no restriction or the broadcaster only; `chatbot2k.script_versions.permission_choices_for`). A form
  sends an audience as text (`audience_text`).
- **Grants** (the Permissions page): one role per named permission, or nobody but the broadcaster. Only trusted roles
  can be chosen (decision 16), and only real groups: not a role whose rule is the same for everyone, like the
  Everyone role's `true` (`constant_roles`). The broadcaster holds every permission anyway (decision 5).
- **Fail closed:** a value that isn't one of the choices (a role deleted meanwhile, an untrusted role, a made-up
  value) refuses the whole save, and nothing changes.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.database.engine import Database
from chatbot2k.roles.audiences import Audience
from chatbot2k.roles.audiences import BuiltinCommand
from chatbot2k.roles.audiences import audience_text
from chatbot2k.roles.audiences import parse_audience
from chatbot2k.roles.audiences import user_command_key
from chatbot2k.roles.editing import RoleTable
from chatbot2k.roles.permissions import PERMISSIONS
from chatbot2k.roles.permissions import Applies
from chatbot2k.roles.permissions import Permission
from chatbot2k.roles.service import RoleService
from chatbot2k.scripting import ast
from chatbot2k.scripting.lexer import TokenKind
from chatbot2k.scripting.lexer import tokenize
from chatbot2k.scripting.parser import parse_expression
from chatbot2k.scripting.source import Source

# The value of "only the broadcaster" in the grant fields.
BROADCASTER_GRANT: Final = "broadcaster"

# The built-in commands on the Chat Commands page, in its order: (audience key, command, what it does).
BUILTIN_COMMANDS: Final[tuple[tuple[BuiltinCommand, str, str], ...]] = (
    (BuiltinCommand.QUOTE, "!quote", "Show quotes. Approving and rejecting needs the permission quotes.review."),
    (
        BuiltinCommand.QUOTE_ADD,
        "!quote add",
        "Add quotes. Quotes of viewers wait for review; holders of quotes.review can always add quotes.",
    ),
    (BuiltinCommand.GIVEAWAY_ENTER, "!enter", "Enter the current giveaway."),
    (BuiltinCommand.GIVEAWAY, "!giveaway", "Start and end giveaways, and pick a winner."),
    (BuiltinCommand.TTS, "!tts", "Switch text-to-speech on and off."),
    (BuiltinCommand.SOUNDBOARD, "!soundboard", "Switch the soundboard on and off."),
    (BuiltinCommand.DICTIONARY, "!dict", "Add, change and remove dictionary entries."),
    (BuiltinCommand.COMMAND, "!command", "Add, change and remove commands."),
)

_APPLIES: Final = {Applies.WEB: "Web", Applies.CHAT: "Chat", Applies.BOTH: "Web and chat"}


def parse_audience_choice(roles: RoleService, value: str) -> Optional[Audience]:
    """The audience a field sent; `None` if it isn't one, or its role doesn't exist (anymore)."""
    audience: Final = parse_audience(value)
    if audience is None or (audience.role_id is not None and roles.role_name(audience.role_id) is None):
        return None
    return audience


@final
@dataclass(frozen=True, kw_only=True)
class AudienceRow:
    """A command on the Chat Commands page."""

    key: str
    # The form field's name.
    field: str
    command: str
    description: str
    value: str


def _field_of(index: int) -> str:
    return f"audience-{index}"


def command_rows(roles: RoleService, database: Database) -> tuple[list[AudienceRow], list[AudienceRow]]:
    """The built-in commands, and the static and parameterized commands (by name), with their audiences."""
    builtin: Final = [
        AudienceRow(
            key=key.value,
            field=_field_of(index),
            command=command,
            description=description,
            value=audience_text(roles.command_audience(key.value)),
        )
        for index, (key, command, description) in enumerate(BUILTIN_COMMANDS)
    ]
    made: Final = [(command.name, command.response) for command in database.get_static_commands()]
    made.extend((command.name, command.response) for command in database.get_parameterized_commands())
    made.sort(key=lambda command: command[0].lower())
    custom: Final = [
        AudienceRow(
            key=user_command_key(name),
            field=_field_of(len(builtin) + index),
            command=f"!{name}",
            description=response,
            value=audience_text(roles.user_command_audience(name)),
        )
        for index, (name, response) in enumerate(made)
    ]
    return builtin, custom


def read_audiences(
    roles: RoleService, rows: list[AudienceRow], form: Mapping[str, str]
) -> tuple[dict[str, Audience], list[str]]:
    """The audiences the Chat Commands form sent (key → audience), and the commands whose value can't be used. A
    command missing from the form keeps its audience."""
    audiences: Final[dict[str, Audience]] = {}
    refused: Final[list[str]] = []
    for row in rows:
        value = form.get(row.field)
        if value is None:
            continue
        audience = parse_audience_choice(roles, value)
        if audience is None:
            refused.append(row.command)
        else:
            audiences[row.key] = audience
    return audiences, refused


def stored_audiences(audiences: Mapping[str, Audience]) -> dict[str, tuple[str, Optional[int]]]:
    """Audiences as `Database.set_command_audiences` stores them."""
    return {key: (audience.kind.value, audience.role_id) for key, audience in audiences.items()}


# Grants.


@final
@dataclass(frozen=True, kw_only=True)
class GrantRow:
    """A permission on the Permissions page."""

    key: str
    description: str
    applies: str
    value: str
    # (value, label): only the broadcaster, and the roles that can hold permissions; the granted role also if it can't
    # (anymore, e.g. after a manual database edit), so the page shows what is stored.
    choices: list[tuple[str, str]]
    # Why the granted role can't hold it (it isn't trusted, or doesn't check).
    problem: Optional[str]


def _fold(expression: ast.Expression, constants: Mapping[str, bool]) -> Optional[bool]:
    """The value of a rule's expression if it is the same for every user: `true`/`false`, `not`, `and`/`or` (with
    one side known where that decides it, e.g. `x or true`), and `user.has_role(Role::X)` of a role `X` whose rule
    folds (`constants`, by key). `None` if it can't be told this way."""
    match expression:
        case ast.BoolLiteral(value=value):
            return value
        case ast.UnaryExpression(operator=ast.UnaryOperator.NOT, operand=operand):
            folded = _fold(operand, constants)
            return None if folded is None else not folded
        case ast.BinaryExpression(operator=ast.BinaryOperator.OR | ast.BinaryOperator.AND as operator):
            left, right = _fold(expression.left, constants), _fold(expression.right, constants)
            deciding = operator is ast.BinaryOperator.OR  # `true` decides `or`, `false` decides `and`.
            if deciding in (left, right):
                return deciding
            return None if left is None or right is None else not deciding
        case ast.Call(
            callee=ast.FieldAccess(
                target=ast.NameReference(name=ast.Name(text="user")), field=ast.Name(text="has_role")
            ),
            arguments=(ast.VariantReference(library=None, enum=ast.Name(text="Role"), variant=ast.Name(text=key)),),
        ):
            return constants.get(key)
        case _:
            return None


def _looks_at_the_user(source: str) -> bool:
    """Whether the rule mentions `user`, the only name a rule can learn anything about the user from."""
    return any(
        token.kind is TokenKind.IDENTIFIER and token.lexeme == "user" for token in tokenize(Source(source)).tokens
    )


def constant_roles(table: RoleTable) -> frozenset[int]:
    """The roles that aren't a real group of users (the maintainer's decision on #505, R7): their rule is the same for
    everyone, like the Everyone role's `true`. That's a rule that folds to `true` or `false` (`_fold`, through the
    roles it uses), or one that never mentions `user`. A simple check, not the checker's: other always-true rules
    (e.g. `users.chat_messages(user) >= 0`) aren't found."""
    parsed: Final = {
        entry.id: (entry.key, parse_expression(entry.rule_source).expression, entry.rule_source)
        for entry in table.entries
        if not entry.has_errors
    }
    constants: Final[dict[str, bool]] = {}
    changed = True
    while changed:  # Until nothing new folds (each round folds at least one more role, or stops).
        changed = False
        for key, expression, _ in parsed.values():
            if key not in constants and expression is not None:
                folded = _fold(expression, constants)
                if folded is not None:
                    constants[key] = folded
                    changed = True
    return frozenset(
        role_id for role_id, (key, _, source) in parsed.items() if key in constants or not _looks_at_the_user(source)
    )


def trusted_role_choices(table: RoleTable) -> list[tuple[str, str]]:
    """The roles a permission can be granted to (decision 16): the trusted ones whose rules check, by ID, without
    those that aren't a real group (`constant_roles`, e.g. Everyone)."""
    constant: Final = constant_roles(table)
    return [
        (str(entry.id), entry.name)
        for entry in sorted(table.entries, key=lambda entry: entry.id)
        if entry.is_trusted and not entry.has_errors and entry.id not in constant
    ]


def grant_rows(database: Database, table: RoleTable) -> list[GrantRow]:
    granted: Final = {grant.permission_key: grant.role_id for grant in database.get_permission_grants()}
    trusted: Final = trusted_role_choices(table)
    rows: Final[list[GrantRow]] = []
    for permission, info in PERMISSIONS.items():
        role_id = granted.get(permission.value)
        choices = [(BROADCASTER_GRANT, "Only the broadcaster"), *trusted]
        problem: Optional[str] = None
        if role_id is not None and all(value != str(role_id) for value, _ in trusted):
            entry = table.entry(role_id)
            name = entry.name if entry is not None else f"role {role_id}"
            choices.append((str(role_id), f"{name} (can't hold permissions)"))
            problem = (
                f"{name} can't hold permissions: its rule isn't trusted (any more), or it is the same for everyone. "
                + "Choose another role."
            )
        rows.append(
            GrantRow(
                key=permission.value,
                description=info.description,
                applies=_APPLIES[info.applies],
                value=BROADCASTER_GRANT if role_id is None else str(role_id),
                choices=choices,
                problem=problem,
            )
        )
    return rows


def read_grants(table: RoleTable, form: Mapping[str, str]) -> tuple[dict[str, Optional[int]], list[str]]:
    """The grants the Permissions form sent (permission key → role ID, `None`: only the broadcaster), and the
    permissions whose value can't be used (not a trusted role). A permission missing from the form keeps its grant."""
    trusted: Final = {value for value, _ in trusted_role_choices(table)}
    grants: Final[dict[str, Optional[int]]] = {}
    refused: Final[list[str]] = []
    for permission in Permission:
        value = form.get(permission.value)
        if value is None:
            continue
        if value == BROADCASTER_GRANT:
            grants[permission.value] = None
        elif value in trusted:
            grants[permission.value] = int(value)
        else:
            refused.append(permission.value)
    return grants, refused
