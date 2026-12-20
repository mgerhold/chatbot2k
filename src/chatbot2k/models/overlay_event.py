from chatbot2k.models.soundboard_event import SoundboardEvent
from chatbot2k.models.tts_event import TtsEvent
from chatbot2k.models.tts_event import TtsStopEvent

# Everything the overlay (`/overlay/events`) receives.
type OverlayEvent = SoundboardEvent | TtsEvent | TtsStopEvent
