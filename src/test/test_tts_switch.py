"""Tests for the moderator controls of TTS (#304): turning TTS off and on (pausing and resuming the TTS rewards on
Twitch, withdrawing reviews, refunding redemptions), and the `!tts` chat command."""

import asyncio
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Final
from typing import Optional
from typing import final
from typing import override
from unittest.mock import MagicMock

import pytest
from sqlmodel import SQLModel

from chatbot2k.command_handlers.tts_handler import TtsHandler
from chatbot2k.database.engine import Database
from chatbot2k.database.tables import RewardScript
from chatbot2k.models.tts_event import TtsOverlayEvent
from chatbot2k.moderation.reviews import ReviewDecision
from chatbot2k.moderator_activity import Moderator
from chatbot2k.redemptions import REASON_TTS_OFF
from chatbot2k.redemptions import RedemptionStatus
from chatbot2k.reward_scripts import RewardScriptForm
from chatbot2k.translation_key import TranslationKey
from chatbot2k.tts.audio_store import TtsAudioStore
from chatbot2k.tts.engine import TtsEngine
from chatbot2k.tts.language_detection import LanguageDetector
from chatbot2k.tts.player import TtsPlayer
from chatbot2k.tts.state import is_tts_enabled
from chatbot2k.tts.state import is_tts_reward
from chatbot2k.tts.types import SynthesizedAudio
from chatbot2k.tts.types import TtsLanguage
from chatbot2k.tts.types import TtsOutcome
from chatbot2k.tts_switch import TtsSwitch
from chatbot2k.types.chat_command import ChatCommand
from chatbot2k.types.chat_message import ChatMessage
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from chatbot2k.types.permission_level import PermissionLevel
from test.test_execution import _app_state  # type: ignore[reportPrivateUsage]
from test.test_redemptions import _TTS_SCRIPT  # type: ignore[reportPrivateUsage]
from test.test_redemptions import _Setup  # type: ignore[reportPrivateUsage]

_FULFILL_SCRIPT: Final = "PRINT 'redeem_fulfill'();"
_BY: Final = Moderator.in_chat("A_Moderator")


@final
class _Engine(TtsEngine):
    @override
    async def synthesize(self, text: str, language: TtsLanguage) -> SynthesizedAudio:
        return SynthesizedAudio(wav=text.encode(), duration_seconds=1.0)


@final
class _Detector(LanguageDetector):
    @override
    def detect(self, text: str) -> TtsLanguage:
        return TtsLanguage.ENGLISH


class _Switched:
    """The redemption setup with a TTS player and the switch (using the setup's fake Twitch and review board)."""

    def __init__(self, setup: _Setup) -> None:
        self.setup: Final = setup
        self.overlay: Final[list[TtsOverlayEvent]] = []

        async def publish(event: TtsOverlayEvent) -> None:
            self.overlay.append(event)

        self.player: Final = TtsPlayer(
            engine=_Engine(), language_detector=_Detector(), audio_store=TtsAudioStore(), publish=publish
        )
        self.switch: Final = TtsSwitch(
            database=setup.database,
            tts_player=self.player,
            review_board=setup.review_board,
            rewards_api=setup.twitch,
        )

    async def add_visible_reward(self, source_code: str, title: str) -> RewardScript:
        reward_script: Final = await self.setup.add_reward(source_code, title=title)
        return await self.setup.service.update(
            reward_script.id, replace(RewardScriptForm.of(reward_script), is_enabled=True)
        )

    def on_twitch(self, reward_script: RewardScript) -> tuple[bool, bool]:
        """(visible, paused) of the reward on Twitch."""
        assert reward_script.twitch_reward_id is not None
        settings: Final = self.setup.twitch.rewards[reward_script.twitch_reward_id]
        return settings.is_enabled, settings.is_paused

    def reward_script(self, reward_script: RewardScript) -> RewardScript:
        stored: Final = self.setup.database.get_reward_script(reward_script.id)
        assert stored is not None
        return stored


async def _until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(2):
        while not condition():
            await asyncio.sleep(0.001)


@pytest.fixture
def database(tmp_path: Path) -> Database:
    database: Final = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    return database


@pytest.fixture
def switched(database: Database) -> _Switched:
    return _Switched(_Setup(database))


def test_tts_is_on_unless_it_was_turned_off(database: Database) -> None:
    assert is_tts_enabled(database)
    database.store_configuration_setting(ConfigurationSettingKind.TTS_ENABLED, "false")
    assert not is_tts_enabled(database)
    database.store_configuration_setting(ConfigurationSettingKind.TTS_ENABLED, "true")
    assert is_tts_enabled(database)


@pytest.mark.asyncio
async def test_turning_tts_off_pauses_the_visible_tts_rewards_and_on_resumes_them(switched: _Switched) -> None:
    tts: Final = await switched.add_visible_reward(_TTS_SCRIPT, "Read my message")
    other: Final = await switched.add_visible_reward(_FULFILL_SCRIPT, "Hydrate")
    hidden: Final = await switched.setup.add_reward(_TTS_SCRIPT, title="Hidden TTS")
    already_paused: Final = await switched.add_visible_reward(_TTS_SCRIPT, "Paused by the broadcaster")
    assert already_paused.twitch_reward_id is not None
    switched.setup.twitch.change_on_twitch(already_paused.twitch_reward_id, is_paused=True)
    # A change in the Twitch dashboard isn't overwritten by pausing.
    assert tts.twitch_reward_id is not None
    switched.setup.twitch.change_on_twitch(tts.twitch_reward_id, cost=1234)
    assert is_tts_reward(tts, switched.setup.database)
    assert not is_tts_reward(other, switched.setup.database)

    result: Final = await switched.switch.set_enabled(False, by=_BY)

    assert result.not_updated == []
    assert not switched.switch.is_enabled
    assert not switched.player.is_enabled
    assert switched.on_twitch(tts) == (True, True)
    assert switched.setup.twitch.rewards[tts.twitch_reward_id].cost == 1234
    assert switched.on_twitch(other) == (True, False)
    assert switched.on_twitch(hidden) == (False, False)
    assert switched.on_twitch(already_paused) == (True, True)
    assert switched.reward_script(tts).is_paused_for_tts
    assert switched.reward_script(tts).is_paused
    assert not switched.reward_script(already_paused).is_paused_for_tts

    assert (await switched.switch.set_enabled(True, by=_BY)).not_updated == []

    assert switched.switch.is_enabled
    assert switched.player.is_enabled
    assert switched.on_twitch(tts) == (True, False)
    assert not switched.reward_script(tts).is_paused_for_tts
    # Paused by the broadcaster: stays paused.
    assert switched.on_twitch(already_paused) == (True, True)


@pytest.mark.asyncio
async def test_rewards_twitch_does_not_pause_are_reported(switched: _Switched) -> None:
    tts: Final = await switched.add_visible_reward(_TTS_SCRIPT, "Read my message")
    switched.setup.twitch.error = "Twitch can't be reached right now."

    result: Final = await switched.switch.set_enabled(False, by=_BY)

    assert result.not_updated == ["Read my message"]
    assert result.error == "Twitch can't be reached right now."
    # TTS is off anyway; only the reward is still visible.
    assert not switched.switch.is_enabled
    assert not switched.reward_script(tts).is_paused_for_tts

    # Turning it off again (e.g. once Twitch is back) pauses the reward.
    switched.setup.twitch.error = None
    assert (await switched.switch.set_enabled(False, by=_BY)).not_updated == []
    assert switched.on_twitch(tts) == (True, True)


@pytest.mark.asyncio
async def test_turning_tts_off_refunds_tts_redemptions_that_wait_for_a_moderator(switched: _Switched) -> None:
    setup: Final = switched.setup
    setup.add_terms()
    tts: Final = await setup.add_reward(_TTS_SCRIPT)
    other: Final = await setup.add_reward(
        "PRINT 'text_check'('redeem_input'()) == 'allowed' ? 'redeem_fulfill'() : 'redeem_refund'('no');",
        title="Question",
    )
    setup.redeem(tts, "redemption-1", user_input="No spoiler, please")
    setup.redeem(other, "redemption-2", user_input="A spoiler?")
    await setup.until_held("redemption-1")
    await setup.until_held("redemption-2")

    await switched.switch.set_enabled(False, by=_BY)
    await _until(lambda: setup.record("redemption-1").status == RedemptionStatus.REFUNDED)

    record: Final = setup.record("redemption-1")
    assert record.status == RedemptionStatus.REFUNDED
    assert record.reason == REASON_TTS_OFF
    assert record.review_decision == ReviewDecision.WITHDRAWN
    assert setup.twitch.completed["redemption-1"] is False
    # Not a TTS reward: still waits for a moderator.
    assert setup.review_board.is_waiting("redemption-2")
    assert setup.review_board.decide("redemption-2", allow=False)
    await setup.handler.wait_until_idle()


@pytest.mark.asyncio
async def test_redemptions_of_tts_rewards_are_refunded_while_tts_is_off(switched: _Switched) -> None:
    setup: Final = switched.setup
    tts: Final = await setup.add_reward(_TTS_SCRIPT)
    other: Final = await setup.add_reward(_FULFILL_SCRIPT, title="Hydrate")
    await switched.switch.set_enabled(False, by=_BY)

    setup.redeem(tts, "redemption-1")
    setup.redeem(other, "redemption-2")
    await setup.handler.wait_until_idle()

    # The script doesn't run, and no moderator is asked.
    assert setup.record("redemption-1").status == RedemptionStatus.REFUNDED
    assert setup.record("redemption-1").reason == REASON_TTS_OFF
    assert setup.twitch.completed == {"redemption-1": False, "redemption-2": True}
    assert setup.chat == ["@viewer Your “Read my message” redemption was refunded: TTS was turned off."]


@pytest.mark.asyncio
async def test_saving_a_tts_reward_while_tts_is_off_keeps_it_paused(switched: _Switched) -> None:
    tts: Final = await switched.add_visible_reward(_TTS_SCRIPT, "Read my message")
    await switched.switch.set_enabled(False, by=_BY)

    # The editor shows the reward as paused; saving it as it is, or unpausing it, keeps it paused while TTS is off.
    for is_paused in (True, False):
        saved = await switched.setup.service.update(
            tts.id, replace(RewardScriptForm.of(switched.reward_script(tts)), is_paused=is_paused)
        )
        assert saved.is_paused_for_tts
        assert switched.on_twitch(tts) == (True, True)

    # A script that doesn't read texts out anymore isn't paused for TTS.
    no_tts: Final = await switched.setup.service.update(
        tts.id,
        replace(RewardScriptForm.of(switched.reward_script(tts)), is_paused=False, source_code=_FULFILL_SCRIPT),
    )
    assert not no_tts.is_paused_for_tts
    assert switched.on_twitch(tts) == (True, False)


@pytest.mark.asyncio
async def test_skip_without_a_text_being_read_out(switched: _Switched) -> None:
    assert not await switched.switch.skip(by=_BY)


# --- The chat command ----------------------------------------------------------------------------------------------


@final
class _Command:
    def __init__(self, switched: _Switched) -> None:
        database: Final = switched.setup.database
        for key in TranslationKey:
            database.add_translation(
                key=key,
                value=(
                    "Not updated: {rewards} ({error})"
                    if key == TranslationKey.TTS_REWARDS_NOT_UPDATED
                    else f"[{key.value}]"
                ),
            )
        self.app_state: Final = _app_state(database, switched.player)
        self.switched: Final = switched
        self.handler: Final = TtsHandler(self.app_state, rewards_api=lambda: switched.setup.twitch)

    async def run(self, *arguments: str) -> Optional[list[str]]:
        message: Final = ChatMessage(
            text=" ".join(("!tts", *arguments)),
            sender_name="a_mod",
            sender_chat=MagicMock(),
            sender_permission_level=PermissionLevel.MODERATOR,
            meta_data=None,
        )
        responses: Final = await self.handler.handle_command(
            ChatCommand(name="tts", arguments=list(arguments), source_message=message, source_chat=MagicMock())
        )
        return None if responses is None else [response.text for response in responses]


@pytest.mark.asyncio
async def test_the_chat_command(switched: _Switched) -> None:
    command: Final = _Command(switched)
    assert command.handler.min_required_permission_level == PermissionLevel.MODERATOR

    # Moderators hear the stream with a delay: skipping isn't a chat command.
    assert await command.run("skip") is None
    assert await command.run("off") == ["[TTS_DISABLED]"]
    assert not is_tts_enabled(switched.setup.database)
    assert switched.player.enqueue("Hello.").outcome == TtsOutcome.SKIPPED
    assert await command.run("ON") == ["[TTS_ENABLED]"]
    assert is_tts_enabled(switched.setup.database)
    assert await command.run("loud") is None
    assert await command.run() is None


@pytest.mark.asyncio
async def test_the_chat_command_tells_which_rewards_twitch_did_not_update(switched: _Switched) -> None:
    command: Final = _Command(switched)
    await switched.add_visible_reward(_TTS_SCRIPT, "Read my message")
    switched.setup.twitch.error = "Twitch can't be reached right now."

    assert await command.run("off") == [
        "[TTS_DISABLED] Not updated: “Read my message” (Twitch can't be reached right now.)"
    ]


@pytest.mark.asyncio
async def test_a_held_tts_redemption_is_refunded_after_a_restart_while_tts_is_off(switched: _Switched) -> None:
    setup: Final = switched.setup
    setup.add_terms()
    reward_script: Final = await setup.add_reward(_TTS_SCRIPT)
    setup.redeem(reward_script, user_input="spoiler!")
    await setup.until_held()
    # The bot stops while the text waits, and TTS is turned off before it starts again.
    for task in list(setup.handler._tasks):  # type: ignore[reportPrivateUsage]
        task.cancel()
    await setup.handler.wait_until_idle()
    setup.database.store_configuration_setting(ConfigurationSettingKind.TTS_ENABLED, "false")

    restarted: Final = _Setup(setup.database, twitch=setup.twitch)
    await restarted.handler.resume_held()
    await restarted.handler.wait_until_idle()

    record: Final = restarted.record()
    assert record.status == RedemptionStatus.REFUNDED
    assert record.reason == REASON_TTS_OFF
    assert record.review_decision == ReviewDecision.WITHDRAWN
    assert setup.twitch.completed == {"redemption-1": False}
