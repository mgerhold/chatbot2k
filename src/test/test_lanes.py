"""Tests for the lanes and run modes of scripts (#342, `chatbot2k.lanes`): order, limits, maximum age, drop if busy,
clearing a lane, and `lane.busy(name)`."""

import asyncio
from collections.abc import Callable
from collections.abc import Coroutine
from typing import Any
from typing import Final

import pytest

from chatbot2k.lanes import DEFAULT_LANE_LIMITS
from chatbot2k.lanes import DropReason
from chatbot2k.lanes import LaneDroppedError
from chatbot2k.lanes import LaneLimits
from chatbot2k.lanes import LaneManager
from chatbot2k.lanes import RunMode
from chatbot2k.lanes import RunOrigin
from chatbot2k.lanes import RunSettings
from chatbot2k.lanes import validate_lane_limits
from chatbot2k.lanes import validate_run_settings
from chatbot2k.scripting_engine.environment import ExecutionBudget
from chatbot2k.scripting_engine.environment import ExecutionEnvironment
from chatbot2k.scripting_engine.environment import UnavailableEffects
from chatbot2k.scripting_engine.lexer import Lexer
from chatbot2k.scripting_engine.parser import Parser
from chatbot2k.scripting_engine.types.execution_error import ExecutionError
from test.mock_store import MockStore
from test.test_execution import _MockAppState  # type: ignore[reportPrivateUsage]

_QUEUE: Final = RunSettings(mode=RunMode.QUEUE, lane="alerts")
_DROP: Final = RunSettings(mode=RunMode.DROP_IF_BUSY, lane="alerts")


def _origin(name: str) -> RunOrigin:
    return RunOrigin(script_name=name, trigger="Event: follow", user="viewer")


class _Gate:
    """A run that waits until the test lets it finish, and records when it started and ended."""

    def __init__(self, log: list[str], name: str) -> None:
        self._log: Final = log
        self._name: Final = name
        self.started: Final = asyncio.Event()
        self.release: Final = asyncio.Event()
        self.cancelled = False

    def work(self) -> Callable[[], Coroutine[Any, Any, str]]:
        async def run() -> str:
            self._log.append(f"start {self._name}")
            self.started.set()
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                self.cancelled = True
                raise
            self._log.append(f"end {self._name}")
            return self._name

        return run


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_parallel_runs_start_at_once_and_are_in_no_lane() -> None:
    lanes: Final = LaneManager()
    log: Final[list[str]] = []
    first, second = _Gate(log, "a"), _Gate(log, "b")
    tasks: Final = [
        asyncio.create_task(lanes.run(RunSettings(), _origin("a"), first.work())),
        asyncio.create_task(lanes.run(RunSettings(), _origin("b"), second.work())),
    ]
    await _settle()

    assert log == ["start a", "start b"]
    assert lanes.active_lanes() == []
    first.release.set()
    second.release.set()
    assert await asyncio.gather(*tasks) == ["a", "b"]


@pytest.mark.asyncio
async def test_queued_runs_run_one_after_another_in_order() -> None:
    lanes: Final = LaneManager()
    log: Final[list[str]] = []
    gates: Final = [_Gate(log, name) for name in "abc"]
    tasks: Final[list[asyncio.Task[str]]] = []
    for gate, name in zip(gates, "abc", strict=True):
        tasks.append(asyncio.create_task(lanes.run(_QUEUE, _origin(name), gate.work())))
        await _settle()

    assert log == ["start a"]
    view = lanes.view("alerts")
    assert view.running is not None and view.running.origin.script_name == "a"
    assert [run.origin.script_name for run in view.waiting] == ["b", "c"]
    assert lanes.is_busy("alerts")

    for gate in gates:
        gate.release.set()
        await _settle()

    assert await asyncio.gather(*tasks) == ["a", "b", "c"]
    assert log == ["start a", "end a", "start b", "end b", "start c", "end c"]
    assert not lanes.is_busy("alerts")
    assert lanes.active_lanes() == []


@pytest.mark.asyncio
async def test_different_lanes_dont_wait_for_each_other() -> None:
    lanes: Final = LaneManager()
    log: Final[list[str]] = []
    alert, effect = _Gate(log, "alert"), _Gate(log, "effect")
    tasks: Final = [
        asyncio.create_task(lanes.run(_QUEUE, _origin("alert"), alert.work())),
        asyncio.create_task(lanes.run(RunSettings(RunMode.QUEUE, "effects"), _origin("effect"), effect.work())),
    ]
    await _settle()

    assert log == ["start alert", "start effect"]
    alert.release.set()
    effect.release.set()
    await asyncio.gather(*tasks)


@pytest.mark.asyncio
async def test_drop_if_busy_runs_while_the_lane_is_idle_and_is_dropped_while_it_is_busy() -> None:
    lanes: Final = LaneManager()
    log: Final[list[str]] = []
    first, second = _Gate(log, "a"), _Gate(log, "b")
    running: Final = asyncio.create_task(lanes.run(_DROP, _origin("a"), first.work()))
    await _settle()

    with pytest.raises(LaneDroppedError) as dropped:
        await lanes.run(_DROP, _origin("b"), second.work())

    assert dropped.value.reason == DropReason.BUSY
    assert not dropped.value.started
    assert log == ["start a"]
    assert [run.origin.script_name for run in lanes.recent_drops()] == ["b"]
    first.release.set()
    assert await running == "a"


@pytest.mark.asyncio
async def test_drop_if_busy_is_dropped_while_runs_wait_in_the_lane() -> None:
    lanes: Final = LaneManager()
    log: Final[list[str]] = []
    first, second = _Gate(log, "a"), _Gate(log, "b")
    tasks: Final = [asyncio.create_task(lanes.run(_QUEUE, _origin("a"), first.work()))]
    await _settle()
    tasks.append(asyncio.create_task(lanes.run(_QUEUE, _origin("b"), second.work())))
    await _settle()

    with pytest.raises(LaneDroppedError):
        await lanes.run(_DROP, _origin("c"), _Gate(log, "c").work())

    first.release.set()
    second.release.set()
    await asyncio.gather(*tasks)


@pytest.mark.asyncio
async def test_queued_runs_beyond_the_limit_are_dropped() -> None:
    lanes: Final = LaneManager(lambda _: LaneLimits(max_waiting_runs=1, max_age_seconds=60))
    log: Final[list[str]] = []
    first, second = _Gate(log, "a"), _Gate(log, "b")
    tasks: Final = [asyncio.create_task(lanes.run(_QUEUE, _origin("a"), first.work()))]
    await _settle()
    tasks.append(asyncio.create_task(lanes.run(_QUEUE, _origin("b"), second.work())))
    await _settle()

    with pytest.raises(LaneDroppedError) as dropped:
        await lanes.run(_QUEUE, _origin("c"), _Gate(log, "c").work())

    assert dropped.value.reason == DropReason.FULL
    first.release.set()
    second.release.set()
    assert await asyncio.gather(*tasks) == ["a", "b"]
    assert "start c" not in log


@pytest.mark.asyncio
async def test_queued_runs_that_wait_too_long_are_dropped_and_the_lane_goes_on() -> None:
    lanes: Final = LaneManager(lambda _: LaneLimits(max_waiting_runs=20, max_age_seconds=0.05))
    log: Final[list[str]] = []
    first, late, next_one = _Gate(log, "a"), _Gate(log, "b"), _Gate(log, "c")
    running: Final = asyncio.create_task(lanes.run(_QUEUE, _origin("a"), first.work()))
    await _settle()

    with pytest.raises(LaneDroppedError) as dropped:
        await lanes.run(_QUEUE, _origin("b"), late.work())

    assert dropped.value.reason == DropReason.TOO_OLD
    assert lanes.view("alerts").waiting == []
    waiting: Final = asyncio.create_task(lanes.run(_QUEUE, _origin("c"), next_one.work()))
    await _settle()
    first.release.set()
    next_one.release.set()
    assert await running == "a"
    assert await waiting == "c"
    assert log == ["start a", "end a", "start c", "end c"]


@pytest.mark.asyncio
async def test_clearing_a_lane_drops_the_waiting_runs_and_cancels_the_running_run() -> None:
    lanes: Final = LaneManager()
    log: Final[list[str]] = []
    running_gate, waiting_gate = _Gate(log, "a"), _Gate(log, "b")
    running: Final = asyncio.create_task(lanes.run(_QUEUE, _origin("a"), running_gate.work()))
    await _settle()
    waiting: Final = asyncio.create_task(lanes.run(_QUEUE, _origin("b"), waiting_gate.work()))
    await _settle()

    assert lanes.clear("alerts") == (1, 1)

    with pytest.raises(LaneDroppedError) as cancelled:
        await running
    assert cancelled.value.reason == DropReason.CLEARED
    assert cancelled.value.started
    assert running_gate.cancelled
    with pytest.raises(LaneDroppedError) as dropped:
        await waiting
    assert dropped.value.reason == DropReason.CLEARED
    assert not dropped.value.started
    assert log == ["start a"]
    assert not lanes.is_busy("alerts")
    assert {run.origin.script_name for run in lanes.recent_drops()} == {"a", "b"}

    # The lane works as before afterwards.
    after: Final = _Gate(log, "c")
    after.release.set()
    assert await lanes.run(_QUEUE, _origin("c"), after.work()) == "c"


@pytest.mark.asyncio
async def test_clearing_an_idle_lane_does_nothing() -> None:
    assert LaneManager().clear("alerts") == (0, 0)


@pytest.mark.asyncio
async def test_a_cancelled_waiting_run_leaves_the_lane() -> None:
    lanes: Final = LaneManager()
    log: Final[list[str]] = []
    first, second, third = _Gate(log, "a"), _Gate(log, "b"), _Gate(log, "c")
    running: Final = asyncio.create_task(lanes.run(_QUEUE, _origin("a"), first.work()))
    await _settle()
    cancelled: Final = asyncio.create_task(lanes.run(_QUEUE, _origin("b"), second.work()))
    after: Final = asyncio.create_task(lanes.run(_QUEUE, _origin("c"), third.work()))
    await _settle()

    cancelled.cancel()
    await _settle()

    assert [run.origin.script_name for run in lanes.view("alerts").waiting] == ["c"]
    first.release.set()
    third.release.set()
    await asyncio.gather(running, after)
    assert log == ["start a", "end a", "start c", "end c"]


@pytest.mark.asyncio
async def test_a_cancelled_running_run_hands_the_lane_on() -> None:
    lanes: Final = LaneManager()
    log: Final[list[str]] = []
    first, second = _Gate(log, "a"), _Gate(log, "b")
    running: Final = asyncio.create_task(lanes.run(_QUEUE, _origin("a"), first.work()))
    await _settle()
    waiting: Final = asyncio.create_task(lanes.run(_QUEUE, _origin("b"), second.work()))
    await _settle()

    # E.g. the bot shuts down: the cancellation goes through, it isn't a cleared lane.
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    await _settle()

    assert first.cancelled
    assert log == ["start a", "start b"]
    second.release.set()
    assert await waiting == "b"


@pytest.mark.asyncio
async def test_errors_of_a_run_go_to_the_caller_and_free_the_lane() -> None:
    lanes: Final = LaneManager()

    async def fail() -> str:
        raise ValueError("broken")

    with pytest.raises(ValueError, match="broken"):
        await lanes.run(_QUEUE, _origin("a"), fail)

    assert not lanes.is_busy("alerts")


@pytest.mark.asyncio
async def test_the_lanes_notify_their_changes() -> None:
    lanes: Final = LaneManager()
    log: Final[list[str]] = []
    gate: Final = _Gate(log, "a")
    version: Final = lanes.changes.version
    running: Final = asyncio.create_task(lanes.run(_QUEUE, _origin("a"), gate.work()))
    await _settle()
    assert lanes.changes.version > version

    started: Final = lanes.changes.version
    gate.release.set()
    await running
    assert lanes.changes.version > started


def test_run_settings_are_validated() -> None:
    assert validate_run_settings("parallel", "") == RunSettings()
    assert validate_run_settings("", "  ") == RunSettings()
    assert validate_run_settings("queue", " alerts ") == RunSettings(RunMode.QUEUE, "alerts")
    assert validate_run_settings("drop_if_busy", "fx-1") == RunSettings(RunMode.DROP_IF_BUSY, "fx-1")
    assert "lane" in validate_run_settings("queue", "")  # type: ignore[operator]
    assert "lane" in validate_run_settings("queue", "Alerts")  # type: ignore[operator]
    assert "lane" in validate_run_settings("queue", "a" * 51)  # type: ignore[operator]
    assert "lane" in validate_run_settings("parallel", "alerts")  # type: ignore[operator]
    assert "run_mode" in validate_run_settings("sometimes", "alerts")  # type: ignore[operator]


def test_saved_run_settings_fall_back_to_parallel() -> None:
    assert RunSettings.of("queue", "alerts") == RunSettings(RunMode.QUEUE, "alerts")
    assert RunSettings.of("queue", None) == RunSettings()
    assert RunSettings.of("parallel", "alerts") == RunSettings()
    assert RunSettings.of("unknown", "alerts") == RunSettings()


def test_lane_limits_are_validated() -> None:
    assert DEFAULT_LANE_LIMITS == LaneLimits(max_waiting_runs=20, max_age_seconds=300)
    assert validate_lane_limits("5", "60") == LaneLimits(max_waiting_runs=5, max_age_seconds=60)
    assert validate_lane_limits("0", "abc") == {
        "max_waiting_runs": "Enter a whole number of at least 1.",
        "max_age_seconds": "Enter a whole number of at least 1.",
    }
    assert "max_age_seconds" in validate_lane_limits("5", "100000")  # type: ignore[operator]


async def _run_source(source: str, app_state: _MockAppState) -> str | None:
    script: Final = Parser("!test", Lexer(source).tokenize()).parse()

    async def call_script(script_name: str, *args: str, environment: ExecutionEnvironment) -> str:
        raise ExecutionError("No callable scripts")

    return await script.execute(
        [],
        environment=ExecutionEnvironment(
            persistent_store=MockStore(initial_data={}), effects=UnavailableEffects(), budget=ExecutionBudget()
        ),
        call_script=call_script,
        app_state=app_state,
    )


@pytest.mark.asyncio
async def test_lane_busy_tells_whether_something_runs_or_waits_in_the_lane() -> None:
    app_state: Final = _MockAppState()
    source: Final = "PRINT 'lane_busy'('alerts') + ' ' + 'lane_busy'('effects');"
    assert await _run_source(source, app_state) == "false false"
    assert await _run_source("IF lane.busy('alerts') { PRINT 'busy'; } ELSE { PRINT 'idle'; }", app_state) == "idle"

    log: Final[list[str]] = []
    gate: Final = _Gate(log, "a")
    running: Final = asyncio.create_task(app_state.lanes.run(_QUEUE, _origin("a"), gate.work()))
    await _settle()

    assert await _run_source(source, app_state) == "true false"
    assert await _run_source("IF lane.busy('alerts') { PRINT 'busy'; } ELSE { PRINT 'idle'; }", app_state) == "busy"
    gate.release.set()
    await running
    assert await _run_source(source, app_state) == "false false"
