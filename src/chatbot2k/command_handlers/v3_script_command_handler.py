"""The chat command trigger of a new-language script (#491): only loaded with the developer flag
`CHATBOT2K_SCRIPTING_V3` (see `chatbot2k.script_versions`).

The script runs with `run_v3_script()`, which also decides who may run it (the script's permission setting,
`chatbot2k.scripting.runtime.runs.permits`, the one place that checks it): so this handler admits everyone, and a
refused run stays silent like every command without permission. The script's messages go to the command's chat as it
sends them (`chat.send`, `chat.reply`), not as the handler's responses.
"""

import logging
import time
from typing import Final
from typing import Optional
from typing import final
from typing import override

from chatbot2k.app_state import AppState
from chatbot2k.command_handlers.command_handler import CommandHandler
from chatbot2k.lanes import lane_ticket
from chatbot2k.script_versions import compiled_v3_script
from chatbot2k.script_versions import disabled_message
from chatbot2k.types.chat_command import ChatCommand
from chatbot2k.types.chat_response import ChatResponse
from chatbot2k.types.permission_level import PermissionLevel
from chatbot2k.utils.command_aliases import get_aliases

logger: Final = logging.getLogger(__name__)


def permission_level_of(permission: str) -> PermissionLevel:
    """The lowest level the script's permission setting admits, for listing the command (e.g. on the Commands page).
    An unknown setting admits only the broadcaster."""
    match permission:  # `chatbot2k.scripting.runtime.runs.Permission`
        case "viewer":
            return PermissionLevel.VIEWER
        case "moderator":
            return PermissionLevel.MODERATOR
        case _:
            return PermissionLevel.ADMIN


@final
class V3ScriptCommandHandler(CommandHandler):
    """One chat command trigger (`name`) of the new-language script `script_name`."""

    def __init__(self, app_state: AppState, *, name: str, script_name: str, permission: str) -> None:
        super().__init__(app_state, name=name)
        self.script_name: Final = script_name
        self._permission: Final = permission

    @override
    async def handle_command(self, chat_command: ChatCommand) -> Optional[list[ChatResponse]]:
        # Imported here: the new engine imports much of the bot, which imports the command handlers.
        from chatbot2k.scripting.runtime.runs import CommandStart  # noqa: PLC0415
        from chatbot2k.scripting.runtime.runs import chat_targets_of  # noqa: PLC0415
        from chatbot2k.scripting.runtime.runs import error_reply  # noqa: PLC0415
        from chatbot2k.scripting.runtime.runs import run_v3_script  # noqa: PLC0415

        database: Final = self._app_state.database
        script: Final = database.get_script(self.script_name)
        if script is None:
            return []
        compiled: Final = compiled_v3_script(self._app_state, script)
        if isinstance(compiled, str):
            logger.warning(disabled_message(self.script_name, compiled))
            return [
                ChatResponse(
                    text=error_reply(self._name, disabled_message(self.script_name, compiled)),
                    chat_message=chat_command.source_message,
                    attachment=None,
                )
            ]
        await run_v3_script(
            self._app_state,
            compiled,
            CommandStart(command=chat_command, time_ms=time.time_ns() // 1_000_000),
            targets=chat_targets_of(chat_command.source_message),
            lane=lane_ticket(
                self._app_state.lanes,
                database,
                self.script_name,
                trigger=f"!{self._name}",
                user=chat_command.source_message.sender_name,
            ),
        )
        return []

    @property
    @override
    def min_required_permission_level(self) -> PermissionLevel:
        """Everyone: the run checks the script's permission setting (see the module's documentation)."""
        return PermissionLevel.VIEWER

    @property
    def permission_level(self) -> PermissionLevel:
        """The lowest level the script's permission setting admits (for listing the command)."""
        return permission_level_of(self._permission)

    @property
    @override
    def usages(self) -> list[str]:
        return list(get_aliases(self.regular_expression))

    @property
    @override
    def description(self) -> str:
        return f"Executes the '{self._name}' script"
