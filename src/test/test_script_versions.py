"""Tests for disabled scripts (`chatbot2k.script_versions`, #329): they don't run (their compiling at startup:
test_language_version)."""

from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.event_scripts import EventScriptsOutcome
from chatbot2k.redemptions import REASON_FAILED
from chatbot2k.redemptions import RedemptionStatus
from chatbot2k.twitch_events.models import TwitchEventKind
from test.test_event_scripts import _follow  # type: ignore[reportPrivateUsage]
from test.test_event_scripts import _Setup as _EventSetup  # type: ignore[reportPrivateUsage]
from test.test_redemptions import _Setup as _RewardSetup  # type: ignore[reportPrivateUsage]


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


@pytest.mark.asyncio
async def test_a_disabled_event_script_records_why_it_did_not_run(database: Database) -> None:
    setup: Final = _EventSetup(database)
    await setup.add("alert", 'function main() {\n    chat.send("Hi");\n}\n', TwitchEventKind.FOLLOW)
    database.disable_script("alert", compile_error="Script parsing error: nope")

    await setup.handler.handle(_follow())
    await setup.handler.wait_until_idle()

    assert setup.outcome("follow-1") == EventScriptsOutcome.FAILED
    (run,) = setup.runs("follow-1")
    assert run.error is not None and "disabled" in run.error and "nope" in run.error
    assert setup.chat("follow-1", "alert") == []


@pytest.mark.asyncio
async def test_a_disabled_reward_script_is_refunded(database: Database) -> None:
    setup: Final = _RewardSetup(database)
    reward_script: Final = await setup.add_reward("function main() ~> Decision {\n    Decision::Fulfill\n}\n")
    database.disable_script(reward_script.script_name, compile_error="Script parsing error: nope")

    setup.redeem(reward_script)
    await setup.handler.wait_until_idle()

    record: Final = setup.record()
    assert record.status == RedemptionStatus.REFUNDED
    assert record.reason == REASON_FAILED
    assert record.error is not None and "disabled" in record.error
    assert setup.effects == []
