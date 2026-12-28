"""The `users.*` attribute functions, `User.has_role` and `User.is_broadcaster` (#505, R3 and R8): their implementations
for role rules and scripts.

They read `chatbot2k.user_attributes` (R2) through the run's host, an `AttributeHost` (`Run.context`: the role
evaluator's in a rule, `chatbot2k.roles.evaluator`; the `BotHost` in a script). Each value is known, known absent or
unavailable:

- **known absent** becomes the function's "no" answer: `false`, `none` (not following, not subscribed, not a member) or
  `0` (no chat messages);
- **unavailable** (Twitch or Discord unreachable, a scope missing, sub months outside the chat after 24 h) raises
  `AttributeUnavailableError`: it isn't a `ScriptFailure`, so nothing in the rule catches it, and it ends the whole
  evaluation as "not granted" (decision 12, N4). No `not` or `??` can turn missing data into a grant.

**In scripts** (N5, `script_natives`), an unavailable value (or a role whose rule's result is unknown) fails the run
with a `ScriptFailure` that says what was unavailable: the same abort as in a rule (N4), so a script can't mistake
missing data for a "no" either. Their waits count as waiting, not against the script's timeout. `users.hand_picked`
isn't available to scripts (the checker refuses it: only a rule has a role whose member list it reads).

`User.is_broadcaster` asks the host too: the broadcaster is the hard-coded role (decision 11), not something the `User`
value carries.
"""

import inspect
from collections.abc import Mapping
from datetime import datetime
from typing import Final
from typing import Optional
from typing import Protocol
from typing import cast
from typing import final

from chatbot2k.scripting.builtins.host import waiting
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.runtime.run import Native
from chatbot2k.scripting.runtime.run import Natives
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.values import Duration
from chatbot2k.scripting.runtime.values import EnumValue
from chatbot2k.scripting.runtime.values import UserValue
from chatbot2k.scripting.runtime.values import optional_value
from chatbot2k.user_attributes.attributes import Subject
from chatbot2k.user_attributes.attributes import UserAttributes
from chatbot2k.user_attributes.facts import Fact
from chatbot2k.user_attributes.facts import FactState


@final
class AttributeUnavailableError(Exception):
    """An attribute (or another role's rule) is unknown: the rule's evaluation ends as "not granted"."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason: Final = reason


class AttributeHost(Protocol):
    """What the attribute functions need from the evaluation of a rule (`Run.context`)."""

    @property
    def attributes(self) -> UserAttributes: ...

    def now(self) -> datetime: ...

    def subject_of(self, user: UserValue) -> Subject:
        """The subject a `User` value stands for (with the facts of the chat message if it's the one being checked)."""
        ...

    def is_broadcaster(self, subject: Subject) -> bool: ...

    def is_hand_picked(self, subject: Subject) -> bool:
        """Whether the subject is on the member list of the role whose rule runs (N2)."""
        ...

    async def has_role(self, subject: Subject, variant: str) -> bool:
        """Whether the subject has the role of a `Role` variant; `AttributeUnavailableError` if that's unknown."""
        ...


def _host(run: Run) -> AttributeHost:
    return cast(AttributeHost, run.context)


def _subject(run: Run, user: object) -> Subject:
    return _host(run).subject_of(cast(UserValue, user))


def _value[V](fact: Fact[V], what: str) -> Optional[V]:
    """The value of a known fact, `None` if it's known absent; unavailable raises `AttributeUnavailableError`."""
    if fact.state is FactState.UNAVAILABLE:
        raise AttributeUnavailableError(f"{what}: {fact.reason or 'unavailable'}")
    return fact.value if fact.state is FactState.KNOWN else None


def _age(run: Run, since: Optional[datetime]) -> object:
    """The time since `since` as a `Duration?` (`none` without one)."""
    if since is None:
        return optional_value(None)
    return Duration(max(0, int((_host(run).now() - since).total_seconds() * 1000)))


async def _is_twitch_moderator(run: Run, user: object) -> bool:
    return bool(_value(await _host(run).attributes.is_twitch_moderator(_subject(run, user)), "Twitch moderator"))


async def _is_vip(run: Run, user: object) -> bool:
    return bool(_value(await _host(run).attributes.is_vip(_subject(run, user)), "VIP"))


async def _is_subscriber(run: Run, user: object) -> bool:
    return bool(_value(await _host(run).attributes.is_subscriber(_subject(run, user)), "subscriber"))


async def _sub_tier(run: Run, user: object) -> object:
    return optional_value(_value(await _host(run).attributes.sub_tier(_subject(run, user)), "sub tier"))


def _sub_months(run: Run, user: object) -> object:
    return optional_value(_value(_host(run).attributes.sub_months(_subject(run, user)), "sub months"))


def _is_founder(run: Run, user: object) -> bool:
    return bool(_value(_host(run).attributes.is_founder(_subject(run, user)), "founder"))


async def _follow_age(run: Run, user: object) -> object:
    return _age(run, _value(await _host(run).attributes.followed_at(_subject(run, user)), "follow date"))


async def _account_age(run: Run, user: object) -> object:
    return _age(run, _value(await _host(run).attributes.account_created_at(_subject(run, user)), "account age"))


def _chat_messages(run: Run, user: object) -> int:
    total: Final = _value(_host(run).attributes.chat_total(_subject(run, user)), "chat messages")
    return 0 if total is None else total.messages


def _streams_chatted(run: Run, user: object) -> int:
    total: Final = _value(_host(run).attributes.chat_total(_subject(run, user)), "streams chatted in")
    return 0 if total is None else total.streams


async def _has_discord_role(run: Run, user: object, role_id: str) -> bool:
    member: Final = _value(await _host(run).attributes.discord_member(_subject(run, user)), "Discord member")
    return member is not None and role_id.strip() in member.role_ids


async def _is_discord_admin(run: Run, user: object) -> bool:
    member: Final = _value(await _host(run).attributes.discord_member(_subject(run, user)), "Discord member")
    return member is not None and member.is_administrator


async def _discord_member_since(run: Run, user: object) -> object:
    member: Final = _value(await _host(run).attributes.discord_member(_subject(run, user)), "Discord member")
    if member is None:
        return optional_value(None)
    if member.member_since is None:
        raise AttributeUnavailableError("Discord member since: Discord didn't tell")
    return _age(run, member.member_since)


async def _is_booster(run: Run, user: object) -> bool:
    member: Final = _value(await _host(run).attributes.discord_member(_subject(run, user)), "Discord member")
    return member is not None and member.is_booster


def _is_linked(run: Run, user: object) -> bool:
    return UserAttributes.is_linked(_subject(run, user))


def _hand_picked(run: Run, user: object) -> bool:
    return _host(run).is_hand_picked(_subject(run, user))


async def _has_role(run: Run, user: object, role: object) -> bool:
    return await _host(run).has_role(_subject(run, user), cast(EnumValue, role).variant.name)


def _is_broadcaster(run: Run, user: object) -> bool:
    return _host(run).is_broadcaster(_subject(run, user))


FUNCTIONS: Final[dict[str, Native]] = {
    "users.is_twitch_moderator": _is_twitch_moderator,
    "users.is_vip": _is_vip,
    "users.is_subscriber": _is_subscriber,
    "users.sub_tier": _sub_tier,
    "users.sub_months": _sub_months,
    "users.is_founder": _is_founder,
    "users.follow_age": _follow_age,
    "users.account_age": _account_age,
    "users.chat_messages": _chat_messages,
    "users.streams_chatted": _streams_chatted,
    "users.has_discord_role": _has_discord_role,
    "users.is_discord_admin": _is_discord_admin,
    "users.discord_member_since": _discord_member_since,
    "users.is_booster": _is_booster,
    "users.is_linked": _is_linked,
    "users.hand_picked": _hand_picked,
}

METHODS: Final[Mapping[tuple[str, str], Native]] = {
    ("User", "has_role"): _has_role,
    ("User", "is_broadcaster"): _is_broadcaster,
}


def rule_natives(base: Natives) -> Natives:
    """The built-ins of role rules: `base` (the pure ones) with the attribute functions and the `User` methods above."""
    return Natives(functions={**base.functions, **FUNCTIONS}, methods={**base.methods, **METHODS})


def _unavailable(error: AttributeUnavailableError) -> ScriptFailure:
    return ScriptFailure(f"this isn't known right now ({error.reason}); try again later")


def _in_script(native: Native) -> Native:
    """`native` for a script: an unavailable value fails the run; waiting counts as waiting."""
    if inspect.iscoroutinefunction(native):

        async def waiting_native(run: Run, *arguments: object) -> object:
            try:
                async with waiting(run):
                    return await native(run, *arguments)
            except AttributeUnavailableError as error:
                raise _unavailable(error) from None

        return waiting_native

    def immediate_native(run: Run, *arguments: object) -> object:
        try:
            return native(run, *arguments)
        except AttributeUnavailableError as error:
            raise _unavailable(error) from None

    return immediate_native


# Only role rules have a role whose member list `users.hand_picked` reads.
_RULES_ONLY: Final = frozenset({"users.hand_picked"})


def script_natives(base: Natives) -> Natives:
    """The built-ins of scripts: `base` with the attribute functions (but `users.hand_picked`) and the `User` methods
    above, failing the run when a value is unavailable (N5)."""
    functions: Final = {name: _in_script(native) for name, native in FUNCTIONS.items() if name not in _RULES_ONLY}
    methods: Final = {key: _in_script(native) for key, native in METHODS.items()}
    return Natives(functions={**base.functions, **functions}, methods={**base.methods, **methods})
