"""Scenes (#683): `tts.prepare`, the scene items `overlay.node`, `overlay.sound` and `overlay.speech`, `overlay.play`
and `overlay.asset_length` (see `chatbot2k.stage.scenes`).

A script prepares what has no fixed length first (the speech, with `tts.prepare`; asset lengths with
`overlay.asset_length`), computes every start and end in plain code, builds one `Scene` and plays it. `overlay.play`
sends it in one message and returns once it has ended.

A `Speech` value refers to its audio by its `id`: the prepared speeches are kept here for a while (scripts can't build
a `Speech`, so an `id` always comes from `tts.prepare`)."""

from collections import OrderedDict
from typing import Final
from typing import Optional

from chatbot2k.moderation.checks import Verdict
from chatbot2k.script_runs.effects import unready_speech
from chatbot2k.scripting.builtins.host import host_of
from chatbot2k.scripting.builtins.host import waiting
from chatbot2k.scripting.catalogue.records import BUILTIN_RECORDS
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.runtime.run import Native
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.values import NONE
from chatbot2k.scripting.runtime.values import Duration
from chatbot2k.scripting.runtime.values import EnumValue
from chatbot2k.scripting.runtime.values import RecordValue
from chatbot2k.scripting.runtime.values import record_class
from chatbot2k.stage.elements import ElementError
from chatbot2k.stage.scenes import PreparedSpeech
from chatbot2k.stage.scenes import SceneItemSpec
from chatbot2k.stage.scenes import plan_scene
from chatbot2k.stage.script_effects import SceneRequest
from chatbot2k.stage.templates import MAX_SCENE_MS
from chatbot2k.stage.templates import TemplateError
from chatbot2k.tts.types import TtsLanguage

_SPEECH: Final = record_class(BUILTIN_RECORDS["Speech"])
_ITEM: Final = record_class(BUILTIN_RECORDS["SceneItem"])
_LANGUAGES: Final = {"En": TtsLanguage.ENGLISH, "De": TtsLanguage.GERMAN}

# The prepared speeches by ID, the latest last; older ones are forgotten.
_MAX_SPEECHES: Final = 500
_speeches: Final[OrderedDict[str, PreparedSpeech]] = OrderedDict()


def _remember(speech: PreparedSpeech) -> None:
    _speeches[speech.id] = speech
    while len(_speeches) > _MAX_SPEECHES:
        _speeches.popitem(last=False)


def _speech_value(speech: PreparedSpeech) -> RecordValue:
    return _SPEECH((speech.text, Duration(speech.length_ms), speech.ready, speech.id))


def _optional_ms(value: object) -> Optional[int]:
    return value.ms if isinstance(value, Duration) else None


def _volume(value: object) -> float:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else 1.0


async def _prepare(run: Run, text: str, language: object) -> RecordValue:
    """Moderates and synthesizes the text (`Effects.prepare_speech`); a text that won't play is a speech that isn't
    ready."""
    host: Final = host_of(run)
    language_: Final = _LANGUAGES[language.variant.name] if isinstance(language, EnumValue) else None
    checked: Final = host.moderate(text)
    if checked.verdict in (Verdict.BLOCKED, Verdict.UNCERTAIN):
        speech = unready_speech(text, checked.describe())
        await host.effects.stage.warn(f"`tts.prepare`: the text isn't read out ({checked.describe()}).")
    else:
        async with waiting(run):
            speech = await host.effects.prepare_speech(text, language_)
        if not speech.ready and speech.reason:
            await host.effects.stage.warn(f"`tts.prepare`: the text isn't read out ({speech.reason})")
    _remember(speech)
    return _speech_value(speech)


def _node(_run: Run, id_: str, start: Duration, end: object) -> RecordValue:
    return _ITEM((id_, start, NONE if not isinstance(end, Duration) else end, NONE, NONE, 1.0))


def _sound(run: Run, name: str, asset: str, start: Duration, volume: object) -> RecordValue:
    found: Final = host_of(run).find_asset(asset)
    length: Final = None if found is None else found.length_ms
    end: Final = NONE if length is None else Duration(start.ms + length)
    return _ITEM((name, start, end, asset, NONE, _volume(volume)))


def _speech(_run: Run, name: str, speech: object, start: Duration, volume: object) -> RecordValue:
    if not isinstance(speech, RecordValue):
        # No speech (e.g. TTS only when the viewer wrote a message): an item that plays nothing.
        return _ITEM((name, start, NONE, NONE, _SPEECH(("", Duration(0), False, "")), _volume(volume)))
    length: Final = speech[1]
    ready: Final = speech[2]
    end: Final = Duration(start.ms + length.ms) if ready is True and isinstance(length, Duration) else NONE
    return _ITEM((name, start, end, NONE, speech, _volume(volume)))


def _asset_length(run: Run, asset: str) -> object:
    found: Final = host_of(run).find_asset(asset)
    if found is None or found.length_ms is None:
        return NONE
    return Duration(found.length_ms)


def _item_spec(item: RecordValue) -> SceneItemSpec:
    rule, start, end, sound, speech, volume = item
    prepared: Optional[PreparedSpeech] = None
    if isinstance(speech, RecordValue):
        speech_id = speech[3]
        prepared = _speeches.get(speech_id) if isinstance(speech_id, str) else None
        if prepared is None:
            # Forgotten (a very old value): it plays nothing.
            prepared = PreparedSpeech(id=str(speech_id), text=str(speech[0]), ready=False)
    return SceneItemSpec(
        rule=str(rule),
        start_ms=start.ms if isinstance(start, Duration) else 0,
        end_ms=_optional_ms(end),
        sound=sound if isinstance(sound, str) else None,
        speech=prepared,
        volume=_volume(volume),
    )


async def _play(run: Run, scene: RecordValue) -> None:
    """Sends the scene's element and waits until it has ended. A missing template plays nothing (a warning); a missing
    layer plays on the default one."""
    host: Final = host_of(run)
    stage: Final = host.effects.stage
    template, texts, items, outro_start, layer = scene
    if not isinstance(template, str) or not isinstance(texts, dict) or not isinstance(outro_start, Duration):
        raise TypeError("expected a `Scene`")
    if outro_start.ms > MAX_SCENE_MS:
        raise ScriptFailure(f"A scene can last at most {MAX_SCENE_MS // 60_000} minutes.")
    layer_name: Optional[str] = layer if isinstance(layer, str) else None
    slot_texts: Final = {str(key): str(value) for key, value in texts.items()}  # type: ignore[reportUnknownVariableType]
    try:
        try:
            request, warnings = host.element_request(template, "", None, layer_name, slot_texts)
        except ElementError as error:  # A missing layer: the default one.
            await stage.warn(f"`overlay.play`: {error} The scene shows on the default layer.")
            layer_name = None
            request, warnings = host.element_request(template, "", None, layer_name, slot_texts)
    except TemplateError as error:
        await stage.warn(f"`overlay.play`: {error} Nothing shows.")
        return
    except ElementError as error:
        raise ScriptFailure(str(error)) from None
    for warning in warnings:
        await stage.warn(f"`overlay.play` with the template '{template}': {warning}")
    specs: Final = [_item_spec(item) for item in items if isinstance(item, RecordValue)]  # type: ignore[reportUnknownVariableType]
    plan: Final = plan_scene(
        root=request.root,
        template_sounds=request.sounds,
        items=specs,
        outro_start_ms=outro_start.ms,
        exit_ms=request.exit.duration_ms,
        find_asset=host.find_asset,
    )
    for warning in plan.warnings:
        await stage.warn(f"`overlay.play`: {warning}")
    element: Final = type(request)(
        template=request.template,
        root=plan.root,
        text=request.text,
        enter=request.enter,
        exit=request.exit,
        layer_id=request.layer_id,
        layer_name=request.layer_name,
        sounds=plan.sounds,
        texts=request.texts,
    )
    async with waiting(run):
        await stage.play(
            SceneRequest(
                element=element, hide_at_ms=plan.hide_at_ms, remove_at_ms=plan.remove_at_ms, timing=plan.timing
            )
        )


FUNCTIONS: Final[dict[str, Native]] = {
    "tts.prepare": _prepare,
    "overlay.node": _node,
    "overlay.sound": _sound,
    "overlay.speech": _speech,
    "overlay.play": _play,
    "overlay.asset_length": _asset_length,
}
