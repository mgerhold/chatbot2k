"""What a running script can reach beyond its own variables: the persistent store, the effects
(actions with side effects), the time budget and, for reward scripts, the redemption."""

import asyncio
import time
from abc import ABC
from abc import abstractmethod
from collections.abc import AsyncGenerator
from collections.abc import Callable
from collections.abc import Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from dataclasses import replace
from enum import StrEnum
from typing import Final
from typing import Optional
from typing import final
from typing import override

from chatbot2k.moderation.reviews import ReviewDecision
from chatbot2k.scripting_engine.stores import BasicPersistentStore
from chatbot2k.scripting_engine.types.execution_error import ExecutionError
from chatbot2k.tts.types import TtsLanguage

# How many chat messages one script run may send with 'chat_send', so that a loop can't flood the chat.
MAX_CHAT_MESSAGES_PER_RUN: Final = 5


def check_chat_message_limit(messages_sent: int) -> None:
    """Raises if a script run that already sent `messages_sent` messages may not send another one."""
    if messages_sent >= MAX_CHAT_MESSAGES_PER_RUN:
        raise ExecutionError(f"A script may send at most {MAX_CHAT_MESSAGES_PER_RUN} chat messages.")


@final
class TtsSayOutcome(StrEnum):
    """What `tts_say()` returns to the script."""

    PLAYED = "played"
    # Synthesis failed (possibly after some sentences were played).
    FAILED = "failed"
    # Not queued at all: empty or too long text, or too many texts waiting.
    REJECTED = "rejected"
    # A moderator stopped it ('!tts skip'), possibly after some sentences were played, or TTS is off ('!tts off').
    SKIPPED = "skipped"
    # Not queued, since the text contains a blocked term (see `chatbot2k.moderation`).
    BLOCKED = "blocked"
    # Not queued, since the text may contain a blocked term. The script can ask a moderator ('moderator_review').
    UNCERTAIN = "uncertain"


class Effects(ABC):
    """Every action of a script with an effect outside the script goes through here."""

    @abstractmethod
    async def send_chat_message(self, text: str) -> None: ...

    @abstractmethod
    async def say(self, text: str, language: Optional[TtsLanguage]) -> TtsSayOutcome:
        """Reads the text out and returns once it has been played (or failed)."""

    @abstractmethod
    async def skip_say(self, text: str, language: Optional[TtsLanguage], outcome: TtsSayOutcome, reason: str) -> None:
        """`tts_say()` doesn't read the text out, since it contains (or may contain) a blocked term: `reason`."""

    @abstractmethod
    async def request_review(self, text: str) -> ReviewDecision:
        """Asks a moderator whether the text may be used, and waits for the decision."""


@final
class UnavailableEffects(Effects):
    """For code that must not have effects, e.g. the initial values of stores."""

    @override
    async def send_chat_message(self, text: str) -> None:
        raise ExecutionError("Sending chat messages is not available here.")

    @override
    async def say(self, text: str, language: Optional[TtsLanguage]) -> TtsSayOutcome:
        raise ExecutionError("Text-to-speech is not available here.")

    @override
    async def skip_say(self, text: str, language: Optional[TtsLanguage], outcome: TtsSayOutcome, reason: str) -> None:
        raise ExecutionError("Text-to-speech is not available here.")

    @override
    async def request_review(self, text: str) -> ReviewDecision:
        raise ExecutionError("Asking a moderator is not available here.")


@final
@dataclass(frozen=True)
class Redemption:
    """A channel point redemption, as the reward script sees it."""

    redemption_id: str
    reward_id: str
    reward_title: str
    cost: int
    user_id: str
    user_login: str
    user_display_name: str
    # Empty if the reward doesn't take any input. Cleaned up (e.g. without links) as the reward's settings say.
    user_input: str
    # The text as the viewer entered it.
    user_input_raw: str = ""


@final
class RedemptionDecisionKind(StrEnum):
    FULFILL = "fulfill"
    REFUND = "refund"


@final
@dataclass(frozen=True)
class RedemptionDecision:
    kind: RedemptionDecisionKind
    # Only for refunds.
    reason: Optional[str] = None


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
class ExecutionBudget:
    """
    Keeps track of how long a script has been waiting for effects (e.g. for its TTS to be played).

    The script timeout only applies to the time the script runs by itself. Waiting for effects
    has its own, much larger limit, since a long TTS queue can take minutes.
    """

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock: Final = clock
        self._waited_seconds = 0.0
        self._waiting_since: Optional[float] = None
        # Set whenever waiting starts or ends, so that a supervisor can re-check its deadlines.
        self.changed: Final = asyncio.Event()

    @property
    def is_waiting(self) -> bool:
        return self._waiting_since is not None

    def waited_seconds(self) -> float:
        ongoing: Final = 0.0 if self._waiting_since is None else self._clock() - self._waiting_since
        return self._waited_seconds + ongoing

    @asynccontextmanager
    async def waiting(self) -> AsyncGenerator[None]:
        if self._waiting_since is not None:
            raise AssertionError("A script can't wait for two effects at the same time.")
        self._waiting_since = self._clock()
        self.changed.set()
        try:
            yield
        finally:
            self._waited_seconds += self._clock() - self._waiting_since
            self._waiting_since = None
            self.changed.set()


@final
class ExecutionTrace:
    """Which line of a script runs right now, so that an error or a timeout can tell where it happened. Only the lines
    of `script_name` are recorded: the scripts it calls keep the line of the call."""

    def __init__(self, script_name: str) -> None:
        self.script_name: Final = script_name
        self.line: Optional[int] = None

    def record(self, script_name: str, line: Optional[int]) -> None:
        if script_name == self.script_name:
            self.line = line


@final
@dataclass(frozen=True)
class ExecutionEnvironment:
    persistent_store: BasicPersistentStore
    effects: Effects
    budget: ExecutionBudget
    # Only set when a reward script runs for a redemption (also for the scripts it calls).
    redemption: Optional[RedemptionContext] = None
    # Whether this script may fulfill or refund the redemption: only the reward script itself may,
    # not the scripts it calls or code it evaluates.
    may_decide: bool = True
    # Where the script is, if someone wants to know (see `run_reward_script`).
    trace: Optional[ExecutionTrace] = None

    def for_nested_script(self) -> "ExecutionEnvironment":
        """The environment for a script called by this one (or code evaluated by it)."""
        return replace(self, may_decide=False)
