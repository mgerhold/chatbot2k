"""Posting to Discord from scripts with 'discord_send' (#367).

Scripts name a channel by a name that the broadcaster configures in the admin area (Discord Channels, see
`chatbot2k.routes.admin_discord_channels`); the name stands for a Discord channel ID. The messages go through the bot's
Discord connection (`chatbot2k.chats.discord_chat.DiscordChat`), which the main loop owns: it is reached through the
command queue, like the admin pages reach it for the list of channels.
"""

import asyncio
import re
from collections.abc import Awaitable
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.app_state import AppState
from chatbot2k.chats.discord_chat import DiscordChat
from chatbot2k.types.commands import RetrieveDiscordChatCommand

# How long to wait for the main loop to hand out the Discord connection. It doesn't answer if the bot isn't running.
_DISCORD_CHAT_TIMEOUT_SECONDS: Final = 5.0
# The admin pages wait less, so that they don't hang if Discord isn't there.
_CHANNEL_LIST_TIMEOUT_SECONDS: Final = 1.0

MAX_CHANNEL_NAME_LENGTH: Final = 50
_CHANNEL_NAME_PATTERN: Final = re.compile(rf"[a-z0-9][a-z0-9_-]{{0,{MAX_CHANNEL_NAME_LENGTH - 1}}}")
# Discord's IDs (snowflakes) have 17 to 20 digits.
_CHANNEL_ID_PATTERN: Final = re.compile(r"[0-9]{17,20}")


def normalize_channel_name(name: str) -> str:
    """Names are compared in lowercase, without surrounding spaces (also the names scripts use)."""
    return name.strip().lower()


def channel_name_error(name: str) -> Optional[str]:
    """Why `name` (normalized) can't be a channel name, or `None`."""
    if not name:
        return "Enter a name."
    if _CHANNEL_NAME_PATTERN.fullmatch(name) is None:
        return (
            f"Use up to {MAX_CHANNEL_NAME_LENGTH} lowercase letters, digits, '-' and '_', starting with a letter or "
            + "digit, e.g. announcements."
        )
    return None


def parse_channel_id(text: str) -> Optional[int]:
    """The Discord channel ID in `text`, or `None` if it isn't one."""
    stripped: Final = text.strip()
    return int(stripped) if _CHANNEL_ID_PATTERN.fullmatch(stripped) is not None else None


@final
@dataclass(frozen=True)
class DiscordTextChannelOption:
    """A text channel the bot can post in, to choose from in the admin area."""

    id: int
    name: str
    guild_name: str


async def _discord_chat(app_state: AppState, timeout_seconds: float) -> Optional[DiscordChat]:
    """The bot's Discord connection, or `None` if the main loop doesn't hand it out in time."""
    future: Final[asyncio.Future[DiscordChat]] = asyncio.get_running_loop().create_future()

    async def _callback(discord_chat: DiscordChat) -> None:
        if not future.done():
            future.set_result(discord_chat)

    await app_state.command_queue.put(RetrieveDiscordChatCommand(_callback))
    try:
        return await asyncio.wait_for(future, timeout=timeout_seconds)
    except TimeoutError:
        return None


async def get_discord_text_channel_options(app_state: AppState) -> Optional[list[DiscordTextChannelOption]]:
    """The text channels the bot can post in, by guild and name, or `None` if Discord isn't reachable."""
    discord_chat: Final = await _discord_chat(app_state, _CHANNEL_LIST_TIMEOUT_SECONDS)
    if discord_chat is None:
        return None
    return sorted(
        (
            DiscordTextChannelOption(id=channel.id, name=channel.name, guild_name=channel.guild.name)
            for channel in discord_chat.list_writable_text_channels()
        ),
        key=lambda option: (option.guild_name.lower(), option.name.lower(), option.id),
    )


@final
@dataclass(frozen=True)
class DiscordRoleOption:
    """A role of the bot's Discord server(s), for the roles page (#505, N1: rules name Discord roles by ID)."""

    id: str
    name: str
    guild_name: str


async def get_discord_role_options(app_state: AppState) -> Optional[list[DiscordRoleOption]]:
    """The roles of the bot's Discord servers, by guild and name, or `None` if Discord isn't reachable."""
    discord_chat: Final = await _discord_chat(app_state, _CHANNEL_LIST_TIMEOUT_SECONDS)
    if discord_chat is None:
        return None
    return sorted(
        (
            DiscordRoleOption(id=str(role.id), name=role.name, guild_name=role.guild.name)
            for role in discord_chat.list_roles()
        ),
        key=lambda option: (option.guild_name.lower(), option.name.lower(), option.id),
    )


async def send_discord_message(app_state: AppState, channel_id: int, text: str, *, allow_pings: bool = False) -> bool:
    """Posts the text to the Discord channel and returns whether it worked. With `allow_pings`, @everyone, @here and
    role mentions ping."""
    discord_chat: Final = await _discord_chat(app_state, _DISCORD_CHAT_TIMEOUT_SECONDS)
    if discord_chat is None:
        return False
    return await discord_chat.send_to_channel(channel_id, text, allow_pings=allow_pings)


def discord_sender(app_state: AppState) -> Callable[[int, str, bool], Awaitable[bool]]:
    """For `LiveEffects(send_discord_message=...)`."""

    async def _send(channel_id: int, text: str, allow_pings: bool) -> bool:
        return await send_discord_message(app_state, channel_id, text, allow_pings=allow_pings)

    return _send
