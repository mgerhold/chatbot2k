"""A minimal `AppState` for tests (`_MockAppState`, `_app_state()`): the config, a temporary database, the review
board, the lanes, the stage and the state of the scripting language; everything else raises `NotImplementedError`."""

import asyncio
import tempfile
from pathlib import Path
from typing import Final
from typing import Optional
from typing import override
from uuid import UUID

from sqlmodel import SQLModel

from chatbot2k.app_state import AppState
from chatbot2k.automatic_shoutouts import AutomaticShoutoutHandler
from chatbot2k.broadcasters.broadcaster import Broadcaster
from chatbot2k.channel_connection import ChannelConnectionManager
from chatbot2k.chat_activity import ChatActivity
from chatbot2k.command_handlers.command_handler import CommandHandler
from chatbot2k.config import Config
from chatbot2k.database.engine import Database
from chatbot2k.dictionary import Dictionary
from chatbot2k.entrance_sounds import EntranceSoundHandler
from chatbot2k.event_scripts import EventScriptHandler
from chatbot2k.lanes import LaneManager
from chatbot2k.meters import MeterRelay
from chatbot2k.models.overlay_event import OverlayEvent
from chatbot2k.models.soundboard_state_event import SoundboardStateEvent
from chatbot2k.moderation.reviews import ReviewBoard
from chatbot2k.roles.service import RoleService
from chatbot2k.scripting.compiled_scripts import CompiledScripts
from chatbot2k.scripting.runtime.chat_waits import ChatWaits
from chatbot2k.scripting.runtime.signals import Signals
from chatbot2k.scripting.stores import LiveStores
from chatbot2k.stage.hub import StageHub
from chatbot2k.translations_manager import TranslationsManager
from chatbot2k.tts.audio_store import TtsAudioStore
from chatbot2k.tts.player import TtsPlayer
from chatbot2k.twitch_events.dispatcher import TwitchEventDispatcher
from chatbot2k.types.commands import Command
from chatbot2k.user_attributes.attributes import UserAttributes
from chatbot2k.utils.changes import ChangeSignal


class _MockAppState(AppState):
    def __init__(self, database: Optional[Database] = None, tts_player: Optional[TtsPlayer] = None) -> None:
        self._config: Final = Config()
        self._database = database
        self._tts_player: Final = tts_player
        self._review_board: Final = ReviewBoard()
        self._lanes: Final = LaneManager()
        self._chat_waits: Final = ChatWaits()
        self._script_signals: Final = Signals()
        self._live_stores: Optional[LiveStores] = None
        self._v3_scripts: Final = CompiledScripts()
        self._stage: Final = StageHub()
        self._overlay_event_queues: Final[dict[UUID, asyncio.Queue[OverlayEvent]]] = {}

    @property
    @override
    def config(self) -> Config:
        return self._config

    @property
    @override
    def database(self) -> Database:
        """An empty database (e.g. without blocked terms) unless the test passes one."""
        if self._database is None:
            self._database = Database(Path(tempfile.mkdtemp()) / "test.db")
            SQLModel.metadata.create_all(self._database._engine)  # type: ignore[reportPrivateUsage]
        return self._database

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
        if self._live_stores is None:
            self._live_stores = LiveStores(self.database)
        return self._live_stores

    @property
    @override
    def v3_scripts(self) -> CompiledScripts:
        return self._v3_scripts

    @property
    @override
    def redemption_changes(self) -> ChangeSignal:
        raise NotImplementedError

    @property
    @override
    def twitch_event_changes(self) -> ChangeSignal:
        raise NotImplementedError

    @property
    @override
    def meter_relay(self) -> MeterRelay:
        raise NotImplementedError

    @property
    @override
    def stage(self) -> StageHub:
        return self._stage

    @property
    @override
    def command_handlers(self) -> list[CommandHandler]:
        raise NotImplementedError

    @property
    @override
    def broadcasters(self) -> list[Broadcaster]:
        raise NotImplementedError

    @property
    @override
    def dictionary(self) -> Dictionary:
        raise NotImplementedError

    @property
    @override
    def translations_manager(self) -> TranslationsManager:
        """The translations in the database (the test has to add them)."""
        return TranslationsManager(self.database)

    @property
    @override
    def monitored_channels_changed(self) -> asyncio.Event:
        raise NotImplementedError

    @property
    @override
    def overlay_event_queues(self) -> dict[UUID, asyncio.Queue[OverlayEvent]]:
        return self._overlay_event_queues

    @property
    @override
    def tts_player(self) -> TtsPlayer:
        if self._tts_player is None:
            raise NotImplementedError
        return self._tts_player

    @property
    @override
    def channel_connection(self) -> ChannelConnectionManager:
        raise NotImplementedError

    @property
    @override
    def twitch_events(self) -> TwitchEventDispatcher:
        raise NotImplementedError

    @property
    @override
    def chat_activity(self) -> ChatActivity:
        raise NotImplementedError

    @property
    @override
    def user_attributes(self) -> UserAttributes:
        raise NotImplementedError

    @property
    @override
    def roles(self) -> RoleService:
        raise NotImplementedError

    @property
    @override
    def tts_audio_store(self) -> TtsAudioStore:
        raise NotImplementedError

    @property
    @override
    def soundboard_state_event_queues(self) -> dict[UUID, asyncio.Queue[SoundboardStateEvent]]:
        raise NotImplementedError

    @property
    @override
    def event_script_handler(self) -> Optional[EventScriptHandler]:
        return None

    @event_script_handler.setter
    @override
    def event_script_handler(self, value: Optional[EventScriptHandler]) -> None:
        raise NotImplementedError

    @property
    @override
    def is_soundboard_enabled(self) -> bool:
        raise NotImplementedError

    @is_soundboard_enabled.setter
    @override
    def is_soundboard_enabled(self, value: bool) -> None:
        raise NotImplementedError

    @property
    @override
    def entrance_sound_handler(self) -> EntranceSoundHandler:
        raise NotImplementedError

    @property
    @override
    def automatic_shoutout_handler(self) -> AutomaticShoutoutHandler:
        raise NotImplementedError

    @property
    @override
    def command_queue(self) -> asyncio.Queue[Command]:
        raise NotImplementedError

    @override
    def reload_command_handlers(self) -> None:
        raise NotImplementedError

    @override
    async def reload_broadcasters(self) -> None:
        raise NotImplementedError

    @property
    @override
    def is_shutting_down(self) -> asyncio.Event:
        raise NotImplementedError

    def _on_commands_changed(self) -> None:
        raise NotImplementedError

    def _reload_command_handlers(self) -> dict[str, CommandHandler]:
        raise NotImplementedError

    @staticmethod
    def _load_broadcasters(app_state: AppState) -> list[Broadcaster]:
        raise NotImplementedError

    @staticmethod
    def _load_dictionary(database: Database) -> Dictionary:
        raise NotImplementedError


def _app_state(  # pyright: ignore[reportUnusedFunction]  (used by other tests)
    database: Optional[Database] = None, tts_player: Optional[TtsPlayer] = None
) -> AppState:
    return _MockAppState(database, tts_player)
