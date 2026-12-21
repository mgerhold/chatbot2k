from collections.abc import Generator
from collections.abc import Iterable
from contextlib import contextmanager
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from enum import Enum
from enum import auto
from pathlib import Path
from typing import Final
from typing import Literal
from typing import NamedTuple
from typing import Optional
from typing import final

from sqlalchemy import delete
from sqlalchemy import event
from sqlalchemy import func
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.pool.base import ConnectionPoolEntry
from sqlalchemy.sql.operators import is_
from sqlmodel import Session
from sqlmodel import col
from sqlmodel import create_engine
from sqlmodel import desc
from sqlmodel import select

from chatbot2k.database.tables import AccountLink
from chatbot2k.database.tables import AutomaticShoutout
from chatbot2k.database.tables import Broadcast
from chatbot2k.database.tables import CachedSourceCode
from chatbot2k.database.tables import ConfigurationSetting
from chatbot2k.database.tables import Constant
from chatbot2k.database.tables import DictionaryEntry
from chatbot2k.database.tables import DiscordLogin
from chatbot2k.database.tables import EmailVerificationToken
from chatbot2k.database.tables import EntranceSound
from chatbot2k.database.tables import LiveNotificationChannel
from chatbot2k.database.tables import MixerChannelSetting
from chatbot2k.database.tables import ModerationTerm
from chatbot2k.database.tables import ModeratorActivity
from chatbot2k.database.tables import Notification
from chatbot2k.database.tables import Parameter
from chatbot2k.database.tables import ParameterizedCommand
from chatbot2k.database.tables import PendingSoundboardClip
from chatbot2k.database.tables import RaidEventAction
from chatbot2k.database.tables import ReceivedTwitchMessage
from chatbot2k.database.tables import RewardRedemption
from chatbot2k.database.tables import RewardScript
from chatbot2k.database.tables import RewardScriptStore
from chatbot2k.database.tables import Script
from chatbot2k.database.tables import ScriptStore
from chatbot2k.database.tables import SoundboardCommand
from chatbot2k.database.tables import StaticCommand
from chatbot2k.database.tables import Translation
from chatbot2k.database.tables import TwitchChannelConnection
from chatbot2k.database.tables import TwitchTokenSet
from chatbot2k.database.tables import UserProfile
from chatbot2k.models.parameterized_command import ParameterizedCommand as ParameterizedCommandModel
from chatbot2k.translation_key import TranslationKey
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind


@final
class ScriptStoreData(NamedTuple):
    """Data for a script store to be added to the database."""

    store_name: str
    store_json: str
    value_json: str


def create_database_url(sqlite_db_path: Path) -> str:
    return f"sqlite:///{sqlite_db_path}"


@final
class TwitchUserVariants(Enum):
    ALL_USERS = auto()


@final
class Database:
    def __init__(self, sqlite_db_path: Path, *, echo: bool = False) -> None:
        url: Final = create_database_url(sqlite_db_path)
        self._engine: Final = create_engine(url, echo=echo)

        # Ensure SQLite enforces ON DELETE CASCADE at the DB level
        if url.startswith("sqlite"):

            @event.listens_for(self._engine, "connect")
            def _set_sqlite_pragma(dbapi_connection: DBAPIConnection, _: ConnectionPoolEntry) -> None:  # type: ignore[reportUnusedFunction]
                cursor: Final = dbapi_connection.cursor()
                try:
                    cursor.execute("PRAGMA foreign_keys=ON")
                finally:
                    cursor.close()

    @contextmanager
    def _session(self) -> Generator[Session]:
        with Session(self._engine) as session:
            yield session

    def store_configuration_setting(self, kind: ConfigurationSettingKind, value: str) -> None:
        key: Final = kind.value
        with self._session() as s:
            object_ = s.get(ConfigurationSetting, key)
            if object_ is None:
                object_ = ConfigurationSetting(key=key, value=value)
            else:
                object_.value = value
            s.add(object_)
            s.commit()

    def retrieve_configuration_setting(self, kind: ConfigurationSettingKind) -> Optional[str]:
        key: Final = kind.value
        with self._session() as s:
            object_ = s.get(ConfigurationSetting, key)
            if object_ is None:
                return None
            return object_.value

    def retrieve_configuration_setting_or_default[T](self, kind: ConfigurationSettingKind, default: T) -> str | T:
        result: Final = self.retrieve_configuration_setting(kind)
        return default if result is None else result

    def retrieve_configuration_setting_or_raise(self, kind: ConfigurationSettingKind) -> str:
        result: Final = self.retrieve_configuration_setting(kind)
        if result is None:
            raise KeyError(f"Configuration setting '{kind.value}' not found")
        return result

    def add_static_command(self, *, name: str, response: str) -> StaticCommand:
        with self._session() as s:
            existing = s.get(StaticCommand, name)
            if existing:
                raise ValueError(f"StaticCommand '{name}' already exists")
            obj = StaticCommand(name=name, response=response)
            s.add(obj)
            s.commit()
            s.refresh(obj)
            return obj

    def remove_static_command(self, *, name: str) -> None:
        with self._session() as s:
            obj = s.get(StaticCommand, name)
            if not obj:
                raise KeyError(f"StaticCommand '{name}' not found")
            s.delete(obj)
            s.commit()

    def get_static_commands(self) -> list[StaticCommand]:
        with self._session() as s:
            return list(s.exec(select(StaticCommand)).all())

    def add_parameterized_command(
        self,
        *,
        name: str,
        response: str,
        parameters: Iterable[str],
    ) -> ParameterizedCommand:
        with self._session() as s:
            if s.get(ParameterizedCommand, name):
                raise ValueError(f"ParameterizedCommand '{name}' already exists")

            cmd = ParameterizedCommand(name=name, response=response)
            seen: set[str] = set()
            for p in parameters:
                p = p.strip()
                if not p or p in seen:
                    continue
                seen.add(p)
                cmd.parameters.append(Parameter(command_name=name, name=p))

            s.add(cmd)
            s.commit()
            s.refresh(cmd)
            return cmd

    def remove_parameterized_command(self, *, name: str) -> None:
        with self._session() as s:
            cmd = s.get(ParameterizedCommand, name)
            if not cmd:
                raise KeyError(f"ParameterizedCommand '{name}' not found")
            s.delete(cmd)  # ORM delete -> cascades delete-orphan
            s.commit()

    def get_parameterized_commands(self) -> list[ParameterizedCommandModel]:
        with self._session() as s:
            return [
                ParameterizedCommandModel(
                    name=command.name,
                    response=command.response,
                    parameters=[parameter.name for parameter in command.parameters],
                )
                for command in s.exec(select(ParameterizedCommand)).all()
            ]

    def add_soundboard_command(
        self,
        *,
        name: str,
        filename: str,
        uploader_twitch_id: Optional[str],
        uploader_twitch_login: Optional[str],
        uploader_twitch_display_name: Optional[str],
    ) -> SoundboardCommand:
        with self._session() as s:
            if s.get(SoundboardCommand, name):
                raise ValueError(f"SoundboardCommand '{name}' already exists")
            obj = SoundboardCommand(
                name=name,
                filename=filename,
                uploader_twitch_id=uploader_twitch_id,
                uploader_twitch_login=uploader_twitch_login,
                uploader_twitch_display_name=uploader_twitch_display_name,
            )
            s.add(obj)
            s.commit()
            s.refresh(obj)
            return obj

    def remove_command_case_insensitive(self, *, name: str) -> bool:
        with self._session() as s:
            # Handle regular commands (`StaticCommand`, `ParameterizedCommand`, `SoundboardCommand`).
            for command_type in (StaticCommand, ParameterizedCommand, SoundboardCommand):
                obj = s.exec(select(command_type).where(func.lower(command_type.name) == name.lower())).one_or_none()
                if obj is not None:
                    s.delete(obj)
                    s.commit()
                    return True

            # Handle Script commands (use `command` field instead of `name`).
            script_object: Final = s.exec(
                select(Script).where(func.lower(Script.command) == name.lower())
            ).one_or_none()
            if script_object is not None:
                s.delete(script_object)
                s.commit()
                return True

            return False

    def remove_soundboard_command(self, *, name: str) -> None:
        with self._session() as s:
            obj = s.get(SoundboardCommand, name)
            if obj is None:
                raise KeyError(f"SoundboardCommand '{name}' not found")
            s.delete(obj)
            s.commit()

    def get_soundboard_commands(self) -> list[SoundboardCommand]:
        with self._session() as s:
            return list(s.exec(select(SoundboardCommand)).all())

    def get_soundboard_commands_by_uploader(self, *, twitch_user_id: str) -> list[SoundboardCommand]:
        """Get the soundboard commands that name the given Twitch user as their uploader."""
        with self._session() as s:
            return list(
                s.exec(
                    select(SoundboardCommand)
                    .where(SoundboardCommand.uploader_twitch_id == twitch_user_id)
                    .order_by(col(SoundboardCommand.name))
                ).all()
            )

    def remove_uploader_from_soundboard_commands(self, *, twitch_user_id: str, name: Optional[str] = None) -> list[str]:
        """Remove the uploader info of the given Twitch user from their soundboard commands (only from the command
        `name`, if given). The commands themselves are kept. Returns the names of the changed commands."""
        with self._session() as s:
            statement = select(SoundboardCommand).where(SoundboardCommand.uploader_twitch_id == twitch_user_id)
            if name is not None:
                statement = statement.where(SoundboardCommand.name == name)
            commands: Final = s.exec(statement).all()
            for command in commands:
                command.uploader_twitch_id = None
                command.uploader_twitch_login = None
                command.uploader_twitch_display_name = None
                s.add(command)
            s.commit()
            return sorted(command.name for command in commands)

    def update_soundboard_command_name(self, *, old_name: str, new_name: str) -> None:
        """Update the name of a soundboard command."""
        with self._session() as s:
            # Check if new name already exists (case-insensitive).
            existing_with_new_name = s.exec(
                select(SoundboardCommand).where(func.lower(SoundboardCommand.name) == new_name.lower())
            ).one_or_none()
            if existing_with_new_name is not None and existing_with_new_name.name != old_name:
                raise ValueError(f"SoundboardCommand '{new_name}' already exists")

            # Get the command to update
            obj = s.get(SoundboardCommand, old_name)
            if obj is None:
                raise KeyError(f"SoundboardCommand '{old_name}' not found")

            # Update the name
            obj.name = new_name
            s.add(obj)
            s.commit()

    def update_soundboard_command_volume(self, *, name: str, volume: float) -> None:
        """Update the volume of a soundboard command."""
        if volume < 0.0 or volume > 1.0:
            raise ValueError("Volume must be between 0.0 and 1.0")

        with self._session() as s:
            obj: Final = s.exec(
                select(SoundboardCommand).where(func.lower(SoundboardCommand.name) == name.lower())
            ).one_or_none()
            if obj is None:
                raise KeyError(f"SoundboardCommand '{name}' not found")

            obj.volume = volume
            s.add(obj)
            s.commit()

    def add_broadcast(
        self,
        *,
        interval_seconds: int,
        message: str,
        alias_command: Optional[str] = None,
    ) -> Broadcast:
        with self._session() as s:
            obj = Broadcast(
                interval_seconds=interval_seconds,
                message=message,
                alias_command=alias_command,
            )
            s.add(obj)
            s.commit()
            s.refresh(obj)
            return obj

    def remove_broadcast(self, *, id_: int) -> None:
        with self._session() as s:
            obj = s.get(Broadcast, id_)
            if not obj:
                raise KeyError(f"Broadcast id {id_} not found")
            s.delete(obj)
            s.commit()

    def update_broadcast(
        self,
        *,
        id_: int,
        interval_seconds: int,
        message: str,
        alias_command: Optional[str],
    ) -> None:
        """Update an existing broadcast."""
        with self._session() as s:
            broadcast = s.get(Broadcast, id_)
            if broadcast is None:
                raise KeyError(f"Broadcast with id {id_} not found")
            broadcast.interval_seconds = interval_seconds
            broadcast.message = message
            broadcast.alias_command = alias_command
            s.add(broadcast)
            s.commit()

    def get_broadcasts(self) -> list[Broadcast]:
        with self._session() as s:
            return list(s.exec(select(Broadcast)).all())

    def add_constant(self, *, name: str, text: str) -> Constant:
        with self._session() as s:
            if s.get(Constant, name):
                raise ValueError(f"Constant '{name}' already exists")
            obj = Constant(name=name, text=text)
            s.add(obj)
            s.commit()
            s.refresh(obj)
            return obj

    def remove_constant(self, *, name: str) -> None:
        with self._session() as s:
            obj = s.get(Constant, name)
            if not obj:
                raise KeyError(f"Constant '{name}' not found")
            s.delete(obj)
            s.commit()

    def get_constants(self) -> list[Constant]:
        with self._session() as s:
            return list(s.exec(select(Constant)).all())

    def add_dictionary_entry(self, *, word: str, explanation: str) -> DictionaryEntry:
        with self._session() as s:
            if s.get(DictionaryEntry, word):
                raise ValueError(f"DictionaryEntry '{word}' already exists")
            obj = DictionaryEntry(word=word, explanation=explanation)
            s.add(obj)
            s.commit()
            s.refresh(obj)
            return obj

    def update_dictionary_entry_case_insensitive(self, *, word: str, new_explanation: str) -> None:
        with self._session() as s:
            obj: Final = s.exec(
                select(DictionaryEntry).where(func.lower(DictionaryEntry.word) == word.lower())
            ).one_or_none()
            if obj is None:
                raise KeyError(f"DictionaryEntry '{word}' not found")
            obj.explanation = new_explanation
            s.add(obj)
            s.commit()

    def remove_dictionary_entry_case_insensitive(self, *, word: str) -> None:
        with self._session() as s:
            obj: Final = s.exec(
                select(DictionaryEntry).where(func.lower(DictionaryEntry.word) == word.lower())
            ).one_or_none()
            if obj is None:
                raise KeyError(f"DictionaryEntry '{word}' not found")
            s.delete(obj)
            s.commit()

    def get_dictionary_entry_case_insensitive(self, *, word: str) -> Optional[DictionaryEntry]:
        with self._session() as s:
            stmt = select(DictionaryEntry).where(func.lower(DictionaryEntry.word) == word.lower())
            return s.exec(stmt).one_or_none()

    def get_dictionary_entries(self) -> list[DictionaryEntry]:
        with self._session() as s:
            return list(s.exec(select(DictionaryEntry)).all())

    def add_translation(self, *, key: TranslationKey, value: str) -> Translation:
        with self._session() as s:
            if s.get(Translation, key):
                raise ValueError(f"Translation '{key}' already exists")
            obj = Translation(key=key, value=value)
            s.add(obj)
            s.commit()
            s.refresh(obj)
            return obj

    def remove_translation(self, *, key: str) -> None:
        with self._session() as s:
            obj = s.get(Translation, key)
            if not obj:
                raise KeyError(f"Translation '{key}' not found")
            s.delete(obj)
            s.commit()

    def get_translations(self) -> list[Translation]:
        with self._session() as s:
            return list(s.exec(select(Translation)).all())

    def add_script(
        self,
        *,
        command: str,
        source_code: str,
        script_json: str,
        stores: list[ScriptStoreData],
    ) -> Script:
        """Add a script command with its stores to the database.

        Args:
            command: Command name (e.g., "!hello-world")
            source_code: Original source code
            script_json: JSON representation of the `Script` Pydantic model
            stores: List of `ScriptStoreData` containing store information

        Returns:
            The created `Script` object
        """
        with self._session() as s:
            existing: Final = s.get(Script, command)
            if existing is not None:
                raise ValueError(f"Script command '{command}' already exists")

            script_object: Final = Script(
                command=command,
                source_code=source_code,
                script_json=script_json,
            )
            s.add(script_object)

            # Add all stores.
            for store_data in stores:
                store_obj = ScriptStore(
                    script_command=command,
                    store_name=store_data.store_name,
                    store_json=store_data.store_json,
                    value_json=store_data.value_json,
                )
                s.add(store_obj)

            s.commit()
            s.refresh(script_object)
            return script_object

    def get_scripts(self) -> list[Script]:
        """Get all script commands from the database."""
        with self._session() as s:
            return list(s.exec(select(Script)).all())

    def get_script(self, command: str) -> Optional[Script]:
        """Get a specific script command by name."""
        with self._session() as s:
            return s.get(Script, command)

    def remove_script(self, command: str) -> bool:
        """Remove a script command and its stores from the database.

        Returns:
            `True` if the script was removed, `False` if it didn't exist
        """
        with self._session() as s:
            script_object: Final = s.get(Script, command)
            if script_object is None:
                return False
            s.delete(script_object)  # CASCADE will delete associated stores
            s.commit()
            return True

    def get_script_store(self, *, script_command: str, store_name: str) -> Optional[ScriptStore]:
        """Get a specific script store by script command and store name."""
        with self._session() as s:
            return s.exec(
                select(ScriptStore).where(
                    ScriptStore.script_command == script_command,
                    ScriptStore.store_name == store_name,
                )
            ).one_or_none()

    def update_script_store_value(self, *, script_command: str, store_name: str, value_json: str) -> None:
        """Update the value of a script store."""
        with self._session() as s:
            store: Final = s.exec(
                select(ScriptStore).where(
                    ScriptStore.script_command == script_command,
                    ScriptStore.store_name == store_name,
                )
            ).one_or_none()

            if store is None:
                raise KeyError(f"ScriptStore '{store_name}' for script '{script_command}' not found")

            store.value_json = value_json
            s.add(store)
            s.commit()

    def add_or_update_twitch_token_set(
        self,
        *,
        user_id: str,
        access_token: str,
        refresh_token: str,
        expires_at: int,
    ) -> None:
        """Add or update a Twitch token set for a user."""
        with self._session() as s:
            token_set = s.get(TwitchTokenSet, user_id)
            if token_set is None:
                token_set = TwitchTokenSet(
                    id=None,
                    user_id=user_id,
                    access_token=access_token,
                    refresh_token=refresh_token,
                    expires_at=expires_at,
                )
            else:
                token_set.access_token = access_token
                token_set.refresh_token = refresh_token
                token_set.expires_at = expires_at

            s.add(token_set)
            s.commit()

    def get_twitch_token_set(self, *, user_id: str) -> Optional[TwitchTokenSet]:
        """Get a Twitch token set for a user."""
        with self._session() as s:
            return s.exec(
                select(TwitchTokenSet)
                .where(TwitchTokenSet.user_id == user_id)
                .order_by(desc(TwitchTokenSet.expires_at))
            ).first()

    def delete_twitch_token_set(self, *, user_id: str) -> None:
        """Delete all token sets for a user."""
        with self._session() as s:
            token_sets: Final = s.exec(select(TwitchTokenSet).where(TwitchTokenSet.user_id == user_id)).all()
            for token_set in token_sets:
                s.delete(token_set)
            s.commit()

    def add_live_notification_channel(
        self,
        *,
        broadcaster_id: str,
        text_template: str,
        target_channel: str,
    ) -> None:
        """Add a live notification channel for a broadcaster."""
        with self._session() as s:
            existing: Final = s.exec(
                select(LiveNotificationChannel).where(
                    LiveNotificationChannel.broadcaster_id == broadcaster_id,
                )
            ).one_or_none()
            if existing is not None:
                msg: Final = f"Live notification channel for broadcaster ID '{broadcaster_id}' already exists."
                raise ValueError(msg)
            live_notification_channel: Final = LiveNotificationChannel(
                broadcaster_id=broadcaster_id,
                text_template=text_template,
                target_channel=target_channel,
            )
            s.add(live_notification_channel)
            s.commit()

    def get_live_notification_channels(self) -> list[LiveNotificationChannel]:
        """Get all live notification channels."""
        with self._session() as s:
            return list(s.exec(select(LiveNotificationChannel)).all())

    def update_live_notification_channel(
        self,
        *,
        id_: int,
        text_template: str,
        target_channel: str,
    ) -> None:
        """Update a live notification channel."""
        with self._session() as s:
            channel: Final = s.exec(
                select(LiveNotificationChannel).where(LiveNotificationChannel.id == id_)
            ).one_or_none()
            if channel is None:
                raise KeyError(f"Live notification channel with id '{id_}' not found")
            channel.text_template = text_template
            channel.target_channel = target_channel
            s.add(channel)
            s.commit()

    def remove_live_notification_channel(self, *, broadcaster_id: str) -> None:
        """Remove a live notification channel for a broadcaster."""
        with self._session() as s:
            live_notification_channel: Final = s.exec(
                select(LiveNotificationChannel).where(
                    LiveNotificationChannel.broadcaster_id == broadcaster_id,
                )
            ).one_or_none()
            if live_notification_channel is None:
                msg: Final = f"Live notification channel for broadcaster ID {broadcaster_id} not found"
                raise KeyError(msg)
            s.delete(live_notification_channel)
            s.commit()

    def get_live_notification_channel_by_broadcaster_id(
        self, *, broadcaster_id: str
    ) -> Optional[LiveNotificationChannel]:
        """Get the live notification channel of a broadcaster, if there is one."""
        with self._session() as s:
            return s.exec(
                select(LiveNotificationChannel).where(LiveNotificationChannel.broadcaster_id == broadcaster_id)
            ).one_or_none()

    def add_pending_soundboard_clip(
        self,
        *,
        name: str,
        filename: str,
        uploader_twitch_id: str,
        uploader_twitch_login: str,
        uploader_twitch_display_name: str,
        may_persist_uploader_info: bool,
    ) -> None:
        """Add a pending soundboard clip."""
        with self._session() as s:
            existing: Final = s.exec(
                select(PendingSoundboardClip).where(func.lower(PendingSoundboardClip.name) == name.lower())
            ).first()
            if existing is not None:
                raise ValueError(f"PendingSoundboardClip '{name}' already exists")
            clip: Final = PendingSoundboardClip(
                name=name,
                filename=filename,
                uploader_twitch_id=uploader_twitch_id,
                uploader_twitch_login=uploader_twitch_login,
                uploader_twitch_display_name=uploader_twitch_display_name,
                may_persist_uploader_info=may_persist_uploader_info,
            )
            s.add(clip)
            s.commit()

    def update_pending_soundboard_clip(
        self,
        *,
        id_: int,
        name: str,
        may_persist_uploader_info: bool,
    ) -> None:
        """Update a pending soundboard clip."""
        with self._session() as s:
            clip: Final = s.get(PendingSoundboardClip, id_)
            if clip is None:
                raise KeyError(f"PendingSoundboardClip with ID {id_} not found")
            clip.name = name
            clip.may_persist_uploader_info = may_persist_uploader_info
            s.add(clip)
            s.commit()

    def remove_pending_soundboard_clip(self, *, id_: int) -> None:
        """Remove a pending soundboard clip by ID."""
        with self._session() as s:
            clip: Final = s.get(PendingSoundboardClip, id_)
            if clip is None:
                raise KeyError(f"PendingSoundboardClip with ID {id_} not found")
            s.delete(clip)
            s.commit()

    def get_number_of_pending_soundboard_clips(self) -> int:
        """Get the number of pending soundboard clips."""
        with self._session() as s:
            return s.exec(select(func.count()).select_from(PendingSoundboardClip)).one()

    def get_all_pending_soundboard_clips(self) -> list[PendingSoundboardClip]:
        """Get all pending soundboard clips."""
        with self._session() as s:
            return list(s.exec(select(PendingSoundboardClip).order_by(PendingSoundboardClip.name)).all())

    def get_pending_soundboard_clips_by_twitch_user_id(self, *, twitch_user_id: str) -> list[PendingSoundboardClip]:
        """Get pending soundboard clips for a specific Twitch user ID."""
        with self._session() as s:
            return list(
                s.exec(
                    select(PendingSoundboardClip)
                    .where(PendingSoundboardClip.uploader_twitch_id == twitch_user_id)
                    .order_by(PendingSoundboardClip.name)
                ).all()
            )

    def add_entrance_sound(
        self,
        *,
        twitch_user_id: str,
        filename: str,
    ) -> None:
        """Add an entrance sound for a Twitch user."""
        with self._session() as s:
            existing: Final = s.exec(
                select(EntranceSound).where(EntranceSound.twitch_user_id == twitch_user_id)
            ).one_or_none()
            if existing is not None:
                raise ValueError(f"EntranceSound for Twitch user ID '{twitch_user_id}' already exists")
            entrance_sound: Final = EntranceSound(
                twitch_user_id=twitch_user_id,
                filename=filename,
            )
            s.add(entrance_sound)
            s.commit()

    def get_all_entry_sounds(self) -> list[EntranceSound]:
        """Get all entrance sounds."""
        with self._session() as s:
            return list(s.exec(select(EntranceSound)).all())

    def get_entrance_sound_by_twitch_user_id(self, *, twitch_user_id: str) -> Optional[EntranceSound]:
        """Get an entrance sound for a specific Twitch user ID."""
        with self._session() as s:
            return s.exec(select(EntranceSound).where(EntranceSound.twitch_user_id == twitch_user_id)).one_or_none()

    def delete_entrance_sound(self, *, twitch_user_id: str) -> None:
        """Delete an entrance sound for a Twitch user."""
        with self._session() as s:
            entrance_sound: Final = s.exec(
                select(EntranceSound).where(EntranceSound.twitch_user_id == twitch_user_id)
            ).one_or_none()
            if entrance_sound is None:
                raise KeyError(f"EntranceSound for Twitch user ID '{twitch_user_id}' not found")
            s.delete(entrance_sound)
            s.commit()

    def add_automatic_shoutout(self, *, twitch_user_id: str) -> None:
        """Add a Twitch user to receive automatic shoutouts."""
        with self._session() as s:
            existing: Final = s.exec(
                select(AutomaticShoutout).where(AutomaticShoutout.twitch_user_id == twitch_user_id)
            ).one_or_none()
            if existing is not None:
                raise ValueError(f"AutomaticShoutout for Twitch user ID '{twitch_user_id}' already exists")
            automatic_shoutout: Final = AutomaticShoutout(twitch_user_id=twitch_user_id)
            s.add(automatic_shoutout)
            s.commit()

    def get_all_automatic_shoutouts(self) -> list[AutomaticShoutout]:
        """Get all Twitch users configured to receive automatic shoutouts."""
        with self._session() as s:
            return list(s.exec(select(AutomaticShoutout)).all())

    def get_automatic_shoutout_by_twitch_user_id(self, *, twitch_user_id: str) -> Optional[AutomaticShoutout]:
        """Get the automatic shoutout configuration for a specific Twitch user ID."""
        with self._session() as s:
            return s.exec(
                select(AutomaticShoutout).where(AutomaticShoutout.twitch_user_id == twitch_user_id)
            ).one_or_none()

    def delete_automatic_shoutout(self, *, twitch_user_id: str) -> None:
        """Remove a Twitch user from receiving automatic shoutouts."""
        with self._session() as s:
            automatic_shoutout: Final = s.exec(
                select(AutomaticShoutout).where(AutomaticShoutout.twitch_user_id == twitch_user_id)
            ).one_or_none()
            if automatic_shoutout is None:
                raise KeyError(f"AutomaticShoutout for Twitch user ID '{twitch_user_id}' not found")
            s.delete(automatic_shoutout)
            s.commit()

    def add_or_update_cached_source_code(self, *, url: str, source_code: str) -> None:
        """Add or update cached source code for a URL."""
        with self._session() as s:
            entry = s.exec(select(CachedSourceCode).where(CachedSourceCode.url == url)).one_or_none()
            if entry is None:
                entry = CachedSourceCode(url=url, source_code=source_code)
            else:
                entry.source_code = source_code
            s.add(entry)
            s.commit()

    def get_cached_source_code(self, *, url: str) -> Optional[str]:
        """Get cached source code for a URL."""
        with self._session() as s:
            entry: Final = s.exec(select(CachedSourceCode).where(CachedSourceCode.url == url)).one_or_none()
            if entry is None:
                return None
            return entry.source_code

    def delete_cached_source_code(self, *, url: str) -> None:
        """Delete cached source code for a URL."""
        with self._session() as s:
            entry: Final = s.exec(select(CachedSourceCode).where(CachedSourceCode.url == url)).one_or_none()
            if entry is None:
                raise KeyError(f"CachedSourceCode for URL '{url}' not found")
            s.delete(entry)
            s.commit()

    def add_or_update_received_twitch_message(self, *, message_id: str, timestamp: datetime) -> None:
        """Add a received Twitch message ID with timestamp."""
        with self._session() as s:
            message = s.exec(
                select(ReceivedTwitchMessage).where(ReceivedTwitchMessage.message_id == message_id)
            ).one_or_none()
            if message is None:
                message = ReceivedTwitchMessage(message_id=message_id, timestamp=timestamp)
            else:
                message.timestamp = timestamp
            s.add(message)
            s.commit()

    def purge_received_twitch_messages(self, *, expiry_minutes: int) -> None:
        """Purge received Twitch messages older than the specified expiry in minutes."""
        # > NOTE All timestamps are in RFC3339 format and use nanoseconds instead of milliseconds.
        # (https://dev.twitch.tv/docs/eventsub/handling-webhook-events/)
        # However, in the database, we store `datetime` objects.
        expiry_threshold: Final = datetime.now(UTC) - timedelta(minutes=expiry_minutes)

        with self._session() as s:
            s.exec(
                delete(ReceivedTwitchMessage)
                .where(col(ReceivedTwitchMessage.timestamp) < expiry_threshold)
                .execution_options(synchronize_session=False)
            )
            s.commit()

    def has_twitch_message_been_received(self, *, message_id: str) -> bool:
        """Check if a Twitch message ID has already been received before."""
        with self._session() as s:
            message: Final = s.exec(
                select(ReceivedTwitchMessage).where(ReceivedTwitchMessage.message_id == message_id)
            ).one_or_none()
            return message is not None

    def upsert_user_profile(self, *, twitch_user_id: str, email: Optional[str]) -> None:
        """Add a user profile with the given email, or update the email of an existing one. Changing or removing
        the email resets its verification status."""
        with self._session() as s:
            user_profile = s.exec(select(UserProfile).where(UserProfile.twitch_user_id == twitch_user_id)).one_or_none()
            if user_profile is None:
                user_profile = UserProfile(twitch_user_id=twitch_user_id, email=email)
            else:
                previous_email: Final = user_profile.email
                if email is None or previous_email is None or email.lower() != previous_email.lower():
                    # A changed (or removed) email address has to be verified again. Verification links that
                    # were sent to the previous address must not verify the new one.
                    user_profile.email_is_verified = False
                    s.exec(
                        delete(EmailVerificationToken)
                        .where(col(EmailVerificationToken.twitch_user_id) == twitch_user_id)
                        .execution_options(synchronize_session=False)
                    )
                user_profile.email = email
            s.add(user_profile)
            s.commit()

    def get_user_profile(self, *, twitch_user_id: str) -> Optional[UserProfile]:
        """Get a user profile by Twitch user ID."""
        with self._session() as s:
            return s.exec(select(UserProfile).where(UserProfile.twitch_user_id == twitch_user_id)).one_or_none()

    def delete_user_profile(self, *, twitch_user_id: str) -> None:
        """Delete a user profile by Twitch user ID."""
        with self._session() as s:
            user_profile: Final = s.exec(
                select(UserProfile).where(UserProfile.twitch_user_id == twitch_user_id)
            ).one_or_none()
            if user_profile is None:
                raise KeyError(f"UserProfile with ID '{twitch_user_id}' not found")
            s.delete(user_profile)
            # Verification links of the deleted email address must not work anymore.
            s.exec(
                delete(EmailVerificationToken)
                .where(col(EmailVerificationToken.twitch_user_id) == twitch_user_id)
                .execution_options(synchronize_session=False)
            )
            s.commit()

    def mark_email_as_verified(self, *, twitch_user_id: str) -> None:
        """Mark a user’s email as verified."""
        with self._session() as s:
            user_profile: Final = s.exec(
                select(UserProfile).where(UserProfile.twitch_user_id == twitch_user_id)
            ).one_or_none()
            if user_profile is None:
                raise KeyError(f"UserProfile with ID '{twitch_user_id}' not found")
            user_profile.email_is_verified = True
            s.add(user_profile)
            s.commit()

    def add_email_verification_token(self, *, token: str, twitch_user_id: str, created_at: datetime) -> None:
        """Add an email verification token for a Twitch user."""
        with self._session() as s:
            email_verification_token: Final = EmailVerificationToken(
                twitch_user_id=twitch_user_id,
                token=token,
                created_at=created_at,
            )
            s.add(email_verification_token)
            s.commit()

    def get_email_verification_token(self, *, token: str) -> Optional[EmailVerificationToken]:
        """Get an email verification token by token string."""
        with self._session() as s:
            return s.exec(select(EmailVerificationToken).where(EmailVerificationToken.token == token)).one_or_none()

    def get_email_verification_tokens_by_twitch_user_id(self, *, twitch_user_id: str) -> list[EmailVerificationToken]:
        """Get the (not yet used) email verification tokens of a Twitch user."""
        with self._session() as s:
            return list(
                s.exec(
                    select(EmailVerificationToken).where(EmailVerificationToken.twitch_user_id == twitch_user_id)
                ).all()
            )

    def delete_email_verification_token(self, *, token: str) -> None:
        """Delete an email verification token by token string."""
        with self._session() as s:
            email_verification_token: Final = s.exec(
                select(EmailVerificationToken).where(EmailVerificationToken.token == token)
            ).one_or_none()
            if email_verification_token is None:
                raise KeyError(f"EmailVerificationToken with token '{token}' not found")
            s.delete(email_verification_token)
            s.commit()

    def purge_expired_email_verification_tokens(self, *, expiry_minutes: int) -> None:
        """Purge email verification tokens older than the specified expiry in minutes."""
        expiry_threshold: Final = datetime.now(UTC) - timedelta(minutes=expiry_minutes)

        with self._session() as s:
            s.exec(
                delete(EmailVerificationToken)
                .where(col(EmailVerificationToken.created_at) < expiry_threshold)
                .execution_options(synchronize_session=False)
            )
            s.commit()

    def add_notification(self, *, twitch_user_id: str, message: str, sent_at: datetime) -> None:
        """Add a notification for a Twitch user."""
        with self._session() as s:
            notification: Final = Notification(
                twitch_user_id=twitch_user_id,
                message=message,
                sent_at=sent_at,
                has_been_read=False,
            )
            s.add(notification)
            s.commit()

    def get_notification(self, *, notification_id: int) -> Optional[Notification]:
        """Get a notification by its ID."""
        with self._session() as s:
            return s.get(Notification, notification_id)

    def get_notifications(self, *, twitch_user_id: str) -> list[Notification]:
        """Get all notifications for a Twitch user (ordered from newest to oldest)."""
        with self._session() as s:
            return list(
                s.exec(
                    select(Notification)
                    .where(Notification.twitch_user_id == twitch_user_id)
                    .order_by(desc(Notification.id))
                ).all()
            )

    def mark_notification_as_read(self, *, notification_id: int) -> None:
        """Mark a notification as read by its ID."""
        with self._session() as s:
            notification: Final = s.get(Notification, notification_id)
            if notification is None:
                raise KeyError(f"Notification with ID '{notification_id}' not found")
            notification.has_been_read = True
            s.add(notification)
            s.commit()

    def mark_notification_as_unread(self, *, notification_id: int) -> None:
        """Mark a notification as unread by its ID."""
        with self._session() as s:
            notification: Final = s.get(Notification, notification_id)
            if notification is None:
                raise KeyError(f"Notification with ID '{notification_id}' not found")
            notification.has_been_read = False
            s.add(notification)
            s.commit()

    def delete_notification(self, *, notification_id: int) -> None:
        """Delete a notification by its ID."""
        with self._session() as s:
            notification: Final = s.get(Notification, notification_id)
            if notification is None:
                raise KeyError(f"Notification with ID '{notification_id}' not found")
            s.delete(notification)
            s.commit()

    def delete_notifications(self, *, twitch_user_id: str) -> None:
        """Delete all notifications of a Twitch user."""
        with self._session() as s:
            s.exec(
                delete(Notification)
                .where(col(Notification.twitch_user_id) == twitch_user_id)
                .execution_options(synchronize_session=False)
            )
            s.commit()

    def add_raid_event_action(
        self,
        *,
        twitch_user_id: str | Literal[TwitchUserVariants.ALL_USERS],
        chat_message_to_send: Optional[str],
        soundboard_clip_to_play: Optional[str],
        should_shoutout: bool,
    ) -> None:
        with self._session() as s:
            action: Final = RaidEventAction(
                twitch_user_id=None if twitch_user_id == TwitchUserVariants.ALL_USERS else twitch_user_id,
                chat_message_to_send=chat_message_to_send,
                soundboard_clip_to_play=soundboard_clip_to_play,
                should_shoutout=should_shoutout,
            )
            s.add(action)
            s.commit()

    def get_raid_event_actions(self) -> list[RaidEventAction]:
        with self._session() as s:
            return list(s.exec(select(RaidEventAction)).all())

    def get_general_raid_event_action(self) -> Optional[RaidEventAction]:
        """Gets the general raid event action for all users (if it exists)."""
        with self._session() as s:
            return s.exec(select(RaidEventAction).where(is_(col(RaidEventAction.twitch_user_id), None))).one_or_none()

    def get_raid_event_action_by_id(self, *, id_: int) -> Optional[RaidEventAction]:
        """Gets a raid event action by its ID."""
        with self._session() as s:
            return s.get(RaidEventAction, id_)

    def get_raid_event_action_by_twitch_user(self, *, twitch_user_id: str) -> Optional[RaidEventAction]:
        """
        Gets a raid event action for a specific Twitch user ID or for all users if no
        entry for the specified user ID exists. Returns `None` if there is no entry for
        that user ID and no general fallback entry (for all users).
        """
        with self._session() as s:
            action: Final = s.exec(
                select(RaidEventAction).where(RaidEventAction.twitch_user_id == twitch_user_id)
            ).one_or_none()
            if action is not None:
                return action

            # Fallback to the "all users" entry.
            return s.exec(select(RaidEventAction).where(is_(col(RaidEventAction.twitch_user_id), None))).one_or_none()

    def get_raid_event_action_for_twitch_user_only(self, *, twitch_user_id: str) -> Optional[RaidEventAction]:
        """Gets the raid event action that was set up for exactly this Twitch user (without the fallback to the
        entry for all users)."""
        with self._session() as s:
            return s.exec(select(RaidEventAction).where(RaidEventAction.twitch_user_id == twitch_user_id)).one_or_none()

    def update_raid_event_action(
        self,
        *,
        twitch_user_id: str | Literal[TwitchUserVariants.ALL_USERS],
        chat_message_to_send: Optional[str],
        soundboard_clip_to_play: Optional[str],
        should_shoutout: bool,
    ) -> None:
        with self._session() as s:
            match twitch_user_id:
                case TwitchUserVariants.ALL_USERS:
                    statement = select(RaidEventAction).where(is_(col(RaidEventAction.twitch_user_id), None))
                case str():
                    statement = select(RaidEventAction).where(RaidEventAction.twitch_user_id == twitch_user_id)
            action: Final = s.exec(statement).one_or_none()
            if action is None:
                raise KeyError(f"RaidEventAction for Twitch user ID '{twitch_user_id}' not found")
            action.chat_message_to_send = chat_message_to_send
            action.soundboard_clip_to_play = soundboard_clip_to_play
            action.should_shoutout = should_shoutout
            s.add(action)
            s.commit()

    def delete_raid_event_action(
        self,
        *,
        twitch_user_id: str | Literal[TwitchUserVariants.ALL_USERS],
    ) -> None:
        with self._session() as s:
            match twitch_user_id:
                case TwitchUserVariants.ALL_USERS:
                    statement = select(RaidEventAction).where(is_(col(RaidEventAction.twitch_user_id), None))
                case str():
                    statement = select(RaidEventAction).where(RaidEventAction.twitch_user_id == twitch_user_id)
            action: Final = s.exec(statement).one_or_none()
            if action is None:
                raise KeyError(f"RaidEventAction for Twitch user ID '{twitch_user_id}' not found")
            s.delete(action)
            s.commit()

    def add_or_update_discord_login(
        self, *, discord_user_id: str, username: str, display_name: str, logged_in_at: datetime
    ) -> None:
        """Record that a Discord user logged in to the web interface (or update their names)."""
        with self._session() as s:
            login = s.get(DiscordLogin, discord_user_id)
            if login is None:
                login = DiscordLogin(
                    discord_user_id=discord_user_id,
                    username=username,
                    display_name=display_name,
                    logged_in_at=logged_in_at,
                )
            else:
                login.username = username
                login.display_name = display_name
                login.logged_in_at = logged_in_at
            s.add(login)
            s.commit()

    def add_reward_script(self, reward_script: RewardScript, stores: list[ScriptStoreData]) -> None:
        with self._session() as s:
            s.add(reward_script)
            for store in stores:
                s.add(
                    RewardScriptStore(
                        reward_script_id=reward_script.id,
                        store_name=store.store_name,
                        store_json=store.store_json,
                        value_json=store.value_json,
                    )
                )
            s.commit()
            # Keep the object usable after the session (committing expires it).
            s.refresh(reward_script)

    def get_reward_scripts(self) -> list[RewardScript]:
        """All reward scripts, the oldest first."""
        with self._session() as s:
            return list(s.exec(select(RewardScript).order_by(RewardScript.created_at)).all())  # type: ignore[arg-type]

    def get_reward_script(self, reward_script_id: str) -> Optional[RewardScript]:
        with self._session() as s:
            return s.get(RewardScript, reward_script_id)

    def update_reward_script(self, reward_script: RewardScript, stores: Optional[list[ScriptStoreData]] = None) -> None:
        """Saves the changed reward script. With `stores`, its stores are replaced by them."""
        with self._session() as s:
            s.merge(reward_script)
            if stores is not None:
                for old_store in s.exec(
                    select(RewardScriptStore).where(RewardScriptStore.reward_script_id == reward_script.id)
                ).all():
                    s.delete(old_store)
                s.flush()
                for store in stores:
                    s.add(
                        RewardScriptStore(
                            reward_script_id=reward_script.id,
                            store_name=store.store_name,
                            store_json=store.store_json,
                            value_json=store.value_json,
                        )
                    )
            s.commit()

    def delete_reward_script(self, reward_script_id: str) -> bool:
        """Deletes the reward script and its stores. Returns whether it existed."""
        with self._session() as s:
            reward_script: Final = s.get(RewardScript, reward_script_id)
            if reward_script is None:
                return False
            s.delete(reward_script)
            s.commit()
            return True

    def get_reward_script_stores(self, reward_script_id: str) -> list[RewardScriptStore]:
        with self._session() as s:
            return list(
                s.exec(select(RewardScriptStore).where(RewardScriptStore.reward_script_id == reward_script_id)).all()
            )

    def get_reward_script_store(self, *, reward_script_id: str, store_name: str) -> Optional[RewardScriptStore]:
        with self._session() as s:
            return s.get(RewardScriptStore, (reward_script_id, store_name))

    def update_reward_script_store_value(self, *, reward_script_id: str, store_name: str, value_json: str) -> None:
        with self._session() as s:
            store: Final = s.get(RewardScriptStore, (reward_script_id, store_name))
            if store is None:
                raise KeyError(f"Store '{store_name}' of reward script '{reward_script_id}' not found")
            store.value_json = value_json
            s.add(store)
            s.commit()

    def get_twitch_channel_connection(self) -> Optional[TwitchChannelConnection]:
        with self._session() as s:
            return s.get(TwitchChannelConnection, 1)

    def save_twitch_channel_connection(self, connection: TwitchChannelConnection) -> None:
        """Adds the connection, or replaces the existing one."""
        with self._session() as s:
            s.merge(connection)
            s.commit()

    def delete_twitch_channel_connection(self) -> None:
        with self._session() as s:
            connection: Final = s.get(TwitchChannelConnection, 1)
            if connection is not None:
                s.delete(connection)
                s.commit()

    def get_discord_login(self, *, discord_user_id: str) -> Optional[DiscordLogin]:
        with self._session() as s:
            return s.get(DiscordLogin, discord_user_id)

    def delete_discord_login(self, *, discord_user_id: str) -> bool:
        """End the Discord user's sessions. Returns whether they were logged in."""
        with self._session() as s:
            login: Final = s.get(DiscordLogin, discord_user_id)
            if login is None:
                return False
            s.delete(login)
            s.commit()
            return True

    def add_account_link(
        self,
        *,
        twitch_user_id: str,
        twitch_login: str,
        twitch_display_name: str,
        discord_user_id: str,
        discord_username: str,
        discord_display_name: str,
        linked_at: datetime,
    ) -> None:
        """Link a Twitch and a Discord account. Raises `ValueError` if one of them is linked to another account
        already; linking the same two accounts again only updates the names."""
        with self._session() as s:
            by_twitch: Final = s.get(AccountLink, twitch_user_id)
            by_discord: Final = s.exec(
                select(AccountLink).where(AccountLink.discord_user_id == discord_user_id)
            ).one_or_none()
            if (by_twitch is not None and by_twitch.discord_user_id != discord_user_id) or (
                by_discord is not None and by_discord.twitch_user_id != twitch_user_id
            ):
                raise ValueError("One of the accounts is linked to another account already.")
            link = by_twitch or AccountLink(
                twitch_user_id=twitch_user_id,
                twitch_login=twitch_login,
                twitch_display_name=twitch_display_name,
                discord_user_id=discord_user_id,
                discord_username=discord_username,
                discord_display_name=discord_display_name,
                linked_at=linked_at,
            )
            link.twitch_login = twitch_login
            link.twitch_display_name = twitch_display_name
            link.discord_username = discord_username
            link.discord_display_name = discord_display_name
            s.add(link)
            s.commit()

    def get_account_link(
        self, *, twitch_user_id: Optional[str] = None, discord_user_id: Optional[str] = None
    ) -> Optional[AccountLink]:
        """The link of the Twitch account or of the Discord account (give one of them)."""
        if (twitch_user_id is None) == (discord_user_id is None):
            raise ValueError("Give either a Twitch or a Discord user ID.")
        with self._session() as s:
            if twitch_user_id is not None:
                return s.get(AccountLink, twitch_user_id)
            return s.exec(select(AccountLink).where(AccountLink.discord_user_id == discord_user_id)).one_or_none()

    def update_account_link_names(
        self,
        *,
        twitch_user_id: Optional[str] = None,
        twitch_login: Optional[str] = None,
        twitch_display_name: Optional[str] = None,
        discord_user_id: Optional[str] = None,
        discord_username: Optional[str] = None,
        discord_display_name: Optional[str] = None,
    ) -> None:
        """After a login: keep the names of the account in its link (if it has one) up to date."""
        link: Final = self.get_account_link(twitch_user_id=twitch_user_id, discord_user_id=discord_user_id)
        if link is None:
            return
        with self._session() as s:
            if twitch_login is not None and twitch_display_name is not None:
                link.twitch_login = twitch_login
                link.twitch_display_name = twitch_display_name
            if discord_username is not None and discord_display_name is not None:
                link.discord_username = discord_username
                link.discord_display_name = discord_display_name
            s.add(link)
            s.commit()

    def delete_account_link(
        self, *, twitch_user_id: Optional[str] = None, discord_user_id: Optional[str] = None
    ) -> bool:
        """Unlink the Twitch or the Discord account (give one of them). Returns whether it was linked."""
        link: Final = self.get_account_link(twitch_user_id=twitch_user_id, discord_user_id=discord_user_id)
        if link is None:
            return False
        with self._session() as s:
            s.delete(link)
            s.commit()
            return True

    def add_reward_redemption(self, redemption: RewardRedemption) -> bool:
        """Records a redemption. Returns `False` (and changes nothing) if it was recorded before."""
        with self._session() as s:
            if s.get(RewardRedemption, redemption.id) is not None:
                return False
            s.add(redemption)
            s.commit()
            s.refresh(redemption)
            return True

    def get_reward_redemption(self, redemption_id: str) -> Optional[RewardRedemption]:
        with self._session() as s:
            return s.get(RewardRedemption, redemption_id)

    def update_reward_redemption(self, redemption: RewardRedemption) -> None:
        with self._session() as s:
            s.merge(redemption)
            s.commit()

    def get_recent_reward_redemptions(self, *, limit: int) -> list[RewardRedemption]:
        """The latest redemptions, the newest first."""
        with self._session() as s:
            return list(
                s.exec(
                    select(RewardRedemption).order_by(desc(RewardRedemption.redeemed_at)).limit(limit)  # type: ignore[arg-type]
                ).all()
            )

    def get_reward_redemptions_by_user(self, *, user_id: str) -> list[RewardRedemption]:
        """The redemptions of a viewer, the newest first."""
        with self._session() as s:
            return list(
                s.exec(
                    select(RewardRedemption)
                    .where(RewardRedemption.user_id == user_id)
                    .order_by(desc(RewardRedemption.redeemed_at))  # type: ignore[arg-type]
                ).all()
            )

    def delete_reward_redemptions_by_user(self, *, user_id: str) -> int:
        """Deletes the redemptions of a viewer. Returns how many there were."""
        with self._session() as s:
            redemptions: Final = s.exec(select(RewardRedemption).where(RewardRedemption.user_id == user_id)).all()
            for redemption in redemptions:
                s.delete(redemption)
            s.commit()
            return len(redemptions)

    def get_reward_redemptions_by_status(self, status: str) -> list[RewardRedemption]:
        """The redemptions with the status, the oldest first."""
        with self._session() as s:
            return list(
                s.exec(
                    select(RewardRedemption)
                    .where(RewardRedemption.status == status)
                    .order_by(RewardRedemption.redeemed_at)  # type: ignore[arg-type]
                ).all()
            )

    def get_moderation_terms(self) -> list[ModerationTerm]:
        """All terms, alphabetically."""
        with self._session() as s:
            return list(s.exec(select(ModerationTerm).order_by(func.lower(ModerationTerm.term))).all())

    def get_moderation_term(self, term_id: int) -> Optional[ModerationTerm]:
        with self._session() as s:
            return s.get(ModerationTerm, term_id)

    def add_moderation_terms(self, terms: Iterable[ModerationTerm]) -> int:
        """Adds the terms that aren't on the list yet (ignoring case). Returns how many were added."""
        with self._session() as s:
            existing: Final = {term.casefold() for term in s.exec(select(ModerationTerm.term)).all()}
            added = 0
            for term in terms:
                key = term.term.casefold()
                if key in existing:
                    continue
                existing.add(key)
                s.add(term)
                added += 1
            s.commit()
            return added

    def update_moderation_term(self, term_id: int, *, match: str, action: str) -> Optional[ModerationTerm]:
        with self._session() as s:
            term: Final = s.get(ModerationTerm, term_id)
            if term is None:
                return None
            term.match = match
            term.action = action
            s.add(term)
            s.commit()
            s.refresh(term)
            return term

    def delete_moderation_term(self, term_id: int) -> bool:
        with self._session() as s:
            term: Final = s.get(ModerationTerm, term_id)
            if term is None:
                return False
            s.delete(term)
            s.commit()
            return True

    def purge_reward_redemptions(self, *, redeemed_before: datetime) -> None:
        """Deletes the redemptions older than `redeemed_before`."""
        with self._session() as s:
            s.exec(
                delete(RewardRedemption)
                .where(col(RewardRedemption.redeemed_at) < redeemed_before)
                .execution_options(synchronize_session=False)
            )
            s.commit()

    def add_moderator_activity(self, activity: ModeratorActivity, *, purge_before: datetime) -> None:
        """Records what a moderator did, and deletes the records older than `purge_before`."""
        with self._session() as s:
            s.exec(
                delete(ModeratorActivity)
                .where(col(ModeratorActivity.happened_at) < purge_before)
                .execution_options(synchronize_session=False)
            )
            s.add(activity)
            s.commit()

    def get_recent_moderator_activities(self, *, limit: int) -> list[ModeratorActivity]:
        """The latest activities, the newest first."""
        with self._session() as s:
            return list(
                s.exec(
                    select(ModeratorActivity)
                    .order_by(desc(ModeratorActivity.happened_at), desc(ModeratorActivity.id))  # type: ignore[arg-type]
                    .limit(limit)
                ).all()
            )

    def get_mixer_channel_settings(self) -> list[MixerChannelSetting]:
        """The saved settings of the audio mixer's channels (channels that were never changed have no row)."""
        with self._session() as s:
            return list(s.exec(select(MixerChannelSetting)).all())

    def store_mixer_channel_setting(self, *, channel: str, volume: float, is_muted: bool) -> None:
        """Saves the volume (0.0–1.0) and the mute switch of a channel of the audio mixer."""
        if not 0.0 <= volume <= 1.0:
            raise ValueError("Volume must be between 0.0 and 1.0")
        with self._session() as s:
            object_ = s.get(MixerChannelSetting, channel)
            if object_ is None:
                object_ = MixerChannelSetting(channel=channel, volume=volume, is_muted=is_muted)
            else:
                object_.volume = volume
                object_.is_muted = is_muted
            s.add(object_)
            s.commit()
