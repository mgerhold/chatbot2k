"""Lanes and run modes of scripts (#342).

A script's run mode decides how its runs wait for each other. It is a setting of the script (in the editor, next to the
triggers), and applies to all kinds of triggers (chat commands, rewards, Twitch events):

- **parallel** (the default, also for all scripts from before): every run starts at once. Such runs are in no lane.
- **queue**: the run waits in the script's lane until the runs before it have finished. A lane runs one run at a time,
  first come, first served (no priorities); several scripts can share a lane (e.g. all alerts in "alerts").
- **drop if busy**: the run is dropped if its lane is busy (a run is running or waiting there).

A lane exists as long as a script names it. Its limits (`LaneLimits`): how many runs may wait (further runs are
dropped) and how long a run may wait (then it is dropped). Moderators and the broadcaster see the lanes on the Lanes
page and can clear one: its waiting runs are dropped and its running run is cancelled. Every dropped run is logged.

The TTS queue is separate: a run that reads a text out waits for it there, inside its lane.
"""

import asyncio
import logging
import re
from collections import deque
from collections.abc import Callable
from collections.abc import Coroutine
from dataclasses import dataclass
from dataclasses import field
from datetime import UTC
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING
from typing import Any
from typing import Final
from typing import Optional
from typing import final
from uuid import UUID
from uuid import uuid4

from chatbot2k.utils.changes import ChangeSignal

if TYPE_CHECKING:
    from chatbot2k.database.engine import Database

logger: Final = logging.getLogger(__name__)

# The longest lane name the editor accepts.
MAX_LANE_NAME_LENGTH: Final = 50
# Like script names: lowercase letters, digits, - and _.
_LANE_NAME: Final = re.compile(r"[a-z0-9][a-z0-9_-]*")
# The limits the Lanes page accepts.
MAX_WAITING_RUNS_LIMIT: Final = 1000
MAX_AGE_SECONDS_LIMIT: Final = 60 * 60
# How many dropped runs the Lanes page shows.
RECENT_DROPS: Final = 20


@final
class RunMode(StrEnum):
    """How the runs of a script wait for each other (`Script.run_mode`)."""

    PARALLEL = "parallel"
    QUEUE = "queue"
    DROP_IF_BUSY = "drop_if_busy"

    @property
    def label(self) -> str:
        match self:
            case RunMode.PARALLEL:
                return "Parallel"
            case RunMode.QUEUE:
                return "Queue"
            case RunMode.DROP_IF_BUSY:
                return "Drop if busy"


# The run modes as the editor offers them: (value, label).
RUN_MODE_CHOICES: Final = [(mode.value, mode.label) for mode in RunMode]


@final
@dataclass(frozen=True)
class RunSettings:
    """A script's run mode and lane. `lane` is `None` exactly for `RunMode.PARALLEL`."""

    mode: RunMode = RunMode.PARALLEL
    lane: Optional[str] = None

    @classmethod
    def of(cls, run_mode: str, lane: Optional[str]) -> "RunSettings":
        """The settings as saved (`Script.run_mode`, `Script.lane`). Anything unexpected runs in parallel."""
        try:
            mode: Final = RunMode(run_mode)
        except ValueError:
            return cls()
        if mode == RunMode.PARALLEL or not lane:
            return cls()
        return cls(mode=mode, lane=lane)


def is_lane_name(text: str) -> bool:
    return len(text) <= MAX_LANE_NAME_LENGTH and _LANE_NAME.fullmatch(text) is not None


def validate_run_settings(run_mode: str, lane: str) -> RunSettings | dict[str, str]:
    """The editor's run mode and lane fields, or the errors by field name ("run_mode", "lane")."""
    try:
        mode: Final = RunMode(run_mode or RunMode.PARALLEL.value)
    except ValueError:
        return {"run_mode": "Choose a run mode."}
    name: Final = lane.strip()
    if mode == RunMode.PARALLEL:
        if name:
            return {"lane": "Parallel runs are in no lane. Leave the lane empty, or choose Queue or Drop if busy."}
        return RunSettings()
    if not name:
        return {"lane": "Enter the lane, e.g. alerts."}
    if len(name) > MAX_LANE_NAME_LENGTH:
        return {"lane": f"Use at most {MAX_LANE_NAME_LENGTH} characters."}
    if not _LANE_NAME.fullmatch(name):
        return {"lane": "Use lowercase letters, digits, - and _ (starting with a letter or digit)."}
    return RunSettings(mode=mode, lane=name)


@final
@dataclass(frozen=True)
class LaneLimits:
    max_waiting_runs: int
    # Whole seconds as saved; tests use fractions.
    max_age_seconds: float


# Decided 2026-12-24 (#342).
DEFAULT_LANE_LIMITS: Final = LaneLimits(max_waiting_runs=20, max_age_seconds=5 * 60)


def known_lanes(database: "Database") -> list[str]:
    """The lanes the scripts use, by name."""
    return sorted({script.lane for script in database.get_scripts() if script.lane})


def lane_limits_of(database: "Database", lane: str) -> LaneLimits:
    """The limits of the lane, as changed on the Lanes page, or the defaults."""
    row: Final = database.get_lane_limits(lane)
    if row is None:
        return DEFAULT_LANE_LIMITS
    return LaneLimits(max_waiting_runs=row.max_waiting_runs, max_age_seconds=row.max_age_seconds)


def validate_lane_limits(max_waiting_runs: str, max_age_seconds: str) -> LaneLimits | dict[str, str]:
    """The Lanes page's limit fields, or the errors by field name."""
    errors: Final[dict[str, str]] = {}

    def number(name: str, text: str, maximum: int) -> int:
        value: Final = text.strip()
        if not value.isdigit() or int(value) < 1:
            errors[name] = "Enter a whole number of at least 1."
            return 0
        if int(value) > maximum:
            errors[name] = f"Use at most {maximum:,}."
            return 0
        return int(value)

    waiting: Final = number("max_waiting_runs", max_waiting_runs, MAX_WAITING_RUNS_LIMIT)
    age: Final = number("max_age_seconds", max_age_seconds, MAX_AGE_SECONDS_LIMIT)
    if errors:
        return errors
    return LaneLimits(max_waiting_runs=waiting, max_age_seconds=age)


@final
class DropReason(StrEnum):
    """Why a run in a lane didn't run (to the end)."""

    # Drop if busy: the lane was busy.
    BUSY = "busy"
    # Queue: the lane had as many waiting runs as it may have.
    FULL = "full"
    # Queue: the run waited for longer than the lane allows.
    TOO_OLD = "too_old"
    # A moderator cleared the lane: a waiting run was dropped, or the running run was cancelled.
    CLEARED = "cleared"


def drop_message(reason: DropReason, lane: str, *, started: bool = False) -> str:
    """Why the run didn't run (to the end), e.g. for the Event Log."""
    match reason:
        case DropReason.BUSY:
            return f"Dropped: the lane “{lane}” was busy."
        case DropReason.FULL:
            return f"Dropped: too many runs were waiting in the lane “{lane}”."
        case DropReason.TOO_OLD:
            return f"Dropped: waited in the lane “{lane}” for too long."
        case DropReason.CLEARED:
            if started:
                return f"Cancelled: the lane “{lane}” was cleared."
            return f"Dropped: the lane “{lane}” was cleared."


@final
class LaneDroppedError(Exception):
    """The run was dropped from its lane, or cancelled because its lane was cleared (`started`)."""

    def __init__(self, reason: DropReason, lane: str, *, started: bool = False) -> None:
        super().__init__(drop_message(reason, lane, started=started))
        self.reason: Final = reason
        self.lane: Final = lane
        self.started: Final = started


@final
@dataclass(frozen=True)
class RunOrigin:
    """What started a run, for the Lanes page and the log."""

    script_name: str
    # E.g. "!hello", "Reward “Hydrate”", "Event: follow".
    trigger: str
    # Who caused it (display name), if anyone.
    user: Optional[str] = None

    def describe(self) -> str:
        by: Final = "" if self.user is None else f" by {self.user}"
        return f"“{self.script_name}” ({self.trigger}{by})"


@final
@dataclass(frozen=True)
class LaneRunView:
    """A run in a lane, as the Lanes page shows it."""

    id: UUID
    origin: RunOrigin
    queued_at: datetime
    started_at: Optional[datetime]


@final
@dataclass(frozen=True)
class LaneView:
    name: str
    running: Optional[LaneRunView]
    waiting: list[LaneRunView]


@final
@dataclass(frozen=True)
class DroppedRun:
    origin: RunOrigin
    lane: str
    reason: DropReason
    started: bool
    at: datetime

    @property
    def message(self) -> str:
        return drop_message(self.reason, self.lane, started=self.started)


@dataclass(eq=False)
class _Run:
    origin: RunOrigin
    queued_at: datetime
    id: UUID = field(default_factory=uuid4)
    started_at: Optional[datetime] = None
    # Resolved when the run's turn has come (`None`), or when it was dropped meanwhile (the reason).
    turn: "asyncio.Future[Optional[DropReason]]" = field(
        default_factory=lambda: asyncio.get_running_loop().create_future()
    )
    task: "Optional[asyncio.Task[object]]" = None
    # Whether the lane was cleared while the run was running (or just about to start).
    cleared: bool = False

    def view(self) -> LaneRunView:
        return LaneRunView(id=self.id, origin=self.origin, queued_at=self.queued_at, started_at=self.started_at)


@dataclass(eq=False)
class _Lane:
    name: str
    running: Optional[_Run] = None
    waiting: deque[_Run] = field(default_factory=deque[_Run])

    @property
    def is_busy(self) -> bool:
        return self.running is not None or bool(self.waiting)


@final
class LaneManager:
    """The lanes of the bot, in memory: what runs and what waits. Runs of scripts go through `run()`."""

    def __init__(
        self,
        limits: Callable[[str], LaneLimits] = lambda _: DEFAULT_LANE_LIMITS,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._limits: Final = limits
        self._now: Final = now
        self._lanes: Final[dict[str, _Lane]] = {}
        self._recent_drops: Final = deque[DroppedRun](maxlen=RECENT_DROPS)
        # Notified whenever a run starts waiting, starts, ends or is dropped (for the Lanes page).
        self.changes: Final = ChangeSignal()

    def is_busy(self, lane: str) -> bool:
        """Whether a run is running or waiting in the lane (`lane.busy(name)`)."""
        state: Final = self._lanes.get(lane)
        return state is not None and state.is_busy

    def view(self, lane: str) -> LaneView:
        state: Final = self._lanes.get(lane)
        if state is None:
            return LaneView(name=lane, running=None, waiting=[])
        return LaneView(
            name=lane,
            running=None if state.running is None else state.running.view(),
            waiting=[run.view() for run in state.waiting],
        )

    def active_lanes(self) -> list[str]:
        """The lanes in which a run is running or waiting."""
        return sorted(self._lanes)

    def recent_drops(self) -> list[DroppedRun]:
        """The latest dropped (and cancelled) runs, the newest first."""
        return list(reversed(self._recent_drops))

    async def run[T](self, settings: RunSettings, origin: RunOrigin, work: Callable[[], Coroutine[Any, Any, T]]) -> T:
        """Runs `work` (a run of the script) as the script's run settings say. Raises `LaneDroppedError` if the run is
        dropped, or cancelled because its lane is cleared."""
        if settings.mode == RunMode.PARALLEL or settings.lane is None:
            return await work()
        name: Final = settings.lane
        lane: Final = self._lanes.setdefault(name, _Lane(name))
        run: Final = _Run(origin=origin, queued_at=self._now())
        if lane.is_busy:
            if settings.mode == RunMode.DROP_IF_BUSY:
                raise self._dropped(run, name, DropReason.BUSY)
            limits: Final = self._limits(name)
            if len(lane.waiting) >= limits.max_waiting_runs:
                raise self._dropped(run, name, DropReason.FULL)
            lane.waiting.append(run)
            self.changes.notify()
            await self._wait_for_turn(lane, run, limits)
        else:
            lane.running = run
        try:
            if run.cleared:
                # The lane was cleared between the run's turn and now.
                raise self._dropped(run, name, DropReason.CLEARED)
            run.started_at = self._now()
            self.changes.notify()
            task: Final = asyncio.create_task(work())
            run.task = task
            try:
                return await task
            except asyncio.CancelledError:
                current: Final = asyncio.current_task()
                if run.cleared and (current is None or current.cancelling() == 0):
                    raise self._dropped(run, name, DropReason.CLEARED, started=True) from None
                raise
        finally:
            self._release(lane, run)

    def clear(self, lane: str) -> tuple[int, int]:
        """Drops the waiting runs of the lane and cancels its running run. Returns how many runs were dropped and
        cancelled."""
        state: Final = self._lanes.get(lane)
        if state is None:
            return 0, 0
        waiting: Final = list(state.waiting)
        state.waiting.clear()
        for run in waiting:
            if not run.turn.done():
                run.turn.set_result(DropReason.CLEARED)
        cancelled = 0
        running: Final = state.running
        if running is not None and not running.cleared:
            running.cleared = True
            cancelled = 1
            if running.task is not None:
                running.task.cancel()
        logger.info(f"The lane “{lane}” was cleared: {len(waiting)} waiting run(s) dropped, {cancelled} cancelled.")
        self._forget_if_idle(state)
        self.changes.notify()
        return len(waiting), cancelled

    async def _wait_for_turn(self, lane: _Lane, run: _Run, limits: LaneLimits) -> None:
        try:
            reason = await asyncio.wait_for(asyncio.shield(run.turn), timeout=limits.max_age_seconds)
        except TimeoutError:
            if not run.turn.done():
                run.turn.set_result(DropReason.TOO_OLD)
            # The turn may have come (or the lane may have been cleared) just now.
            reason = run.turn.result()
            if reason is None:
                return
            self._remove_waiting(lane, run)
            raise self._dropped(run, lane.name, reason) from None
        except asyncio.CancelledError:
            # E.g. the bot shuts down.
            if run.turn.done() and run.turn.result() is None:
                self._release(lane, run)
            else:
                if not run.turn.done():
                    run.turn.set_result(DropReason.CLEARED)
                self._remove_waiting(lane, run)
            raise
        if reason is not None:
            raise self._dropped(run, lane.name, reason)

    def _remove_waiting(self, lane: _Lane, run: _Run) -> None:
        if run in lane.waiting:
            lane.waiting.remove(run)
        self._forget_if_idle(lane)
        self.changes.notify()

    def _release(self, lane: _Lane, run: _Run) -> None:
        """The run has ended: the next waiting run's turn comes."""
        if lane.running is not run:
            return
        lane.running = None
        while lane.waiting:
            next_run = lane.waiting.popleft()
            if next_run.turn.done():
                continue
            lane.running = next_run
            next_run.turn.set_result(None)
            break
        self._forget_if_idle(lane)
        self.changes.notify()

    def _forget_if_idle(self, lane: _Lane) -> None:
        if not lane.is_busy and self._lanes.get(lane.name) is lane:
            del self._lanes[lane.name]

    def _dropped(self, run: _Run, lane: str, reason: DropReason, *, started: bool = False) -> LaneDroppedError:
        """Logs the dropped run and returns the error to raise."""
        dropped: Final = DroppedRun(origin=run.origin, lane=lane, reason=reason, started=started, at=self._now())
        self._recent_drops.append(dropped)
        logger.warning(f"The run of {run.origin.describe()} didn't run: {dropped.message}")
        self.changes.notify()
        return LaneDroppedError(reason, lane, started=started)


@final
@dataclass(frozen=True)
class LaneTicket:
    """What a run of a script needs to go through its lane: the lanes, the script's run settings and what started the
    run."""

    manager: LaneManager
    settings: RunSettings
    origin: RunOrigin

    async def run[T](self, work: Callable[[], Coroutine[Any, Any, T]]) -> T:
        """See `LaneManager.run()`."""
        return await self.manager.run(self.settings, self.origin, work)


def lane_ticket(
    manager: LaneManager, database: "Database", script_name: str, *, trigger: str, user: Optional[str] = None
) -> LaneTicket:
    """The ticket of a run of the script, with the script's run settings as saved."""
    script: Final = database.get_script(script_name)
    settings: Final = RunSettings() if script is None else RunSettings.of(script.run_mode, script.lane)
    return LaneTicket(manager=manager, settings=settings, origin=RunOrigin(script_name, trigger, user))
