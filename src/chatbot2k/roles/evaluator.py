"""Evaluating role rules (#505, R3): whether a subject has a role.

`RuleEvaluator.evaluate(role_id, subject)` runs the role's compiled rule (`chatbot2k.scripting.rules`) for the subject
and answers **granted**, **not granted** or **unknown**. Unknown counts as not granted (decision 12): the caller
(`permits`, R4) only grants on `GRANTED`.

- **Attributes** come from `UserAttributes` (R2), with the facts of the chat message being handled if the subject has
  them. The first value that is unavailable, even after the 24 h last-known cache, aborts the evaluation as unknown
  (N4), so no `not` or `??` can turn missing data into a grant. Order matters: `a or b` with `a` true never asks for
  `b`.
- **Other roles** (`user.has_role(Role::X)`, N3) are evaluated in the same evaluation (once per role) and with the
  same budget; an unknown inner role makes the outer rule unknown. `Role::Broadcaster` is the hard-coded broadcaster.
  Cycles are refused when saving; one that appears anyway (e.g. by a manual database edit) makes the evaluation
  unknown.
- **Budget:** `RULE_MAX_STEPS` steps for the whole evaluation and `RULE_TIMEOUT` of time (waiting for Twitch or Discord
  included). Exceeding either, or any runtime error of the rule (e.g. `unwrap` of `none`), is unknown.

The roles themselves (rules, member lists, the broadcaster) come from a `RoleSource`: the roles tables of R4, fakes in
the tests. Results aren't cached here; the per-(role, subject) cache comes with `permits` (R4).
"""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from enum import Enum
from enum import auto
from typing import Final
from typing import Optional
from typing import Protocol
from typing import cast
from typing import final

from chatbot2k.script_runs.budget import ExecutionBudget
from chatbot2k.scripting.builtins.attributes import AttributeUnavailableError
from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.builtins.users import platform_of
from chatbot2k.scripting.builtins.users import user_value
from chatbot2k.scripting.checker.types import USER
from chatbot2k.scripting.rules import BROADCASTER
from chatbot2k.scripting.rules import CompiledRule
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.values import EnumValue
from chatbot2k.scripting.runtime.values import UserValue
from chatbot2k.scripting.runtime.values import field_index
from chatbot2k.types.chat_platform import ChatPlatform
from chatbot2k.user_attributes.attributes import Account
from chatbot2k.user_attributes.attributes import Subject
from chatbot2k.user_attributes.attributes import UserAttributes

logger: Final = logging.getLogger(__name__)

# The budget of one evaluation (decided in the design draft: "a small budget, e.g. 1,000 steps, 2 s").
RULE_MAX_STEPS: Final = 1_000
RULE_TIMEOUT: Final = timedelta(seconds=2)

_PLATFORMS: Final = {ChatPlatform.TWITCH: Platform.TWITCH, ChatPlatform.DISCORD: Platform.DISCORD}
_PLATFORM_FIELD: Final = field_index(USER, "platform")
_ID_FIELD: Final = field_index(USER, "id")


@final
class RuleOutcome(Enum):
    GRANTED = auto()
    NOT_GRANTED = auto()
    # Something the rule needs is unavailable, or the rule failed or ran out of budget: not granted (decision 12).
    UNKNOWN = auto()


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class RuleResult:
    outcome: RuleOutcome
    reason: Optional[str] = None  # For `UNKNOWN`: why (for logs and the roles page).

    @property
    def is_granted(self) -> bool:
        return self.outcome is RuleOutcome.GRANTED


class RoleSource(Protocol):
    """The roles, as the evaluator needs them (R4: the roles tables)."""

    def rule(self, role_id: int) -> Optional[CompiledRule]:
        """The role's compiled rule; `None` if there's no such role."""
        ...

    def is_hand_picked(self, role_id: int, subject: Subject) -> bool:
        """Whether the subject (or their linked account) is on the role's member list (N2)."""
        ...

    def is_broadcaster(self, subject: Subject) -> bool:
        """Whether the subject is the broadcaster (the hard-coded role, decision 11)."""
        ...


def user_of(subject: Subject) -> UserValue:
    """The `User` value of a subject whose login and name aren't known (both are empty)."""
    account: Final = subject.account
    return user_value(_PLATFORMS[account.platform], account.user_id, "", "")


@final
class RuleEvaluator:
    """Evaluates role rules (see the module's description)."""

    def __init__(
        self,
        *,
        attributes: UserAttributes,
        roles: RoleSource,
        max_steps: int = RULE_MAX_STEPS,
        timeout: timedelta = RULE_TIMEOUT,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.attributes: Final = attributes
        self.roles: Final = roles
        self.max_steps: Final = max_steps
        self._timeout: Final = timeout
        self.now: Final = now

    async def evaluate(self, role_id: int, subject: Subject, *, user: Optional[UserValue] = None) -> RuleResult:
        """Whether `subject` has the role; `user` is its `User` value if the caller has one (with login and name)."""
        evaluation: Final = _Evaluation(self, subject, user or user_of(subject))
        try:
            async with asyncio.timeout(self._timeout.total_seconds()):
                granted = await evaluation.role(role_id)
        except AttributeUnavailableError as error:
            return RuleResult(outcome=RuleOutcome.UNKNOWN, reason=error.reason)
        except TimeoutError:
            return RuleResult(
                outcome=RuleOutcome.UNKNOWN, reason=f"it took longer than {self._timeout.total_seconds():g} s"
            )
        return RuleResult(outcome=RuleOutcome.GRANTED if granted else RuleOutcome.NOT_GRANTED)


@final
class _Evaluation:
    """One call of `RuleEvaluator.evaluate`: the subject, the roles evaluated so far and the runs of the rules that
    are running. A rule's run gets the steps its caller has left, and its caller counts the steps it took, so the whole
    evaluation shares one budget."""

    def __init__(self, evaluator: RuleEvaluator, subject: Subject, user: UserValue) -> None:
        self.evaluator: Final = evaluator
        self.subject: Final = subject
        self.user: Final = user
        self._results: Final[dict[int, bool]] = {}
        self._running: Final[list[tuple[int, Run]]] = []  # The roles whose rules are running, outermost first.

    async def role(self, role_id: int) -> bool:
        found: Final = self._results.get(role_id)
        if found is not None:
            return found
        if any(running == role_id for running, _ in self._running):
            raise AttributeUnavailableError("the roles depend on each other in a circle")
        rule: Final = self.evaluator.roles.rule(role_id)
        if rule is None:
            raise AttributeUnavailableError(f"there is no role {role_id}")
        caller: Final = self._running[-1][1] if self._running else None
        steps: Final = self.evaluator.max_steps if caller is None else caller.left
        if steps <= 0:
            raise AttributeUnavailableError(f"the rules took more than {self.evaluator.max_steps} steps")
        run: Final = Run(budget=ExecutionBudget(max_steps=steps), context=_RuleHost(self, role_id, rule))
        self._running.append((role_id, run))
        try:
            granted = await rule.run(run, self.user)
        except ScriptFailure as failure:
            if run.left < 0:
                raise AttributeUnavailableError(f"the rules took more than {self.evaluator.max_steps} steps") from None
            raise AttributeUnavailableError(f"the rule failed: {failure.message}") from None
        finally:
            self._running.pop()
            if caller is not None:
                caller.left -= run.steps
        if caller is not None and caller.left < 0:
            raise AttributeUnavailableError(f"the rules took more than {self.evaluator.max_steps} steps")
        self._results[role_id] = granted
        return granted


@final
class _RuleHost:
    """The `AttributeHost` of one rule's run (`chatbot2k.scripting.builtins.attributes`)."""

    def __init__(self, evaluation: _Evaluation, role_id: int, rule: CompiledRule) -> None:
        self._evaluation: Final = evaluation
        self._role_id: Final = role_id
        self._rule: Final = rule

    @property
    def attributes(self) -> UserAttributes:
        return self._evaluation.evaluator.attributes

    def now(self) -> datetime:
        return self._evaluation.evaluator.now()

    def subject_of(self, user: UserValue) -> Subject:
        evaluation: Final = self._evaluation
        if user == evaluation.user:
            return evaluation.subject
        platform: Final = platform_of(cast(EnumValue, user[_PLATFORM_FIELD]))
        chat_platform: Final = ChatPlatform.TWITCH if platform is Platform.TWITCH else ChatPlatform.DISCORD
        return self.attributes.subject_of_account(Account(chat_platform, str(user[_ID_FIELD])))

    def is_broadcaster(self, subject: Subject) -> bool:
        return self._evaluation.evaluator.roles.is_broadcaster(subject)

    def is_hand_picked(self, subject: Subject) -> bool:
        return self._evaluation.evaluator.roles.is_hand_picked(self._role_id, subject)

    async def has_role(self, subject: Subject, variant: str) -> bool:
        evaluation: Final = self._evaluation
        if variant == BROADCASTER:
            return self.is_broadcaster(subject)
        role_id: Final = self._rule.role_ids.get(variant)
        if role_id is None:
            raise AttributeUnavailableError(f"there is no role `{variant}`")
        if subject is evaluation.subject:
            return await evaluation.role(role_id)
        result: Final = await evaluation.evaluator.evaluate(role_id, subject)
        if result.outcome is RuleOutcome.UNKNOWN:
            raise AttributeUnavailableError(result.reason or "unknown")
        return result.is_granted
