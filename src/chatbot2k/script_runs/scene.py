"""The timed scene of a preview run (#349, alert editor A6): what the overlay, the chat and TTS would get, and when.

A preview test run records its effects with their times on the virtual clock (`PreviewEffects.timed`,
`chatbot2k.script_runs.virtual_time`). `timed_scene` turns them into the messages the overlay would get, in time order,
so the overlay renderer's scene player (`frontend/overlay/player.js`) can play them back to any time on its manual
clock, and a timeline can show them:

- `{"t_ms": 0, "element_show": {…}}`: an element as the overlay gets it (`ElementShow`: the filled-in tree, its
  animations, layer, sound cues and seed);
- `{"t_ms": 4450, "element_hide": {"id": …, "exit": {…}}}`: it leaves (with the exit it would leave with);
- `{"t_ms": …, "sound": {"asset", "src", "volume"}}`: a sound played with `sound.play` or a clip (sound cues of a
  template are in its element);
- `{"t_ms": …, "tts": {"text", "outcome", "reason", "chunks": [{"text", "audio_url", "duration_ms"}]}}`: a text read
  out (synthesized, so its length is exact);
- `{"t_ms": …, "chat": {"text", "is_reply"}}`, `{"t_ms": …, "discord": {"channel", "text", "outcome"}}`,
  `{"t_ms": …, "review": {"text", "decision"}}` and `{"t_ms": …, "warning": "…"}`: recorded only.

Every event is a plain JSON object. Effects that happen at the same time keep the order they were recorded in.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.script_runs.preview_effects import ChatMessageEffect
from chatbot2k.script_runs.preview_effects import DiscordMessageEffect
from chatbot2k.script_runs.preview_effects import RecordedEffect
from chatbot2k.script_runs.preview_effects import ReviewEffect
from chatbot2k.script_runs.preview_effects import TtsEffect
from chatbot2k.stage.elements import ElementShow
from chatbot2k.stage.script_effects import OverlayHideEffect
from chatbot2k.stage.script_effects import OverlayShowEffect
from chatbot2k.stage.script_effects import SoundEffect
from chatbot2k.stage.script_effects import StageWarningEffect

type SceneEvent = dict[str, Any]


@final
@dataclass(frozen=True, kw_only=True)
class TimedScene:
    """`events`: in time order; `duration_ms`: when the last of them is over (an element's exit, a text's audio)."""

    events: list[SceneEvent]
    duration_ms: int

    def shown_templates(self) -> list[str]:
        """The templates of the elements that showed, in order."""
        return [event["element_show"]["template"] for event in self.events if "element_show" in event]


def _ms(seconds: float) -> int:
    return round(seconds * 1000)


def timed_scene(timed: Iterable[tuple[int, RecordedEffect]]) -> TimedScene:
    """The scene of a preview run's effects (`PreviewEffects.timed()`)."""
    elements: Final[dict[str, tuple[ElementShow, int]]] = {}  # By handle: the element and its outro (ms).
    events: Final[list[SceneEvent]] = []
    ends: Final[list[int]] = [0]
    for t_ms, effect in sorted(timed, key=lambda item: item[0]):
        event: Optional[SceneEvent] = None
        match effect:
            case OverlayShowEffect(element=ElementShow() as element):
                elements[effect.handle] = (element, effect.outro_ms)
                event = {"element_show": element.model_dump(mode="json")}
                ends.append(t_ms + element.enter.duration_ms)
            case OverlayHideEffect(found=True) if effect.handle in elements:
                element, outro_ms = elements.pop(effect.handle)
                exit = effect.exit or element.exit
                event = {"element_hide": {"id": effect.handle, "exit": exit.model_dump(mode="json")}}
                ends.append(t_ms + max(exit.duration_ms, outro_ms))
            case SoundEffect():
                event = {"sound": {"asset": effect.asset, "src": effect.url, "volume": effect.volume}}
            case StageWarningEffect():
                event = {"warning": effect.message}
            case TtsEffect():
                chunks = [] if effect.preview is None else effect.preview.chunks
                event = {
                    "tts": {
                        "text": effect.text,
                        "outcome": effect.outcome.value,
                        "reason": effect.reason,
                        "chunks": [
                            {
                                "text": chunk.text,
                                "audio_url": chunk.audio_url,
                                "duration_ms": _ms(chunk.duration_seconds),
                            }
                            for chunk in chunks
                        ],
                    }
                }
                ends.append(t_ms + sum(_ms(chunk.duration_seconds) for chunk in chunks))
            case ChatMessageEffect():
                event = {"chat": {"text": effect.text, "is_reply": effect.is_reply}}
            case DiscordMessageEffect():
                event = {
                    "discord": {
                        "channel": effect.message.channel,
                        "text": effect.message.text,
                        "outcome": effect.outcome.value,
                    }
                }
            case ReviewEffect():
                event = {"review": {"text": effect.text, "decision": effect.decision.value}}
            case _:
                pass  # Waits, persisting, and elements of runs that weren't previews: not part of the scene.
        if event is not None:
            events.append({"t_ms": t_ms, **event})
            ends.append(t_ms)
    return TimedScene(events=events, duration_ms=max(ends))
