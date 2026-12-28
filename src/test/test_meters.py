"""Tests for the level meters (#385): the relay from the overlays to the admin pages, and their routes."""

import asyncio
import json
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Final
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.meters import METERING_TIMEOUT_SECONDS
from chatbot2k.meters import MeterFrame
from chatbot2k.meters import MeterReading
from chatbot2k.meters import MeterRelay
from chatbot2k.models.overlay_event import OverlayEvent
from chatbot2k.routes import admin
from chatbot2k.routes import overlay
from chatbot2k.stage.hub import StageHub
from chatbot2k.stage.overlay_key import get_overlay_key
from chatbot2k.types.user_info import UserInfo

_BROADCASTER: Final = UserInfo(id="1", login="streamer", display_name="Streamer")


class _Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def _frame(master_peak: float) -> MeterFrame:
    return MeterFrame(channels={"master": MeterReading(peak=master_peak, rms=master_peak - 3.0)})


# --- The relay ------------------------------------------------------------------------------------------------------


def test_without_overlays_there_are_no_levels() -> None:
    snapshot: Final = MeterRelay().snapshot(overlays=0)

    assert snapshot.overlays == 0
    assert not snapshot.is_metering
    assert snapshot.channels is None


def test_the_newest_frame_of_the_first_overlay_is_shown() -> None:
    relay: Final = MeterRelay(clock=_Clock())
    first: Final = relay.connect()
    second: Final = relay.connect()

    relay.publish(first, _frame(-20.0))
    relay.publish(second, _frame(-1.0))
    relay.publish(first, _frame(-10.0))

    snapshot: Final = relay.snapshot(overlays=2)
    assert snapshot.overlays == 2
    assert snapshot.is_metering
    assert snapshot.channels == {"master": MeterReading(peak=-10.0, rms=-13.0)}


def test_the_next_overlay_is_shown_when_the_first_one_disconnects() -> None:
    relay: Final = MeterRelay(clock=_Clock())
    first: Final = relay.connect()
    second: Final = relay.connect()
    relay.publish(first, _frame(-10.0))

    relay.disconnect(first)

    # No levels until the next overlay sends some (not the first overlay's last ones).
    assert relay.snapshot(overlays=1).channels is None
    relay.publish(second, _frame(-5.0))
    assert relay.snapshot(overlays=1).channels == {"master": MeterReading(peak=-5.0, rms=-8.0)}


def test_another_overlay_disconnecting_keeps_the_levels() -> None:
    relay: Final = MeterRelay(clock=_Clock())
    first: Final = relay.connect()
    second: Final = relay.connect()
    relay.publish(first, _frame(-10.0))

    relay.disconnect(second)
    relay.disconnect(second)  # Twice is harmless.

    assert relay.snapshot(overlays=1).is_metering


def test_levels_that_stopped_coming_are_not_shown() -> None:
    clock: Final = _Clock()
    relay: Final = MeterRelay(clock=clock)
    source: Final = relay.connect()
    relay.publish(source, _frame(-10.0))

    clock.now += METERING_TIMEOUT_SECONDS
    assert relay.snapshot(overlays=1).is_metering
    clock.now += 0.01
    snapshot: Final = relay.snapshot(overlays=1)
    assert not snapshot.is_metering
    assert snapshot.channels is None


def test_the_relay_signals_frames_and_connections() -> None:
    relay: Final = MeterRelay()
    before: Final = relay.changes.version

    source: Final = relay.connect()
    relay.publish(source, _frame(-10.0))
    relay.publish(UUID(int=0), _frame(-10.0))  # Ignored: not a connected overlay.
    relay.disconnect(source)

    assert relay.changes.version == before + 3


@pytest.mark.parametrize(
    "payload",
    [
        {"channels": {"master": {"peak": 30.0, "rms": None}}},  # Above the scale.
        {"channels": {"master": {"peak": -500.0, "rms": None}}},  # Below the scale.
        {"channels": {"cowbell": {"peak": -6.0, "rms": -9.0}}},  # Not a strip.
        {"channels": {"tts": {"peak": -6.0, "rms": -9.0}}},  # A kind of sound, not a strip (#435).
        {"channels": {"master": {"peak": -6.0, "rms": -9.0, "lufs": -14.0}}},  # Unknown field.
        {"channels": {}, "secret": 1},
    ],
)
def test_invalid_frames_are_refused(payload: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        MeterFrame.model_validate_json(json.dumps(payload))


def test_frames_carry_the_meters_of_the_limiters_that_are_on() -> None:
    relay: Final = MeterRelay(clock=_Clock())
    source: Final = relay.connect()
    frame: Final = MeterFrame.model_validate_json(
        json.dumps(
            {
                "channels": {"layer-1": {"peak": -1.0, "rms": -4.0}},
                "limiters": {
                    "layer-1/2": {
                        "input": {"peak": 2.5, "rms": -1.0},
                        "output": {"peak": -1.0, "rms": -4.0},
                        "gain_reduction": -2.0,
                        "gain_reduction_max": -3.5,
                    }
                },
            }
        )
    )

    relay.publish(source, frame)

    limiters: Final = relay.snapshot(overlays=1).limiters
    assert limiters is not None
    assert limiters["layer-1/2"].gain_reduction_max == -3.5


@pytest.mark.parametrize("key", ["layer-1", "layer-1/0", "master/", "nope/1"])
def test_limiter_meters_are_keyed_by_effect(key: str) -> None:
    reading: Final = {"peak": None, "rms": None}
    with pytest.raises(ValidationError):
        MeterFrame.model_validate(
            {
                "channels": {},
                "limiters": {
                    key: {"input": reading, "output": reading, "gain_reduction": 0.0, "gain_reduction_max": 0.0}
                },
            }
        )


@pytest.mark.parametrize("gain_reduction", [0.5, -201.0])
def test_gain_reductions_are_zero_or_less(gain_reduction: float) -> None:
    reading: Final = {"peak": None, "rms": None}
    with pytest.raises(ValidationError):
        MeterFrame.model_validate(
            {
                "channels": {},
                "limiters": {
                    "layer-1/1": {
                        "input": reading,
                        "output": reading,
                        "gain_reduction": gain_reduction,
                        "gain_reduction_max": 0.0,
                    }
                },
            }
        )


def test_silence_is_null() -> None:
    frame: Final = MeterFrame.model_validate_json('{"channels": {"layer-1": {"peak": null, "rms": null}}}')

    assert frame.channels == {"layer-1": MeterReading()}


# --- Routes ---------------------------------------------------------------------------------------------------------


class _AppState:
    def __init__(self) -> None:
        self.meter_relay = MeterRelay()
        self.is_shutting_down = asyncio.Event()
        self.overlay_event_queues: dict[UUID, asyncio.Queue[OverlayEvent]] = {}
        self.stage = StageHub()
        self.database = Database(Path(tempfile.mkdtemp()) / "test.db")
        SQLModel.metadata.create_all(self.database._engine)  # type: ignore[reportPrivateUsage]

    @property
    def overlay_meters_url(self) -> str:
        return f"/overlay/meters?key={get_overlay_key(self.database)}"


def _make_client(app_state: _AppState) -> TestClient:
    app = FastAPI()
    app.include_router(admin.router)
    app.include_router(overlay.router)
    app.dependency_overrides[get_app_state] = lambda: app_state
    app.dependency_overrides[get_broadcaster_user] = lambda: _BROADCASTER
    return TestClient(app)


def _wait_until(condition: Callable[[], bool]) -> None:
    deadline: Final = time.monotonic() + 5.0
    while not condition():
        assert time.monotonic() < deadline, "Timed out."
        time.sleep(0.01)


def test_an_overlay_sends_levels_over_the_websocket() -> None:
    app_state: Final = _AppState()
    relay: Final = app_state.meter_relay

    with _make_client(app_state).websocket_connect(app_state.overlay_meters_url) as websocket:
        websocket.send_text("not json")
        websocket.send_text('{"channels": {"master": {"peak": 99, "rms": 0}}}')
        websocket.send_bytes(b"\x00")
        websocket.send_text(" " * 5000)
        websocket.send_text(_frame(-12.5).model_dump_json())

        _wait_until(lambda: relay.snapshot(overlays=1).is_metering)
        assert relay.snapshot(overlays=1).channels == {"master": MeterReading(peak=-12.5, rms=-15.5)}

    # Disconnected: the levels are gone.
    _wait_until(lambda: not relay.snapshot(overlays=0).is_metering)


def test_the_admin_stream_starts_with_the_current_levels() -> None:
    app_state: Final = _AppState()
    # A frozen clock: with the real one, a slow machine can take longer than the metering timeout between the
    # frame and the snapshot, and the snapshot then says the overlay isn't metering.
    app_state.meter_relay = MeterRelay(clock=_Clock())
    source: Final = app_state.meter_relay.connect()
    app_state.meter_relay.publish(source, _frame(-6.0))
    app_state.overlay_event_queues[UUID(int=1)] = asyncio.Queue()
    # The stream ends after the first snapshot (as when the bot shuts down), so the test can read it completely.
    app_state.is_shutting_down.set()

    response: Final = _make_client(app_state).get("/admin/mixer/meters")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    data: Final = json.loads(response.text.split("data: ", 1)[1])
    assert data == {
        "overlays": 1,
        "is_metering": True,
        "channels": {"master": {"peak": -6.0, "rms": -9.0}},
        "limiters": {},
    }
