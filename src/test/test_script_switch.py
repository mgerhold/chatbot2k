"""Tests for switching scripts off and on (#431, `chatbot2k.script_switch`): a switched-off chat command answers like an
unknown one, a switched-off event script doesn't run, and a switched-off reward script's reward is paused on Twitch
(and redemptions that still come in are refunded). Other scripts can't call a switched-off script."""

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Final

import pytest
from sqlmodel import SQLModel

from chatbot2k import command_scripts
from chatbot2k.command_handlers.loader import load_commands
from chatbot2k.command_handlers.loader import make_script_caller
from chatbot2k.command_scripts import CommandScriptForm
from chatbot2k.database.engine import Database
from chatbot2k.database.tables import RewardScript
from chatbot2k.event_scripts import EventScriptsOutcome
from chatbot2k.moderator_activity import Moderator
from chatbot2k.redemptions import REASON_SWITCHED_OFF
from chatbot2k.redemptions import RedemptionStatus
from chatbot2k.reward_scripts import RewardScriptForm
from chatbot2k.script_switch import set_switched_off
from chatbot2k.scripting_engine.environment import ExecutionBudget
from chatbot2k.scripting_engine.environment import ExecutionEnvironment
from chatbot2k.scripting_engine.environment import UnavailableEffects
from chatbot2k.scripting_engine.stores import AlwaysEmptyPersistentStore
from chatbot2k.scripting_engine.types.execution_error import ExecutionError
from chatbot2k.tts_switch import TtsSwitch
from chatbot2k.twitch_events.models import TwitchEventKind
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from test.fake_twitch_rewards import FakeTwitchRewardsApi
from test.test_event_scripts import _follow  # type: ignore[reportPrivateUsage]
from test.test_event_scripts import _parsed_follow  # type: ignore[reportPrivateUsage]
from test.test_event_scripts import _Setup as _EventSetup  # type: ignore[reportPrivateUsage]
from test.test_execution import _app_state  # type: ignore[reportPrivateUsage]
from test.test_redemptions import _TTS_SCRIPT  # type: ignore[reportPrivateUsage]
from test.test_redemptions import _Setup as _RewardSetup  # type: ignore[reportPrivateUsage]
from test.tts_fakes import RecordingPlayer

_COUNTER: Final = "STORE count = 0; count = count + 1; PRINT count;"
_FULFILL: Final = "PRINT 'redeem_fulfill'();"
_BY: Final = Moderator.in_chat("A_Moderator")


class _AppState:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.config = _app_state(database).config
        self.reloads = 0
        self.command_handlers = load_commands(self)  # type: ignore[arg-type]

    def reload_command_handlers(self) -> None:
        self.reloads += 1
        self.command_handlers = load_commands(self)  # type: ignore[arg-type]


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


@pytest.fixture
def app_state(database: Database) -> _AppState:
    return _AppState(database)


def _environment() -> ExecutionEnvironment:
    return ExecutionEnvironment(
        persistent_store=AlwaysEmptyPersistentStore(), effects=UnavailableEffects(), budget=ExecutionBudget()
    )


# --- Chat commands ---


@pytest.mark.asyncio
async def test_a_switched_off_command_is_not_loaded_and_cannot_be_called(
    app_state: _AppState, database: Database
) -> None:
    await command_scripts.create(app_state, CommandScriptForm(command="counter", source_code=_COUNTER))  # type: ignore[arg-type]
    await command_scripts.create(app_state, CommandScriptForm(command="other", source_code="PRINT 'other';"))  # type: ignore[arg-type]
    stores_before: Final = [(store.store_name, store.value_json) for store in database.get_script_stores("counter")]

    result: Final = await set_switched_off(app_state, "counter", True, FakeTwitchRewardsApi())  # type: ignore[arg-type]

    assert result.twitch_error is None
    script: Final = database.get_script("counter")
    assert script is not None and script.is_switched_off and script.compile_error is None
    # Like an unknown command: not loaded at all.
    assert [handler.name for handler in app_state.command_handlers] == ["other"]
    with pytest.raises(ExecutionError, match="switched off"):
        await make_script_caller(app_state)("!counter", environment=_environment())  # type: ignore[arg-type]
    # The stores keep their values.
    assert [(store.store_name, store.value_json) for store in database.get_script_stores("counter")] == stores_before

    await set_switched_off(app_state, "counter", False, FakeTwitchRewardsApi())  # type: ignore[arg-type]

    assert sorted(handler.name for handler in app_state.command_handlers) == ["counter", "other"]


@pytest.mark.asyncio
async def test_saving_a_switched_off_script_keeps_it_switched_off(app_state: _AppState, database: Database) -> None:
    await command_scripts.create(app_state, CommandScriptForm(command="greet", source_code="PRINT 'hi';"))  # type: ignore[arg-type]
    await set_switched_off(app_state, "greet", True, FakeTwitchRewardsApi())  # type: ignore[arg-type]

    await command_scripts.update(app_state, "greet", CommandScriptForm(command="greet", source_code="PRINT 'hello';"))  # type: ignore[arg-type]

    script: Final = database.get_script("greet")
    assert script is not None and script.is_switched_off
    assert app_state.command_handlers == []


@pytest.mark.asyncio
async def test_switching_an_unknown_script_fails(app_state: _AppState) -> None:
    with pytest.raises(KeyError):
        await set_switched_off(app_state, "nope", True, FakeTwitchRewardsApi())  # type: ignore[arg-type]


# --- Event scripts ---


@pytest.mark.asyncio
async def test_a_switched_off_event_script_does_not_run(database: Database) -> None:
    setup: Final = _EventSetup(database)
    await setup.add("alert", "PRINT 'chat_send'('Hi');", TwitchEventKind.FOLLOW)
    await setup.add("other", "PRINT 'chat_send'('Hello');", TwitchEventKind.FOLLOW)
    database.set_script_switched_off("alert", True)

    await setup.handler.handle(_follow())
    await setup.handler.wait_until_idle()

    # The event log shows the event without a run of the switched-off script.
    assert [run.script_name for run in setup.runs("follow-1")] == ["other"]
    assert setup.chat("follow-1", "alert") == []
    assert setup.chat("follow-1", "other") == ["Hello"]
    assert setup.outcome("follow-1") == EventScriptsOutcome.RAN


@pytest.mark.asyncio
async def test_an_event_whose_scripts_are_all_switched_off_runs_nothing(database: Database) -> None:
    setup: Final = _EventSetup(database)
    await setup.add("alert", "PRINT 'chat_send'('Hi');", TwitchEventKind.FOLLOW)
    database.set_script_switched_off("alert", True)

    await setup.handler.handle(_parsed_follow())
    await setup.handler.wait_until_idle()

    assert setup.runs("follow-1") == []
    assert setup.outcome("follow-1") is None
    # Not for a replay either.
    assert not setup.handler.replay("follow-1")


# --- Reward scripts ---


async def _visible_reward(setup: _RewardSetup, source_code: str = _FULFILL, title: str = "Hydrate") -> RewardScript:
    reward_script: Final = await setup.add_reward(source_code, title=title)
    return await setup.service.update(reward_script.id, replace(RewardScriptForm.of(reward_script), is_enabled=True))


def _on_twitch(setup: _RewardSetup, reward_script: RewardScript) -> tuple[bool, bool]:
    """(visible, paused) of the reward on Twitch."""
    assert reward_script.twitch_reward_id is not None
    settings: Final = setup.twitch.rewards[reward_script.twitch_reward_id]
    return settings.is_enabled, settings.is_paused


def _stored(setup: _RewardSetup, reward_script: RewardScript) -> RewardScript:
    stored: Final = setup.database.get_reward_script(reward_script.id)
    assert stored is not None
    return stored


@pytest.mark.asyncio
async def test_switching_a_reward_script_off_pauses_the_reward_and_on_resumes_it(database: Database) -> None:
    setup: Final = _RewardSetup(database)
    reward_script: Final = await _visible_reward(setup)
    already_paused: Final = await _visible_reward(setup, title="Paused by the broadcaster")
    assert reward_script.twitch_reward_id is not None and already_paused.twitch_reward_id is not None
    setup.twitch.change_on_twitch(already_paused.twitch_reward_id, is_paused=True)
    # A change in the Twitch dashboard isn't overwritten.
    setup.twitch.change_on_twitch(reward_script.twitch_reward_id, cost=1234)

    result: Final = await set_switched_off(setup.app_state, reward_script.script_name, True, setup.twitch)
    await set_switched_off(setup.app_state, already_paused.script_name, True, setup.twitch)

    assert result.twitch_error is None
    # Still visible, but can't be redeemed.
    assert _on_twitch(setup, reward_script) == (True, True)
    assert setup.twitch.rewards[reward_script.twitch_reward_id].cost == 1234
    assert _stored(setup, reward_script).is_switched_off
    assert _stored(setup, reward_script).is_paused_while_off
    assert not _stored(setup, already_paused).is_paused_while_off

    await set_switched_off(setup.app_state, reward_script.script_name, False, setup.twitch)
    await set_switched_off(setup.app_state, already_paused.script_name, False, setup.twitch)

    assert _on_twitch(setup, reward_script) == (True, False)
    assert not _stored(setup, reward_script).is_paused_while_off
    assert not _stored(setup, reward_script).is_switched_off
    # Paused by the broadcaster: stays paused.
    assert _on_twitch(setup, already_paused) == (True, True)


@pytest.mark.asyncio
async def test_a_reward_twitch_does_not_pause_is_reported(database: Database) -> None:
    setup: Final = _RewardSetup(database)
    reward_script: Final = await _visible_reward(setup)
    setup.twitch.error = "Twitch can't be reached right now."

    result: Final = await set_switched_off(setup.app_state, reward_script.script_name, True, setup.twitch)

    assert result.twitch_error == "Twitch can't be reached right now."
    # Switched off anyway (redemptions are refunded); only the reward isn't paused.
    assert _stored(setup, reward_script).is_switched_off
    assert not _stored(setup, reward_script).is_paused_while_off

    # Switching it off again (e.g. once Twitch is back) pauses the reward.
    setup.twitch.error = None
    assert (await set_switched_off(setup.app_state, reward_script.script_name, True, setup.twitch)).twitch_error is None
    assert _on_twitch(setup, reward_script) == (True, True)


@pytest.mark.asyncio
async def test_saving_a_switched_off_reward_script_keeps_the_reward_paused(database: Database) -> None:
    setup: Final = _RewardSetup(database)
    reward_script: Final = await _visible_reward(setup)
    await set_switched_off(setup.app_state, reward_script.script_name, True, setup.twitch)

    # E.g. "Paused" unchecked in the editor: visibility is the broadcaster's, the pause stays.
    await setup.service.update(
        reward_script.id, replace(RewardScriptForm.of(_stored(setup, reward_script)), cost="250", is_paused=False)
    )

    assert _on_twitch(setup, reward_script) == (True, True)
    assert _stored(setup, reward_script).cost == 250
    assert _stored(setup, reward_script).is_paused_while_off

    # Hiding it in the editor while it is off is kept.
    await setup.service.update(
        reward_script.id, replace(RewardScriptForm.of(_stored(setup, reward_script)), is_enabled=False)
    )
    assert _on_twitch(setup, reward_script) == (False, True)

    await set_switched_off(setup.app_state, reward_script.script_name, False, setup.twitch)
    assert _on_twitch(setup, reward_script) == (False, False)


@pytest.mark.asyncio
async def test_a_tts_reward_switched_on_while_tts_is_off_stays_paused_for_tts(database: Database) -> None:
    setup: Final = _RewardSetup(database)
    reward_script: Final = await _visible_reward(setup, _TTS_SCRIPT, "Read my message")
    await set_switched_off(setup.app_state, reward_script.script_name, True, setup.twitch)
    database.store_configuration_setting(ConfigurationSettingKind.TTS_ENABLED, "false")

    await set_switched_off(setup.app_state, reward_script.script_name, False, setup.twitch)

    assert _on_twitch(setup, reward_script) == (True, True)
    assert _stored(setup, reward_script).is_paused_for_tts
    assert not _stored(setup, reward_script).is_paused_while_off


@pytest.mark.asyncio
async def test_turning_tts_on_does_not_resume_a_switched_off_reward(database: Database) -> None:
    setup: Final = _RewardSetup(database)
    reward_script: Final = await _visible_reward(setup, _TTS_SCRIPT, "Read my message")
    switch: Final = TtsSwitch(
        database=database,
        tts_player=RecordingPlayer().player,
        review_board=setup.review_board,
        rewards_api=setup.twitch,
    )
    await switch.set_enabled(False, by=_BY)
    assert _stored(setup, reward_script).is_paused_for_tts

    # Paused for TTS first, then switched off: the pause is the switch's from now on.
    await set_switched_off(setup.app_state, reward_script.script_name, True, setup.twitch)
    assert _stored(setup, reward_script).is_paused_while_off
    assert not _stored(setup, reward_script).is_paused_for_tts
    await switch.set_enabled(True, by=_BY)

    assert _on_twitch(setup, reward_script) == (True, True)

    await set_switched_off(setup.app_state, reward_script.script_name, False, setup.twitch)
    assert _on_twitch(setup, reward_script) == (True, False)


@pytest.mark.asyncio
async def test_turning_tts_on_keeps_a_reward_paused_whose_script_was_switched_off_meanwhile(
    database: Database,
) -> None:
    setup: Final = _RewardSetup(database)
    reward_script: Final = await _visible_reward(setup, _TTS_SCRIPT, "Read my message")
    switch: Final = TtsSwitch(
        database=database,
        tts_player=RecordingPlayer().player,
        review_board=setup.review_board,
        rewards_api=setup.twitch,
    )
    await switch.set_enabled(False, by=_BY)
    # E.g. switched off while Twitch couldn't be reached: only the flag of the script changed.
    database.set_script_switched_off(reward_script.script_name, True)

    await switch.set_enabled(True, by=_BY)

    assert _on_twitch(setup, reward_script) == (True, True)
    assert _stored(setup, reward_script).is_paused_while_off


@pytest.mark.asyncio
async def test_a_redemption_of_a_switched_off_reward_script_is_refunded(database: Database) -> None:
    setup: Final = _RewardSetup(database)
    reward_script: Final = await setup.add_reward(_FULFILL)
    database.set_script_switched_off(reward_script.script_name, True)

    setup.redeem(reward_script)
    await setup.handler.wait_until_idle()

    record: Final = setup.record()
    assert record.status == RedemptionStatus.REFUNDED
    assert record.reason == REASON_SWITCHED_OFF
    assert record.error is not None and "switched off" in record.error
    assert setup.effects == []
