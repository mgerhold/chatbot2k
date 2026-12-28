from __future__ import annotations

import asyncio
import re
from abc import ABC
from abc import abstractmethod
from pathlib import PurePosixPath
from typing import TYPE_CHECKING
from typing import Final
from typing import Optional
from typing import final
from uuid import UUID

from chatbot2k.broadcasters.broadcaster import Broadcaster
from chatbot2k.config import Config
from chatbot2k.database.engine import Database
from chatbot2k.dictionary import Dictionary
from chatbot2k.meters import MeterRelay
from chatbot2k.mixer import SoundKind
from chatbot2k.stage.hub import StageHub
from chatbot2k.translations_manager import TranslationsManager
from chatbot2k.types.clip_placement import pick_of
from chatbot2k.types.commands import Command
from chatbot2k.utils.regular_expressions import parse_regular_expression

if TYPE_CHECKING:
    # We have to avoid circular imports, so we use a string annotation below.
    from chatbot2k.automatic_shoutouts import AutomaticShoutoutHandler
    from chatbot2k.channel_connection import ChannelConnectionManager
    from chatbot2k.chat_activity import ChatActivity
    from chatbot2k.command_handlers.command_handler import CommandHandler
    from chatbot2k.entrance_sounds import EntranceSoundHandler
    from chatbot2k.event_scripts import EventScriptHandler
    from chatbot2k.lanes import LaneManager
    from chatbot2k.models.overlay_event import OverlayEvent
    from chatbot2k.models.soundboard_state_event import SoundboardStateEvent
    from chatbot2k.moderation.reviews import ReviewBoard
    from chatbot2k.roles.service import RoleService
    from chatbot2k.scripting.compiled_scripts import CompiledScripts
    from chatbot2k.scripting.runtime.chat_waits import ChatWaits
    from chatbot2k.scripting.runtime.signals import Signals
    from chatbot2k.scripting.stores import LiveStores
    from chatbot2k.tts.audio_store import TtsAudioStore
    from chatbot2k.tts.player import TtsPlayer
    from chatbot2k.twitch_events.dispatcher import TwitchEventDispatcher
    from chatbot2k.user_attributes.attributes import UserAttributes
    from chatbot2k.utils.changes import ChangeSignal


class AppState(ABC):
    @property
    @abstractmethod
    def config(self) -> Config: ...

    @property
    @abstractmethod
    def database(self) -> Database: ...

    @property
    @abstractmethod
    def command_handlers(self) -> list[CommandHandler]: ...

    @property
    @abstractmethod
    def broadcasters(self) -> list[Broadcaster]: ...

    @property
    @abstractmethod
    def dictionary(self) -> Dictionary: ...

    @property
    @abstractmethod
    def translations_manager(self) -> TranslationsManager: ...

    @property
    @abstractmethod
    def monitored_channels_changed(self) -> asyncio.Event: ...

    @property
    @abstractmethod
    def overlay_event_queues(self) -> dict[UUID, asyncio.Queue[OverlayEvent]]:
        """Per-client queues for the connected overlays (soundboard clips, TTS audio and the mixer settings)."""

    @property
    @abstractmethod
    def soundboard_state_event_queues(self) -> dict[UUID, asyncio.Queue[SoundboardStateEvent]]:
        """
        Per-client queues for admin listeners (SSE), notified whenever
        `is_soundboard_enabled` changes, regardless of whether the change came from a
        chat command or the admin web interface.
        """

    @final
    def lookup_command(self, string: str) -> Optional[CommandHandler]:
        """
        Performs a lookup for the given string in the command handlers using their internal
        regular expressions. Returns the first `CommandHandler` object whose regex matches
        (full match) the given string, or `None` if no match is found.
        """
        normalized_command: Final = string.removeprefix("!").lower()
        # Parse the incoming command as a literal pattern (once) so that non-regex
        # handlers can be matched with a cheap pattern-equality check instead of a
        # full FSM traversal.  `parse_regular_expression()` caches its results, so
        # repeated invocations for the same trigger string are essentially free.
        incoming: Final = parse_regular_expression(re.escape(normalized_command))

        for handler in self.command_handlers:
            if handler.is_regular_expression:
                if handler.regular_expression.matches(normalized_command):
                    return handler
            else:
                if incoming == handler.regular_expression:
                    return handler
        return None

    @final
    async def enqueue_soundboard_clip_url(
        self,
        clip_url: str,
        volume: float,
        sound_kind: SoundKind = SoundKind.SOUNDBOARD,
    ) -> None:
        """Plays a clip on the overlay on the layer `sound_kind` is routed to (unless the soundboard is off). A video
        shows where its clip's placement says (#432)."""
        if not self.is_soundboard_enabled:
            return
        await self.play_clip_on_overlay(clip_url, volume, sound_kind)

    @final
    async def play_clip_on_overlay(
        self,
        clip_url: str,
        volume: float,
        sound_kind: SoundKind = SoundKind.SOUNDBOARD,
    ) -> None:
        """Plays a clip on the overlay, also while the soundboard is off (the admin's "Play on stream", #457). A video
        shows where its clip's placement says, with its random values drawn for this play."""
        # Local import to avoid circular dependency at module level
        from chatbot2k.models.soundboard_event import SoundboardEvent

        placement: Final = self.database.get_clip_placement(
            PurePosixPath(clip_url).name, is_entrance_sound=sound_kind == SoundKind.ENTRANCE_SOUND
        )
        await self.publish_overlay_event(
            SoundboardEvent(clip_url=clip_url, volume=volume, sound_kind=sound_kind, placement=pick_of(placement))
        )

    @final
    async def publish_overlay_event(self, event: OverlayEvent) -> None:
        """Sends the event to every connected overlay."""
        for queue in self.overlay_event_queues.values():
            await queue.put(event)

    @property
    @abstractmethod
    def tts_player(self) -> TtsPlayer:
        """Reads texts out on the overlay. Internal for now: there is no public interface yet."""

    @property
    @abstractmethod
    def tts_audio_store(self) -> TtsAudioStore:
        """Synthesized audio the overlay can fetch from `/overlay/tts/<id>.wav`."""

    @property
    @abstractmethod
    def review_board(self) -> ReviewBoard:
        """Passes moderators' decisions about uncertain texts on to the redemptions that wait for them."""

    @property
    @abstractmethod
    def lanes(self) -> LaneManager:
        """The lanes of the scripts (#342): what runs and what waits in them."""

    @property
    @abstractmethod
    def chat_waits(self) -> ChatWaits:
        """The runs of new-language scripts that wait for chat messages (`chat.wait`, `chat.collect`)."""

    @property
    @abstractmethod
    def script_signals(self) -> Signals:
        """The signals of new-language scripts (`signal.send`, `signal.wait`) for every live run."""

    @property
    @abstractmethod
    def live_stores(self) -> LiveStores:
        """The stores of new-language scripts: one live copy of each, shared by all runs, saved on every write."""

    @property
    @abstractmethod
    def v3_scripts(self) -> CompiledScripts:
        """The compiled forms of the saved new-language scripts, cached in memory (`chatbot2k.script_versions`)."""

    @property
    @abstractmethod
    def redemption_changes(self) -> ChangeSignal:
        """Notified whenever a channel point redemption is recorded, changes or is deleted (for the live lists)."""

    @property
    @abstractmethod
    def twitch_event_changes(self) -> ChangeSignal:
        """Notified whenever a Twitch event is recorded in the event log or deleted from it (for the live list)."""

    @property
    @abstractmethod
    def meter_relay(self) -> MeterRelay:
        """The level meters of the mixer, from the overlay to the admin pages (#385)."""

    @property
    @abstractmethod
    def stage(self) -> StageHub:
        """The connected overlays (which are previews, what they render with) (#346)."""

    @property
    @abstractmethod
    def twitch_events(self) -> TwitchEventDispatcher:
        """The Twitch events of the broadcaster's channel (follows, subs, cheers, raids, ...): subscribe to react."""

    @property
    @abstractmethod
    def chat_activity(self) -> ChatActivity:
        """How many chat messages the viewers send (#366): for the scripts, the stream summary and the privacy page."""

    @property
    @abstractmethod
    def user_attributes(self) -> UserAttributes:
        """What the permission system can ask about a user (#505): Twitch and Discord attributes, with their caches."""

    @property
    @abstractmethod
    def roles(self) -> RoleService:
        """The roles of the permission system (#505): who may use which command, and who holds which permission."""

    @property
    @abstractmethod
    def channel_connection(self) -> ChannelConnectionManager:
        """The broadcaster's Twitch channel, connected to the bot's app (for channel point rewards)."""

    @property
    @abstractmethod
    def event_script_handler(self) -> Optional[EventScriptHandler]:
        """Runs the event scripts (e.g. to replay an event, #343). `None` until the bot's main loop has set it (see
        `chatbot2k.core`)."""

    @event_script_handler.setter
    @abstractmethod
    def event_script_handler(self, value: Optional[EventScriptHandler]) -> None: ...

    @property
    @abstractmethod
    def is_soundboard_enabled(self) -> bool: ...

    @is_soundboard_enabled.setter
    @abstractmethod
    def is_soundboard_enabled(self, value: bool) -> None: ...

    @property
    @abstractmethod
    def entrance_sound_handler(self) -> EntranceSoundHandler: ...

    @property
    @abstractmethod
    def automatic_shoutout_handler(self) -> AutomaticShoutoutHandler: ...

    @property
    @abstractmethod
    def command_queue(self) -> asyncio.Queue[Command]:
        """Queue of commands to allow communication between otherwise unrelated components."""

    @abstractmethod
    def reload_command_handlers(self) -> None:
        """Reload all command handlers from the database."""

    @abstractmethod
    async def reload_broadcasters(self) -> None:
        """Reload all broadcasters from the database."""

    @final
    def shut_down(self) -> None:
        self.is_shutting_down.set()

    @property
    @abstractmethod
    def is_shutting_down(self) -> asyncio.Event: ...
