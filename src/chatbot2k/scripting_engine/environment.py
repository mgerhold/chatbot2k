"""What a running script can reach beyond its own variables: the persistent store, the effects
(actions with side effects), the time budget and, for reward scripts, the redemption (for event scripts, the event).
The engine-neutral parts live in `chatbot2k.script_runs`."""

from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import replace
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.script_runs.budget import ExecutionBudget
from chatbot2k.script_runs.budget import ExecutionTrace
from chatbot2k.script_runs.effects import Effects
from chatbot2k.script_runs.errors import ExecutionError
from chatbot2k.script_runs.redemptions import Redemption
from chatbot2k.script_runs.redemptions import RedemptionDecision
from chatbot2k.script_runs.stores import BasicPersistentStore
from chatbot2k.scripting_engine.event_data import EventContext
from chatbot2k.scripting_engine.types.value import Value


@final
class RedemptionContext:
    """The redemption a reward script runs for, and the decision the script made about it."""

    def __init__(self, redemption: Redemption, *, approved_texts: Sequence[str] = ()) -> None:
        self.redemption: Final = redemption
        self._decision: Optional[RedemptionDecision] = None
        # Texts a moderator allowed: the text checks ('text_check', 'tts_say') skip them.
        self.approved_texts: Final = list(approved_texts)

    @property
    def decision(self) -> Optional[RedemptionDecision]:
        return self._decision

    def decide(self, decision: RedemptionDecision) -> None:
        if self._decision is not None:
            raise ExecutionError(
                f"The redemption was already decided ({self._decision.kind.value}); "
                + "a reward script must call 'redeem_fulfill' or 'redeem_refund' exactly once."
            )
        self._decision = decision


@final
@dataclass(frozen=True)
class ExecutionEnvironment:
    persistent_store: BasicPersistentStore[Value]
    effects: Effects
    budget: ExecutionBudget
    # Only set when a reward script runs for a redemption (also for the scripts it calls).
    redemption: Optional[RedemptionContext] = None
    # Only set when an event script runs for a Twitch event (also for the scripts it calls).
    event: Optional[EventContext] = None
    # Whether this script may fulfill or refund the redemption: only the reward script itself may,
    # not the scripts it calls or code it evaluates.
    may_decide: bool = True
    # Where the script is, if someone wants to know (see `run_reward_script`).
    trace: Optional[ExecutionTrace] = None
    # The kind of trigger that started the run (`TriggerKind`, e.g. "command", and "event:follow" for events), as
    # `'trigger'()` returns it. Scripts called by the script get the same. `None` where no trigger applies (e.g. the
    # initial values of stores).
    trigger: Optional[str] = None

    def for_nested_script(self) -> "ExecutionEnvironment":
        """The environment for a script called by this one (or code evaluated by it)."""
        return replace(self, may_decide=False)
