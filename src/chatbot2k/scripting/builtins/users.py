"""`users.*` (spec §6.3.12) and how a `User` value is made (§6.2)."""

from typing import Final
from typing import Optional
from typing import cast

from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.builtins.host import host_of
from chatbot2k.scripting.builtins.host import waiting
from chatbot2k.scripting.catalogue.records import BUILTIN_ENUMS
from chatbot2k.scripting.checker.types import USER
from chatbot2k.scripting.runtime.run import Native
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.values import EnumValue
from chatbot2k.scripting.runtime.values import UserValue
from chatbot2k.scripting.runtime.values import optional_value
from chatbot2k.scripting.runtime.values import record_class
from chatbot2k.scripting.runtime.values import variant_value
from chatbot2k.types.chat_message import ChatMessage
from chatbot2k.types.chat_message import ChatUser
from chatbot2k.types.chat_platform import ChatPlatform
from chatbot2k.types.sender_facts import DiscordMemberFacts
from chatbot2k.types.sender_facts import SenderFacts
from chatbot2k.types.sender_facts import TwitchBadgeFacts


def user_value(platform: Platform, user_id: str, login: str, name: str) -> UserValue:
    """A `User`. The key is the platform in lowercase and the user ID, e.g. `twitch:123456`. What else is known about
    the user (badges, roles) isn't part of the value: scripts ask with `users.*` and `has_role` (#505)."""
    fields: Final = (
        f"{platform.value.lower()}:{user_id}",
        variant_value(BUILTIN_ENUMS["Platform"], platform.value),
        user_id,
        login,
        name,
    )
    return cast(UserValue, record_class(USER)(fields))


_PLATFORMS: Final = {ChatPlatform.TWITCH: Platform.TWITCH, ChatPlatform.DISCORD: Platform.DISCORD}


def chat_user_value(user: ChatUser) -> Optional[UserValue]:
    """The `User` of someone in a chat (`None` on the mock chat)."""
    platform: Final = _PLATFORMS.get(user.platform)
    if platform is None:
        return None
    return user_value(platform, user.user_id, user.login, user.display_name)


def level_of(facts: Optional[SenderFacts]) -> str:
    """The old permission level a chat message tells, for the script's permission setting until it holds a role (#505,
    R9; scripts don't see it): on Twitch the broadcaster, a moderator or a VIP from the badges; on Discord, server
    administrators are moderators (not the broadcaster any more, #505). Everyone else is "Regular"."""
    if isinstance(facts, TwitchBadgeFacts):
        if facts.is_broadcaster:
            return "Broadcaster"
        if facts.is_moderator:
            return "Moderator"
        return "Vip" if facts.is_vip else "Regular"
    if isinstance(facts, DiscordMemberFacts) and facts.is_administrator:
        return "Moderator"
    return "Regular"


def sender_value(message: ChatMessage) -> Optional[UserValue]:
    """The `User` who sent a chat message (`None` if the chat doesn't say, e.g. the mock chat)."""
    if message.sender is None:
        return None
    return chat_user_value(message.sender)


def platform_of(value: EnumValue) -> Platform:
    return Platform(value.variant.name)


async def _twitch(run: Run, login: str) -> object:
    """A Twitch account by login (`@` and surrounding spaces stripped); `none` if there is none."""
    name: Final = login.strip().removeprefix("@").strip()
    if not name:
        return optional_value(None)
    async with waiting(run):
        found: Final = await host_of(run).twitch_user(name)
    return optional_value(found)


def _known(run: Run, name: str, platform: object) -> object:
    host: Final = host_of(run)
    wanted: Final[Optional[Platform]] = platform_of(platform) if isinstance(platform, EnumValue) else None
    name_: Final = name.strip().removeprefix("@").strip()
    return optional_value(host.known_user(name_, wanted or host.platform) if name_ else None)


FUNCTIONS: Final[dict[str, Native]] = {"users.twitch": _twitch, "users.known": _known}
