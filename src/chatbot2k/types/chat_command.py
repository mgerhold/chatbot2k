import shlex
from typing import Final
from typing import NamedTuple
from typing import Optional
from typing import Self
from typing import final

from chatbot2k.chats.chat import Chat
from chatbot2k.types.chat_message import ChatMessage


def split_command_line(text: str) -> list[str]:
    """Splits a chat message into its words, respecting quotes and escapes. Raises `ValueError` for unbalanced
    quotes."""
    lexer: Final = shlex.shlex(text, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = ""  # treat '#' as normal char, not a comment
    return list(lexer)


@final
class ChatCommand(NamedTuple):
    name: str
    arguments: list[str]
    source_message: ChatMessage
    source_chat: Chat

    @classmethod
    def from_chat_message(cls, message: ChatMessage) -> Optional[Self]:
        text: Final = message.text.strip()
        if not text.startswith("!"):
            return None

        try:
            parts: Final = split_command_line(text)
        except ValueError:
            # Unbalanced quotes -> not a valid command
            return None

        if not parts:
            return None

        # First token is the command; strip the leading '!'
        name: Final = parts.pop(0).removeprefix("!").strip()
        if not name:
            return None

        arguments: Final = parts  # already quote-aware tokens
        return cls(
            name=name,
            arguments=arguments,
            source_message=message,
            source_chat=message.sender_chat,
        )
