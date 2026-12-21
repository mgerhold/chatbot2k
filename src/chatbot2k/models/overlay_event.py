from chatbot2k.mixer import MixerEvent
from chatbot2k.mixer import MixerTestEvent
from chatbot2k.models.soundboard_event import SoundboardEvent
from chatbot2k.models.tts_event import TtsEvent
from chatbot2k.models.tts_event import TtsStopEvent
from chatbot2k.overlay_version import OverlayReconnectEvent

# Everything the overlay (`/overlay/events`) receives. `OverlayReconnectEvent` isn't sent: it ends the stream.
type OverlayEvent = SoundboardEvent | TtsEvent | TtsStopEvent | MixerEvent | MixerTestEvent | OverlayReconnectEvent
