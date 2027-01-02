"""Tests for the timelines of test runs (#302): every effect a script can have is shown. The test runs themselves are
tested in `test_script_test_runs.py`."""

from collections.abc import Awaitable
from collections.abc import Callable
from typing import Final
from typing import final
from typing import get_args
from typing import override

import pytest

from chatbot2k.fake_redeems import effect_entry
from chatbot2k.models.tts_event import TtsOverlayEvent
from chatbot2k.script_runs.effects import DiscordMessage
from chatbot2k.script_runs.effects import Effects
from chatbot2k.script_runs.effects import TtsSayOutcome
from chatbot2k.script_runs.preview_effects import PreviewEffects
from chatbot2k.script_runs.preview_effects import RecordedEffect
from chatbot2k.stage.animations import AnimationPhase
from chatbot2k.stage.animations import parse_animation
from chatbot2k.stage.assets import Asset
from chatbot2k.stage.assets import AssetKind
from chatbot2k.stage.script_effects import ElementRequest
from chatbot2k.stage.script_effects import StageEffect
from chatbot2k.stage.script_effects import StageEffects
from chatbot2k.stage.templates import require_template
from chatbot2k.tts.audio_store import TtsAudioStore
from chatbot2k.tts.engine import TtsEngine
from chatbot2k.tts.language_detection import LanguageDetector
from chatbot2k.tts.player import TtsPlayer
from chatbot2k.tts.types import SynthesizedAudio
from chatbot2k.tts.types import TtsLanguage


@final
class _Engine(TtsEngine):
    @override
    async def synthesize(self, text: str, language: TtsLanguage) -> SynthesizedAudio:
        return SynthesizedAudio(wav=text.encode(), duration_seconds=len(text) / 10)


@final
class _Detector(LanguageDetector):
    @override
    def detect(self, text: str) -> TtsLanguage:
        return TtsLanguage.ENGLISH


async def _no_overlay(event: TtsOverlayEvent) -> None:
    pass


def _player() -> TtsPlayer:
    return TtsPlayer(engine=_Engine(), language_detector=_Detector(), audio_store=TtsAudioStore(), publish=_no_overlay)


@pytest.mark.asyncio
async def test_every_effect_has_a_preview_and_a_timeline_entry() -> None:
    """New effects (and intrinsics) can't be added without showing them in fake redeems."""
    effects: Final = PreviewEffects(tts_player=_player())
    calls: Final[dict[str, Callable[[], Awaitable[object]]]] = {
        "send_chat_message": lambda: effects.send_chat_message("hi"),
        "say": lambda: effects.say("hi", None),
        "skip_say": lambda: effects.skip_say("hi", None, TtsSayOutcome.BLOCKED, "“hi”"),
        "request_review": lambda: effects.request_review("hi"),
        "send_discord_message": lambda: effects.send_discord_message(DiscordMessage.of("news", 1, "hi")),
        "prepare_speech": lambda: effects.prepare_speech("hi", None),
    }
    # `send_discord_message` and `prepare_speech` aren't abstract (effects without Discord or scenes needn't implement
    # them), but previews record them.
    assert set(calls) == set(Effects.__abstractmethods__) | {"send_discord_message", "prepare_speech"}
    template: Final = require_template("alert")
    request: Final = ElementRequest(
        template=template,
        root=template.root,
        text="hi",
        enter=parse_animation("pop", AnimationPhase.ENTER),
        exit=parse_animation("fade", AnimationPhase.EXIT),
        layer_id=None,
    )
    sound: Final = Asset(
        id="as_chime", name="chime", kind=AssetKind.SOUND, url="/static/soundboard/stage-assets/chime.wav"
    )
    # The overlay's effects (`is_overlay_connected` only answers).
    stage_calls: Final[dict[str, Callable[[], Awaitable[object]]]] = {
        "show": lambda: effects.stage.show(request),
        "wait": lambda: effects.stage.wait("preview-1", None),
        "persist": lambda: effects.stage.persist("preview-1"),
        "hide": lambda: effects.stage.hide("preview-1", None),
        "play_sound": lambda: effects.stage.play_sound(sound),
        "warn": lambda: effects.stage.warn("The asset 'nope' doesn't exist: the overlay skips it."),
    }
    assert set(stage_calls) == set(StageEffects.__abstractmethods__) - {"is_overlay_connected"}
    for name, call in [*calls.items(), *stage_calls.items()]:
        before = len(effects.recorded)
        await call()
        assert len(effects.recorded) == before + 1, name

    recorded_types: Final = {type(effect) for effect in effects.recorded}
    stage_types: Final = set(get_args(StageEffect.__value__))
    assert recorded_types == (set(get_args(RecordedEffect.__value__)) - {StageEffect}) | stage_types
    for effect in effects.recorded:
        assert effect_entry(effect).title
