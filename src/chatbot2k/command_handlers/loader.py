import logging
from typing import Final

from chatbot2k.app_state import AppState
from chatbot2k.command_handlers.clip_handler import ClipHandler
from chatbot2k.command_handlers.command_handler import CommandHandler
from chatbot2k.command_handlers.parameterized_response_command import ParameterizedResponseCommand
from chatbot2k.command_handlers.script_command_handler import ScriptCommandHandler
from chatbot2k.command_handlers.static_response_command import StaticResponseCommand
from chatbot2k.command_handlers.v3_script_command_handler import V3ScriptCommandHandler
from chatbot2k.config import is_scripting_v3_enabled
from chatbot2k.script_runs.errors import ExecutionError
from chatbot2k.script_switch import switched_off_message
from chatbot2k.script_versions import disabled_message
from chatbot2k.script_versions import is_new_language
from chatbot2k.scripting_engine.environment import ExecutionEnvironment
from chatbot2k.scripting_engine.parser import Script
from chatbot2k.scripting_engine.types.script_caller import ScriptCaller


def load_commands(app_state: AppState) -> list[CommandHandler]:
    result: list[CommandHandler] = []
    for static_command in app_state.database.get_static_commands():
        if static_command.name.lower() in (command.name.lower() for command in result):
            raise AssertionError
        logging.info(f"Loaded static command: !{static_command.name}")
        result.append(
            StaticResponseCommand(
                app_state=app_state,
                name=static_command.name,
                response=static_command.response,
            )
        )

    for parameterized_command in app_state.database.get_parameterized_commands():
        if parameterized_command.name.lower() in (command.name.lower() for command in result):
            raise AssertionError
        logging.info(
            f"Loaded parameterized command: !{parameterized_command.name} "
            + f"{' '.join(f'{parameter}' for parameter in parameterized_command.parameters)}"
        )
        result.append(
            ParameterizedResponseCommand(
                app_state=app_state,
                name=parameterized_command.name,
                parameters=parameterized_command.parameters,
                format_string=parameterized_command.response,
            )
        )

    for soundboard_command in app_state.database.get_soundboard_commands():
        if soundboard_command.name.lower() in (command.name.lower() for command in result):
            raise AssertionError
        logging.info(f"Loaded soundboard command: !{soundboard_command.name}")
        result.append(
            ClipHandler(
                app_state=app_state,
                name=soundboard_command.name,
                filename=soundboard_command.filename,
                volume=soundboard_command.volume,
                uploader_twitch_login=soundboard_command.uploader_twitch_login,
                uploader_twitch_display_name=soundboard_command.uploader_twitch_display_name,
            )
        )

    call_script: Final = make_script_caller(app_state)

    # One handler per chat command trigger (a script can have several).
    for command_script in app_state.database.get_command_scripts():
        if command_script.command.lower() in (command.name.lower() for command in result):
            raise AssertionError
        if command_script.script.compile_error is not None:
            # Disabled after a change of the language (see `chatbot2k.script_versions`): its triggers don't fire.
            logging.warning(f"Not loading the script command !{command_script.command}: it doesn't compile anymore.")
            continue
        if command_script.script.is_switched_off:
            # Switched off by the broadcaster (#431): the command answers like an unknown one.
            logging.info(f"Not loading the script command !{command_script.command}: it is switched off.")
            continue
        if is_new_language(command_script.script):
            if not is_scripting_v3_enabled():
                logging.info(
                    f"Not loading the script command !{command_script.command}: it's written in the new scripting "
                    + "language, which needs the developer flag."
                )
                continue
            logging.info(f"Loaded new-language script command: !{command_script.command}")
            result.append(
                V3ScriptCommandHandler(
                    app_state=app_state,
                    name=command_script.command,
                    script_name=command_script.script.name,
                    permission=command_script.script.permission,
                )
            )
            continue
        logging.info(f"Loaded script command: !{command_script.command}")
        result.append(
            ScriptCommandHandler(
                app_state=app_state,
                name=command_script.command,
                script_name=command_script.script.name,
                script_json=command_script.script.script_json,
                call_script=call_script,
            )
        )

    return result


def make_script_caller(app_state: AppState) -> ScriptCaller:
    """How a script calls another script by its name (e.g. `'!other'(arg)`; scripts added as chat commands are named
    after their command), for scripts with any trigger. The called script runs with the caller's trigger."""

    async def _call_script(script_name: str, *args: str, environment: ExecutionEnvironment) -> str:
        script_name = script_name.removeprefix("!").lower()
        database_script: Final = app_state.database.get_script(script_name)
        if database_script is None:
            msg = f"Script '{script_name}' not found."
            raise ExecutionError(msg)
        if database_script.compile_error is not None:
            raise ExecutionError(disabled_message(script_name, database_script.compile_error))
        if database_script.is_switched_off:
            raise ExecutionError(switched_off_message(script_name))
        if is_new_language(database_script):
            # Until the switch-over, the two languages don't call each other (new-language calls come with PR 18).
            raise ExecutionError(f"The script '{script_name}' is written in the new scripting language.")
        script: Final = Script.model_validate_json(database_script.script_json)
        # Note: `Script.execute()` performs an arity check.
        script_output: Final = await script.execute(
            list(args),
            environment=environment,
            call_script=_call_script,
            app_state=app_state,
        )
        if script_output is None:
            msg = f"Script '{script_name}' did not return any output."
            raise ExecutionError(msg)
        return script_output

    return _call_script
