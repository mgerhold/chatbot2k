import logging

from chatbot2k.app_state import AppState
from chatbot2k.command_handlers.clip_handler import ClipHandler
from chatbot2k.command_handlers.command_handler import CommandHandler
from chatbot2k.command_handlers.parameterized_response_command import ParameterizedResponseCommand
from chatbot2k.command_handlers.static_response_command import StaticResponseCommand
from chatbot2k.command_handlers.v3_script_command_handler import V3ScriptCommandHandler
from chatbot2k.script_versions import OLD_LANGUAGE
from chatbot2k.script_versions import is_new_language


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
        if not is_new_language(command_script.script):
            # Since the switch-over, the old language doesn't run (`chatbot2k.script_versions`).
            logging.warning(f"Not loading the script command !{command_script.command}: {OLD_LANGUAGE}")
            continue
        logging.info(f"Loaded script command: !{command_script.command}")
        result.append(
            V3ScriptCommandHandler(
                app_state=app_state,
                name=command_script.command,
                script_name=command_script.script.name,
                permission=command_script.script.permission,
            )
        )

    return result
