import asyncio
from functools import cache
from typing import Final
from typing import NamedTuple
from typing import Optional
from typing import final
from typing import override

import requests
from greenery import Pattern  # type: ignore[reportMissingTypeStubs]

from chatbot2k.app_state import AppState
from chatbot2k.command_handlers.clip_handler import ClipHandler
from chatbot2k.command_handlers.command_handler import CommandHandler
from chatbot2k.command_handlers.v3_script_command_handler import V3ScriptCommandHandler
from chatbot2k.database.engine import ScriptStoreData
from chatbot2k.roles.audiences import BuiltinCommand
from chatbot2k.script_versions import forget_deleted_script
from chatbot2k.scripting_engine.compiler import CompileError
from chatbot2k.scripting_engine.compiler import compile_script
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.scripting_engine.types.ast import ScriptPermission
from chatbot2k.translation_key import TranslationKey
from chatbot2k.types.chat_command import ChatCommand
from chatbot2k.types.chat_response import ChatResponse
from chatbot2k.utils.regular_expressions import is_regex_pattern
from chatbot2k.utils.regular_expressions import parse_regular_expression


@final
class _SerializedScript(NamedTuple):
    script_json: str
    store_data: list[ScriptStoreData]
    # The script's `PERMISSION` declaration: the code of viewer scripts is public by default.
    permission: ScriptPermission


type _ErrorMessage = str


@cache
def triggers_overlap(new_pattern: Pattern, existing_pattern: Pattern) -> bool:
    """Returns `True` if the two command triggers could match the same chat message.

    For the common case where both sides are plain constant strings this uses
    pattern equality (which is blazingly fast™ and also cached). A full FSM
    intersection is only performed when at least one side is a genuine regular
    expression, which is rare in practice.

    Pattern equality correctly handles unusual notations such as "hell[o]" and
    "hello", which describe the same single accepted string.

    The comparison is case-insensitive: `parse_regular_expression()` always
    lower-cases its input, so two names that differ only in case produce the
    same `Pattern` object via `@cache` and compare equal here.
    """
    if not is_regex_pattern(new_pattern) and not is_regex_pattern(existing_pattern):
        return new_pattern == existing_pattern  # Note: Pattern comparison, not string comparison.
    # At least one side is a genuine regex — full FSM intersection (rare case). This is slow.
    return not (new_pattern & existing_pattern).empty()


@final
class CommandManagementCommand(CommandHandler):
    COMMAND_NAME = "command"
    _ADD_SUBCOMMAND = "add"
    _ADD_SCRIPT_SUBCOMMAND = "add-script"
    _UPDATE_SUBCOMMAND = "update"
    _REMOVE_SUBCOMMAND = "remove"

    def __init__(self, app_state: AppState) -> None:
        super().__init__(app_state, name=CommandManagementCommand.COMMAND_NAME)

    @override
    async def handle_command(self, chat_command: ChatCommand) -> Optional[list[ChatResponse]]:
        argc: Final = len(chat_command.arguments)  # The subcommand (e.g. "add") is included in this count!
        if argc < 1:
            return None
        match chat_command.arguments[0].lower():
            case CommandManagementCommand._ADD_SUBCOMMAND if argc >= 3:
                success, response = CommandManagementCommand._add_or_update_command(
                    self._app_state,
                    chat_command,
                    is_update=False,
                )
            case CommandManagementCommand._ADD_SCRIPT_SUBCOMMAND if argc >= 3:
                success, response = await CommandManagementCommand._add_script_command(
                    self._app_state,
                    chat_command,
                )
            case CommandManagementCommand._UPDATE_SUBCOMMAND if argc >= 3:
                success, response = CommandManagementCommand._add_or_update_command(
                    self._app_state,
                    chat_command,
                    is_update=True,
                )
            case CommandManagementCommand._REMOVE_SUBCOMMAND if argc >= 2:
                success, response = CommandManagementCommand._remove_command(
                    self._app_state,
                    chat_command,
                )
            case _:
                return None
        if success:
            self._app_state.reload_command_handlers()
        return [
            ChatResponse(
                text=response,
                chat_message=chat_command.source_message,
                attachment=None,
            )
        ]

    @property
    @override
    def audience_key(self) -> Optional[str]:
        return BuiltinCommand.COMMAND.value

    @property
    @override
    def usages(self) -> list[str]:
        return ["!command [add|add-script|update|remove] <parameters>..."]

    @property
    @override
    def description(self) -> str:
        return (
            "Manage custom commands. Use `!command add` to add a new command, to add "
            + "a soundboard command, `!command add-script` to add a script command, `!command update` to "
            + "update an existing command, and `!command remove` to delete a command."
        )

    @staticmethod
    def _add_or_update_command(
        app_state: AppState,
        chat_command: ChatCommand,
        *,
        is_update: bool,
    ) -> tuple[bool, str]:
        name: Final = chat_command.arguments[1].lstrip("!")
        name_regex: Final = parse_regular_expression(name)

        soundboard_commands: Final = app_state.database.get_soundboard_commands()
        if any(triggers_overlap(name_regex, cmd.regular_expression) for cmd in soundboard_commands):
            return (
                False,
                app_state.translations_manager.get_translation(TranslationKey.CANNOT_ADD_OR_UPDATE_SOUNDBOARD_COMMAND),
            )

        command_scripts: Final = app_state.database.get_command_scripts()
        if any(
            triggers_overlap(name_regex, parse_regular_expression(command_script.command))
            for command_script in command_scripts
        ):
            return (
                False,
                app_state.translations_manager.get_translation(TranslationKey.CANNOT_ADD_OR_UPDATE_SCRIPT_COMMAND),
            )

        static_commands: Final = app_state.database.get_static_commands()
        parameterized_commands: Final = app_state.database.get_parameterized_commands()
        commands: Final = static_commands + parameterized_commands

        existing_command: Final = next(
            (command for command in commands if triggers_overlap(name_regex, command.regular_expression)),
            None,
        )
        existing_command_has_same_pattern: Final = (
            False if existing_command is None else existing_command.name.lower() == name.lower()
        )

        # We need a special check for *all* registered command handlers, because there are
        # also builtin ones that are not included in the database. Those can neither be
        # added nor updated, so we return an error message.
        if existing_command is None and any(
            triggers_overlap(name_regex, handler.regular_expression) for handler in app_state.command_handlers
        ):
            return (
                False,
                app_state.translations_manager.get_translation(TranslationKey.BUILTIN_COMMAND_CANNOT_BE_CHANGED),
            )

        if existing_command is None and is_update:
            return (
                False,
                app_state.translations_manager.get_translation(TranslationKey.COMMAND_TO_UPDATE_NOT_FOUND),
            )
        if existing_command is not None and is_update and not existing_command_has_same_pattern:
            return (
                False,
                app_state.translations_manager.get_translation(TranslationKey.COMMAND_UPDATE_CAUSES_AMBIGUITY),
            )
        if existing_command is not None and not is_update:
            return (
                False,
                app_state.translations_manager.get_translation(TranslationKey.COMMAND_ALREADY_EXISTS),
            )
        if existing_command is not None:
            # An update keeps who may use the command (#505, R7).
            app_state.database.remove_command_case_insensitive(name=existing_command.name, keep_audience=True)

        if len(chat_command.arguments) == 3:
            app_state.database.add_static_command(
                name=name,
                response=chat_command.arguments[2],
            )
        else:
            parameters: Final = chat_command.arguments[3:]
            app_state.database.add_parameterized_command(
                name=name,
                response=chat_command.arguments[2],
                parameters=parameters,
            )
        return (
            True,
            app_state.translations_manager.get_translation(
                TranslationKey.COMMAND_UPDATED if is_update else TranslationKey.COMMAND_ADDED
            ),
        )

    @staticmethod
    async def _add_script_command(
        app_state: AppState,
        chat_command: ChatCommand,
    ) -> tuple[bool, str]:
        """Add a script command by parsing the source code and storing it in the database.

        Args:
            app_state: Application state containing database and other services
            chat_command: The chat command containing arguments: [subcommand, name, source_code]

        Returns:
            Tuple of (success: bool, response_message: str)
        """
        name: Final = chat_command.arguments[1].lstrip("!")
        name_regex: Final = parse_regular_expression(name)
        source_code: Final = chat_command.arguments[2]

        # Check if command already exists.
        if any(triggers_overlap(name_regex, handler.regular_expression) for handler in app_state.command_handlers):
            return (
                False,
                app_state.translations_manager.get_translation(TranslationKey.COMMAND_ALREADY_EXISTS),
            )

        serialized_script = await CommandManagementCommand._try_serialize_script(app_state, name, source_code)

        if isinstance(serialized_script, str):
            # Parsing did not work. Let's try to interpret the source code as a URL to a script file.
            try:
                response: Final = await asyncio.to_thread(requests.get, source_code)
            except Exception as e:
                return (
                    False,
                    f"Failed to fetch script from URL: {e}",
                )
            serialized_script = await CommandManagementCommand._try_serialize_script(app_state, name, response.text)

        match serialized_script:
            case str():
                return (
                    False,
                    serialized_script,
                )
            case _SerializedScript(script_json, store_data, permission):
                if app_state.database.get_script(name) is not None:
                    # A script of that name without this chat command (e.g. one that only has a reward trigger).
                    return (
                        False,
                        app_state.translations_manager.get_translation(TranslationKey.COMMAND_ALREADY_EXISTS),
                    )
                # Add to database: a script named after the command, with that chat command as its trigger.
                app_state.database.add_script(
                    command=name,
                    source_code=source_code,
                    script_json=script_json,
                    stores=store_data,
                    is_code_public=permission == ScriptPermission.VIEWER,
                )

                return (
                    True,
                    app_state.translations_manager.get_translation(TranslationKey.COMMAND_ADDED),
                )

    @staticmethod
    async def _try_serialize_script(
        app_state: AppState,
        name: str,
        source_code: str,
    ) -> _SerializedScript | _ErrorMessage:
        compiled: Final = await compile_script(name, source_code, TriggerKind.COMMAND, app_state)
        if isinstance(compiled, CompileError):
            return str(compiled)
        return _SerializedScript(compiled.script_json, compiled.stores, compiled.script.permission)

    @staticmethod
    def _remove_command(app_state: AppState, chat_command: ChatCommand) -> tuple[bool, str]:
        name: Final = chat_command.arguments[1].lstrip("!").lower()

        existing_command: Final = next(
            (command for command in app_state.command_handlers if command.regular_expression.matches(name)),
            None,
        )

        if existing_command is None:
            return (
                False,
                app_state.translations_manager.get_translation(TranslationKey.COMMAND_TO_DELETE_NOT_FOUND),
            )

        # Check if this is a soundboard command—if so, prevent removal via chat.
        if isinstance(existing_command, ClipHandler):
            return (
                False,
                app_state.translations_manager.get_translation(TranslationKey.SOUNDBOARD_MANAGED_VIA_WEB_UI),
            )

        script: Final = (
            app_state.database.get_script(existing_command.script_name)
            if isinstance(existing_command, V3ScriptCommandHandler)
            else None
        )
        was_removed: Final = app_state.database.remove_command_case_insensitive(name=existing_command.name)
        forget_deleted_script(app_state, script)
        if was_removed:
            return (
                True,
                app_state.translations_manager.get_translation(TranslationKey.COMMAND_REMOVED),
            )

        return (
            False,
            app_state.translations_manager.get_translation(TranslationKey.COMMAND_TO_DELETE_NOT_FOUND),
        )
