import logging
import time
from typing import Final
from typing import Optional
from typing import final
from typing import override

from chatbot2k.app_state import AppState
from chatbot2k.command_handlers.command_handler import CommandHandler
from chatbot2k.database.engine import Database
from chatbot2k.discord_messages import discord_sender
from chatbot2k.lanes import LaneDroppedError
from chatbot2k.lanes import lane_ticket
from chatbot2k.scripting_engine.database_persistent_store import DatabasePersistentStore
from chatbot2k.scripting_engine.effects import LiveEffects
from chatbot2k.scripting_engine.environment import DEFAULT_MAX_STEPS
from chatbot2k.scripting_engine.environment import ExecutionBudget
from chatbot2k.scripting_engine.environment import ExecutionEnvironment
from chatbot2k.scripting_engine.runner import ScriptTimeoutError
from chatbot2k.scripting_engine.runner import run_script
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.scripting_engine.types.ast import Script
from chatbot2k.scripting_engine.types.ast import ScriptPermission
from chatbot2k.scripting_engine.types.script_caller import ScriptCaller
from chatbot2k.stage.script_effects import LiveStageEffects
from chatbot2k.types.chat_command import ChatCommand
from chatbot2k.types.chat_response import ChatResponse
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from chatbot2k.types.permission_level import PermissionLevel
from chatbot2k.utils.command_aliases import get_aliases

logger: Final = logging.getLogger(__name__)


def script_timeout_seconds(database: Database) -> int:
    """The time a script may run by itself (General Settings)."""
    timeout_string: Final = database.retrieve_configuration_setting(ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT)
    if timeout_string is None or not timeout_string or not timeout_string.isdigit():
        raise AssertionError("Invalid script timeout configuration - this should never happen")
    return int(timeout_string)


def script_max_steps(database: Database) -> int:
    """How many steps a script run may take (General Settings), see `ExecutionBudget`."""
    steps_string: Final = database.retrieve_configuration_setting(ConfigurationSettingKind.SCRIPT_MAX_STEPS)
    if steps_string is None or not steps_string.isdigit() or int(steps_string) < 1:
        return DEFAULT_MAX_STEPS
    return int(steps_string)


def permission_level_of(permission: ScriptPermission) -> PermissionLevel:
    match permission:
        case ScriptPermission.VIEWER:
            return PermissionLevel.VIEWER
        case ScriptPermission.MODERATOR:
            return PermissionLevel.MODERATOR
        case ScriptPermission.BROADCASTER:
            return PermissionLevel.ADMIN


@final
class ScriptCommandHandler(CommandHandler):
    """Command handler that executes a stored script: one chat command trigger of the script (`name` is the
    command)."""

    def __init__(
        self,
        app_state: AppState,
        *,
        name: str,
        script_json: str,
        call_script: ScriptCaller,
        script_name: Optional[str] = None,
    ) -> None:
        super().__init__(app_state, name=name)
        # The name of the script (`Script.name`), if not the same as the command.
        self.script_name: Final = name if script_name is None else script_name
        # Deserialize the script from JSON.
        self._script: Final = Script.model_validate_json(script_json)
        self._persistent_store: Final = DatabasePersistentStore(app_state.database)
        self._call_script: Final = call_script

    @override
    async def handle_command(self, chat_command: ChatCommand) -> Optional[list[ChatResponse]]:
        timeout_seconds: Final = script_timeout_seconds(self._app_state.database)

        def respond(text: str) -> ChatResponse:
            return ChatResponse(text=text, chat_message=chat_command.source_message, attachment=None)

        # Messages sent with 'chat_send'() are answered before the output of the script.
        responses: Final[list[ChatResponse]] = []

        async def send_chat_message(text: str) -> None:
            responses.append(respond(text))

        environment: Final = ExecutionEnvironment(
            persistent_store=self._persistent_store,
            effects=LiveEffects(
                send_chat_message=send_chat_message,
                tts_player=self._app_state.tts_player,
                stage=LiveStageEffects(self._app_state),
                send_discord_message=discord_sender(self._app_state),
            ),
            budget=ExecutionBudget(max_steps=script_max_steps(self._app_state.database)),
            trigger=TriggerKind.COMMAND,
        )
        start_time: Final = time.monotonic()

        async def run() -> Optional[str]:
            return await run_script(
                self._script,
                arguments=chat_command.arguments,
                environment=environment,
                call_script=self._call_script,
                app_state=self._app_state,
                timeout_seconds=timeout_seconds,
            )

        lane: Final = lane_ticket(
            self._app_state.lanes,
            self._app_state.database,
            self.script_name,
            trigger=f"!{self._name}",
            user=chat_command.source_message.sender_name,
        )
        try:
            output: Final = await lane.run(run)
        except LaneDroppedError:
            # Logged by the lanes. The chat messages the script sent before it was cancelled still go out.
            return responses or None
        except ScriptTimeoutError as e:
            return [*responses, respond(f"Script '!{self._name}' execution timed out ({e})")]
        except Exception as e:
            return [*responses, respond(f"An error occurred while executing the script '!{self._name}': {e}")]

        logger.info(f"Executed script '!{self._name}' in {(time.monotonic() - start_time) * 1000.0:.4f} ms")
        if output is not None:
            responses.append(respond(output))
        return responses or None

    @property
    @override
    def min_required_permission_level(self) -> PermissionLevel:
        """The script's declaration (`PERMISSION moderator;`). Only runs from chat check it."""
        return permission_level_of(self._script.permission)

    @property
    @override
    def usages(self) -> list[str]:
        return list(get_aliases(self.regular_expression))

    @property
    @override
    def description(self) -> str:
        return f"Executes the '{self._name}' script"
