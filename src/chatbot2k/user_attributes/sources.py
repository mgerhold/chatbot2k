"""Where user attributes come from (#505, R2): Twitch's Helix API and the bot's Discord connection.

The sources only ask; caching and the known/absent/unavailable distinction are `chatbot2k.user_attributes.attributes`'
job. A source raises `ScopeMissingError` when the broadcaster's channel connection lacks the permission it needs,
`SourceUnavailableError` when it can't ask at all, and passes other errors on (all of them make the value
unavailable). The tests use fakes of `HelixSource` and `DiscordMemberSource`.

- Moderators: `GET /moderation/moderators` with the channel connection's `moderation:read`; without it, the user's own
  Twitch login (`GET /moderation/channels`, `user:read:moderated_channels`), as `chatbot2k.moderators` does.
- VIPs: `GET /channels/vips` with `channel:read:vips` (optional, added for this).
- Subscriptions: `GET /subscriptions` with `channel:read:subscriptions` (only the tier, no months).
- Followers: `GET /channels/followers` with `moderator:read:followers`.
- Users (account creation date): `GET /users` with the app's own token, no scope.
- Discord members: `guild.fetch_member` (HTTP, no privileged intent) with the bot's Discord connection.
"""

import asyncio
from datetime import datetime
from typing import TYPE_CHECKING
from typing import Final
from typing import Optional
from typing import Protocol
from typing import final

from twitchAPI.twitch import Twitch
from twitchAPI.type import AuthScope

from chatbot2k.types.sender_facts import DiscordMemberFacts
from chatbot2k.user_attributes.facts import ScopeMissingError
from chatbot2k.user_attributes.facts import SourceUnavailableError

if TYPE_CHECKING:
    from chatbot2k.app_state import AppState

# How long to wait for the main loop to hand out the Discord connection (see `chatbot2k.discord_messages`).
_DISCORD_CHAT_TIMEOUT_SECONDS: Final = 2.0


class HelixSource(Protocol):
    """Twitch's answers about a user of the broadcaster's channel."""

    def is_scope_granted(self, scope: AuthScope) -> bool:
        """Whether the broadcaster's channel connection has the scope."""
        ...

    async def is_moderator(self, user_id: str) -> bool:
        """Whether the user moderates the channel (the broadcaster does, implicitly)."""
        ...

    async def is_vip(self, user_id: str) -> bool: ...

    async def subscription_tier(self, user_id: str) -> Optional[int]:
        """1, 2 or 3; `None` if the user doesn't subscribe."""
        ...

    async def followed_at(self, user_id: str) -> Optional[datetime]:
        """When the user followed the channel; `None` if they don't follow it."""
        ...

    async def account_created_at(self, user_id: str) -> Optional[datetime]:
        """When the Twitch account was created; `None` if it doesn't exist (any more)."""
        ...


class DiscordMemberSource(Protocol):
    """Discord's answers about a member of the bot's server(s)."""

    async def member_facts(self, user_id: str) -> Optional[DiscordMemberFacts]:
        """The user's member facts; `None` if they aren't a member."""
        ...


@final
class LiveHelix:
    """`HelixSource` with the broadcaster's channel connection (`chatbot2k.channel_connection`)."""

    def __init__(self, app_state: "AppState") -> None:
        self._app_state: Final = app_state

    def is_scope_granted(self, scope: AuthScope) -> bool:
        return self._app_state.channel_connection.has_scope(scope)

    async def is_moderator(self, user_id: str) -> bool:
        # Imported here: `chatbot2k.moderators` imports the app state at runtime.
        from chatbot2k.channel_connection import ChannelConnectionState
        from chatbot2k.moderators import is_listed_moderator
        from chatbot2k.utils.auth import get_authenticated_twitch_client
        from chatbot2k.utils.auth import get_broadcaster_id
        from chatbot2k.utils.auth import is_user_moderator

        connection: Final = self._app_state.channel_connection
        status: Final = connection.status()
        if status.state == ChannelConnectionState.CONNECTED and status.user_id == user_id:
            return True
        if connection.has_scope(AuthScope.MODERATION_READ) and status.user_id is not None:
            return await is_listed_moderator(await connection.get_twitch(), status.user_id, user_id)
        # The fallback of `chatbot2k.moderators`: the user's own Twitch login. Without one, nobody can tell.
        if self._app_state.database.get_twitch_token_set(user_id=user_id) is None:
            raise ScopeMissingError(AuthScope.MODERATION_READ.value)
        twitch: Final = await get_authenticated_twitch_client(self._app_state, user_id)
        try:
            broadcaster_id: Final = await get_broadcaster_id(twitch, self._app_state.config.twitch_channel)
            return await is_user_moderator(twitch, broadcaster_id, user_id)
        finally:
            await twitch.close()

    async def is_vip(self, user_id: str) -> bool:
        twitch, broadcaster_id = await self._channel(AuthScope.CHANNEL_READ_VIPS)
        async for vip in twitch.get_vips(broadcaster_id, user_ids=[user_id]):
            if vip.user_id == user_id:
                return True
        return False

    async def subscription_tier(self, user_id: str) -> Optional[int]:
        twitch, broadcaster_id = await self._channel(AuthScope.CHANNEL_READ_SUBSCRIPTIONS)
        subscriptions: Final = await twitch.get_broadcaster_subscriptions(broadcaster_id, user_ids=[user_id])
        for subscription in subscriptions.data:
            if subscription.user_id == user_id:
                return _tier_of_plan(subscription.tier)
        return None

    async def followed_at(self, user_id: str) -> Optional[datetime]:
        twitch, broadcaster_id = await self._channel(AuthScope.MODERATOR_READ_FOLLOWERS)
        followers: Final = await twitch.get_channel_followers(broadcaster_id, user_id=user_id)
        for follower in followers.data:
            if follower.user_id == user_id:
                return follower.followed_at
        return None

    async def account_created_at(self, user_id: str) -> Optional[datetime]:
        config: Final = self._app_state.config
        twitch: Final = await Twitch(config.twitch_client_id, config.twitch_client_secret)
        try:
            async for user in twitch.get_users(user_ids=[user_id]):
                if user.id == user_id:
                    return user.created_at
            return None
        finally:
            await twitch.close()

    async def _channel(self, scope: AuthScope) -> tuple[Twitch, str]:
        connection: Final = self._app_state.channel_connection
        status: Final = connection.status()
        if not connection.has_scope(scope) or status.user_id is None:
            raise ScopeMissingError(scope.value)
        return await connection.get_twitch(), status.user_id


@final
class LiveDiscordMembers:
    """`DiscordMemberSource` with the bot's Discord connection, which the main loop hands out (as for
    `chatbot2k.discord_messages`)."""

    def __init__(self, app_state: "AppState") -> None:
        self._app_state: Final = app_state

    async def member_facts(self, user_id: str) -> Optional[DiscordMemberFacts]:
        from chatbot2k.chats.discord_chat import DiscordChat
        from chatbot2k.chats.discord_chat import DiscordNotReadyError
        from chatbot2k.types.commands import RetrieveDiscordChatCommand

        future: Final[asyncio.Future[DiscordChat]] = asyncio.get_running_loop().create_future()

        async def _callback(discord_chat: DiscordChat) -> None:
            if not future.done():
                future.set_result(discord_chat)

        await self._app_state.command_queue.put(RetrieveDiscordChatCommand(_callback))
        try:
            discord_chat: Final = await asyncio.wait_for(future, timeout=_DISCORD_CHAT_TIMEOUT_SECONDS)
        except TimeoutError as error:
            raise SourceUnavailableError("the bot isn't connected to Discord") from error
        try:
            return await discord_chat.fetch_member_facts(user_id)
        except DiscordNotReadyError as error:
            raise SourceUnavailableError("the bot isn't connected to Discord") from error


def _tier_of_plan(plan: str) -> int:
    """Helix's tiers are "1000", "2000" and "3000"."""
    try:
        return max(1, min(3, int(plan) // 1000))
    except ValueError:
        return 1
