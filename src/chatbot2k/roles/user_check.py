"""The "check a user" box of the roles page (#505, R6): whether a user has a role, the values the rule used, and
which value was unknown.

The role's saved rule is evaluated like `RoleService.has_role` evaluates it (the same attributes, caches and budget,
N4's abort on the first unknown value), but without the 60 s result cache, and with every attribute function and
`User` method of the rules wrapped so that each call is recorded: which role's rule called it, with what, and what it
answered (or why it was unknown). The roles the rule uses (`user.has_role`) are traced too.
"""

import inspect
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.database.engine import Database
from chatbot2k.roles.evaluator import RuleEvaluator
from chatbot2k.roles.evaluator import RuleOutcome
from chatbot2k.roles.service import RoleService
from chatbot2k.scripting.builtins import pure_natives
from chatbot2k.scripting.builtins.attributes import FUNCTIONS
from chatbot2k.scripting.builtins.attributes import METHODS
from chatbot2k.scripting.builtins.attributes import AttributeUnavailableError
from chatbot2k.scripting.checker.names import NameKind
from chatbot2k.scripting.checker.names import fits
from chatbot2k.scripting.rules import BROADCASTER
from chatbot2k.scripting.rules import CompiledRule
from chatbot2k.scripting.rules import RoleKey
from chatbot2k.scripting.rules import check_rule
from chatbot2k.scripting.rules import compile_rule
from chatbot2k.scripting.rules import role_enum
from chatbot2k.scripting.runtime.run import Native
from chatbot2k.scripting.runtime.run import Natives
from chatbot2k.scripting.runtime.run import PerType
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.values import NONE
from chatbot2k.scripting.runtime.values import Duration
from chatbot2k.scripting.runtime.values import EnumValue
from chatbot2k.scripting.runtime.values import UserValue
from chatbot2k.scripting.runtime.values import duration_text
from chatbot2k.user_attributes.attributes import Subject
from chatbot2k.user_attributes.attributes import UserAttributes


@final
@dataclass(frozen=True, kw_only=True)
class UsedValue:
    """One call of an attribute function or `User` method while checking."""

    role: str  # The key of the role whose rule called it.
    call: str  # E.g. `users.follow_age(user)`.
    value: str  # What it answered, or why it was unknown.
    is_unknown: bool


@final
@dataclass(frozen=True, kw_only=True)
class UserCheck:
    outcome: RuleOutcome
    reason: Optional[str]  # Why it is unknown.
    values: tuple[UsedValue, ...]
    # The broadcaster passes every role-limited setting anyway (decision 5).
    is_broadcaster: bool


async def check_user(
    database: Database,
    roles: RoleService,
    attributes: UserAttributes,
    *,
    role_id: int,
    subject: Subject,
    user: UserValue,
) -> UserCheck:
    """Evaluates the role's saved rule for the user and records the values it used."""
    values: Final[list[UsedValue]] = []
    source: Final = _TracedRoles(database, roles, values.append)
    result: Final = await RuleEvaluator(attributes=attributes, roles=source).evaluate(role_id, subject, user=user)
    return UserCheck(
        outcome=result.outcome,
        reason=result.reason,
        values=tuple(values),
        is_broadcaster=roles.is_broadcaster(subject),
    )


@final
class _TracedRoles:
    """The evaluator's `RoleSource`: the rules compiled with recording built-ins; the members and the broadcaster
    from the role service."""

    def __init__(self, database: Database, roles: RoleService, record: Callable[[UsedValue], None]) -> None:
        self._roles: Final = roles
        usable: Final = [
            role
            for role in database.get_roles()
            if role.id is not None and role.key != BROADCASTER and fits(role.key, NameKind.TYPE)
        ]
        enum: Final = role_enum([RoleKey(role.id, role.key) for role in usable if role.id is not None])
        self._rules: Final[dict[int, CompiledRule]] = {}
        for role in usable:
            checked = check_rule(role.rule_source, enum)
            if role.id is not None and checked.is_valid:
                natives = _traced_natives(role.key, record)
                self._rules[role.id] = compile_rule(checked, enum, natives, name=role.key)

    def rule(self, role_id: int) -> Optional[CompiledRule]:
        return self._rules.get(role_id)

    def is_hand_picked(self, role_id: int, subject: Subject) -> bool:
        return self._roles.is_hand_picked(role_id, subject)

    def is_broadcaster(self, subject: Subject) -> bool:
        return self._roles.is_broadcaster(subject)


def _traced_natives(role: str, record: Callable[[UsedValue], None]) -> Natives:
    base: Final = pure_natives()
    functions: Final = {name: _traced(role, name, native, record) for name, native in FUNCTIONS.items()}
    methods: Final = {
        (type_, name): _traced(role, f"user.{name}", native, record)
        for (type_, name), native in METHODS.items()
        if not isinstance(native, PerType)
    }
    return Natives(functions={**base.functions, **functions}, methods={**base.methods, **methods})


def _traced(role: str, name: str, native: Native, record: Callable[[UsedValue], None]) -> Native:
    """`native`, recording each call (keeps it `async` if it is, so the compiler still knows it waits)."""

    def call_text(args: tuple[object, ...]) -> str:
        extra: Final = [_argument_text(argument) for argument in args[1:]]
        if name.startswith("user."):
            return f"{name}({', '.join(extra)})"
        return f"{name}({', '.join(['user', *extra])})"

    def unknown(args: tuple[object, ...], error: AttributeUnavailableError) -> None:
        record(UsedValue(role=role, call=call_text(args), value=error.reason, is_unknown=True))

    def answered(args: tuple[object, ...], result: object) -> None:
        record(UsedValue(role=role, call=call_text(args), value=value_text(result), is_unknown=False))

    if inspect.iscoroutinefunction(native):

        async def traced_async(run: Run, *args: object) -> object:
            try:
                result = await native(run, *args)
            except AttributeUnavailableError as error:
                unknown(args, error)
                raise
            answered(args, result)
            return result

        return traced_async

    def traced(run: Run, *args: object) -> object:
        try:
            result = native(run, *args)
        except AttributeUnavailableError as error:
            unknown(args, error)
            raise
        answered(args, result)
        return result

    return traced


def _argument_text(argument: object) -> str:
    if isinstance(argument, EnumValue):
        return f"Role::{argument.variant.name}"
    if isinstance(argument, str):
        return f'"{argument}"'
    return value_text(argument)


def value_text(value: object) -> str:
    """A value an attribute function answered, as the rule would write it."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is NONE:
        return "none"
    if isinstance(value, Duration):
        return duration_text(value.ms)
    return str(value)
