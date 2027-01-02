from collections.abc import Generator
from collections.abc import Iterable
from collections.abc import Mapping
from contextlib import contextmanager
from datetime import UTC
from datetime import date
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
from uuid import uuid4

from sqlalchemy import ColumnElement
from sqlalchemy import delete
from sqlalchemy import event
from sqlalchemy import func
from sqlalchemy import or_
from sqlalchemy import text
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
from chatbot2k.database.tables import ChatterTotal
from chatbot2k.database.tables import CommandAudience
from chatbot2k.database.tables import ConfigurationSetting
from chatbot2k.database.tables import Constant
from chatbot2k.database.tables import DictionaryEntry
from chatbot2k.database.tables import DiscordLogin
from chatbot2k.database.tables import DiscordScriptChannel
from chatbot2k.database.tables import EmailVerificationToken
from chatbot2k.database.tables import EntranceSound
from chatbot2k.database.tables import LaneLimits
from chatbot2k.database.tables import LiveNotificationChannel
from chatbot2k.database.tables import MixerChannelSetting
from chatbot2k.database.tables import MixerEffectChain
from chatbot2k.database.tables import MixerGroup
from chatbot2k.database.tables import ModerationTerm
from chatbot2k.database.tables import ModeratorActivity
from chatbot2k.database.tables import Notification
from chatbot2k.database.tables import Parameter
from chatbot2k.database.tables import ParameterizedCommand
from chatbot2k.database.tables import PendingSoundboardClip
from chatbot2k.database.tables import PermissionGrant
from chatbot2k.database.tables import Quote
from chatbot2k.database.tables import RaidEventAction
from chatbot2k.database.tables import ReceivedTwitchMessage
from chatbot2k.database.tables import RewardRedemption
from chatbot2k.database.tables import RewardScript
from chatbot2k.database.tables import RewardTrigger
from chatbot2k.database.tables import Role
from chatbot2k.database.tables import RoleMember
from chatbot2k.database.tables import Script
from chatbot2k.database.tables import ScriptStore
from chatbot2k.database.tables import ScriptTrigger
from chatbot2k.database.tables import SoundboardCommand
from chatbot2k.database.tables import StageAlert
from chatbot2k.database.tables import StageAlertRevision
from chatbot2k.database.tables import StageAsset
from chatbot2k.database.tables import StageElement
from chatbot2k.database.tables import StageLayer
from chatbot2k.database.tables import StageSoundRoute
from chatbot2k.database.tables import StaticCommand
from chatbot2k.database.tables import StoredTemplate
from chatbot2k.database.tables import Translation
from chatbot2k.database.tables import TwitchChannelConnection
from chatbot2k.database.tables import TwitchChatterCount
from chatbot2k.database.tables import TwitchEventDailyStatistic
from chatbot2k.database.tables import TwitchEventRecord
from chatbot2k.database.tables import TwitchEventScriptRun
from chatbot2k.database.tables import TwitchStream
from chatbot2k.database.tables import TwitchTokenSet
from chatbot2k.database.tables import UserProfile
from chatbot2k.database.tables import UserStoreValue
from chatbot2k.models.parameterized_command import ParameterizedCommand as ParameterizedCommandModel
from chatbot2k.roles.audiences import AudienceKind
from chatbot2k.roles.audiences import user_command_key
from chatbot2k.roles.audiences import user_command_of_key
from chatbot2k.script_triggers import TriggerKind
from chatbot2k.translation_key import TranslationKey
from chatbot2k.types.clip_placement import ClipPlacement
from chatbot2k.types.clip_placement import placement_from_json
from chatbot2k.types.clip_placement import placement_to_json
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind


def _delete_user_command_audience(s: Session, name: str) -> None:
    """Deletes the audience of a removed static, parameterized or soundboard-clip command (#505, R7)."""
    audience: Final = s.get(CommandAudience, user_command_key(name))
    if audience is not None:
        s.delete(audience)


def placement_of(clip: SoundboardCommand | EntranceSound) -> Optional[ClipPlacement]:
    """Where a clip's video shows on the overlay (`None`: the whole canvas)."""
    return placement_from_json(clip.placement)


def _store_placement(clip: SoundboardCommand | EntranceSound, placement: Optional[ClipPlacement]) -> None:
    # The whole canvas is the default: stored as no placement.
    clip.placement = placement_to_json(placement)


@final
class ScriptStoreData(NamedTuple):
    """Data for a script store to be added to the database."""

    store_name: str
    value_json: str


@final
class ChatterTotalIncrement(NamedTuple):
    """What to add to a viewer's all-time chat total (`ChatterTotal`, #593)."""

    platform: str
    user_id: str
    # The viewer's names as of their last message.
    user_login: str
    user_display_name: str
    messages: int
    streams: int
    first_message_at: datetime
    last_message_at: datetime


@final
class CommandScript(NamedTuple):
    """A chat command trigger and its script."""

    command: str  # Without "!": a name or a regular expression.
    script: Script


@final
class EventScript(NamedTuple):
    """A script with Twitch event triggers, and the kinds of events they react to."""

    script: Script
    # `TwitchEventKind` values, sorted.
    event_kinds: list[str]


_REWARD_SETTINGS: Final = (
    "title",
    "cost",
    "prompt",
    "background_color",
    "is_user_input_required",
    "global_cooldown_seconds",
    "max_per_stream",
    "max_per_user_per_stream",
    "is_enabled",
    "is_paused",
    "twitch_reward_id",
    "created_at",
    "max_input_length",
    "check_terms",
    "remove_links",
    "remove_noise",
    "is_paused_for_tts",
    "is_paused_while_off",
)


def _reward_script(trigger: ScriptTrigger, reward: RewardTrigger, script: Script) -> RewardScript:
    return RewardScript(
        id=trigger.id,
        source_code=script.source_code,
        script_name=script.name,
        compile_error=script.compile_error,
        is_switched_off=script.is_switched_off,
        is_converted=script.migration_notes is not None,
        run_mode=script.run_mode,
        lane=script.lane,
        language_version=script.language_version,
        **{name: getattr(reward, name) for name in _REWARD_SETTINGS},
    )


def _store_rows(script_name: str, stores: Iterable[ScriptStoreData]) -> list[ScriptStore]:
    return [
        ScriptStore(
            script_name=script_name,
            store_name=store.store_name,
            value_json=store.value_json,
        )
        for store in stores
    ]


def _as_utc(timestamp: datetime) -> datetime:
    """SQLite returns the stored UTC timestamps without a time zone."""
    return timestamp.replace(tzinfo=UTC) if timestamp.tzinfo is None else timestamp


@final
class StageAlertConflict(Exception):
    """An operation on an alert was made from another revision than the draft's (#349)."""

    def __init__(self, current_revision: int) -> None:
        super().__init__(f"The alert is at revision {current_revision}")
        self.current_revision: Final = current_revision


@final
class AlertScriptRow(NamedTuple):
    """What publishing an alert (#349, `chatbot2k.alerts.publish`) writes into its script: a new-language script with
    one Twitch event trigger, run as the alert's lane settings say."""

    name: str
    source_code: str
    event_kind: str
    run_mode: str
    lane: Optional[str]


def _add_to_chatter_total(s: Session, increment: ChatterTotalIncrement) -> None:
    stored: Final = s.get(ChatterTotal, (increment.platform, increment.user_id))
    if stored is None:
        s.add(
            ChatterTotal(
                platform=increment.platform,
                user_id=increment.user_id,
                user_login=increment.user_login,
                user_display_name=increment.user_display_name,
                message_count=increment.messages,
                stream_count=increment.streams,
                first_message_at=increment.first_message_at,
                last_message_at=increment.last_message_at,
            )
        )
        return
    stored.user_login = increment.user_login
    stored.user_display_name = increment.user_display_name
    stored.message_count += increment.messages
    stored.stream_count += increment.streams
    stored.first_message_at = min(_as_utc(stored.first_message_at), increment.first_message_at)
    stored.last_message_at = max(_as_utc(stored.last_message_at), increment.last_message_at)
    s.add(stored)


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

    def ping(self) -> None:
        """Runs a trivial query (`SELECT 1`), e.g. for the health check. Raises if the database doesn't answer."""
        with self._engine.connect() as connection:
            connection.execute(text("SELECT 1"))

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
            _delete_user_command_audience(s, name)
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
            _delete_user_command_audience(s, name)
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

    def remove_command_case_insensitive(self, *, name: str, keep_audience: bool = False) -> bool:
        """Removes a command made in chat or on the soundboard page, or a script's chat command trigger. The command's
        audience (#505, R7) goes with it, unless `keep_audience` (`!command update` replaces the command)."""
        with self._session() as s:
            # Handle regular commands (`StaticCommand`, `ParameterizedCommand`, `SoundboardCommand`).
            for command_type in (StaticCommand, ParameterizedCommand, SoundboardCommand):
                obj = s.exec(select(command_type).where(func.lower(command_type.name) == name.lower())).one_or_none()
                if obj is not None:
                    s.delete(obj)
                    if not keep_audience:
                        _delete_user_command_audience(s, obj.name)
                    s.commit()
                    return True

            # Handle chat command triggers of scripts. A script without triggers left is deleted with its stores.
            trigger: Final = s.exec(
                select(ScriptTrigger).where(
                    ScriptTrigger.kind == TriggerKind.COMMAND,
                    func.lower(ScriptTrigger.argument) == name.lower(),
                )
            ).first()
            if trigger is not None:
                self._delete_trigger(s, trigger)
                s.commit()
                return True

            return False

    def remove_soundboard_command(self, *, name: str) -> None:
        with self._session() as s:
            obj = s.get(SoundboardCommand, name)
            if obj is None:
                raise KeyError(f"SoundboardCommand '{name}' not found")
            s.delete(obj)
            _delete_user_command_audience(s, name)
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

            # Update the name; the clip's audience (#505, R7) moves with it.
            obj.name = new_name
            s.add(obj)
            old_key: Final = user_command_key(old_name)
            new_key: Final = user_command_key(new_name)
            audience: Final = s.get(CommandAudience, old_key)
            if audience is not None and old_key != new_key:
                s.add(CommandAudience(command_key=new_key, kind=audience.kind, role_id=audience.role_id))
                s.delete(audience)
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

    def set_soundboard_clip_placement(self, *, name: str, placement: Optional[ClipPlacement]) -> None:
        """Sets where the video of a soundboard clip shows on the overlay (`None`: the whole canvas)."""
        with self._session() as s:
            obj: Final = s.exec(
                select(SoundboardCommand).where(func.lower(SoundboardCommand.name) == name.lower())
            ).one_or_none()
            if obj is None:
                raise KeyError(f"SoundboardCommand '{name}' not found")
            _store_placement(obj, placement)
            s.add(obj)
            s.commit()

    def set_entrance_sound_placement(self, *, twitch_user_id: str, placement: Optional[ClipPlacement]) -> None:
        """Sets where the video of an entrance sound shows on the overlay (`None`: the whole canvas)."""
        with self._session() as s:
            obj: Final = s.get(EntranceSound, twitch_user_id)
            if obj is None:
                raise KeyError(f"EntranceSound for Twitch user ID '{twitch_user_id}' not found")
            _store_placement(obj, placement)
            s.add(obj)
            s.commit()

    def get_clip_placement(self, filename: str, *, is_entrance_sound: bool) -> Optional[ClipPlacement]:
        """Where the video of the soundboard clip (or entrance sound) with this file shows on the overlay."""
        with self._session() as s:
            row: Final = (
                s.exec(select(EntranceSound).where(EntranceSound.filename == filename)).first()
                if is_entrance_sound
                else s.exec(select(SoundboardCommand).where(SoundboardCommand.filename == filename)).first()
            )
            return None if row is None else placement_of(row)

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
        stores: list[ScriptStoreData],
        is_code_public: bool = True,
        name: Optional[str] = None,
    ) -> Script:
        """Add a script with a chat command trigger, and its stores. The script is named after the command, unless
        `name` is given (new-language scripts have a snake_case name of their own, #491).

        Args:
            command: Command name (e.g., "hello-world"), also the script's name by default
            source_code: Original source code
            stores: List of `ScriptStoreData` containing store information
            is_code_public: Whether the public Commands page shows the code

        Returns:
            The created `Script` object
        """
        script_name: Final = command if name is None else name
        with self._session() as s:
            existing: Final = s.get(Script, script_name)
            if existing is not None:
                raise ValueError(f"Script '{script_name}' already exists")

            script_object: Final = Script(
                name=script_name,
                source_code=source_code,
                is_code_public=is_code_public,
            )
            s.add(script_object)
            s.add(ScriptTrigger(id=uuid4().hex, script_name=script_name, kind=TriggerKind.COMMAND, argument=command))
            s.add_all(_store_rows(script_name, stores))
            s.commit()
            s.refresh(script_object)
            return script_object

    def save_v3_script(  # noqa: PLR0913
        self,
        name: str,
        *,
        source_code: str,
        permission: str,
        may_control_obs: bool,
        is_code_public: Optional[bool] = None,
    ) -> None:
        """Saves a new-language script's code and settings (`chatbot2k.script_versions.save_v3_script`, which checked
        them): language version 3, enabled, nothing left to review from the switch-over
        (`Script.migration_notes`). Its stores are saved separately (`chatbot2k.scripting.stores.save_stores`). Raises
        `KeyError`."""
        with self._session() as s:
            script_object: Final = s.get(Script, name)
            if script_object is None:
                raise KeyError(f"Script '{name}' not found")
            script_object.language_version = 3
            script_object.source_code = source_code
            script_object.compile_error = None
            script_object.migration_notes = None
            script_object.permission = permission
            script_object.may_control_obs = may_control_obs
            if is_code_public is not None:
                script_object.is_code_public = is_code_public
            s.add(script_object)
            s.commit()

    def enable_script(self, name: str) -> None:
        """Enables a script that was disabled because it didn't compile (see `Script.compile_error`)."""
        with self._session() as s:
            script_object: Final = s.get(Script, name)
            if script_object is not None and script_object.compile_error is not None:
                script_object.compile_error = None
                s.add(script_object)
                s.commit()

    def disable_script(self, name: str, *, compile_error: str) -> None:
        """Disables a script whose source code no longer compiles (see `Script.compile_error`). Raises `KeyError`."""
        with self._session() as s:
            script_object: Final = s.get(Script, name)
            if script_object is None:
                raise KeyError(f"Script '{name}' not found")
            script_object.compile_error = compile_error
            s.add(script_object)
            s.commit()

    def set_script_switched_off(self, name: str, is_switched_off: bool) -> None:
        """Switches the script off or on (`Script.is_switched_off`). Raises `KeyError`."""
        with self._session() as s:
            script_object: Final = s.get(Script, name)
            if script_object is None:
                raise KeyError(f"Script '{name}' not found")
            script_object.is_switched_off = is_switched_off
            s.add(script_object)
            s.commit()

    def set_script_run_settings(self, name: str, *, run_mode: str, lane: Optional[str]) -> None:
        """Saves how the script's runs wait for each other (`Script.run_mode`, `Script.lane`). Raises `KeyError`."""
        with self._session() as s:
            script_object: Final = s.get(Script, name)
            if script_object is None:
                raise KeyError(f"Script '{name}' not found")
            script_object.run_mode = run_mode
            script_object.lane = lane
            s.add(script_object)
            s.commit()

    def get_lane_limits(self, name: str) -> Optional[LaneLimits]:
        """The limits of the lane, or `None` if it has the defaults."""
        with self._session() as s:
            return s.get(LaneLimits, name)

    def get_all_lane_limits(self) -> list[LaneLimits]:
        """The lanes whose limits were changed, by name."""
        with self._session() as s:
            return list(s.exec(select(LaneLimits).order_by(col(LaneLimits.name))).all())

    def set_lane_limits(self, name: str, *, max_waiting_runs: int, max_age_seconds: int) -> None:
        """Saves the limits of the lane."""
        with self._session() as s:
            limits: Final = s.get(LaneLimits, name) or LaneLimits(
                name=name, max_waiting_runs=max_waiting_runs, max_age_seconds=max_age_seconds
            )
            limits.max_waiting_runs = max_waiting_runs
            limits.max_age_seconds = max_age_seconds
            s.add(limits)
            s.commit()

    def get_scripts(self) -> list[Script]:
        """All scripts, by name."""
        with self._session() as s:
            return list(s.exec(select(Script).order_by(col(Script.name))).all())

    def get_script(self, name: str) -> Optional[Script]:
        """The script with this name (`Script.name`)."""
        with self._session() as s:
            return s.get(Script, name)

    def get_script_triggers(self, script_name: Optional[str] = None) -> list[ScriptTrigger]:
        """The triggers of a script, or of all scripts (`None`)."""
        with self._session() as s:
            statement = select(ScriptTrigger)
            if script_name is not None:
                statement = statement.where(ScriptTrigger.script_name == script_name)
            return list(s.exec(statement).all())

    def get_command_scripts(self) -> list[CommandScript]:
        """The chat command triggers with their scripts."""
        with self._session() as s:
            rows: Final = s.exec(
                select(ScriptTrigger, Script)
                .join(Script, col(Script.name) == col(ScriptTrigger.script_name))
                .where(ScriptTrigger.kind == TriggerKind.COMMAND)
            ).all()
            return [CommandScript(command=trigger.argument or "", script=script) for trigger, script in rows]

    def add_event_script(
        self,
        *,
        name: str,
        source_code: str,
        stores: list[ScriptStoreData],
        event_kinds: Iterable[str],
    ) -> None:
        """Adds a script with a Twitch event trigger per kind of event (`TwitchEventKind` values), and its stores. Its
        code is never public: only chat commands are listed on the Commands page. Raises `ValueError` if a script with
        the name exists."""
        with self._session() as s:
            if s.get(Script, name) is not None:
                raise ValueError(f"Script '{name}' already exists")
            s.add(Script(name=name, source_code=source_code, is_code_public=False))
            s.add_all(
                ScriptTrigger(id=uuid4().hex, script_name=name, kind=TriggerKind.EVENT, argument=kind)
                for kind in sorted(set(event_kinds))
            )
            s.add_all(_store_rows(name, stores))
            s.commit()

    def set_event_triggers(self, script_name: str, event_kinds: Iterable[str]) -> None:
        """Sets the kinds of events the script reacts to: adds and removes its Twitch event triggers (its other
        triggers stay). The script stays even without any trigger left. Raises `KeyError`."""
        wanted: Final = set(event_kinds)
        with self._session() as s:
            if s.get(Script, script_name) is None:
                raise KeyError(f"Script '{script_name}' not found")
            existing: Final = s.exec(
                select(ScriptTrigger).where(
                    ScriptTrigger.script_name == script_name, ScriptTrigger.kind == TriggerKind.EVENT
                )
            ).all()
            for trigger in existing:
                if trigger.argument not in wanted:
                    s.delete(trigger)
            kept: Final = {trigger.argument for trigger in existing}
            s.add_all(
                ScriptTrigger(id=uuid4().hex, script_name=script_name, kind=TriggerKind.EVENT, argument=kind)
                for kind in sorted(wanted - kept)
            )
            s.commit()

    def set_called_trigger(self, script_name: str, *, called: bool) -> None:
        """Adds or removes the script's trigger "called by scripts" (new-language scripts, `scripts.<name>(…)`); its
        other triggers stay, and so does the script. Raises `KeyError`."""
        with self._session() as s:
            if s.get(Script, script_name) is None:
                raise KeyError(f"Script '{script_name}' not found")
            existing: Final = s.exec(
                select(ScriptTrigger).where(
                    ScriptTrigger.script_name == script_name, ScriptTrigger.kind == TriggerKind.CALLED
                )
            ).all()
            if called and not existing:
                s.add(ScriptTrigger(id=uuid4().hex, script_name=script_name, kind=TriggerKind.CALLED))
            elif not called:
                for trigger in existing:
                    s.delete(trigger)
            s.commit()

    def get_event_scripts(self, event_kind: Optional[str] = None) -> list[EventScript]:
        """The scripts with Twitch event triggers (only those reacting to `event_kind`, if given), by name."""
        with self._session() as s:
            rows: Final = s.exec(
                select(ScriptTrigger, Script)
                .join(Script, col(Script.name) == col(ScriptTrigger.script_name))
                .where(ScriptTrigger.kind == TriggerKind.EVENT)
            ).all()
        kinds: Final[dict[str, set[str]]] = {}
        scripts: Final[dict[str, Script]] = {}
        for trigger, script in rows:
            kinds.setdefault(script.name, set()).add(trigger.argument or "")
            scripts[script.name] = script
        return [
            EventScript(script=scripts[name], event_kinds=sorted(kinds[name]))
            for name in sorted(scripts)
            if event_kind is None or event_kind in kinds[name]
        ]

    def remove_script(self, name: str) -> bool:
        """Remove a script with its triggers and stores (and the rewards of its reward triggers, but not on Twitch).

        Returns:
            `True` if the script was removed, `False` if it didn't exist
        """
        with self._session() as s:
            script_object: Final = s.get(Script, name)
            if script_object is None:
                return False
            s.delete(script_object)  # CASCADE will delete associated triggers and stores
            s.commit()
            return True

    def remove_triggers(self, script_name: str, kind: TriggerKind) -> bool:
        """Removes the script's triggers of this kind, and the script with its stores if it has no other triggers.
        Returns whether there were any."""
        with self._session() as s:
            triggers: Final = s.exec(
                select(ScriptTrigger).where(ScriptTrigger.script_name == script_name, ScriptTrigger.kind == kind)
            ).all()
            for trigger in triggers:
                self._delete_trigger(s, trigger)
            s.commit()
            return bool(triggers)

    def get_script_stores(self, script_name: str) -> list[ScriptStore]:
        with self._session() as s:
            return list(s.exec(select(ScriptStore).where(ScriptStore.script_name == script_name)).all())

    def get_script_store(self, *, script_name: str, store_name: str) -> Optional[ScriptStore]:
        """Get a specific script store by script name and store name."""
        with self._session() as s:
            return s.get(ScriptStore, (script_name, store_name))

    def update_script_store_value(self, *, script_name: str, store_name: str, value_json: str) -> None:
        """Update the value of a script store."""
        with self._session() as s:
            store: Final = s.get(ScriptStore, (script_name, store_name))
            if store is None:
                raise KeyError(f"ScriptStore '{store_name}' for script '{script_name}' not found")

            store.value_json = value_json
            s.add(store)
            s.commit()

    # Stores of new-language scripts (#491, `chatbot2k.scripting.stores`): the `ScriptStore` row has the type and
    # the value (for a per-user store: the initial value), the users' values of a per-user store are `UserStoreValue`s.

    def write_store_values(
        self,
        *,
        stores: Iterable[tuple[str, ScriptStoreData]] = (),
        user_values: Iterable[UserStoreValue] = (),
        deleted_user_values: Iterable[tuple[str, str, str, str]] = (),
    ) -> None:
        """Writes store values in one transaction: `stores` as `(script name, store)`, `user_values` (replacing the
        user's row) and `deleted_user_values` as `(script name, store name, platform, user ID)`. Values of scripts that
        don't exist (any more) are skipped."""
        store_rows: Final = list(stores)
        users: Final = list(user_values)
        deleted: Final = list(deleted_user_values)
        with self._session() as s:
            names: Final = {name for name, _ in store_rows} | {row.script_name for row in users}
            names.update(script_name for script_name, _, _, _ in deleted)
            existing: Final = set(s.exec(select(Script.name).where(col(Script.name).in_(names))).all())
            for script_name, store in store_rows:
                if script_name in existing:
                    s.merge(_store_rows(script_name, [store])[0])
            for row in users:
                if row.script_name in existing:
                    s.merge(row)
            for key in deleted:
                row = s.get(UserStoreValue, key)
                if row is not None:
                    s.delete(row)
            s.commit()

    def get_user_store_values(self, *, script_name: str, store_name: str) -> list[UserStoreValue]:
        with self._session() as s:
            return list(
                s.exec(
                    select(UserStoreValue).where(
                        UserStoreValue.script_name == script_name, UserStoreValue.store_name == store_name
                    )
                ).all()
            )

    def replace_v3_store_definitions(
        self, script_name: str, *, kept: Iterable[str], new: Iterable[ScriptStoreData]
    ) -> None:
        """When a new-language script is saved: the stores in `kept` keep their rows (and users' values); the `new`
        ones get their row with the initial value and lose their users' values; all other stores of the script are
        deleted with their users' values."""
        kept_names: Final = set(kept)
        new_stores: Final = list(new)
        with self._session() as s:
            for row in s.exec(select(ScriptStore).where(ScriptStore.script_name == script_name)).all():
                if row.store_name not in kept_names:
                    s.delete(row)
            s.exec(
                delete(UserStoreValue)
                .where(
                    col(UserStoreValue.script_name) == script_name,
                    col(UserStoreValue.store_name).not_in(kept_names),
                )
                .execution_options(synchronize_session=False)
            )
            s.flush()
            s.add_all(_store_rows(script_name, new_stores))
            s.commit()

    def get_user_store_values_by_user(self, *, platform: str, user_id: str) -> list[UserStoreValue]:
        """A user's values in per-user stores, by script and store."""
        with self._session() as s:
            return list(
                s.exec(
                    select(UserStoreValue)
                    .where(UserStoreValue.platform == platform, UserStoreValue.user_id == user_id)
                    .order_by(col(UserStoreValue.script_name), col(UserStoreValue.store_name))
                ).all()
            )

    def delete_user_store_value(self, *, script_name: str, store_name: str, platform: str, user_id: str) -> bool:
        """Deletes one user's value of a per-user store. Returns whether there was one."""
        with self._session() as s:
            row: Final = s.get(UserStoreValue, (script_name, store_name, platform, user_id))
            if row is None:
                return False
            s.delete(row)
            s.commit()
            return True

    def delete_user_store_values_by_user(self, *, platform: str, user_id: str) -> int:
        """Deletes a user's values in all per-user stores. Returns how many there were."""
        with self._session() as s:
            result: Final = s.exec(
                delete(UserStoreValue)
                .where(col(UserStoreValue.platform) == platform, col(UserStoreValue.user_id) == user_id)
                .execution_options(synchronize_session=False)
            )
            s.commit()
            return result.rowcount

    @staticmethod
    def _replace_stores(s: Session, script_name: str, stores: Iterable[ScriptStoreData]) -> None:
        for old_store in s.exec(select(ScriptStore).where(ScriptStore.script_name == script_name)).all():
            s.delete(old_store)
        s.flush()
        s.add_all(_store_rows(script_name, stores))

    @staticmethod
    def _delete_trigger(s: Session, trigger: ScriptTrigger) -> None:
        """Deletes the trigger (and its reward), and its script if it has no other trigger. Doesn't commit."""
        script_name: Final = trigger.script_name
        s.delete(trigger)
        s.flush()
        if s.exec(select(ScriptTrigger).where(ScriptTrigger.script_name == script_name)).first() is None:
            script_object = s.get(Script, script_name)
            if script_object is not None:
                s.delete(script_object)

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

    def record_live_notification_channel_live(
        self, *, broadcaster_id: str, started_at: datetime, now: datetime
    ) -> bool:
        """Records that a monitored channel is live (#97): its stream started at `started_at`, and the bot saw it live
        at `now`. Returns whether the channel is monitored."""
        with self._session() as s:
            channel: Final = s.exec(
                select(LiveNotificationChannel).where(LiveNotificationChannel.broadcaster_id == broadcaster_id)
            ).first()
            if channel is None:
                return False
            channel.live_since = started_at
            channel.last_live_at = now if channel.last_live_at is None else max(now, _as_utc(channel.last_live_at))
            s.add(channel)
            s.commit()
            return True

    def update_live_notification_channels_live_status(
        self, *, live_since_by_broadcaster_id: dict[str, datetime], now: datetime, offline_grace: timedelta
    ) -> None:
        """Records the result of a live check of all monitored channels (#97): the channels in
        `live_since_by_broadcaster_id` are live (with their stream's start), all others offline. A channel the bot saw
        live less than `offline_grace` ago stays live (Twitch's API can report a stream a little after its
        `stream.online`)."""
        with self._session() as s:
            for channel in s.exec(select(LiveNotificationChannel)).all():
                started_at = live_since_by_broadcaster_id.get(channel.broadcaster_id)
                if started_at is not None:
                    channel.live_since = started_at
                    channel.last_live_at = now
                elif channel.live_since is not None and (
                    channel.last_live_at is None or now - _as_utc(channel.last_live_at) >= offline_grace
                ):
                    channel.live_since = None
                else:
                    continue
                s.add(channel)
            s.commit()

    def add_pending_soundboard_clip(
        self,
        *,
        name: str,
        filename: str,
        uploader_twitch_id: str,
        uploader_twitch_login: str,
        uploader_twitch_display_name: str,
        may_persist_uploader_info: bool,
        note: Optional[str] = None,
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
                note=note,
            )
            s.add(clip)
            s.commit()

    def update_pending_soundboard_clip(
        self,
        *,
        id_: int,
        name: str,
        may_persist_uploader_info: bool,
        note: Optional[str],
    ) -> None:
        """Update a pending soundboard clip."""
        with self._session() as s:
            clip: Final = s.get(PendingSoundboardClip, id_)
            if clip is None:
                raise KeyError(f"PendingSoundboardClip with ID {id_} not found")
            clip.name = name
            clip.may_persist_uploader_info = may_persist_uploader_info
            clip.note = note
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

    def set_script_editor_view(self, *, twitch_user_id: str, view: str) -> None:
        """Remember the tab of the script editors ("blocks" or "code", #436) the user used last."""
        with self._session() as s:
            user_profile = s.exec(select(UserProfile).where(UserProfile.twitch_user_id == twitch_user_id)).one_or_none()
            if user_profile is None:
                user_profile = UserProfile(twitch_user_id=twitch_user_id)
            user_profile.script_editor_view = view
            s.add(user_profile)
            s.commit()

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
        """Adds a script with a reward trigger (`reward_script.id`), the trigger's reward, and the script's stores."""
        with self._session() as s:
            s.add(
                Script(
                    name=reward_script.script_name,
                    source_code=reward_script.source_code,
                    is_code_public=False,
                )
            )
            s.add(ScriptTrigger(id=reward_script.id, script_name=reward_script.script_name, kind=TriggerKind.REWARD))
            s.flush()
            s.add(
                RewardTrigger(
                    trigger_id=reward_script.id,
                    **{name: getattr(reward_script, name) for name in _REWARD_SETTINGS},
                )
            )
            s.add_all(_store_rows(reward_script.script_name, stores))
            s.commit()

    def get_reward_scripts(self) -> list[RewardScript]:
        """All reward triggers with their scripts, the oldest first."""
        with self._session() as s:
            rows: Final = s.exec(
                select(ScriptTrigger, RewardTrigger, Script)
                .join(RewardTrigger, col(RewardTrigger.trigger_id) == col(ScriptTrigger.id))
                .join(Script, col(Script.name) == col(ScriptTrigger.script_name))
                .order_by(col(RewardTrigger.created_at))
            ).all()
            return [_reward_script(trigger, reward, script) for trigger, reward, script in rows]

    def get_reward_script(self, reward_script_id: str) -> Optional[RewardScript]:
        """The reward trigger with this ID, with its script."""
        with self._session() as s:
            trigger: Final = s.get(ScriptTrigger, reward_script_id)
            reward: Final = s.get(RewardTrigger, reward_script_id)
            if trigger is None or reward is None:
                return None
            script: Final = s.get(Script, trigger.script_name)
            return None if script is None else _reward_script(trigger, reward, script)

    def update_reward_script(self, reward_script: RewardScript, stores: Optional[list[ScriptStoreData]] = None) -> None:
        """Saves the changed reward and the script's code. With `stores`, the script's stores are replaced by them."""
        with self._session() as s:
            reward: Final = s.get(RewardTrigger, reward_script.id)
            script_object: Final = s.get(Script, reward_script.script_name)
            if reward is None or script_object is None:
                raise KeyError(f"Reward script '{reward_script.id}' not found")
            for name in _REWARD_SETTINGS:
                setattr(reward, name, getattr(reward_script, name))
            script_object.source_code = reward_script.source_code
            s.add(reward)
            s.add(script_object)
            if stores is not None:
                self._replace_stores(s, reward_script.script_name, stores)
            s.commit()

    def delete_reward_script(self, reward_script_id: str) -> bool:
        """Deletes the reward trigger with its reward, and its script (with the stores) unless the script has other
        triggers. Returns whether the trigger existed."""
        with self._session() as s:
            trigger: Final = s.get(ScriptTrigger, reward_script_id)
            if trigger is None or trigger.kind != TriggerKind.REWARD:
                return False
            self._delete_trigger(s, trigger)
            s.commit()
            return True

    def get_reward_script_stores(self, reward_script_id: str) -> list[ScriptStore]:
        """The stores of the script of the reward trigger."""
        with self._session() as s:
            trigger: Final = s.get(ScriptTrigger, reward_script_id)
            if trigger is None:
                return []
            return list(s.exec(select(ScriptStore).where(ScriptStore.script_name == trigger.script_name)).all())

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

    def add_twitch_event(self, record: TwitchEventRecord, *, counted: bool = True) -> bool:
        """Records a Twitch event and counts it in the daily statistics of its day (UTC), unless not `counted` (the
        Run button's runs). Returns `False` (and changes nothing) if an event with the same message ID was recorded
        before."""
        with self._session() as s:
            if s.get(TwitchEventRecord, record.message_id) is not None:
                return False
            if counted:
                occurred_at = record.occurred_at
                day = (occurred_at if occurred_at.tzinfo is None else occurred_at.astimezone(UTC)).date()
                statistic = s.get(TwitchEventDailyStatistic, (day, record.kind)) or TwitchEventDailyStatistic(
                    day=day, kind=record.kind
                )
                statistic.count += 1
                statistic.bits += record.bits or 0
                statistic.gift_subs += record.gift_total or 0
                statistic.raid_viewers += record.viewers or 0
                s.add(statistic)
            s.add(record)
            s.commit()
            s.refresh(record)
            return True

    def get_twitch_event(self, message_id: str) -> Optional[TwitchEventRecord]:
        with self._session() as s:
            return s.get(TwitchEventRecord, message_id)

    def set_twitch_event_outcome(self, message_id: str, outcome: str) -> bool:
        """Stores what the event scripts did with the event (#340). Returns whether the event is recorded."""
        with self._session() as s:
            record: Final = s.get(TwitchEventRecord, message_id)
            if record is None:
                return False
            record.outcome = outcome
            s.add(record)
            s.commit()
            return True

    def add_event_script_run(self, run: TwitchEventScriptRun) -> TwitchEventScriptRun:
        """Records that an event script started for an event (#340)."""
        with self._session() as s:
            s.add(run)
            s.commit()
            s.refresh(run)
            return run

    def finish_event_script_run(
        self,
        run_id: int,
        *,
        finished_at: datetime,
        output: Optional[str],
        error: Optional[str],
        error_line: Optional[int],
        warnings: Optional[str] = None,
    ) -> bool:
        """Records how an event script run ended. Returns `False` if the run is gone (e.g. its event was deleted)."""
        with self._session() as s:
            run: Final = s.get(TwitchEventScriptRun, run_id)
            if run is None:
                return False
            run.finished_at = finished_at
            run.output = output
            run.error = error
            run.error_line = error_line
            run.warnings = warnings
            s.add(run)
            s.commit()
            return True

    def get_event_script_runs(self, message_ids: Iterable[str]) -> list[TwitchEventScriptRun]:
        """The script runs of the events, in the order they started."""
        ids: Final = list(message_ids)
        if not ids:
            return []
        with self._session() as s:
            return list(
                s.exec(
                    select(TwitchEventScriptRun)
                    .where(col(TwitchEventScriptRun.message_id).in_(ids))
                    .order_by(col(TwitchEventScriptRun.started_at), col(TwitchEventScriptRun.id))
                ).all()
            )

    def finish_unfinished_event_script_runs(
        self, *, started_before: datetime, finished_at: datetime, error: str
    ) -> set[str]:
        """Marks the runs that started before `started_before` and never finished (the bot stopped meanwhile) as failed
        with `error`. Returns the message IDs of their events."""
        with self._session() as s:
            runs: Final = s.exec(
                select(TwitchEventScriptRun).where(
                    col(TwitchEventScriptRun.finished_at).is_(None),
                    col(TwitchEventScriptRun.started_at) < started_before,
                )
            ).all()
            for run in runs:
                run.finished_at = finished_at
                run.error = error
                s.add(run)
            s.commit()
            return {run.message_id for run in runs}

    def get_recent_twitch_events(self, *, limit: int, kind: Optional[str] = None) -> list[TwitchEventRecord]:
        """The latest events (of the kind, if given), the newest first."""
        with self._session() as s:
            statement = select(TwitchEventRecord)
            if kind is not None:
                statement = statement.where(TwitchEventRecord.kind == kind)
            return list(s.exec(statement.order_by(desc(TwitchEventRecord.occurred_at)).limit(limit)).all())  # type: ignore[arg-type]

    def get_twitch_events_between(
        self, *, since: datetime, until: datetime, kinds: Iterable[str]
    ) -> list[TwitchEventRecord]:
        """The events of the kinds from `since` to `until` (both included), the oldest first."""
        with self._session() as s:
            return list(
                s.exec(
                    select(TwitchEventRecord)
                    .where(col(TwitchEventRecord.kind).in_(list(kinds)))
                    .where(col(TwitchEventRecord.occurred_at) >= since)
                    .where(col(TwitchEventRecord.occurred_at) <= until)
                    .order_by(col(TwitchEventRecord.occurred_at), col(TwitchEventRecord.message_id))
                ).all()
            )

    def count_twitch_events(self) -> int:
        with self._session() as s:
            return s.exec(select(func.count()).select_from(TwitchEventRecord)).one()

    def find_known_twitch_user(self, name: str) -> Optional[tuple[str, str, str]]:
        """A Twitch user the bot has seen in this channel, by login or display name (case-insensitive): in the chat
        (`TwitchChatterCount`, the latest message first), then in the event log (the latest event first). Returns the
        user ID, the login and the display name as last seen; `None` if nobody has that name."""
        wanted: Final = name.lower()
        with self._session() as s:
            chatter: Final = s.exec(
                select(TwitchChatterCount)
                .where(
                    or_(
                        func.lower(TwitchChatterCount.user_login) == wanted,
                        func.lower(TwitchChatterCount.user_display_name) == wanted,
                    )
                )
                .order_by(desc(col(TwitchChatterCount.last_message_at)))
                .limit(1)
            ).first()
            if chatter is not None:
                return chatter.user_id, chatter.user_login, chatter.user_display_name
            event: Final = s.exec(
                select(TwitchEventRecord)
                .where(
                    col(TwitchEventRecord.user_id).is_not(None),
                    or_(
                        func.lower(TwitchEventRecord.user_login) == wanted,
                        func.lower(TwitchEventRecord.user_display_name) == wanted,
                    ),
                )
                .order_by(desc(col(TwitchEventRecord.occurred_at)))
                .limit(1)
            ).first()
            if event is None or event.user_id is None:
                return None
            return event.user_id, event.user_login or "", event.user_display_name or event.user_login or ""

    def get_twitch_events_by_user(self, *, user_id: str) -> list[TwitchEventRecord]:
        """The events a viewer caused, the newest first."""
        with self._session() as s:
            return list(
                s.exec(
                    select(TwitchEventRecord)
                    .where(TwitchEventRecord.user_id == user_id)
                    .order_by(desc(TwitchEventRecord.occurred_at))  # type: ignore[arg-type]
                ).all()
            )

    def delete_twitch_events_by_user(self, *, user_id: str) -> int:
        """Deletes the events a viewer caused (the daily statistics stay: they are anonymous). Returns how many there
        were."""
        with self._session() as s:
            records: Final = s.exec(select(TwitchEventRecord).where(TwitchEventRecord.user_id == user_id)).all()
            for record in records:
                s.delete(record)
            s.commit()
            return len(records)

    def purge_twitch_events(self, *, occurred_before: datetime) -> int:
        """Deletes the events older than `occurred_before` (the daily statistics stay). Returns how many there were."""
        with self._session() as s:
            result: Final = s.exec(
                delete(TwitchEventRecord)
                .where(col(TwitchEventRecord.occurred_at) < occurred_before)
                .execution_options(synchronize_session=False)
            )
            s.commit()
            return result.rowcount

    def get_twitch_event_daily_statistics(
        self, *, since: Optional[date] = None, until: Optional[date] = None
    ) -> list[TwitchEventDailyStatistic]:
        """The daily statistics from `since` to `until` (both included; all if not given), the oldest day first."""
        with self._session() as s:
            statement = select(TwitchEventDailyStatistic)
            if since is not None:
                statement = statement.where(col(TwitchEventDailyStatistic.day) >= since)
            if until is not None:
                statement = statement.where(col(TwitchEventDailyStatistic.day) <= until)
            return list(
                s.exec(
                    statement.order_by(col(TwitchEventDailyStatistic.day), col(TwitchEventDailyStatistic.kind))
                ).all()
            )

    def get_open_twitch_streams(self) -> list[TwitchStream]:
        """The streams without an end (live, or the bot missed their `stream.offline`), the latest first."""
        with self._session() as s:
            return list(
                s.exec(
                    select(TwitchStream)
                    .where(col(TwitchStream.ended_at).is_(None))
                    .order_by(desc(col(TwitchStream.started_at)), desc(col(TwitchStream.id)))
                ).all()
            )

    def get_latest_twitch_stream(self) -> Optional[TwitchStream]:
        """The stream that started last."""
        with self._session() as s:
            return s.exec(
                select(TwitchStream).order_by(desc(col(TwitchStream.started_at)), desc(col(TwitchStream.id))).limit(1)
            ).first()

    def start_twitch_stream(self, *, twitch_stream_id: str, started_at: datetime) -> TwitchStream:
        """Records that a stream started. A stream with the same Twitch ID that was recorded before is reopened (it has
        no end again) and returned instead."""
        with self._session() as s:
            stream: Final = s.exec(
                select(TwitchStream).where(TwitchStream.twitch_stream_id == twitch_stream_id)
            ).first() or TwitchStream(twitch_stream_id=twitch_stream_id, started_at=started_at)
            stream.ended_at = None
            s.add(stream)
            s.commit()
            s.refresh(stream)
            return stream

    def end_twitch_stream(self, stream_id: int, *, ended_at: datetime) -> bool:
        """Records that a stream ended. Returns whether it is recorded."""
        with self._session() as s:
            stream: Final = s.get(TwitchStream, stream_id)
            if stream is None:
                return False
            stream.ended_at = ended_at
            s.add(stream)
            s.commit()
            return True

    def save_twitch_stream_chat_activity(
        self,
        stream_id: int,
        *,
        message_count: int,
        last_message_at: Optional[datetime],
        chatters: Iterable[TwitchChatterCount],
        totals: Iterable[ChatterTotalIncrement] = (),
    ) -> bool:
        """Stores the number of chat messages in a stream, the given viewers' counts in it (replacing their stored
        counts), and adds to the viewers' all-time totals (`totals`), in one transaction. Returns `False` (and stores
        nothing) if the stream isn't recorded."""
        with self._session() as s:
            stream: Final = s.get(TwitchStream, stream_id)
            if stream is None:
                return False
            stream.message_count = message_count
            stream.last_message_at = last_message_at
            s.add(stream)
            for chatter in chatters:
                stored = s.get(TwitchChatterCount, (stream_id, chatter.user_id))
                if stored is None:
                    s.add(
                        TwitchChatterCount(
                            stream_id=stream_id,
                            user_id=chatter.user_id,
                            user_login=chatter.user_login,
                            user_display_name=chatter.user_display_name,
                            message_count=chatter.message_count,
                            last_message_at=chatter.last_message_at,
                        )
                    )
                    continue
                stored.user_login = chatter.user_login
                stored.user_display_name = chatter.user_display_name
                stored.message_count = chatter.message_count
                stored.last_message_at = chatter.last_message_at
                s.add(stored)
            for increment in totals:
                _add_to_chatter_total(s, increment)
            s.commit()
            return True

    def get_twitch_chatter_counts(self, *, stream_id: int) -> list[TwitchChatterCount]:
        """The viewers' message counts in a stream, the most messages first."""
        with self._session() as s:
            return list(
                s.exec(
                    select(TwitchChatterCount)
                    .where(TwitchChatterCount.stream_id == stream_id)
                    .order_by(desc(col(TwitchChatterCount.message_count)), col(TwitchChatterCount.user_id))
                ).all()
            )

    def get_twitch_chatter_counts_by_user(self, *, user_id: str) -> list[tuple[TwitchChatterCount, TwitchStream]]:
        """A viewer's message counts, with their streams, the latest stream first."""
        with self._session() as s:
            return [
                (count, stream)
                for count, stream in s.exec(
                    select(TwitchChatterCount, TwitchStream)
                    .join(TwitchStream, col(TwitchStream.id) == col(TwitchChatterCount.stream_id))
                    .where(TwitchChatterCount.user_id == user_id)
                    .order_by(desc(col(TwitchStream.started_at)), desc(col(TwitchStream.id)))
                ).all()
            ]

    def delete_twitch_chatter_counts_by_user(self, *, user_id: str) -> int:
        """Deletes a viewer's message counts (the streams' totals stay: they are anonymous). Returns how many there
        were."""
        with self._session() as s:
            result: Final = s.exec(
                delete(TwitchChatterCount)
                .where(col(TwitchChatterCount.user_id) == user_id)
                .execution_options(synchronize_session=False)
            )
            s.commit()
            return result.rowcount

    def purge_twitch_chatter_counts(self, *, last_message_before: datetime) -> int:
        """Deletes the message counts whose last message is older than `last_message_before` (the streams' totals
        stay). Returns how many there were."""
        with self._session() as s:
            result: Final = s.exec(
                delete(TwitchChatterCount)
                .where(col(TwitchChatterCount.last_message_at) < last_message_before)
                .execution_options(synchronize_session=False)
            )
            s.commit()
            return result.rowcount

    def get_chatter_total(self, *, platform: str, user_id: str) -> Optional[ChatterTotal]:
        """A viewer's all-time chat total (`None` if they have none)."""
        with self._session() as s:
            return s.get(ChatterTotal, (platform, user_id))

    def delete_chatter_totals_by_user(self, *, platform: str, user_id: str) -> int:
        """Deletes a viewer's all-time chat total. Returns how many rows there were (0 or 1)."""
        with self._session() as s:
            result: Final = s.exec(
                delete(ChatterTotal)
                .where(col(ChatterTotal.platform) == platform, col(ChatterTotal.user_id) == user_id)
                .execution_options(synchronize_session=False)
            )
            s.commit()
            return result.rowcount

    def purge_chatter_totals(self, *, last_message_before: datetime) -> int:
        """Deletes the all-time chat totals whose last message is older than `last_message_before`. Returns how many
        there were."""
        with self._session() as s:
            result: Final = s.exec(
                delete(ChatterTotal)
                .where(col(ChatterTotal.last_message_at) < last_message_before)
                .execution_options(synchronize_session=False)
            )
            s.commit()
            return result.rowcount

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

    def add_quote(self, quote: Quote) -> Quote:
        """Stores a new quote and returns it with its ID."""
        with self._session() as s:
            s.add(quote)
            s.commit()
            s.refresh(quote)
            return quote

    def get_quote(self, *, id_: int) -> Optional[Quote]:
        with self._session() as s:
            return s.get(Quote, id_)

    def get_quote_by_message_id(self, *, message_id: str) -> Optional[Quote]:
        """The quote of a chat message that isn't rejected (there is at most one), if any."""
        with self._session() as s:
            return s.exec(
                select(Quote).where(Quote.message_id == message_id, Quote.status != "rejected").order_by(col(Quote.id))
            ).first()

    def get_shown_quote_ids(self) -> list[int]:
        """The IDs of the quotes `!quote` can show: approved and not hidden."""
        with self._session() as s:
            return [
                id_
                for id_ in s.exec(
                    select(Quote.id).where(Quote.status == "approved", col(Quote.is_hidden_while_banned).is_(False))
                ).all()
                if id_ is not None
            ]

    def decide_quote(self, *, id_: int, status: str, decided_by: str, decided_at: datetime) -> Optional[Quote]:
        """Approves or rejects a quote (`status`). Returns the changed quote, `None` if there is none with this ID."""
        with self._session() as s:
            quote: Final = s.get(Quote, id_)
            if quote is None:
                return None
            quote.status = status
            quote.decided_by = decided_by
            quote.decided_at = decided_at
            s.add(quote)
            s.commit()
            s.refresh(quote)
            return quote

    def delete_quote(self, *, id_: int) -> bool:
        """Deletes a quote (its ID isn't used again). Returns whether it existed."""
        with self._session() as s:
            quote: Final = s.get(Quote, id_)
            if quote is None:
                return False
            s.delete(quote)
            s.commit()
            return True

    def get_number_of_pending_quotes(self) -> int:
        with self._session() as s:
            return s.exec(select(func.count()).select_from(Quote).where(Quote.status == "pending")).one()

    def find_quotes(self, *, status: Optional[str], search: str, limit: int) -> tuple[list[Quote], int]:
        """The quotes with the status (all if `None`) whose text (original or corrected) or quoted person's name
        contains `search` (case-insensitive; "#12" or "12" also finds quote 12), the newest first: at most `limit`, and
        how many there are in total."""
        conditions: Final[list[ColumnElement[bool]]] = [] if status is None else [col(Quote.status) == status]
        term: Final = search.strip()
        if term:
            # `%` and `_` in the search are meant literally.
            escaped = term.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            pattern = f"%{escaped}%"
            matches: list[ColumnElement[bool]] = [
                func.lower(col(Quote.original_text)).like(pattern, escape="\\"),
                func.lower(col(Quote.edited_text)).like(pattern, escape="\\"),
                func.lower(col(Quote.quoted_display_name)).like(pattern, escape="\\"),
                func.lower(col(Quote.quoted_login)).like(pattern, escape="\\"),
            ]
            digits = term.removeprefix("#")
            if digits.isascii() and digits.isdigit() and len(digits) < 10:
                matches.append(col(Quote.id) == int(digits))
            conditions.append(or_(*matches))
        with self._session() as s:
            total: Final = s.exec(select(func.count()).select_from(Quote).where(*conditions)).one()
            quotes: Final = list(
                s.exec(select(Quote).where(*conditions).order_by(desc(col(Quote.id))).limit(limit)).all()
            )
            return quotes, total

    def update_quote_text(self, *, id_: int, edited_text: Optional[str]) -> bool:
        """Sets the corrected text of a quote (`None`: the original is shown). Returns whether the quote exists."""
        with self._session() as s:
            quote: Final = s.get(Quote, id_)
            if quote is None:
                return False
            quote.edited_text = edited_text
            s.add(quote)
            s.commit()
            return True

    def delete_quotes_of_message(self, *, message_id: str) -> list[int]:
        """Deletes the quotes of a chat message (e.g. when Twitch reports that it was deleted). Returns their IDs."""
        with self._session() as s:
            quotes: Final = s.exec(select(Quote).where(Quote.message_id == message_id)).all()
            ids: Final = [quote.id for quote in quotes if quote.id is not None]
            for quote in quotes:
                s.delete(quote)
            s.commit()
            return ids

    def set_quotes_of_user_hidden(self, *, platform: str, user_id: str, hidden: bool) -> list[int]:
        """Hides the quotes of a user while they are banned (`hidden`), or shows them again. Returns the IDs of the
        quotes that changed."""
        with self._session() as s:
            quotes: Final = s.exec(
                select(Quote).where(
                    Quote.quoted_platform == platform,
                    Quote.quoted_user_id == user_id,
                    col(Quote.is_hidden_while_banned).is_(not hidden),
                )
            ).all()
            for quote in quotes:
                quote.is_hidden_while_banned = hidden
                s.add(quote)
            s.commit()
            return [quote.id for quote in quotes if quote.id is not None]

    def has_quotes_of_platform(self, *, platform: str) -> bool:
        """Whether there are quotes of people on this platform (with a user ID)."""
        with self._session() as s:
            return (
                s.exec(
                    select(Quote.id).where(Quote.quoted_platform == platform, col(Quote.quoted_user_id).is_not(None))
                ).first()
                is not None
            )

    def sync_hidden_quotes(self, *, platform: str, banned_user_ids: set[str]) -> tuple[list[int], list[int]]:
        """Hides the quotes of the banned users and shows the hidden quotes of everyone else again. Returns the IDs
        of the quotes that were hidden and of those shown again."""
        hidden: Final[list[int]] = []
        shown: Final[list[int]] = []
        with self._session() as s:
            quotes: Final = s.exec(
                select(Quote).where(Quote.quoted_platform == platform, col(Quote.quoted_user_id).is_not(None))
            ).all()
            for quote in quotes:
                is_banned = quote.quoted_user_id in banned_user_ids
                if quote.is_hidden_while_banned == is_banned or quote.id is None:
                    continue
                quote.is_hidden_while_banned = is_banned
                s.add(quote)
                (hidden if is_banned else shown).append(quote.id)
            s.commit()
        return hidden, shown

    def set_quote_hidden(self, *, id_: int, hidden: bool) -> bool:
        """Hides a quote while its author is banned, or shows it again. Returns whether the quote exists."""
        with self._session() as s:
            quote: Final = s.get(Quote, id_)
            if quote is None:
                return False
            quote.is_hidden_while_banned = hidden
            s.add(quote)
            s.commit()
            return True

    def get_quotes_of_user(self, *, platform: str, user_id: str) -> list[Quote]:
        """The quotes of what a user said, the oldest first."""
        with self._session() as s:
            return list(
                s.exec(
                    select(Quote)
                    .where(Quote.quoted_platform == platform, Quote.quoted_user_id == user_id)
                    .order_by(col(Quote.id))
                ).all()
            )

    def get_quotes_created_by(self, *, platform: str, user_id: str) -> list[Quote]:
        """The quotes a user created, the oldest first."""
        with self._session() as s:
            return list(
                s.exec(
                    select(Quote)
                    .where(Quote.creator_platform == platform, Quote.creator_user_id == user_id)
                    .order_by(col(Quote.id))
                ).all()
            )

    def delete_quotes_of_user(self, *, platform: str, user_id: str) -> int:
        """Deletes the quotes of what a user said. Returns how many there were."""
        with self._session() as s:
            result: Final = s.exec(
                delete(Quote)
                .where(col(Quote.quoted_platform) == platform, col(Quote.quoted_user_id) == user_id)
                .execution_options(synchronize_session=False)
            )
            s.commit()
            return result.rowcount

    def remove_creator_from_quotes(self, *, platform: str, user_id: str) -> int:
        """Removes a user as the creator from the quotes they created (the quotes stay). Returns how many there
        were."""
        with self._session() as s:
            quotes: Final = s.exec(
                select(Quote).where(Quote.creator_platform == platform, Quote.creator_user_id == user_id)
            ).all()
            for quote in quotes:
                quote.creator_platform = None
                quote.creator_user_id = None
                quote.creator_login = None
                quote.creator_display_name = None
                s.add(quote)
            s.commit()
            return len(quotes)

    def get_mixer_channel_settings(self) -> list[MixerChannelSetting]:
        """The saved settings of the audio mixer's channels (channels that were never changed have no row)."""
        with self._session() as s:
            return list(s.exec(select(MixerChannelSetting)).all())

    def get_mixer_effect_chains(self) -> list[MixerEffectChain]:
        """The saved effect chains of the audio mixer's strips (strips that were never changed have no row)."""
        with self._session() as s:
            return list(s.exec(select(MixerEffectChain)).all())

    def store_mixer_effect_chain(self, chain: MixerEffectChain) -> None:
        """Saves the effect chain of a strip of the audio mixer (validated by `chatbot2k.mixer`)."""
        with self._session() as s:
            s.merge(chain)
            s.commit()

    def store_mixer_channel_setting(
        self,
        *,
        channel: str,
        volume: float,
        is_muted: bool,
        input_gain_db: float = 0.0,
        is_soloed: bool = False,
    ) -> None:
        """Saves a channel strip of the audio mixer (the ranges are checked by `chatbot2k.mixer`)."""
        with self._session() as s:
            s.merge(
                MixerChannelSetting(
                    channel=channel,
                    input_gain_db=input_gain_db,
                    volume=volume,
                    is_muted=is_muted,
                    is_soloed=is_soloed,
                )
            )
            s.commit()

    def get_stage_layers(self) -> list[StageLayer]:
        """The layers of the Stage (#346), from the bottom to the top."""
        with self._session() as s:
            return list(s.exec(select(StageLayer).order_by(col(StageLayer.position), col(StageLayer.id))).all())

    def get_stage_layer(self, layer_id: int) -> Optional[StageLayer]:
        with self._session() as s:
            return s.get(StageLayer, layer_id)

    def add_stage_layer(self, name: str) -> StageLayer:
        """Adds a layer on top of the others."""
        with self._session() as s:
            count: Final = s.exec(select(func.count()).select_from(StageLayer)).one()
            top: Final = s.exec(select(func.max(StageLayer.position))).one() if count else -1
            layer: Final = StageLayer(name=name, position=top + 1)
            s.add(layer)
            s.commit()
            s.refresh(layer)
            return layer

    def update_stage_layer(
        self,
        layer_id: int,
        *,
        name: Optional[str] = None,
        is_visible: Optional[bool] = None,
        volume: Optional[float] = None,
        is_muted: Optional[bool] = None,
        plays_while_hidden: Optional[bool] = None,
        input_gain_db: Optional[float] = None,
        is_soloed: Optional[bool] = None,
        icon: Optional[str] = None,
        group_id: Optional[int] = None,
        clear_group: bool = False,
        sends_json: Optional[str] = None,
    ) -> Optional[StageLayer]:
        """Changes the given settings of a layer (the ranges are checked by `chatbot2k.stage.layers`). `None` if there
        is no such layer."""
        with self._session() as s:
            layer: Final = s.get(StageLayer, layer_id)
            if layer is None:
                return None
            if name is not None:
                layer.name = name
            if is_visible is not None:
                layer.is_visible = is_visible
            if volume is not None:
                layer.volume = volume
            if is_muted is not None:
                layer.is_muted = is_muted
            if plays_while_hidden is not None:
                layer.plays_while_hidden = plays_while_hidden
            if input_gain_db is not None:
                layer.input_gain_db = input_gain_db
            if is_soloed is not None:
                layer.is_soloed = is_soloed
            if icon is not None:
                layer.icon = icon
            if group_id is not None:
                layer.group_id = group_id
            if clear_group:
                layer.group_id = None
            if sends_json is not None:
                layer.sends_json = sends_json
            s.add(layer)
            s.commit()
            s.refresh(layer)
            return layer

    def reorder_stage_layers(self, layer_ids: list[int]) -> None:
        """Puts the layers in this order (the first at the bottom). Layers not listed keep their place above them."""
        with self._session() as s:
            layers: Final = {layer.id: layer for layer in s.exec(select(StageLayer)).all()}
            rest: Final = sorted(
                (layer for layer_id, layer in layers.items() if layer_id not in layer_ids),
                key=lambda layer: (layer.position, layer.id or 0),
            )
            ordered: Final = [layers[layer_id] for layer_id in layer_ids if layer_id in layers] + rest
            for position, layer in enumerate(ordered):
                layer.position = position
                s.add(layer)
            s.commit()

    def delete_stage_layer(self, layer_id: int) -> bool:
        """Deletes a layer; the kinds of sound routed to it play on no layer again."""
        with self._session() as s:
            layer: Final = s.get(StageLayer, layer_id)
            if layer is None:
                return False
            s.exec(
                delete(StageSoundRoute)
                .where(col(StageSoundRoute.layer_id) == layer_id)
                .execution_options(synchronize_session=False)
            )
            # Its strip's effects (#435, #398).
            chain: Final = s.get(MixerEffectChain, f"layer-{layer_id}")
            if chain is not None:
                s.delete(chain)
            s.delete(layer)
            s.commit()
            return True

    def get_mixer_groups(self) -> list[MixerGroup]:
        """The groups of the audio mixer (#435), in their order."""
        with self._session() as s:
            return list(s.exec(select(MixerGroup).order_by(col(MixerGroup.position), col(MixerGroup.id))).all())

    def add_mixer_group(self, name: str, *, icon: str) -> MixerGroup:
        """Adds a group after the others."""
        with self._session() as s:
            count: Final = s.exec(select(func.count()).select_from(MixerGroup)).one()
            last: Final = s.exec(select(func.max(MixerGroup.position))).one() if count else -1
            group: Final = MixerGroup(name=name, position=last + 1, icon=icon)
            s.add(group)
            s.commit()
            s.refresh(group)
            return group

    def update_mixer_group(
        self,
        group_id: int,
        *,
        name: Optional[str] = None,
        icon: Optional[str] = None,
        input_gain_db: Optional[float] = None,
        volume: Optional[float] = None,
        is_muted: Optional[bool] = None,
        is_soloed: Optional[bool] = None,
        output: Optional[str] = None,
    ) -> Optional[MixerGroup]:
        """Changes the given settings of a group (checked by `chatbot2k.mixer`). `None` if there is no such group."""
        with self._session() as s:
            group: Final = s.get(MixerGroup, group_id)
            if group is None:
                return None
            for field, value in (
                ("name", name),
                ("icon", icon),
                ("input_gain_db", input_gain_db),
                ("volume", volume),
                ("is_muted", is_muted),
                ("is_soloed", is_soloed),
                ("output", output),
            ):
                if value is not None:
                    setattr(group, field, value)
            s.add(group)
            s.commit()
            s.refresh(group)
            return group

    def delete_mixer_group(self, group_id: int) -> bool:
        """Deletes a group; the layers that fed it feed the master again."""
        with self._session() as s:
            group: Final = s.get(MixerGroup, group_id)
            if group is None:
                return False
            for layer in s.exec(select(StageLayer).where(col(StageLayer.group_id) == group_id)).all():
                layer.group_id = None
                s.add(layer)
            chain: Final = s.get(MixerEffectChain, f"group-{group_id}")
            if chain is not None:
                s.delete(chain)
            s.delete(group)
            s.commit()
            return True

    def get_stage_sound_routes(self) -> list[StageSoundRoute]:
        with self._session() as s:
            return list(s.exec(select(StageSoundRoute)).all())

    def set_stage_sound_route(self, sound_kind: str, layer_id: Optional[int]) -> None:
        """Routes a kind of sound to a layer (`None`: to no layer)."""
        with self._session() as s:
            route: Final = s.get(StageSoundRoute, sound_kind)
            if route is not None:
                s.delete(route)
                s.flush()
            if layer_id is not None:
                s.add(StageSoundRoute(sound_kind=sound_kind, layer_id=layer_id))
            s.commit()

    def get_stage_elements(self) -> list[StageElement]:
        """The persistent elements of the overlay, oldest first."""
        with self._session() as s:
            return list(s.exec(select(StageElement).order_by(col(StageElement.created_at), col(StageElement.id))).all())

    def add_stage_element(self, element_id: str, data: str) -> None:
        with self._session() as s:
            s.add(StageElement(id=element_id, data=data, created_at=datetime.now(UTC)))
            s.commit()

    def delete_stage_element(self, element_id: str) -> bool:
        with self._session() as s:
            element: Final = s.get(StageElement, element_id)
            if element is None:
                return False
            s.delete(element)
            s.commit()
            return True

    def get_discord_script_channels(self) -> list[DiscordScriptChannel]:
        """The Discord channels scripts post to with 'discord_send', by name."""
        with self._session() as s:
            return list(s.exec(select(DiscordScriptChannel).order_by(col(DiscordScriptChannel.name))).all())

    def get_discord_script_channel(self, name: str) -> Optional[DiscordScriptChannel]:
        with self._session() as s:
            return s.get(DiscordScriptChannel, name)

    def add_discord_script_channel(
        self, *, name: str, discord_channel_id: int, discord_channel_name: str, allow_pings: bool = False
    ) -> None:
        """Raises `ValueError` if the name is taken."""
        with self._session() as s:
            if s.get(DiscordScriptChannel, name) is not None:
                raise ValueError(f"Discord channel '{name}' already exists")
            s.add(
                DiscordScriptChannel(
                    name=name,
                    discord_channel_id=discord_channel_id,
                    discord_channel_name=discord_channel_name,
                    allow_pings=allow_pings,
                )
            )
            s.commit()

    def update_discord_script_channel(
        self, *, old_name: str, name: str, discord_channel_id: int, discord_channel_name: str, allow_pings: bool = False
    ) -> None:
        """Renames the channel and changes the Discord channel it stands for, at once. Raises `KeyError` if it doesn't
        exist, `ValueError` if the new name is taken."""
        with self._session() as s:
            channel = s.get(DiscordScriptChannel, old_name)
            if channel is None:
                raise KeyError(f"Discord channel '{old_name}' not found")
            if name != old_name and s.get(DiscordScriptChannel, name) is not None:
                raise ValueError(f"Discord channel '{name}' already exists")
            s.delete(channel)
            s.flush()
            s.add(
                DiscordScriptChannel(
                    name=name,
                    discord_channel_id=discord_channel_id,
                    discord_channel_name=discord_channel_name,
                    allow_pings=allow_pings,
                )
            )
            s.commit()

    def remove_discord_script_channel(self, name: str) -> None:
        """Raises `KeyError` if it doesn't exist."""
        with self._session() as s:
            channel = s.get(DiscordScriptChannel, name)
            if channel is None:
                raise KeyError(f"Discord channel '{name}' not found")
            s.delete(channel)
            s.commit()

    def get_stage_assets(self) -> list[StageAsset]:
        """The assets of the Stage (#348), by name."""
        with self._session() as s:
            return list(s.exec(select(StageAsset).order_by(col(StageAsset.name))).all())

    def get_stage_asset(self, asset_id: str) -> Optional[StageAsset]:
        """An asset by its ID (#704)."""
        with self._session() as s:
            return s.get(StageAsset, asset_id)

    def get_stage_asset_by_name(self, name: str) -> Optional[StageAsset]:
        """An asset by its name (normalized)."""
        with self._session() as s:
            return s.exec(select(StageAsset).where(col(StageAsset.name) == name)).first()

    def put_stage_asset(
        self,
        *,
        name: str,
        kind: str,
        filename: str,
        size_bytes: int,
        uploaded_at: datetime,
        description: str = "",
        length_ms: Optional[int] = None,
        sha256: Optional[str] = None,
        asset_id: Optional[str] = None,
    ) -> Optional[StageAsset]:
        """Adds an asset (with a new ID, or `asset_id`), or replaces the file of the one with this name (its ID stays,
        and so does its description unless a new one is given). Returns the replaced asset (`None` if there was none),
        so that its file can be deleted. `length_ms`: as measured (`chatbot2k.stage.asset_lengths`); `sha256`: the
        file's hash (`chatbot2k.stage.asset_hashes`)."""
        from chatbot2k.stage.assets import new_asset_id  # noqa: PLC0415 (the stage package imports this module)

        with self._session() as s:
            existing: Final = s.exec(select(StageAsset).where(col(StageAsset.name) == name)).first()
            replaced: Final = None if existing is None else StageAsset.model_validate(existing.model_dump())
            if existing is None:
                s.add(
                    StageAsset(
                        id=asset_id or new_asset_id(lambda candidate: s.get(StageAsset, candidate) is not None),
                        name=name,
                        kind=kind,
                        filename=filename,
                        size_bytes=size_bytes,
                        uploaded_at=uploaded_at,
                        description=description,
                        length_ms=length_ms,
                        length_measured=True,
                        sha256=sha256,
                    )
                )
            else:
                existing.kind = kind
                existing.filename = filename
                existing.size_bytes = size_bytes
                existing.uploaded_at = uploaded_at
                existing.length_ms = length_ms
                existing.length_measured = True
                existing.sha256 = sha256
                if description:
                    existing.description = description
                s.add(existing)
            s.commit()
            return replaced

    def get_unmeasured_stage_assets(self) -> list[StageAsset]:
        """The assets whose length was never measured (uploaded before #683)."""
        with self._session() as s:
            return list(s.exec(select(StageAsset).where(col(StageAsset.length_measured).is_(False))).all())

    def set_stage_asset_length(self, *, asset_id: str, filename: str, length_ms: Optional[int]) -> None:
        """Stores a measured length, unless the asset was deleted or replaced (another file) in the meantime."""
        with self._session() as s:
            asset: Final = s.get(StageAsset, asset_id)
            if asset is None or asset.filename != filename:
                return
            asset.length_ms = length_ms
            asset.length_measured = True
            s.add(asset)
            s.commit()

    def find_stage_asset_by_sha256(self, sha256: str) -> Optional[StageAsset]:
        """An asset whose file has this hash (#700; the first by name if there are several), or `None`."""
        with self._session() as s:
            return s.exec(
                select(StageAsset).where(col(StageAsset.sha256) == sha256).order_by(col(StageAsset.name))
            ).first()

    def get_unhashed_stage_assets(self) -> list[StageAsset]:
        """The assets without a hash of their file (uploaded before #700)."""
        with self._session() as s:
            return list(
                s.exec(select(StageAsset).where(col(StageAsset.sha256).is_(None)).order_by(col(StageAsset.name))).all()
            )

    def set_stage_asset_sha256(self, *, asset_id: str, filename: str, sha256: str) -> None:
        """Stores a file's hash, unless the asset was deleted or replaced (another file) in the meantime."""
        with self._session() as s:
            asset: Final = s.get(StageAsset, asset_id)
            if asset is None or asset.filename != filename:
                return
            asset.sha256 = sha256
            s.add(asset)
            s.commit()

    def set_stage_asset_kind(self, *, asset_id: str, filename: str, kind: str, length_ms: Optional[int]) -> None:
        """Changes an asset's kind and length (an animated WebP that was an image, #702), unless the asset was deleted
        or replaced (another file) in the meantime."""
        with self._session() as s:
            asset: Final = s.get(StageAsset, asset_id)
            if asset is None or asset.filename != filename:
                return
            asset.kind = kind
            asset.length_ms = length_ms
            asset.length_measured = True
            s.add(asset)
            s.commit()

    def update_stage_asset(self, *, asset_id: str, name: str, description: str) -> None:
        """Renames an asset and changes its description (its ID stays, #704). Raises `KeyError` if it doesn't exist,
        `ValueError` if the new name is taken."""
        with self._session() as s:
            asset: Final = s.get(StageAsset, asset_id)
            if asset is None:
                raise KeyError(f"Asset '{asset_id}' not found")
            if name != asset.name:
                taken = s.exec(select(StageAsset).where(col(StageAsset.name) == name)).first()
                if taken is not None:
                    raise ValueError(f"Asset '{name}' already exists")
                asset.name = name
            asset.description = description
            s.add(asset)
            s.commit()

    def remove_stage_asset(self, asset_id: str) -> StageAsset:
        """Deletes an asset and returns it (to delete its file). Raises `KeyError` if it doesn't exist."""
        with self._session() as s:
            asset: Final = s.get(StageAsset, asset_id)
            if asset is None:
                raise KeyError(f"Asset '{asset_id}' not found")
            removed: Final = StageAsset.model_validate(asset.model_dump())
            s.delete(asset)
            s.commit()
            return removed

    def get_stored_templates(self) -> list[StoredTemplate]:
        """The templates the broadcaster made (#578), by name."""
        with self._session() as s:
            return list(s.exec(select(StoredTemplate).order_by(col(StoredTemplate.name))).all())

    def get_stored_template(self, name: str) -> Optional[StoredTemplate]:
        with self._session() as s:
            return s.get(StoredTemplate, name)

    def add_stored_template(self, *, name: str, data: str, now: datetime) -> None:
        """Raises `ValueError` if there is a template with this name."""
        with self._session() as s:
            if s.get(StoredTemplate, name) is not None:
                raise ValueError(f"Template '{name}' already exists")
            s.add(StoredTemplate(name=name, data=data, created_at=now, updated_at=now))
            s.commit()

    def update_stored_template(self, *, old_name: str, name: str, data: str, now: datetime) -> None:
        """Replaces a template's data and renames it (`created_at` stays). Raises `KeyError` if it doesn't exist,
        `ValueError` if the new name is taken."""
        with self._session() as s:
            template = s.get(StoredTemplate, old_name)
            if template is None:
                raise KeyError(f"Template '{old_name}' not found")
            if name != old_name:
                if s.get(StoredTemplate, name) is not None:
                    raise ValueError(f"Template '{name}' already exists")
                created_at: Final = template.created_at
                managed_by: Final = template.managed_by_alert_id
                s.delete(template)
                s.flush()
                template = StoredTemplate(
                    name=name, data=data, created_at=created_at, updated_at=now, managed_by_alert_id=managed_by
                )
                s.add(template)
            else:
                template.data = data
                template.updated_at = now
            s.commit()

    def remove_stored_template(self, name: str) -> None:
        """Raises `KeyError` if it doesn't exist."""
        with self._session() as s:
            template: Final = s.get(StoredTemplate, name)
            if template is None:
                raise KeyError(f"Template '{name}' not found")
            s.delete(template)
            s.commit()

    # --- Alerts of the alert editor (#349, `chatbot2k.alerts.service`) ---

    def get_stage_alerts(self) -> list[StageAlert]:
        """The alerts, by name."""
        with self._session() as s:
            return list(s.exec(select(StageAlert).order_by(func.lower(StageAlert.name))).all())

    def get_stage_alert(self, alert_id: str) -> Optional[StageAlert]:
        with self._session() as s:
            return s.get(StageAlert, alert_id)

    def find_stage_alert_by_name(self, name: str) -> Optional[StageAlert]:
        """The alert with this name, case ignored."""
        with self._session() as s:
            return s.exec(select(StageAlert).where(func.lower(StageAlert.name) == name.lower())).first()

    def add_stage_alert(
        self,
        *,
        alert_id: str,
        name: str,
        event_kind: str,
        document_json: str,
        operation_json: str,
        author: str,
        now: datetime,
    ) -> None:
        """Adds an alert with its first revision (1). Raises `ValueError` if the ID or the name is taken."""
        with self._session() as s:
            if s.get(StageAlert, alert_id) is not None:
                raise ValueError(f"Alert '{alert_id}' already exists")
            if s.exec(select(StageAlert).where(func.lower(StageAlert.name) == name.lower())).first() is not None:
                raise ValueError(f"An alert named '{name}' already exists")
            s.add(
                StageAlert(
                    id=alert_id,
                    name=name,
                    event_kind=event_kind,
                    draft_json=document_json,
                    draft_revision=1,
                    created_at=now,
                    updated_at=now,
                )
            )
            s.flush()
            s.add(
                StageAlertRevision(
                    alert_id=alert_id,
                    revision=1,
                    document_json=document_json,
                    operation_json=operation_json,
                    author=author,
                    created_at=now,
                )
            )
            s.commit()

    def _stage_alert_at(self, s: Session, alert_id: str, base_revision: int) -> StageAlert:
        alert: Final = s.get(StageAlert, alert_id)
        if alert is None:
            raise KeyError(f"Alert '{alert_id}' not found")
        if alert.draft_revision != base_revision:
            raise StageAlertConflict(alert.draft_revision)
        return alert

    def add_stage_alert_revision(
        self,
        *,
        alert_id: str,
        base_revision: int,
        name: str,
        document_json: str,
        operation_json: str,
        author: str,
        now: datetime,
        keep: int,
    ) -> int:
        """Stores a new draft revision made from `base_revision` (which must be the draft's revision) and moves the
        draft to it. Deletes all but the last `keep` revisions, except published ones. Returns the new revision's
        number. Raises `KeyError` if the alert doesn't exist, `StageAlertConflict` if `base_revision` isn't the
        draft's revision, `ValueError` if another alert has the name."""
        with self._session() as s:
            alert: Final = self._stage_alert_at(s, alert_id, base_revision)
            self._check_stage_alert_name(s, alert_id, name)
            newest: Final = s.exec(
                select(func.max(StageAlertRevision.revision)).where(StageAlertRevision.alert_id == alert_id)
            ).one()
            revision: Final = (newest or 0) + 1
            s.add(
                StageAlertRevision(
                    alert_id=alert_id,
                    revision=revision,
                    parent_revision=base_revision,
                    document_json=document_json,
                    operation_json=operation_json,
                    author=author,
                    created_at=now,
                )
            )
            alert.name = name
            alert.draft_json = document_json
            alert.draft_revision = revision
            alert.updated_at = now
            s.add(alert)
            s.flush()
            kept: Final = (
                select(StageAlertRevision.revision)
                .where(StageAlertRevision.alert_id == alert_id)
                .order_by(desc(StageAlertRevision.revision))
                .limit(keep)
            )
            s.exec(
                delete(StageAlertRevision).where(
                    col(StageAlertRevision.alert_id) == alert_id,
                    col(StageAlertRevision.is_published).is_(False),
                    col(StageAlertRevision.revision).not_in(kept),
                )
            )
            s.commit()
            return revision

    @staticmethod
    def _check_stage_alert_name(s: Session, alert_id: str, name: str) -> None:
        other: Final = s.exec(
            select(StageAlert).where(func.lower(StageAlert.name) == name.lower(), StageAlert.id != alert_id)
        ).first()
        if other is not None:
            raise ValueError(f"An alert named '{name}' already exists")

    def move_stage_alert_draft(
        self, *, alert_id: str, base_revision: int, revision: int, name: str, now: datetime
    ) -> None:
        """Moves the draft to a stored revision (undo and redo). Raises like `add_stage_alert_revision`, and `KeyError`
        if the revision isn't stored."""
        with self._session() as s:
            alert: Final = self._stage_alert_at(s, alert_id, base_revision)
            target: Final = s.get(StageAlertRevision, (alert_id, revision))
            if target is None:
                raise KeyError(f"Revision {revision} of alert '{alert_id}' not found")
            self._check_stage_alert_name(s, alert_id, name)
            alert.name = name
            alert.draft_json = target.document_json
            alert.draft_revision = revision
            alert.updated_at = now
            s.add(alert)
            s.commit()

    def get_stage_alert_revision(self, alert_id: str, revision: int) -> Optional[StageAlertRevision]:
        with self._session() as s:
            return s.get(StageAlertRevision, (alert_id, revision))

    def get_stage_alert_revisions(self, alert_id: str) -> list[StageAlertRevision]:
        """The stored revisions of an alert, the newest first."""
        with self._session() as s:
            return list(
                s.exec(
                    select(StageAlertRevision)
                    .where(StageAlertRevision.alert_id == alert_id)
                    .order_by(desc(StageAlertRevision.revision))
                ).all()
            )

    def get_stage_alert_redo_revision(self, alert_id: str, revision: int) -> Optional[StageAlertRevision]:
        """The newest stored revision made from `revision` (what redo goes to)."""
        with self._session() as s:
            return s.exec(
                select(StageAlertRevision)
                .where(StageAlertRevision.alert_id == alert_id, StageAlertRevision.parent_revision == revision)
                .order_by(desc(StageAlertRevision.revision))
            ).first()

    def publish_stage_alert(  # noqa: PLR0913
        self,
        *,
        alert_id: str,
        base_revision: int,
        now: datetime,
        script: Optional[AlertScriptRow] = None,
        templates: Iterable[tuple[str, str]] = (),
    ) -> None:
        """Publishes the draft: marks its revision as published (kept for good) and stores it as the published
        document. With `script`, in the same transaction: writes the alert's script (creates it, or replaces the code,
        the triggers and the run settings of the one it manages; whether it's switched off stays) and its templates
        (`(name, data)`; the alert's other templates are deleted). Raises like `add_stage_alert_revision`, and
        `ValueError` if a script or template of the name exists that the alert doesn't manage."""
        with self._session() as s:
            alert: Final = self._stage_alert_at(s, alert_id, base_revision)
            revision: Final = s.get(StageAlertRevision, (alert_id, alert.draft_revision))
            if revision is None:
                raise KeyError(f"Revision {alert.draft_revision} of alert '{alert_id}' not found")
            if script is not None:
                self._write_alert_templates(s, alert_id, templates, now)
                self._write_alert_script(s, alert_id, script)
                alert.script_name = script.name
            revision.is_published = True
            alert.published_json = alert.draft_json
            alert.published_revision = alert.draft_revision
            alert.updated_at = now
            s.add(revision)
            s.add(alert)
            s.commit()

    def replace_stage_alert_published(
        self,
        *,
        alert_id: str,
        document_json: str,
        now: datetime,
        script: Optional[AlertScriptRow] = None,
        templates: Iterable[tuple[str, str]] = (),
    ) -> None:
        """Replaces the published document of an alert without publishing its draft (a deleted asset taken out of
        it, #703): the draft, the history and the published revision's number stay. With `script`, writes the alert's
        script and templates in the same transaction, as `publish_stage_alert` does. Raises `KeyError` if the alert
        doesn't exist, `ValueError` if it was never published or a script or template of the name exists that the
        alert doesn't manage."""
        with self._session() as s:
            alert: Final = s.get(StageAlert, alert_id)
            if alert is None:
                raise KeyError(f"Alert '{alert_id}' not found")
            if alert.published_json is None:
                raise ValueError(f"Alert '{alert_id}' was never published")
            if script is not None:
                self._write_alert_templates(s, alert_id, templates, now)
                self._write_alert_script(s, alert_id, script)
                alert.script_name = script.name
            alert.published_json = document_json
            alert.updated_at = now
            s.add(alert)
            s.commit()

    @staticmethod
    def _write_alert_templates(s: Session, alert_id: str, templates: Iterable[tuple[str, str]], now: datetime) -> None:
        wanted: Final = dict(templates)
        managed: Final = s.exec(select(StoredTemplate).where(StoredTemplate.managed_by_alert_id == alert_id)).all()
        for row in managed:
            if row.name not in wanted:
                s.delete(row)
        s.flush()
        for name, data in wanted.items():
            row = s.get(StoredTemplate, name)
            if row is None:
                s.add(
                    StoredTemplate(name=name, data=data, created_at=now, updated_at=now, managed_by_alert_id=alert_id)
                )
            elif row.managed_by_alert_id == alert_id:
                row.data = data
                row.updated_at = now
                s.add(row)
            else:
                raise ValueError(f"Template '{name}' already exists")

    @staticmethod
    def _write_alert_script(s: Session, alert_id: str, script: AlertScriptRow) -> None:
        row = s.get(Script, script.name)
        if row is None:
            row = Script(
                name=script.name,
                source_code=script.source_code,
                is_code_public=False,
                language_version=3,
                managed_by_alert_id=alert_id,
            )
        elif row.managed_by_alert_id != alert_id:
            raise ValueError(f"Script '{script.name}' already exists")
        row.source_code = script.source_code
        row.compile_error = None
        row.language_version = 3
        row.run_mode = script.run_mode
        row.lane = script.lane
        s.add(row)
        s.flush()
        kept = False
        for trigger in s.exec(select(ScriptTrigger).where(ScriptTrigger.script_name == script.name)).all():
            if trigger.kind == TriggerKind.EVENT and trigger.argument == script.event_kind and not kept:
                kept = True
            else:
                s.delete(trigger)
        if not kept:
            s.add(
                ScriptTrigger(
                    id=uuid4().hex, script_name=script.name, kind=TriggerKind.EVENT, argument=script.event_kind
                )
            )

    def remove_stage_alert(self, *, alert_id: str, base_revision: int) -> list[str]:
        """Deletes an alert, its revisions, the stored templates it manages and the script it manages (with its
        triggers and stores). Returns the names of the deleted scripts. Raises like `add_stage_alert_revision`."""
        with self._session() as s:
            alert: Final = self._stage_alert_at(s, alert_id, base_revision)
            s.exec(delete(StoredTemplate).where(col(StoredTemplate.managed_by_alert_id) == alert_id))
            scripts: Final = s.exec(select(Script).where(Script.managed_by_alert_id == alert_id)).all()
            names: Final = [script.name for script in scripts]
            for script in scripts:
                s.delete(script)
            s.flush()
            s.delete(alert)
            s.commit()
            return names

    def convert_stage_alert(self, *, alert_id: str, base_revision: int, source_code: str) -> Optional[str]:
        """Turns an alert into an ordinary script for good: the script it manages (with `source_code`) and its stored
        templates become ordinary ones, and the alert with its revisions is deleted. Returns the script's name (`None`
        if it has none). Raises like `add_stage_alert_revision`."""
        with self._session() as s:
            alert: Final = self._stage_alert_at(s, alert_id, base_revision)
            script: Final = s.exec(select(Script).where(Script.managed_by_alert_id == alert_id)).first()
            name: Final = None if script is None else script.name
            if script is not None:
                script.managed_by_alert_id = None
                script.source_code = source_code
                s.add(script)
            for template in s.exec(select(StoredTemplate).where(StoredTemplate.managed_by_alert_id == alert_id)).all():
                template.managed_by_alert_id = None
                s.add(template)
            s.flush()
            s.delete(alert)
            s.commit()
            return name

    # region Roles (#505)

    def get_roles(self) -> list[Role]:
        """All roles, ordered by ID."""
        with self._session() as s:
            return list(s.exec(select(Role).order_by(col(Role.id))).all())

    def update_role_rule(self, *, role_id: int, rule_source: str, now: datetime) -> None:
        """Replaces a role's rule (and counts the change)."""
        with self._session() as s:
            role: Final = s.get(Role, role_id)
            if role is None:
                raise KeyError(f"Role {role_id} not found")
            role.rule_source = rule_source
            role.revision += 1
            role.updated_at = now
            s.add(role)
            s.commit()

    def add_role(self, *, key: str, name: str, description: str, rule_source: str, now: datetime) -> Role:
        """Adds a role (the roles page, R6)."""
        with self._session() as s:
            role: Final = Role(
                key=key, name=name, description=description, rule_source=rule_source, created_at=now, updated_at=now
            )
            s.add(role)
            s.commit()
            s.refresh(role)
            return role

    def update_role(  # noqa: PLR0913
        self, *, role_id: int, key: str, name: str, description: str, rule_source: str, now: datetime
    ) -> None:
        """Changes a role (and counts the change)."""
        with self._session() as s:
            role: Final = s.get(Role, role_id)
            if role is None:
                raise KeyError(f"Role {role_id} not found")
            role.key = key
            role.name = name
            role.description = description
            role.rule_source = rule_source
            role.revision += 1
            role.updated_at = now
            s.add(role)
            s.commit()

    def delete_role(self, role_id: int) -> bool:
        """Deletes a role and its hand-picked members. Returns whether it existed. Raises if an audience or a grant
        still uses it (foreign keys with `RESTRICT`)."""
        with self._session() as s:
            role: Final = s.get(Role, role_id)
            if role is None:
                return False
            s.exec(delete(RoleMember).where(col(RoleMember.role_id) == role_id))
            s.delete(role)
            s.commit()
            return True

    def get_role_members(self) -> list[RoleMember]:
        """The hand-picked members of all roles."""
        with self._session() as s:
            return list(s.exec(select(RoleMember)).all())

    def add_role_member(self, *, role_id: int, platform: str, user_id: str, user_name: str, now: datetime) -> bool:
        """Adds a hand-picked member to a role. Returns whether they weren't one yet."""
        with self._session() as s:
            existing: Final = s.exec(
                select(RoleMember).where(
                    col(RoleMember.role_id) == role_id,
                    col(RoleMember.platform) == platform,
                    col(RoleMember.user_id) == user_id,
                )
            ).first()
            if existing is not None:
                return False
            s.add(RoleMember(role_id=role_id, platform=platform, user_id=user_id, user_name=user_name, added_at=now))
            s.commit()
            return True

    def remove_role_member(self, *, role_id: int, member_id: int) -> bool:
        """Removes a hand-picked member of a role. Returns whether there was one."""
        with self._session() as s:
            member: Final = s.get(RoleMember, member_id)
            if member is None or member.role_id != role_id:
                return False
            s.delete(member)
            s.commit()
            return True

    def get_role_members_by_user(self, *, platform: str, user_id: str) -> list[RoleMember]:
        """The roles a user is a hand-picked member of (the privacy page)."""
        with self._session() as s:
            return list(
                s.exec(
                    select(RoleMember)
                    .where(col(RoleMember.platform) == platform, col(RoleMember.user_id) == user_id)
                    .order_by(col(RoleMember.id))
                ).all()
            )

    def delete_role_members_by_user(self, *, platform: str, user_id: str, role_id: Optional[int] = None) -> int:
        """Removes a user from the member lists of all roles (or of one). Returns how many memberships there were."""
        with self._session() as s:
            statement = delete(RoleMember).where(
                col(RoleMember.platform) == platform, col(RoleMember.user_id) == user_id
            )
            if role_id is not None:
                statement = statement.where(col(RoleMember.role_id) == role_id)
            result: Final = s.exec(statement.execution_options(synchronize_session=False))
            s.commit()
            return result.rowcount

    def get_command_audiences(self) -> list[CommandAudience]:
        with self._session() as s:
            return list(s.exec(select(CommandAudience)).all())

    def set_command_audiences(self, audiences: Mapping[str, tuple[str, Optional[int]]]) -> None:
        """Stores audiences (command key → kind and role ID), in one transaction (R7). A command made in chat or on
        the soundboard page that may be used by everyone keeps no row."""
        with self._session() as s:
            for command_key, (kind, role_id) in audiences.items():
                row = s.get(CommandAudience, command_key)
                if user_command_of_key(command_key) is not None and kind == AudienceKind.NONE.value:
                    if row is not None:
                        s.delete(row)
                    continue
                if row is None:
                    row = CommandAudience(command_key=command_key, kind=kind, role_id=role_id)
                row.kind = kind
                row.role_id = role_id
                s.add(row)
            s.commit()

    def add_command_audience_once(
        self, *, command_key: str, kind: str, role_id: Optional[int], setting: ConfigurationSettingKind
    ) -> bool:
        """Adds an audience unless there is one, and deletes the configuration setting it replaces, in one
        transaction (a startup step, see `chatbot2k.roles.setup`). Whether it was added."""
        with self._session() as s:
            added: Final = s.get(CommandAudience, command_key) is None
            if added:
                s.add(CommandAudience(command_key=command_key, kind=kind, role_id=role_id))
            old_setting: Final = s.get(ConfigurationSetting, setting.value)
            if old_setting is not None:
                s.delete(old_setting)
            s.commit()
            return added

    def set_permission_grants(self, grants: Mapping[str, Optional[int]]) -> None:
        """Grants named permissions (permission key → role ID; `None`: only the broadcaster), in one transaction
        (the Permissions page, R7)."""
        with self._session() as s:
            for permission_key, role_id in grants.items():
                grant = s.get(PermissionGrant, permission_key)
                if role_id is None:
                    if grant is not None:
                        s.delete(grant)
                    continue
                if grant is None:
                    grant = PermissionGrant(permission_key=permission_key, role_id=role_id)
                grant.role_id = role_id
                s.add(grant)
            s.commit()

    def get_permission_grants(self) -> list[PermissionGrant]:
        with self._session() as s:
            return list(s.exec(select(PermissionGrant)).all())

    def grant_permission_once(self, *, permission_key: str, role_id: int, setting: ConfigurationSettingKind) -> bool:
        """Grants a named permission to a role, unless it is granted already, and deletes the configuration setting
        it replaces, in one transaction (a startup step, see `chatbot2k.roles.setup`). Whether it was granted."""
        with self._session() as s:
            granted: Final = s.get(PermissionGrant, permission_key) is None
            if granted:
                s.add(PermissionGrant(permission_key=permission_key, role_id=role_id))
            old_setting: Final = s.get(ConfigurationSetting, setting.value)
            if old_setting is not None:
                s.delete(old_setting)
            s.commit()
            return granted

    def delete_configuration_setting(self, kind: ConfigurationSettingKind) -> None:
        with self._session() as s:
            setting: Final = s.get(ConfigurationSetting, kind.value)
            if setting is not None:
                s.delete(setting)
                s.commit()

    # endregion
