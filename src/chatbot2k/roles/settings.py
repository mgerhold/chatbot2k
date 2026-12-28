"""The settings of the permission system that the broadcaster changes (#505, R7): who may use each chat command, and
which role holds each named permission.

- **Audiences** (the Chat Commands page, and the soundboard clip editor): no restriction, one role or the broadcaster
  only (decision 4), for the built-in commands, `!quote add` (the quote submitters) and the commands made in chat or
  on the soundboard page. Any role can be chosen. A form sends an audience as text (`audience_text`).
- **Grants** (the Permissions page): one role per named permission, or nobody but the broadcaster. Only trusted roles
  can be chosen (decision 16); the broadcaster holds every permission anyway (decision 5).
- **Fail closed:** a value that isn't one of the choices (a role deleted meanwhile, an untrusted role, a made-up
  value) refuses the whole save, and nothing changes.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.database.engine import Database
from chatbot2k.roles.audiences import BROADCASTER_ONLY
from chatbot2k.roles.audiences import NO_RESTRICTION
from chatbot2k.roles.audiences import Audience
from chatbot2k.roles.audiences import BuiltinCommand
from chatbot2k.roles.audiences import audience_text
from chatbot2k.roles.audiences import parse_audience
from chatbot2k.roles.audiences import role_audience
from chatbot2k.roles.audiences import user_command_key
from chatbot2k.roles.editing import RoleTable
from chatbot2k.roles.permissions import PERMISSIONS
from chatbot2k.roles.permissions import Applies
from chatbot2k.roles.permissions import Permission
from chatbot2k.roles.service import RoleService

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


def audience_choices(roles: RoleService) -> list[tuple[str, str]]:
    """The choices of an audience field: (value, label). Like the permission field of new-language scripts (R9)."""
    choices: Final[list[tuple[str, str]]] = [(audience_text(NO_RESTRICTION), "Everyone (no restriction)")]
    choices.extend(
        (audience_text(role_audience(role_id)), f"{name} (and the broadcaster)")
        for role_id, name in roles.role_choices()
    )
    choices.append((audience_text(BROADCASTER_ONLY), "Only the broadcaster"))
    return choices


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
    # (value, label): only the broadcaster, and the trusted roles; the granted role also if it isn't trusted (anymore,
    # e.g. after a manual database edit), so the page shows what is stored.
    choices: list[tuple[str, str]]
    # Why the granted role can't hold it (it isn't trusted, or doesn't check).
    problem: Optional[str]


def trusted_role_choices(table: RoleTable) -> list[tuple[str, str]]:
    """The roles a permission can be granted to (decision 16): the trusted ones whose rules check, by ID."""
    return [
        (str(entry.id), entry.name)
        for entry in sorted(table.entries, key=lambda entry: entry.id)
        if entry.is_trusted and not entry.has_errors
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
            choices.append((str(role_id), f"{name} (not trusted)"))
            problem = f"{name} isn't trusted (any more), so it can't hold permissions. Choose another role."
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
