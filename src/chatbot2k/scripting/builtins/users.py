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
from chatbot2k.types.chat_message import ChatUser
from chatbot2k.types.chat_platform import ChatPlatform
from chatbot2k.types.permission_level import PermissionLevel


def user_value(platform: Platform, user_id: str, login: str, name: str, level: str = "Regular") -> UserValue:
    """A `User`: `level` is a variant name of `Level`. The key is the platform in lowercase and the user ID, e.g.
    `twitch:123456`."""
    fields: Final = (
        f"{platform.value.lower()}:{user_id}",
        variant_value(BUILTIN_ENUMS["Platform"], platform.value),
        user_id,
        login,
        name,
        variant_value(BUILTIN_ENUMS["Level"], level),
    )
    return cast(UserValue, record_class(USER)(fields))


_LEVELS: Final = {
    PermissionLevel.VIEWER: "Regular",
    PermissionLevel.MODERATOR: "Moderator",
    PermissionLevel.ADMIN: "Broadcaster",
}
_PLATFORMS: Final = {ChatPlatform.TWITCH: Platform.TWITCH, ChatPlatform.DISCORD: Platform.DISCORD}


def chat_user_value(user: ChatUser, level: PermissionLevel) -> Optional[UserValue]:
    """The `User` of someone in a chat (`None` on the mock chat). VIPs aren't known here yet: `Level::Regular`."""
    platform: Final = _PLATFORMS.get(user.platform)
    if platform is None:
        return None
    return user_value(platform, user.user_id, user.login, user.display_name, _LEVELS[level])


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
