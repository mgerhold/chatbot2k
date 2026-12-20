from collections.abc import Callable
from typing import Final
from typing import Optional
from typing import final
from typing import override

from chatbot2k.app_state import AppState
from chatbot2k.channel_rewards import LiveTwitchRewardsApi
from chatbot2k.channel_rewards import TwitchRewardsApi
from chatbot2k.command_handlers.command_handler import CommandHandler
from chatbot2k.moderator_activity import Moderator
from chatbot2k.translation_key import TranslationKey
from chatbot2k.tts_switch import TtsSwitch
from chatbot2k.tts_switch import TtsSwitchResult
from chatbot2k.types.chat_command import ChatCommand
from chatbot2k.types.chat_response import ChatResponse
from chatbot2k.types.permission_level import PermissionLevel


@final
class TtsHandler(CommandHandler):
    """`!tts off` and `!tts on`: moderators stop TTS when something slips through (see `TtsSwitch`).

    There is no `!tts skip`: moderators hear the stream with a delay, so by the time they react, the text may be over
    and a skip would hit the next one. Moderators skip a particular text on the TTS queue page."""

    COMMAND_NAME = "tts"
    _OFF_COMMAND = "off"
    _ON_COMMAND = "on"

    def __init__(
        self,
        app_state: AppState,
        *,
        # Replaced by a fake in tests.
        rewards_api: Optional[Callable[[], TwitchRewardsApi]] = None,
    ) -> None:
        super().__init__(app_state, name=TtsHandler.COMMAND_NAME)
        self._rewards_api: Final = rewards_api or (lambda: LiveTwitchRewardsApi(app_state.channel_connection))

    async def handle_command(self, chat_command: ChatCommand) -> Optional[list[ChatResponse]]:
        if len(chat_command.arguments) < 1:
            return None
        switch: Final = TtsSwitch.of(self._app_state, self._rewards_api())
        by: Final = Moderator.in_chat(chat_command.source_message.sender_name)
        match chat_command.arguments[0].lower():
            case TtsHandler._OFF_COMMAND:
                result = await switch.set_enabled(False, by=by)
                text = self._with_problems(self._translation(TranslationKey.TTS_DISABLED), result)
            case TtsHandler._ON_COMMAND:
                result = await switch.set_enabled(True, by=by)
                text = self._with_problems(self._translation(TranslationKey.TTS_ENABLED), result)
            case _:
                # Unknown subcommand.
                return None
        return [ChatResponse(text=text, chat_message=chat_command.source_message, attachment=None)]

    def _translation(self, key: TranslationKey) -> str:
        return self._app_state.translations_manager.get_translation(key)

    def _with_problems(self, text: str, result: TtsSwitchResult) -> str:
        if not result.not_updated:
            return text
        problems: Final = (
            self._translation(TranslationKey.TTS_REWARDS_NOT_UPDATED)
            .replace("{rewards}", ", ".join(f"“{title}”" for title in result.not_updated))
            .replace("{error}", result.error or "")
        )
        return f"{text} {problems}"

    @property
    def min_required_permission_level(self) -> PermissionLevel:
        return PermissionLevel.MODERATOR

    @property
    @override
    def usages(self) -> list[str]:
        return [f"!{TtsHandler.COMMAND_NAME} [{TtsHandler._OFF_COMMAND}|{TtsHandler._ON_COMMAND}]"]

    @property
    def description(self) -> str:
        return (
            f"`!{TtsHandler.COMMAND_NAME} {TtsHandler._OFF_COMMAND}` turns text-to-speech off: the rewards that "
            + "read texts out are paused, and the texts waiting to be read out are refunded. "
            + f"`!{TtsHandler.COMMAND_NAME} {TtsHandler._ON_COMMAND}` turns it on again."
        )
