from typing import Any
from typing import Final
from typing import NamedTuple
from typing import Optional
from typing import cast
from typing import final

from twitchAPI.chat import ChatMessage

from chatbot2k.types.chat_message import ChatUser
from chatbot2k.types.chat_message import RepliedToMessage
from chatbot2k.types.chat_platform import ChatPlatform


@final
class TwitchChatMessageMetadata(NamedTuple):
    message: ChatMessage

    @property
    def custom_reward_id(self) -> Optional[str]:
        """The ID of the channel point reward if this chat message comes from redeeming a reward with text input."""
        return custom_reward_id_of(self.message)

    @property
    def is_redemption(self) -> bool:
        """Whether this chat message is the text input of a channel point redemption, not a regular chat message."""
        return self.custom_reward_id is not None


def custom_reward_id_of(message: ChatMessage) -> Optional[str]:
    """
    The `custom-reward-id` IRC tag of a chat message: when a viewer redeems a channel point reward that asks for
    text input, Twitch also posts that text to chat, tagged with the reward's ID. twitchAPI keeps the tag only in
    the message's parsed IRC data, without an attribute of its own.
    """
    parsed: Final = cast(dict[str, Any], getattr(message, "_parsed", None) or {})
    tags: Final = cast(dict[str, Any], parsed.get("tags") or {})
    reward_id: Final = tags.get("custom-reward-id")
    return reward_id if isinstance(reward_id, str) and reward_id else None


_IRC_TAG_ESCAPES: Final = {":": ";", "s": " ", "\\": "\\", "r": "\r", "n": "\n"}


def unescape_irc_tag_value(value: str) -> str:
    """An IRC tag's value as it was meant (e.g. `reply-parent-msg-body`): twitchAPI keeps the escapes (`\\s` for a
    space, `\\:` for a semicolon, ...)."""
    result: Final[list[str]] = []
    characters: Final = iter(value)
    for character in characters:
        if character != "\\":
            result.append(character)
            continue
        escaped = next(characters, None)
        if escaped is None:
            break  # A lone backslash at the end is dropped.
        result.append(_IRC_TAG_ESCAPES.get(escaped, escaped))
    return "".join(result)


def replied_to_of(message: ChatMessage) -> Optional[RepliedToMessage]:
    """The message that a chat message replies to (Twitch's reply feature), from its IRC tags."""
    message_id: Final = message.reply_parent_msg_id
    user_id: Final = message.reply_parent_user_id
    login: Final = message.reply_parent_user_login
    if not message_id or not user_id or not login:
        return None
    display_name: Final = message.reply_parent_display_name
    return RepliedToMessage(
        message_id=message_id,
        author=ChatUser(
            platform=ChatPlatform.TWITCH,
            user_id=user_id,
            login=login,
            display_name=unescape_irc_tag_value(display_name) if display_name else login,
        ),
        text=unescape_irc_tag_value(message.reply_parent_msg_body or ""),
    )
