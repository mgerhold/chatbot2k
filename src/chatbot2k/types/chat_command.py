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


def command_text_of(message: ChatMessage) -> str:
    """The message's text without surrounding whitespace, and without the mention that Twitch puts in front of a
    reply (e.g. "@someone !quote add" when replying to someone's message), so commands also work in replies."""
    text: Final = message.text.strip()
    replied_to: Final = message.replied_to
    if replied_to is None or not text.startswith("@"):
        return text
    mention, _, rest = text.partition(" ")
    names: Final = {replied_to.author.login.lower(), replied_to.author.display_name.lower()}
    if mention.removeprefix("@").lower() in names:
        return rest.strip()
    return text


@final
class ChatCommand(NamedTuple):
    name: str
    arguments: list[str]
    source_message: ChatMessage
    source_chat: Chat

    @classmethod
    def from_chat_message(cls, message: ChatMessage) -> Optional[Self]:
        text: Final = command_text_of(message)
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
