"""`spawn` and the run tree (spec §5.7, §7.3): what the runs started by one trigger share.

`spawn call;` evaluates the call's arguments in the spawning run, then starts the call as a new run and continues
(the new run starts when the spawning run next suspends). Spawned runs run on independently: they aren't cancelled
when the spawning run ends; only their own limits (script timeout, waiting budget, step budget: each spawned run has
its own), a lane clear (for spawned scripts, which run in their own lane) or shutdown end them. A spawned function or
built-in runs in no lane. Limits: at most `MAX_SPAWNS_PER_RUN` spawns per run, and spawned runs may spawn again up to
`MAX_SPAWN_GENERATIONS` generations. Errors of a spawned run end only that run and are logged with the script's name
and the position.

A **run tree** (`RunTree`) is the run a trigger started together with the runs it spawned or called (§5.8), and theirs:
they share `run.caller()`, `run.origin()`, the platform, real or preview effects with the chat message limit (5 for the
whole tree), and the signals (one live set; a preview tree has its own, §7.7). Every run of the tree has its own
overlay elements, which leave when that run ends (`RunEffects`).

A run tree keeps a **journal** (`JournalEntry`) of what its runs did besides their effects: `log` lines, waits a
preview skipped, spawned runs and their errors, called scripts and their results, and signals. Each entry says how many
effects had been recorded before it, so a test run's timeline can put both in order (§7.7).
"""

import asyncio
import logging
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Coroutine
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from enum import StrEnum
from typing import TYPE_CHECKING
from typing import Any
from typing import Final
from typing import Optional
from typing import final
from typing import override

from chatbot2k.moderation.reviews import ReviewDecision
from chatbot2k.script_runs.effects import DiscordMessage
from chatbot2k.script_runs.effects import DiscordSendOutcome
from chatbot2k.script_runs.effects import Effects
from chatbot2k.script_runs.effects import TtsSayOutcome
from chatbot2k.script_runs.virtual_time import forked_context
from chatbot2k.scripting.builtins.host import Origin

if TYPE_CHECKING:
    from chatbot2k.scripting.stores import StoreValueChange
from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.signals import Signals
from chatbot2k.scripting.runtime.values import UserValue
from chatbot2k.stage.scenes import PreparedSpeech
from chatbot2k.stage.script_effects import StageEffects
from chatbot2k.stage.templates import StageTemplate
from chatbot2k.tts.types import TtsLanguage
from chatbot2k.types.sender_facts import SenderFacts

logger: Final = logging.getLogger(__name__)

# Spec §5.7, §7.3.
MAX_SPAWNS_PER_RUN: Final = 20
MAX_SPAWN_GENERATIONS: Final = 4

# What a spawned run does: the call, in the new run (its arguments were evaluated in the spawning run).
type Work = Callable[[Run], Awaitable[object]]


def count_spawn(run: Run) -> None:
    """Counts a `spawn` of the run; fails the run if it would exceed a limit."""
    if run.generation >= MAX_SPAWN_GENERATIONS:
        raise ScriptFailure(
            f"Spawned runs may spawn again only up to {MAX_SPAWN_GENERATIONS} generations; this run is spawned "
            + f"{run.generation} times over."
        )
    if run.spawns >= MAX_SPAWNS_PER_RUN:
        raise ScriptFailure(f"A run may spawn at most {MAX_SPAWNS_PER_RUN} runs.")
    run.spawns += 1


@final
class RunEffects(Effects):
    """The effects of one run of a run tree: chat, Discord, TTS and reviews go through the tree's effects (so the chat
    message limit is the tree's), the overlay through the run's own `stage` (its elements leave when the run ends).
    Without a `stage`, the run uses the tree's (e.g. a preview, which records everything in one place) and leaves its
    end to the tree's first run."""

    def __init__(self, tree: Effects, stage: Optional[StageEffects] = None) -> None:
        self._tree: Final = tree
        self._stage: Final = stage

    @property
    def tree_effects(self) -> Effects:
        return self._tree

    @property
    @override
    def stage(self) -> StageEffects:
        return self._tree.stage if self._stage is None else self._stage

    @override
    async def send_chat_message(self, text: str) -> None:
        await self._tree.send_chat_message(text)

    @override
    async def send_chat_reply(self, text: str) -> None:
        await self._tree.send_chat_reply(text)

    @override
    async def send_discord_message(self, message: DiscordMessage) -> DiscordSendOutcome:
        return await self._tree.send_discord_message(message)

    @override
    async def say(self, text: str, language: Optional[TtsLanguage]) -> TtsSayOutcome:
        return await self._tree.say(text, language)

    @override
    async def skip_say(self, text: str, language: Optional[TtsLanguage], outcome: TtsSayOutcome, reason: str) -> None:
        await self._tree.skip_say(text, language, outcome, reason)

    @override
    async def request_review(self, text: str) -> ReviewDecision:
        return await self._tree.request_review(text)

    @override
    async def prepare_speech(self, text: str, language: Optional[TtsLanguage]) -> PreparedSpeech:
        return await self._tree.prepare_speech(text, language)

    @override
    async def end_run(self) -> None:
        if self._stage is not None:
            await self._stage.end_run()


@final
class Spawned:
    """The runs of a run tree that were started on their own (spawned functions and built-ins, spawned and called
    scripts' runs that nobody waits for): kept until they end, so a test run can wait for them (`finish`)."""

    def __init__(self) -> None:
        self._tasks: Final[set[asyncio.Task[None]]] = set()
        self.errors: Final[list[str]] = []  # The errors of spawned runs, as logged.

    def start(self, work: Coroutine[Any, Any, None]) -> None:
        """Starts `work` alongside the run that started it (in a preview: on a virtual clock of its own from the
        current time on, `chatbot2k.script_runs.virtual_time`)."""
        task: Final = asyncio.create_task(work, context=forked_context())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def failed(self, script: str, error: str) -> None:
        message: Final = f"A spawned run of the script {script!r} failed: {error}"
        logger.warning(message)
        self.errors.append(error)

    @property
    def running(self) -> int:
        return sum(not task.done() for task in self._tasks)

    async def finish(self) -> None:
        """Waits until every spawned run has ended (also those they spawn meanwhile)."""
        while True:
            self._tasks.difference_update([task for task in self._tasks if task.done()])
            if not self._tasks:
                return
            await asyncio.gather(*self._tasks, return_exceptions=True)


@final
class JournalKind(StrEnum):
    LOG = "log"  # A `log` line.
    WAIT = "wait"  # A wait of a preview (§7.7): skipped, or a signal it found.
    SPAWNED = "spawned"  # `spawn …` started a run.
    SPAWN_FAILED = "spawn_failed"  # A spawned run (or a spawned script's run) ended with an error.
    CALLED = "called"  # `scripts.<name>(…)` started a run of the script.
    CALL_RESULT = "call_result"  # What a waited-for call returned (`RunResult`).
    SIGNAL = "signal"  # `signal.send`.


@final
@dataclass(frozen=True, kw_only=True)
class JournalEntry:
    kind: JournalKind
    text: str
    script: str  # The script whose run it was.
    effects_before: int  # How many effects had been recorded before it (`RunTree.count_effects`).


@final
@dataclass(kw_only=True)
class RunTree:
    """What the runs of one run tree share (see the module's description)."""

    caller: Optional[UserValue]  # `run.caller()`.
    platform: Platform  # The platform of the trigger (`users.known`); Twitch for events, rewards and daemons.
    origin: Origin  # `run.origin()`.
    effects: Effects  # The first run's effects: with the chat message limit of the whole tree.
    signals: Signals
    # Whether called runs check their script's permission setting against `caller` (§5.8): not in trees started by an
    # event or a reward (no user-chosen command), which count as permitted.
    checks_permission: bool = True
    # What is known about `caller` besides the `User` value (#505): the facts of the chat message that started the tree
    # (badges, Discord member), and whether the caller is known to be the broadcaster
    # (events, rewards, daemons, the Run button, test runs; `None`: the roles decide, `RoleService.is_broadcaster`).
    caller_facts: Optional[SenderFacts] = None
    caller_is_broadcaster: Optional[bool] = None
    # The role IDs a test run's made-up sender has (§7.7): the permission setting and `has_role` use them instead of the
    # roles' rules. `None`: a real account.
    caller_roles: Optional[frozenset[int]] = None
    # A new overlay for each further run (live runs); `None`: they use the first run's (previews).
    new_stage: Optional[Callable[[], StageEffects]] = None
    timeout_seconds: float = 30.0  # The script timeout of each run (General Settings).
    max_waiting_seconds: float = 15 * 60  # The waiting budget of each run.
    spawned: Spawned = field(default_factory=Spawned)
    logged: list[str] = field(default_factory=list[str])  # The `log` lines of all its runs.
    notes: list[str] = field(default_factory=list[str])  # Waits its preview runs skipped, for the timeline.
    journal: list[JournalEntry] = field(default_factory=list[JournalEntry])
    # How many effects the tree's effects have recorded so far (test runs, for the journal); `None`: not recorded.
    count_effects: Optional[Callable[[], int]] = None
    # The stored values that called and spawned scripts of a test run changed, each on a copy of its own: (script,
    # changes), in the order the runs ended.
    called_store_changes: list[tuple[str, tuple["StoreValueChange", ...]]] = field(
        default_factory=list[tuple[str, tuple["StoreValueChange", ...]]]
    )
    # Templates that exist only for this run tree, by name, in front of the stored and built-in ones (an alert's
    # preview runs the code generated from its draft, whose templates aren't stored, #349).
    templates: Mapping[str, StageTemplate] = field(default_factory=dict[str, StageTemplate])

    def record(self, kind: JournalKind, text: str, script: str) -> None:
        """Adds an entry to the journal (also to `logged` or `notes` for `log` lines and skipped waits)."""
        match kind:
            case JournalKind.LOG:
                self.logged.append(text)
            case JournalKind.WAIT:
                self.notes.append(text)
            case _:
                pass
        before: Final = 0 if self.count_effects is None else self.count_effects()
        self.journal.append(JournalEntry(kind=kind, text=text, script=script, effects_before=before))

    def spawn_failed(self, script: str, error: str) -> None:
        """A spawned run of `script` ended with `error`: logged, and in the journal."""
        self.spawned.failed(script, error)
        self.record(JournalKind.SPAWN_FAILED, error, script)

    def run_effects(self) -> RunEffects:
        """The effects of a further run of the tree (spawned or called)."""
        return RunEffects(self.effects, None if self.new_stage is None else self.new_stage())
