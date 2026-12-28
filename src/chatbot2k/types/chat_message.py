from typing import TYPE_CHECKING
from typing import Any
from typing import NamedTuple
from typing import Optional
from typing import final

from chatbot2k.types.chat_platform import ChatPlatform
from chatbot2k.types.permission_level import PermissionLevel
from chatbot2k.types.sender_facts import SenderFacts

if TYPE_CHECKING:
    from chatbot2k.chats.chat import Chat


@final
class ChatUser(NamedTuple):
    """Someone in a chat, as the platform knows them."""

    platform: ChatPlatform
    user_id: str
    # The login name on Twitch, the username on Discord.
    login: str
    display_name: str


@final
class RepliedToMessage(NamedTuple):
    """The chat message that a message replies to (Twitch's reply feature, Discord's replies)."""

    message_id: str
    author: ChatUser
    # As it was written (on Discord, with mentions as names).
    text: str


@final
class ChatMessage(NamedTuple):
    text: str
    sender_name: str
    sender_chat: "Chat"
    sender_permission_level: PermissionLevel
    meta_data: Any  # Platform-specific metadata.
    # Who sent it (`None` if the chat doesn't tell, e.g. the mock chat).
    sender: Optional[ChatUser] = None
    # The message it replies to, if any.
    replied_to: Optional[RepliedToMessage] = None
    # Whether the sender subscribes to the Twitch channel (always `False` on other platforms).
    sender_is_subscriber: bool = False
    # Whether the sender is a VIP of the Twitch channel (always `False` on other platforms).
    sender_is_vip: bool = False
    # What the message tells about its sender, for the permission system (#505): the badges on Twitch, the member on
    # Discord. `None` if the chat doesn't tell (e.g. the mock chat, or a Discord direct message).
    sender_facts: Optional[SenderFacts] = None
