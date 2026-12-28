"""The roles of the permission system (#505, R4): the one check `permits(audience, subject)`, named permissions and
the audiences of the chat commands.

- **Roles** come from the `role` table (rules) and `rolemember` (hand-picked members, N2). `reload()` reads them,
  generates the `Role` enum and compiles every rule; a rule that doesn't check (e.g. after a manual database edit) is
  logged, and its role is never granted.
- **The broadcaster** is the hard-coded role (decision 11): the Twitch account of the configured channel (from the
  chat message's badges, else by the user ID of the connected channel) and the Discord account linked to it. Discord
  server administrators are moderators only through the Moderators rule.
- **`permits(audience, subject)`**: no restriction → yes; the broadcaster → yes; broadcaster-only → no; a role → its
  rule (`chatbot2k.roles.evaluator`). Unknown counts as not granted (decision 12: fail closed). Role results are cached
  per role and account for `ROLE_RESULT_TTL`; unknown results aren't cached.
- **`holds(permission, subject)`**: the broadcaster, or whoever has the role granted the permission (`PermissionGrant`).
- **Command audiences** (`CommandAudience`) are read by `reload()` too; a built-in command without one is
  broadcaster-only (fail closed), a command made in chat or on the soundboard page without one is unrestricted (R7).
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.database.engine import Database
from chatbot2k.roles.audiences import BROADCASTER_ONLY
from chatbot2k.roles.audiences import NO_RESTRICTION
from chatbot2k.roles.audiences import Audience
from chatbot2k.roles.audiences import AudienceKind
from chatbot2k.roles.audiences import BuiltinRole
from chatbot2k.roles.audiences import parse_audience
from chatbot2k.roles.audiences import role_audience
from chatbot2k.roles.audiences import user_command_key
from chatbot2k.roles.evaluator import RuleEvaluator
from chatbot2k.roles.evaluator import RuleOutcome
from chatbot2k.roles.evaluator import RuleResult
from chatbot2k.roles.permissions import Permission
from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.builtins.users import user_value
from chatbot2k.scripting.checker.names import NameKind
from chatbot2k.scripting.checker.names import fits
from chatbot2k.scripting.checker.role_enum import NO_ROLES
from chatbot2k.scripting.rules import BROADCASTER
from chatbot2k.scripting.rules import CompiledRule
from chatbot2k.scripting.rules import RoleKey
from chatbot2k.scripting.rules import Roles
from chatbot2k.scripting.rules import check_rule
from chatbot2k.scripting.rules import compile_rule
from chatbot2k.scripting.rules import role_enum
from chatbot2k.scripting.runtime.values import UserValue
from chatbot2k.types.chat_message import ChatMessage
from chatbot2k.types.chat_platform import ChatPlatform
from chatbot2k.user_attributes.attributes import Account
from chatbot2k.user_attributes.attributes import Subject
from chatbot2k.user_attributes.attributes import UserAttributes

logger: Final = logging.getLogger(__name__)

# How long a role's result for an account is used (decided in the design draft).
ROLE_RESULT_TTL: Final = timedelta(seconds=60)
# Beyond this many cached results, the outdated ones are dropped.
_MAX_CACHED_RESULTS: Final = 10_000

_PLATFORMS: Final = {ChatPlatform.TWITCH: Platform.TWITCH, ChatPlatform.DISCORD: Platform.DISCORD}


@final
@dataclass(frozen=True, slots=True)
class _CachedResult:
    granted: bool
    at: datetime


@final
class RoleService:
    """The roles, audiences and grants (see the module's description). Implements the evaluator's `RoleSource`."""

    def __init__(
        self,
        *,
        database: Database,
        attributes: UserAttributes,
        channel: str,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._database: Final = database
        self._channel: Final = channel.lower()
        self._now: Final = now
        self._evaluator: Final = RuleEvaluator(attributes=attributes, roles=self, now=now)
        self._rules: dict[int, CompiledRule] = {}
        self._roles: Roles = NO_ROLES
        self._ids_by_key: dict[str, int] = {}
        self._names: dict[int, str] = {}
        self._members: dict[int, frozenset[Account]] = {}
        self._audiences: dict[str, Audience] = {}
        self._grants: dict[str, int] = {}
        self._results: Final[dict[tuple[int, Account], _CachedResult]] = {}
        # The broadcaster's Twitch user ID, once a chat message of theirs told it.
        self._broadcaster_twitch_id: Optional[str] = None
        self.reload()

    # Loading.

    def reload(self) -> None:
        """Reads the roles, members, audiences and grants again (after a change) and forgets the cached results."""
        roles: Final = self._database.get_roles()
        usable: Final = [role for role in roles if role.id is not None and _is_usable_key(role.key)]
        for role in roles:
            if not _is_usable_key(role.key):
                logger.error(f"The role `{role.key}` has a key that can't be used; nobody has the role.")
        enum: Final = role_enum([RoleKey(role.id, role.key) for role in usable if role.id is not None])
        rules: Final[dict[int, CompiledRule]] = {}
        for role in usable:
            if role.id is None:
                continue
            checked = check_rule(role.rule_source, enum)
            if not checked.is_valid:
                problems = "; ".join(diagnostic.message for diagnostic in checked.diagnostics)
                logger.error(f"The rule of the role `{role.key}` has errors ({problems}); nobody has the role.")
                continue
            rules[role.id] = compile_rule(checked, enum, name=role.key)
        self._rules = rules
        self._roles = enum
        self._ids_by_key = dict(enum.ids)
        self._names = {role.id: role.name for role in roles if role.id is not None}

        members: Final[dict[int, set[Account]]] = {}
        for member in self._database.get_role_members():
            platform = _platform_named(member.platform)
            if platform is not None:
                members.setdefault(member.role_id, set()).add(Account(platform, member.user_id))
        self._members = {role_id: frozenset(accounts) for role_id, accounts in members.items()}

        self.reload_settings()
        self._results.clear()

    def reload_settings(self) -> None:
        """Reads the audiences and grants again (after they changed, R7); the roles and cached results stay."""
        self._audiences = {
            row.command_key: _audience_of(row.kind, row.role_id) for row in self._database.get_command_audiences()
        }
        self._grants = {row.permission_key: row.role_id for row in self._database.get_permission_grants()}

    # The roles.

    @property
    def roles(self) -> Roles:
        """The generated `Role` enum of the current roles (scripts are checked against it, R8)."""
        return self._roles

    def role_id(self, key: str) -> Optional[int]:
        """The ID of the role with this key (`None` if there's none, or its key can't be used)."""
        return self._ids_by_key.get(key)

    def role_name(self, role_id: int) -> Optional[str]:
        return self._names.get(role_id)

    def builtin_role_audience(self, role: BuiltinRole) -> Audience:
        """The audience of a role the migration created, found by its key; broadcaster-only if it was deleted or
        renamed (fail closed)."""
        role_id: Final = self.role_id(role.value)
        return BROADCASTER_ONLY if role_id is None else role_audience(role_id)

    def level_audience(self, level: str) -> Audience:
        """The audience of an old permission level ("viewer", "moderator", "broadcaster"), as the old scripting
        language's `PERMISSION` declaration and the new language's permission setting (saved before R9) store it: no
        restriction, the Moderators role or the broadcaster. Anything else is broadcaster-only (fail closed)."""
        match level:
            case "viewer":
                return NO_RESTRICTION
            case "moderator":
                return self.builtin_role_audience(BuiltinRole.MODERATORS)
            case _:
                return BROADCASTER_ONLY

    def setting_audience(self, stored: str) -> Audience:
        """The audience of a setting stored as text (a new-language script's permission setting, R9): written by
        `audience_text`, or an old level as saved before (`level_audience`). Anything else is broadcaster-only (fail
        closed)."""
        found: Final = parse_audience(stored)
        return found if found is not None else self.level_audience(stored)

    def role_choices(self) -> list[tuple[int, str]]:
        """The roles a setting can hold, by ID (in the order of the `Role` enum): (ID, display name)."""
        return [(role_id, self._names.get(role_id) or key) for key, role_id in self._roles.ids.items()]

    def audience_label(self, audience: Audience) -> str:
        """The audience for people: "everyone", "the broadcaster" or the role's display name."""
        if audience.is_unrestricted:
            return "everyone"
        if audience.role_id is None:
            return "the broadcaster"
        return self.role_name(audience.role_id) or f"a role that doesn't exist anymore ({audience.role_id})"

    def command_audience(self, command_key: str) -> Audience:
        """The audience of a built-in chat command; broadcaster-only if it has none (fail closed)."""
        found: Final = self._audiences.get(command_key)
        if found is None:
            logger.warning(f"The command `{command_key}` has no audience; only the broadcaster may use it.")
            return BROADCASTER_ONLY
        return found

    def user_command_audience(self, name: str) -> Audience:
        """The audience of a static, parameterized or soundboard-clip command (R7); no restriction if it has none,
        as these commands start out."""
        return self._audiences.get(user_command_key(name), NO_RESTRICTION)

    # `RoleSource`.

    def rule(self, role_id: int) -> Optional[CompiledRule]:
        return self._rules.get(role_id)

    def is_hand_picked(self, role_id: int, subject: Subject) -> bool:
        members: Final = self._members.get(role_id, frozenset())
        return subject.account in members or (subject.linked is not None and subject.linked in members)

    def is_broadcaster(self, subject: Subject) -> bool:
        badges: Final = subject.twitch_badges
        if badges is not None and badges.is_broadcaster and subject.account.platform == ChatPlatform.TWITCH:
            self._broadcaster_twitch_id = subject.account.user_id
            return True
        twitch: Final = subject.account_on(ChatPlatform.TWITCH)
        if twitch is None:
            return False
        broadcaster_id: Final = self._broadcaster_id()
        return broadcaster_id is not None and twitch.user_id == broadcaster_id

    # The checks.

    async def permits(
        self, audience: Audience, subject: Optional[Subject], *, user: Optional[UserValue] = None
    ) -> bool:
        """Whether the subject belongs to the audience (`user`: its `User` value, with login and name, if known)."""
        if audience.is_unrestricted:
            return True
        if subject is None:
            return False
        if self.is_broadcaster(subject):
            return True
        if audience.role_id is None:
            return False  # Broadcaster-only.
        return await self.has_role(audience.role_id, subject, user=user)

    async def holds(self, permission: Permission, subject: Optional[Subject]) -> bool:
        """Whether the subject holds the named permission: the broadcaster always, others through the granted role."""
        if subject is None:
            return False
        if self.is_broadcaster(subject):
            return True
        role_id: Final = self._grants.get(permission.value)
        return role_id is not None and await self.has_role(role_id, subject)

    async def has_role(self, role_id: int, subject: Subject, *, user: Optional[UserValue] = None) -> bool:
        """Whether the subject has the role (not counting the broadcaster's pass); unknown is no."""
        result: Final = await self.role_result(role_id, subject, user=user)
        if result.outcome is RuleOutcome.UNKNOWN:
            logger.info(
                f"Whether a {_platform_of(subject)} user has the role {self._key_of(role_id)} is unknown, so they "
                + f"don't: {result.reason}"
            )
        return result.is_granted

    async def role_result(
        self, role_id: int, subject: Subject, *, user: Optional[UserValue] = None, cached: bool = True
    ) -> RuleResult:
        """The result of the role's rule for the subject (not counting the broadcaster's pass), unknown included (a
        script's `has_role` fails then, R8). `cached`: results are kept and reused for `ROLE_RESULT_TTL` (not for
        test runs, whose made-up senders change from one run to the next)."""
        now: Final = self._now()
        key: Final = (role_id, subject.account)
        found: Final = self._results.get(key) if cached else None
        if found is not None and now - found.at < ROLE_RESULT_TTL:
            return RuleResult(outcome=RuleOutcome.GRANTED if found.granted else RuleOutcome.NOT_GRANTED)
        result: Final = await self._evaluator.evaluate(role_id, subject, user=user)
        if result.outcome is RuleOutcome.UNKNOWN or not cached:
            return result
        if len(self._results) >= _MAX_CACHED_RESULTS:
            self._drop_outdated(now)
        self._results[key] = _CachedResult(granted=result.is_granted, at=now)
        return result

    # For chat messages.

    async def permits_message(self, audience: Audience, chat_message: ChatMessage) -> bool:
        """Whether the sender of the chat message belongs to the audience (nobody does without a known sender, except
        for no restriction)."""
        if audience.is_unrestricted:
            return True
        subject, user = self._sender_of(chat_message)
        return await self.permits(audience, subject, user=user)

    async def holds_for_message(self, permission: Permission, chat_message: ChatMessage) -> bool:
        subject, _ = self._sender_of(chat_message)
        return await self.holds(permission, subject)

    # Internals.

    def _sender_of(self, chat_message: ChatMessage) -> tuple[Optional[Subject], Optional[UserValue]]:
        sender: Final = chat_message.sender
        platform: Final = None if sender is None else _PLATFORMS.get(sender.platform)
        if sender is None or platform is None:
            return None, None
        subject: Final = self._evaluator.attributes.subject_of_message(chat_message)
        return subject, user_value(platform, sender.user_id, sender.login, sender.display_name)

    def _key_of(self, role_id: int) -> str:
        return next((key for key, id_ in self._ids_by_key.items() if id_ == role_id), str(role_id))

    def _broadcaster_id(self) -> Optional[str]:
        if self._broadcaster_twitch_id is not None:
            return self._broadcaster_twitch_id
        connection: Final = self._database.get_twitch_channel_connection()
        if connection is None or connection.twitch_login.lower() != self._channel:
            return None
        return connection.twitch_user_id

    def _drop_outdated(self, now: datetime) -> None:
        for key, cached in list(self._results.items()):
            if now - cached.at >= ROLE_RESULT_TTL:
                del self._results[key]
        if len(self._results) >= _MAX_CACHED_RESULTS:
            self._results.clear()


def _is_usable_key(key: str) -> bool:
    return key != BROADCASTER and fits(key, NameKind.TYPE)


def _platform_named(name: str) -> Optional[ChatPlatform]:
    return {ChatPlatform.TWITCH.name: ChatPlatform.TWITCH, ChatPlatform.DISCORD.name: ChatPlatform.DISCORD}.get(name)


def _audience_of(kind: str, role_id: Optional[int]) -> Audience:
    """A stored audience; one that doesn't make sense is broadcaster-only (fail closed)."""
    match kind:
        case AudienceKind.NONE.value if role_id is None:
            return Audience(AudienceKind.NONE)
        case AudienceKind.ROLE.value if role_id is not None:
            return role_audience(role_id)
        case AudienceKind.BROADCASTER.value:
            return BROADCASTER_ONLY
        case _:
            logger.error(f"A stored audience makes no sense (kind `{kind}`, role {role_id}): broadcaster-only.")
            return BROADCASTER_ONLY


def _platform_of(subject: Subject) -> str:
    return subject.account.platform.name.capitalize()
