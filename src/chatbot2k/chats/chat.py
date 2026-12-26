from abc import ABC
from abc import abstractmethod
from collections.abc import AsyncGenerator
from collections.abc import Sequence
from typing import final

from chatbot2k.types.broadcast_message import BroadcastMessage
from chatbot2k.types.chat_message import ChatMessage
from chatbot2k.types.chat_platform import ChatPlatform
from chatbot2k.types.chat_response import ChatResponse
from chatbot2k.types.feature_flags import FeatureFlags
from chatbot2k.types.live_notification import LiveNotification
from chatbot2k.types.shoutout_command import ShoutoutCommand


class Chat(ABC):
    def __init__(self, features: FeatureFlags) -> None:
        self._feature_flags = features

    @final
    @property
    def feature_flags(self) -> FeatureFlags:
        return self._feature_flags

    @abstractmethod
    def get_message_stream(self) -> AsyncGenerator[ChatMessage]: ...

    @abstractmethod
    async def send_responses(self, responses: Sequence[ChatResponse]) -> None: ...

    @abstractmethod
    async def send_broadcast(self, message: BroadcastMessage) -> None: ...

    @abstractmethod
    async def post_live_notification(self, notification: LiveNotification) -> None: ...

    @abstractmethod
    async def react_to_raid(self, message: BroadcastMessage) -> None: ...

    @abstractmethod
    async def shoutout(self, command: ShoutoutCommand) -> None: ...

    @property
    @abstractmethod
    def platform(self) -> ChatPlatform: ...

    @abstractmethod
    def should_show_dictionary_explanation(self, word: str, chat_message: ChatMessage) -> bool:
        """
        Decides whether a dictionary word's explanation should currently be shown, i.e.
        whether it is not in cooldown. Each chat implementation owns its own cooldown
        strategy and state (e.g. time-based globally for Twitch, message-count-based
        per channel for Discord).
        """

    @abstractmethod
    def record_dictionary_explanation_shown(self, word: str, chat_message: ChatMessage) -> None:
        """Records that a dictionary word's explanation was just shown, resetting its cooldown."""

    def dictionary_text(self, chat_message: ChatMessage) -> str:
        """
        Returns the part of the message's text that the dictionary scans for words. By default, that's the whole text;
        chats with markup override this to leave out text that isn't plain prose (e.g. spoilers and code on Discord).
        """
        return chat_message.text
