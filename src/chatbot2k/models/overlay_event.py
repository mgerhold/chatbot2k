from chatbot2k.mixer import MixerEvent
from chatbot2k.mixer import MixerTestEvent
from chatbot2k.models.soundboard_event import ClipPreviewEvent
from chatbot2k.models.soundboard_event import SoundboardEvent
from chatbot2k.models.tts_event import TtsEvent
from chatbot2k.models.tts_event import TtsStopEvent
from chatbot2k.overlay_version import OverlayReconnectEvent
from chatbot2k.stage.elements import ElementHideEvent
from chatbot2k.stage.elements import ElementShowEvent
from chatbot2k.stage.elements import StageElementsEvent
from chatbot2k.stage.layers import StageLayersEvent
from chatbot2k.stage.protocol import OverlayClientEvent

# Everything the overlay (`/overlay/events`) receives. `OverlayReconnectEvent` isn't sent: it ends the stream. See
# `chatbot2k.stage.protocol` for the order of the events when an overlay connects.
type OverlayEvent = (
    SoundboardEvent
    | ClipPreviewEvent
    | TtsEvent
    | TtsStopEvent
    | MixerEvent
    | MixerTestEvent
    | OverlayReconnectEvent
    | OverlayClientEvent
    | StageLayersEvent
    | ElementShowEvent
    | ElementHideEvent
    | StageElementsEvent
)
