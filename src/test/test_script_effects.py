"""Tests for the effects of scripts: the outcome of reading out on stream, and the time a run spends waiting. The
built-ins themselves are tested in `test/scripting/test_builtins_effects.py`."""

import asyncio
from typing import Final
from typing import final
from typing import override

import pytest

from chatbot2k.models.tts_event import TtsOverlayEvent
from chatbot2k.script_runs.budget import ExecutionBudget
from chatbot2k.script_runs.effects import TtsSayOutcome
from chatbot2k.script_runs.live_effects import LiveEffects
from chatbot2k.tts.audio_store import TtsAudioStore
from chatbot2k.tts.engine import TtsEngine
from chatbot2k.tts.language_detection import LanguageDetector
from chatbot2k.tts.player import TtsPlayer
from chatbot2k.tts.types import SynthesizedAudio
from chatbot2k.tts.types import TtsLanguage


def test_budget_counts_only_the_time_spent_waiting() -> None:
    now = 100.0

    def clock() -> float:
        return now

    budget: Final = ExecutionBudget(clock=clock)

    async def wait_for_two_seconds() -> None:
        nonlocal now
        async with budget.waiting():
            assert budget.is_waiting
            now += 2.0
            assert budget.waited_seconds() == 2.0

    asyncio.run(wait_for_two_seconds())
    now += 5.0
    assert not budget.is_waiting
    assert budget.waited_seconds() == 2.0


@final
class _FakeEngine(TtsEngine):
    @override
    async def synthesize(self, text: str, language: TtsLanguage) -> SynthesizedAudio:
        if text == "broken":
            raise RuntimeError("cannot synthesize")
        return SynthesizedAudio(wav=b"", duration_seconds=0.0)


@final
class _FakeDetector(LanguageDetector):
    @override
    def detect(self, text: str) -> TtsLanguage:
        return TtsLanguage.ENGLISH


async def _no_overlay(event: TtsOverlayEvent) -> None:
    pass


async def _no_sleep(seconds: float) -> None:
    await asyncio.sleep(0)


@pytest.mark.parametrize(
    ("text", "expected"),
    [("hello", TtsSayOutcome.PLAYED), ("broken", TtsSayOutcome.FAILED), ("   ", TtsSayOutcome.REJECTED)],
)
@pytest.mark.asyncio
async def test_live_effects_report_the_tts_outcome(text: str, expected: TtsSayOutcome) -> None:
    player: Final = TtsPlayer(
        engine=_FakeEngine(),
        language_detector=_FakeDetector(),
        audio_store=TtsAudioStore(),
        publish=_no_overlay,
        sleep=_no_sleep,
    )
    sent: Final[list[str]] = []

    async def send_chat_message(message: str) -> None:
        sent.append(message)

    effects: Final = LiveEffects(send_chat_message=send_chat_message, tts_player=player)
    player_task: Final = asyncio.create_task(player.run())
    try:
        assert await effects.say(text, None) == expected
        await effects.send_chat_message("hi")
        assert sent == ["hi"]
    finally:
        player_task.cancel()
