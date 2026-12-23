from typing import Any
from typing import Final
from typing import NamedTuple
from typing import Optional
from typing import cast
from typing import final

from twitchAPI.chat import ChatMessage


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
