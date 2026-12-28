from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING
from typing import Final
from typing import Optional
from typing import final
from typing import override
from uuid import UUID

from chatbot2k.app_state import AppState
from chatbot2k.automatic_shoutouts import AutomaticShoutoutHandler
from chatbot2k.broadcasters.broadcaster import Broadcaster
from chatbot2k.broadcasters.parser import parse_broadcasters
from chatbot2k.channel_connection import ChannelConnectionManager
from chatbot2k.channel_connection import LiveTwitchOAuth
from chatbot2k.chat_activity import ChatActivity
from chatbot2k.command_handlers.command_handler import CommandHandler
from chatbot2k.command_handlers.command_management_command import CommandManagementCommand
from chatbot2k.command_handlers.dictionary_handler import DictionaryHandler
from chatbot2k.command_handlers.giveaway_enter_handler import GiveawayEnterCommand
from chatbot2k.command_handlers.giveaway_handler import GiveawayCommand
from chatbot2k.command_handlers.loader import load_commands
from chatbot2k.command_handlers.quote_handler import QuoteHandler
from chatbot2k.command_handlers.soundboard_handlers import SoundboardHandler
from chatbot2k.command_handlers.tts_handler import TtsHandler
from chatbot2k.config import Config
from chatbot2k.database.engine import Database
from chatbot2k.dictionary import Dictionary
from chatbot2k.entrance_sounds import EntranceSoundHandler
from chatbot2k.lanes import LaneManager
from chatbot2k.lanes import lane_limits_of
from chatbot2k.meters import MeterRelay
from chatbot2k.models.overlay_event import OverlayEvent
from chatbot2k.models.soundboard_state_event import SoundboardStateEvent
from chatbot2k.moderation.reviews import ReviewBoard
from chatbot2k.quotes import QuoteDisplayState
from chatbot2k.roles.service import RoleService
from chatbot2k.roles.setup import apply_clip_review_setting
from chatbot2k.roles.setup import apply_discord_moderator_role
from chatbot2k.roles.setup import apply_quote_submitters_setting
from chatbot2k.scripting.compiled_scripts import CompiledScripts
from chatbot2k.scripting.runtime.chat_waits import ChatWaits
from chatbot2k.scripting.runtime.signals import Signals
from chatbot2k.scripting.stores import LiveStores
from chatbot2k.stage.hub import StageHub
from chatbot2k.translations_manager import TranslationsManager
from chatbot2k.tts.audio_store import TtsAudioStore
from chatbot2k.tts.engine import SupertonicEngine
from chatbot2k.tts.language_detection import LinguaLanguageDetector
from chatbot2k.tts.player import TtsPlayer
from chatbot2k.tts.state import is_tts_enabled
from chatbot2k.tts.types import TtsLanguage
from chatbot2k.twitch_events.dispatcher import TwitchEventDispatcher
from chatbot2k.types.commands import Command
from chatbot2k.types.commands import ReloadBroadcastersCommand
from chatbot2k.user_attributes.attributes import UserAttributes
from chatbot2k.user_attributes.sources import LiveDiscordMembers
from chatbot2k.user_attributes.sources import LiveHelix
from chatbot2k.utils.changes import ChangeSignal

if TYPE_CHECKING:
    from chatbot2k.event_scripts import EventScriptHandler


@final
class Globals(AppState):
    def __init__(self) -> None:
        self._is_soundboard_enabled = True
        self._event_script_handler: Optional[EventScriptHandler] = None
        self._config: Final = Config()
        self._database: Final = Database(self.config.database_file, echo=False)
        self._monitored_channels_changed: Final = asyncio.Event()
        self._overlay_event_queues: Final[dict[UUID, asyncio.Queue[OverlayEvent]]] = {}
        self._soundboard_state_event_queues: Final[dict[UUID, asyncio.Queue[SoundboardStateEvent]]] = {}
        # What `!quote` remembers (the last random quote, the cooldown), kept when the command handlers are reloaded.
        self._quote_display_state: Final = QuoteDisplayState()
        self._command_handlers = self._reload_command_handlers()
        self._broadcasters: Final = Globals._load_broadcasters(self)
        self._dictionary: Final = Globals._load_dictionary(self.database)
        self._translations_manager: Final = TranslationsManager(self.database)
        self._entrance_sound_handler: Final = EntranceSoundHandler(self)
        self._automatic_shoutout_handler: Final = AutomaticShoutoutHandler(self)
        self._command_queue: Final = asyncio.Queue[Command]()
        self._is_shutting_down: Final = asyncio.Event()
        self._review_board: Final = ReviewBoard()
        self._lanes: Final = LaneManager(lambda lane: lane_limits_of(self.database, lane))
        self._redemption_changes: Final = ChangeSignal()
        self._twitch_event_changes: Final = ChangeSignal()
        self._meter_relay: Final = MeterRelay()
        self._stage: Final = StageHub()
        self._twitch_events: Final = TwitchEventDispatcher()
        self._chat_activity: Final = ChatActivity(database=self._database)
        self._user_attributes: Final = UserAttributes(
            database=self._database,
            chat_activity=self._chat_activity,
            helix=LiveHelix(self),
            discord_members=LiveDiscordMembers(self),
        )
        apply_discord_moderator_role(self._database, self._config.discord_moderator_role_id)
        apply_clip_review_setting(self._database)
        apply_quote_submitters_setting(self._database)
        self._roles: Final = RoleService(
            database=self._database, attributes=self._user_attributes, channel=self._config.twitch_channel
        )
        self._chat_waits: Final = ChatWaits()
        self._script_signals: Final = Signals()
        self._live_stores: Final = LiveStores(self._database)
        self._v3_scripts: Final = CompiledScripts(roles=lambda: self._roles.roles)
        self._tts_audio_store: Final = TtsAudioStore()
        self._tts_player: Final = TtsPlayer(
            engine=SupertonicEngine(self.config.data_root_path / "tts" / "supertonic-3"),
            # Lingua only falls back to the default for texts without any letters, e.g. "1337".
            language_detector=LinguaLanguageDetector(default_language=TtsLanguage.GERMAN),
            audio_store=self._tts_audio_store,
            publish=self.publish_overlay_event,
            # Turned off by a moderator before the bot restarted: stays off.
            enabled=is_tts_enabled(self.database),
        )
        redirect_uri: Final = self.config.twitch_channel_connection_redirect_uri
        self._channel_connection: Final = ChannelConnectionManager(
            database=self.database,
            oauth=(
                None
                if redirect_uri is None
                else LiveTwitchOAuth(
                    client_id=self.config.twitch_client_id,
                    client_secret=self.config.twitch_client_secret,
                    redirect_uri=redirect_uri,
                )
            ),
            channel=self.config.twitch_channel,
            client_id=self.config.twitch_client_id,
            client_secret=self.config.twitch_client_secret,
        )

    @property
    @override
    def config(self) -> Config:
        return self._config

    @property
    @override
    def database(self) -> Database:
        return self._database

    @property
    @override
    def command_handlers(self) -> list[CommandHandler]:
        return self._command_handlers

    @property
    @override
    def broadcasters(self) -> list[Broadcaster]:
        return self._broadcasters

    @property
    @override
    def dictionary(self) -> Dictionary:
        return self._dictionary

    @property
    @override
    def translations_manager(self) -> TranslationsManager:
        return self._translations_manager

    @property
    @override
    def monitored_channels_changed(self) -> asyncio.Event:
        return self._monitored_channels_changed

    @property
    @override
    def overlay_event_queues(self) -> dict[UUID, asyncio.Queue[OverlayEvent]]:
        return self._overlay_event_queues

    @property
    @override
    def soundboard_state_event_queues(self) -> dict[UUID, asyncio.Queue[SoundboardStateEvent]]:
        return self._soundboard_state_event_queues

    @property
    @override
    def review_board(self) -> ReviewBoard:
        return self._review_board

    @property
    @override
    def lanes(self) -> LaneManager:
        return self._lanes

    @property
    @override
    def chat_waits(self) -> ChatWaits:
        return self._chat_waits

    @property
    @override
    def script_signals(self) -> Signals:
        return self._script_signals

    @property
    @override
    def live_stores(self) -> LiveStores:
        return self._live_stores

    @property
    @override
    def v3_scripts(self) -> CompiledScripts:
        return self._v3_scripts

    @property
    @override
    def redemption_changes(self) -> ChangeSignal:
        return self._redemption_changes

    @property
    @override
    def twitch_event_changes(self) -> ChangeSignal:
        return self._twitch_event_changes

    @property
    @override
    def meter_relay(self) -> MeterRelay:
        return self._meter_relay

    @property
    @override
    def stage(self) -> StageHub:
        return self._stage

    @property
    @override
    def twitch_events(self) -> TwitchEventDispatcher:
        return self._twitch_events

    @property
    @override
    def chat_activity(self) -> ChatActivity:
        return self._chat_activity

    @property
    @override
    def user_attributes(self) -> UserAttributes:
        return self._user_attributes

    @property
    @override
    def roles(self) -> RoleService:
        return self._roles

    @property
    @override
    def event_script_handler(self) -> Optional[EventScriptHandler]:
        return self._event_script_handler

    @event_script_handler.setter
    @override
    def event_script_handler(self, value: Optional[EventScriptHandler]) -> None:
        self._event_script_handler = value

    @property
    @override
    def is_soundboard_enabled(self) -> bool:
        return self._is_soundboard_enabled

    @is_soundboard_enabled.setter
    @override
    def is_soundboard_enabled(self, value: bool) -> None:
        if value == self._is_soundboard_enabled:
            return
        self._is_soundboard_enabled = value
        event: Final = SoundboardStateEvent(is_enabled=value)
        for queue in self._soundboard_state_event_queues.values():
            queue.put_nowait(event)

    @property
    @override
    def entrance_sound_handler(self) -> EntranceSoundHandler:
        return self._entrance_sound_handler

    @property
    @override
    def automatic_shoutout_handler(self) -> AutomaticShoutoutHandler:
        return self._automatic_shoutout_handler

    @property
    @override
    def tts_player(self) -> TtsPlayer:
        return self._tts_player

    @property
    @override
    def tts_audio_store(self) -> TtsAudioStore:
        return self._tts_audio_store

    @property
    @override
    def channel_connection(self) -> ChannelConnectionManager:
        return self._channel_connection

    @property
    @override
    def command_queue(self) -> asyncio.Queue[Command]:
        return self._command_queue

    @override
    def reload_command_handlers(self) -> None:
        """Reload all command handlers from the database, with the audiences (a removed command's audience is gone)."""
        self._roles.reload_settings()
        self._command_handlers.clear()
        self._command_handlers.extend(self._reload_command_handlers())

    @override
    async def reload_broadcasters(self) -> None:
        """
        Reload all broadcasters from the database and send a command into
        the command queue that triggers reloading inside the main loop.
        """
        self._broadcasters.clear()
        self._broadcasters.extend(self._load_broadcasters(self))
        await self._command_queue.put(ReloadBroadcastersCommand())

    @property
    @override
    def is_shutting_down(self) -> asyncio.Event:
        return self._is_shutting_down

    def _reload_command_handlers(self) -> list[CommandHandler]:
        command_handlers: Final = load_commands(self)
        command_handlers.append(CommandManagementCommand(self))
        command_handlers.append(GiveawayCommand(self))
        command_handlers.append(GiveawayEnterCommand(self))
        command_handlers.append(DictionaryHandler(self))
        command_handlers.append(SoundboardHandler(self))
        command_handlers.append(TtsHandler(self))
        command_handlers.append(QuoteHandler(self, display_state=self._quote_display_state))
        return command_handlers

    @staticmethod
    def _load_broadcasters(app_state: AppState) -> list[Broadcaster]:
        return parse_broadcasters(app_state)

    @staticmethod
    def _load_dictionary(database: Database) -> Dictionary:
        return Dictionary(database)
