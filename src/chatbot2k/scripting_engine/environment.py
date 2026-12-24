"""What a running script can reach beyond its own variables: the persistent store, the effects
(actions with side effects), the time budget and, for reward scripts, the redemption (for event scripts, the event)."""

import asyncio
import time
from abc import ABC
from abc import abstractmethod
from collections import deque
from collections.abc import AsyncGenerator
from collections.abc import Callable
from collections.abc import Generator
from collections.abc import Sequence
from contextlib import asynccontextmanager
from contextlib import contextmanager
from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace
from enum import StrEnum
from typing import TYPE_CHECKING
from typing import Final
from typing import Optional
from typing import final
from typing import override

from chatbot2k.moderation.reviews import ReviewDecision
from chatbot2k.scripting_engine.event_data import EventContext
from chatbot2k.scripting_engine.stores import BasicPersistentStore
from chatbot2k.scripting_engine.types.execution_error import ExecutionError
from chatbot2k.stage.script_effects import StageEffects
from chatbot2k.stage.script_effects import UnavailableStageEffects
from chatbot2k.tts.types import TtsLanguage

if TYPE_CHECKING:
    from chatbot2k.scripting_engine.types.execution_context import ScriptModule

# How many messages one script run may send with 'chat_send' and 'discord_send' (together), so that a loop can't flood
# the chat or Discord.
MAX_CHAT_MESSAGES_PER_RUN: Final = 5
# Discord doesn't accept longer messages: 'discord_send' cuts longer texts (see `DiscordMessage.of`).
MAX_DISCORD_MESSAGE_LENGTH: Final = 2000


def check_chat_message_limit(messages_sent: int) -> None:
    """Raises if a script run that already sent `messages_sent` messages (chat and Discord) may not send another one."""
    if messages_sent >= MAX_CHAT_MESSAGES_PER_RUN:
        raise ExecutionError(
            f"A script may send at most {MAX_CHAT_MESSAGES_PER_RUN} chat messages ('chat_send' and 'discord_send' "
            + "together)."
        )


@final
class TtsSayOutcome(StrEnum):
    """What `tts_say()` returns to the script."""

    PLAYED = "played"
    # Synthesis failed (possibly after some sentences were played).
    FAILED = "failed"
    # Not queued at all: empty or too long text, or too many texts waiting.
    REJECTED = "rejected"
    # Skipped on the TTS queue page, possibly after some sentences were played, or TTS is off ('!tts off').
    SKIPPED = "skipped"
    # Not queued, since the text contains a blocked term (see `chatbot2k.moderation`).
    BLOCKED = "blocked"
    # Not queued, since the text may contain a blocked term. The script can ask a moderator ('moderator_review').
    UNCERTAIN = "uncertain"


@final
class DiscordSendOutcome(StrEnum):
    """What `discord_send()` returns to the script."""

    SENT = "sent"
    # No channel with that name is configured in the admin area (Discord Channels).
    UNKNOWN_CHANNEL = "unknown_channel"
    # Not posted: Discord isn't connected, the bot can't post in the channel, or the text is empty.
    FAILED = "failed"


@final
@dataclass(frozen=True)
class DiscordMessage:
    """A message a script posts to Discord with 'discord_send'."""

    # The channel's name as configured in the admin area (as the script wrote it, in lowercase).
    channel: str
    # The Discord channel it stands for; `None` if no channel has that name.
    channel_id: Optional[int]
    # The text as it is posted: cut to `MAX_DISCORD_MESSAGE_LENGTH` characters.
    text: str
    is_truncated: bool = False
    # Whether @everyone, @here and role mentions ping (the channel's setting in the admin area). Users never do.
    allow_pings: bool = False

    @classmethod
    def of(cls, channel: str, channel_id: Optional[int], text: str, *, allow_pings: bool = False) -> "DiscordMessage":
        if len(text) <= MAX_DISCORD_MESSAGE_LENGTH:
            return cls(channel=channel, channel_id=channel_id, text=text, allow_pings=allow_pings)
        return cls(
            channel=channel,
            channel_id=channel_id,
            text=text[: MAX_DISCORD_MESSAGE_LENGTH - 1] + "…",
            is_truncated=True,
            allow_pings=allow_pings,
        )

    def problem(self) -> Optional[DiscordSendOutcome]:
        """Why the message can't be posted at all, whoever posts it."""
        if self.channel_id is None:
            return DiscordSendOutcome.UNKNOWN_CHANNEL
        if not self.text.strip():
            # Discord doesn't accept empty messages.
            return DiscordSendOutcome.FAILED
        return None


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

    async def send_discord_message(self, message: DiscordMessage) -> DiscordSendOutcome:
        """Posts the message to Discord ('discord_send'). Counts against the same limit as `send_chat_message`. Not
        abstract, so that effects that don't post to Discord needn't implement it."""
        raise ExecutionError("Posting to Discord is not available here.")

    @property
    def stage(self) -> StageEffects:
        """The overlay (#347): elements and sounds. Not available unless an implementation provides it."""
        return _UNAVAILABLE_STAGE

    async def end_run(self) -> None:
        """The script run has ended (also if it failed): e.g. its elements on the overlay leave."""
        await self.stage.end_run()


_UNAVAILABLE_STAGE: Final = UnavailableStageEffects()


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


# The defaults below were tuned with the benchmark in `tools/script-bench/` (see its README): with 200 concurrent
# scripts, the event loop lag stays well below 20 ms (p99).

# How many steps a script run may take (see `ExecutionBudget.step`), unless configured otherwise (General Settings).
DEFAULT_MAX_STEPS: Final = 200_000
# After this many steps, a running script lets the rest of the bot run (chat, TTS, other scripts), so that a long
# computation doesn't block the event loop.
YIELD_INTERVAL_STEPS: Final = 20
# How deeply scripts may call each other (or evaluate code with '!'), so that an endless recursion ends with a clear
# error.
MAX_CALL_DEPTH: Final = 32
# How many script runs may run at the same time; further runs wait in a queue (see `ScriptRunLimiter`).
DEFAULT_MAX_RUNNING_SCRIPTS: Final = 3


@final
class ScriptRunLimiter:
    """
    Lets at most `max_running` script runs run at the same time; further runs wait for a slot (first come, first
    served).

    A run that waits for an effect (e.g. for its TTS to be played) gives its slot back meanwhile (see
    `ExecutionBudget.waiting`): waiting costs almost nothing, so it doesn't count against the cap. Not bound to an
    event loop.
    """

    def __init__(self, max_running: int) -> None:
        if max_running < 1:
            raise ValueError("At least one script must be able to run.")
        self.max_running: Final = max_running
        self._running = 0
        self._waiting = 0
        self._queue: Final[deque[asyncio.Future[None]]] = deque()

    @property
    def running_count(self) -> int:
        """Runs that hold a slot."""
        return self._running

    @property
    def queued_count(self) -> int:
        """Runs that wait for a slot."""
        return sum(1 for future in self._queue if not future.done())

    @property
    def waiting_count(self) -> int:
        """Runs that wait for an effect, without a slot."""
        return self._waiting

    async def acquire(self) -> None:
        if self._running < self.max_running and not self._queue:
            self._running += 1
            return
        future: Final = asyncio.get_running_loop().create_future()
        self._queue.append(future)
        try:
            await future
        except asyncio.CancelledError:
            if future.done() and not future.cancelled():
                # The slot was handed over just before the cancellation.
                self.release()
            raise

    def release(self) -> None:
        # Hand the slot over to the next run in the queue, if there is one.
        while self._queue:
            future = self._queue.popleft()
            if not future.done():
                future.set_result(None)
                return
        self._running -= 1

    def pause(self) -> None:
        """A run that holds a slot starts waiting for an effect: it gives its slot back."""
        self._waiting += 1
        self.release()

    async def resume(self) -> None:
        """A run that waited for an effect (see `pause`) wants to run again: it waits for a slot."""
        self._waiting -= 1
        await self.acquire()


# Shared by all script runs of the bot (see `chatbot2k.scripting_engine.runner.run_script`).
DEFAULT_SCRIPT_RUN_LIMITER: Final = ScriptRunLimiter(DEFAULT_MAX_RUNNING_SCRIPTS)


def step_budget_exceeded_message(max_steps: int) -> str:
    return (
        f"The script took more than {max_steps:,} steps and was stopped. "
        + "Does it contain an endless recursion or a very large list?"
    )


@final
class ExecutionBudget:
    """
    Keeps track of what a script run (with the scripts it calls) has used up: steps, call depth and the time it
    has been waiting for effects (e.g. for its TTS to be played).

    The script timeout only applies to the time the script runs by itself. Waiting for effects
    has its own, much larger limit, since a long TTS queue can take minutes.

    A step is a statement (also of a called script or of code run with '!'), an iteration of a list comprehension
    or 'fold', a comparison of 'sort' with a custom comparison, or an element of a list that a range, a concatenation
    or the default 'sort' creates. Unlike time, the number of steps doesn't depend on how busy the bot is.
    """

    def __init__(
        self,
        *,
        max_steps: int = DEFAULT_MAX_STEPS,
        yield_interval: int = YIELD_INTERVAL_STEPS,
        max_call_depth: int = MAX_CALL_DEPTH,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_steps: Final = max_steps
        self._yield_interval: Final = yield_interval
        self._max_call_depth: Final = max_call_depth
        self._clock: Final = clock
        self._steps = 0
        self._steps_until_yield = yield_interval
        self._call_depth = 0
        self._waited_seconds = 0.0
        self._waiting_since: Optional[float] = None
        # The limiter whose slot this run holds while it runs (see `running`).
        self._limiter: Optional[ScriptRunLimiter] = None
        self._holds_slot = False
        # Set whenever waiting starts or ends, so that a supervisor can re-check its deadlines.
        self.changed: Final = asyncio.Event()

    @property
    def steps(self) -> int:
        return self._steps

    @property
    def yield_interval(self) -> int:
        return self._yield_interval

    async def step(self, count: int = 1) -> None:
        """
        Counts `count` steps. Raises an `ExecutionError` when the run takes more steps than allowed, and lets the
        rest of the bot run every `yield_interval` steps.
        """
        self._steps += count
        if self._steps > self.max_steps:
            raise ExecutionError(step_budget_exceeded_message(self.max_steps))
        self._steps_until_yield -= count
        if self._steps_until_yield <= 0:
            self._steps_until_yield = self._yield_interval
            await asyncio.sleep(0)

    @contextmanager
    def call(self) -> Generator[None]:
        """Around running a script, also a called one: limits how deeply scripts call each other."""
        if self._call_depth >= self._max_call_depth:
            raise ExecutionError(
                f"Scripts or functions called each other more than {self._max_call_depth} levels deep. Is there an "
                + "endless recursion?"
            )
        self._call_depth += 1
        try:
            yield
        finally:
            self._call_depth -= 1

    @property
    def is_waiting(self) -> bool:
        return self._waiting_since is not None

    def waited_seconds(self) -> float:
        ongoing: Final = 0.0 if self._waiting_since is None else self._clock() - self._waiting_since
        return self._waited_seconds + ongoing

    @asynccontextmanager
    async def running(self, limiter: ScriptRunLimiter) -> AsyncGenerator[None]:
        """Holds a slot of `limiter` while the run runs. Waiting for the slot counts as waiting (see `waiting`)."""
        if self._limiter is not None:
            raise AssertionError("A script run can't hold two slots.")
        async with self.waiting():
            await limiter.acquire()
        self._limiter = limiter
        self._holds_slot = True
        try:
            yield
        finally:
            if self._holds_slot:
                limiter.release()
            self._holds_slot = False
            self._limiter = None

    @asynccontextmanager
    async def waiting(self) -> AsyncGenerator[None]:
        """Around waiting for an effect. A run that holds a slot (see `running`) gives it back meanwhile."""
        if self._waiting_since is not None:
            raise AssertionError("A script can't wait for two effects at the same time.")
        self._waiting_since = self._clock()
        self.changed.set()
        limiter: Final = self._limiter if self._holds_slot else None
        if limiter is not None:
            limiter.pause()
            self._holds_slot = False
        try:
            yield
        finally:
            try:
                if limiter is not None:
                    # Waiting for the slot again still counts as waiting.
                    await limiter.resume()
                    self._holds_slot = True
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
    # The libraries (#331) the run has loaded so far, by name (`chatbot2k.scripting_engine.libraries`): a run keeps the
    # version of a library it started using. Shared with the scripts it calls.
    libraries: "dict[str, ScriptModule]" = field(default_factory=dict[str, "ScriptModule"])

    def for_nested_script(self) -> "ExecutionEnvironment":
        """The environment for a script called by this one (or code evaluated by it)."""
        return replace(self, may_decide=False)
