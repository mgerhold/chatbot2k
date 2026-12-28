import asyncio
import logging
import time
from collections.abc import AsyncGenerator
from collections.abc import Sequence
from datetime import datetime
from typing import Final
from typing import Optional
from typing import Self
from typing import cast
from typing import final
from typing import override

from twitchAPI.chat import Chat as TwitchChatClient
from twitchAPI.chat import ChatMessage as TwitchChatMessage
from twitchAPI.chat import ClearChatEvent
from twitchAPI.chat import EventData
from twitchAPI.chat import MessageDeletedEvent
from twitchAPI.helper import first
from twitchAPI.oauth import UserAuthenticator
from twitchAPI.object.api import TwitchUser
from twitchAPI.twitch import Twitch
from twitchAPI.type import AuthScope
from twitchAPI.type import ChatEvent

from chatbot2k.app_state import AppState
from chatbot2k.chat_activity import LiveStream
from chatbot2k.chats.chat import Chat
from chatbot2k.models.twitch_chat_message_metadata import TwitchChatMessageMetadata
from chatbot2k.models.twitch_chat_message_metadata import replied_to_of
from chatbot2k.quote_bans import on_chat_cleared
from chatbot2k.quote_bans import on_message_deleted
from chatbot2k.types.broadcast_message import BroadcastMessage
from chatbot2k.types.chat_message import ChatMessage
from chatbot2k.types.chat_message import ChatUser
from chatbot2k.types.chat_platform import ChatPlatform
from chatbot2k.types.chat_response import ChatResponse
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from chatbot2k.types.feature_flags import FeatureFlags
from chatbot2k.types.feature_flags import FormattingSupport
from chatbot2k.types.live_notification import LiveNotification
from chatbot2k.types.sender_facts import twitch_badge_facts_of
from chatbot2k.types.sender_facts import twitch_permission_level
from chatbot2k.types.shoutout_command import ShoutoutCommand
from chatbot2k.types.stream_context import StreamContext

logger: Final = logging.getLogger(__name__)

# How long asking Twitch about a user or the stream may take (e.g. while creating a quote).
_TWITCH_API_TIMEOUT_SECONDS: Final = 5.0

# Twitch's Get Streams takes at most 100 user IDs.
_MAX_IDS_PER_REQUEST: Final = 100


@final
class TwitchChat(Chat):
    _SCOPES = [AuthScope.CHAT_READ, AuthScope.CHAT_EDIT, AuthScope.MODERATOR_MANAGE_SHOUTOUTS]
    _DEFAULT_DICTIONARY_COOLDOWN_SECONDS = 60.0

    def __init__(
        self,
        client: TwitchChatClient,
        *,
        channel: str,
        bot_user: TwitchUser,
        app_state: AppState,
    ) -> None:
        super().__init__(
            FeatureFlags(
                regular_chat=True,
                broadcasting=True,
                formatting_support=FormattingSupport.NONE,
                can_post_live_notifications=False,
                can_react_to_raids=True,
                can_shoutout=True,
                can_trigger_soundboard=True,
                can_post_soundboard_clips=False,
                can_trigger_entrance_sounds=True,
                supports_giveaways=True,
            ),
        )
        self._app_loop: Final = asyncio.get_running_loop()
        self._message_queue: Final[asyncio.Queue[ChatMessage]] = asyncio.Queue()
        self._channel: Final = channel
        self._bot_user: Final = bot_user
        self._app_state: Final = app_state
        self._dictionary_last_shown: Final[dict[str, float]] = {}

        async def _on_ready(ready_event: EventData) -> None:
            await self._on_ready(ready_event)

        async def _on_message(message: TwitchChatMessage) -> None:
            await self._on_message(message)

        async def _on_message_deleted(event: MessageDeletedEvent) -> None:
            self._on_message_deleted(event)

        async def _on_chat_cleared(event: ClearChatEvent) -> None:
            self._on_chat_cleared(event)

        client.register_event(ChatEvent.READY, _on_ready)
        client.register_event(ChatEvent.MESSAGE, _on_message)
        # Quotes of deleted messages and of banned viewers (#282).
        client.register_event(ChatEvent.MESSAGE_DELETE, _on_message_deleted)
        client.register_event(ChatEvent.CHAT_CLEARED, _on_chat_cleared)

        self._twitch_chat_client: Final = client
        self._twitch_chat_client.start()

    @classmethod
    async def create(cls, app_state: AppState) -> Self:
        async def _on_user_refresh(new_access_token: str, new_refresh_token: str) -> None:
            app_state.config.update_twitch_tokens(new_access_token, new_refresh_token)

        if app_state.config.twitch_credentials is None:
            # We only have the client secret, so we have to obtain tokens interactively.
            client = await Twitch(
                app_state.config.twitch_client_id,
                app_state.config.twitch_client_secret,
            )
            client.user_auth_refresh_callback = _on_user_refresh
            auth: Final = UserAuthenticator(client, TwitchChat._SCOPES)
            # The cast in the following line is needed because there's no return type
            # hint on `authenticate()`. However, in the doc string, it mentions that it
            # returns either `None` or a tuple containing both tokens (as `str` values).
            auth_response: Final = cast(Optional[tuple[str, str]], await auth.authenticate())
            if auth_response is None:
                raise AssertionError
            access_token, refresh_token = auth_response
            print(f"Obtained tokens: {access_token}, {refresh_token}")
        else:
            # We already have tokens. Maybe the access token is expired, but we should
            # be able to refresh it.
            access_token, refresh_token = app_state.config.twitch_credentials
            client = await Twitch(
                app_state.config.twitch_client_id,
                app_state.config.twitch_client_secret,
                authenticate_app=False,
            )
            client.user_auth_refresh_callback = _on_user_refresh
        await client.set_user_authentication(
            access_token,
            TwitchChat._SCOPES,
            refresh_token,
            validate=True,
        )
        chat: Final = await TwitchChatClient(client)
        bot_user: Final = await first(chat.twitch.get_users())
        if bot_user is None:
            raise RuntimeError("Could not get bot user ID from Twitch.")

        return cls(
            chat,
            channel=app_state.config.twitch_channel,
            bot_user=bot_user,
            app_state=app_state,
        )

    @override
    async def get_message_stream(self) -> AsyncGenerator[ChatMessage]:
        while True:
            message: ChatMessage = await self._message_queue.get()
            yield message

    @override
    async def send_responses(self, responses: Sequence[ChatResponse]) -> None:
        for response in responses:
            metadata = response.chat_message.meta_data
            if response.is_reply and isinstance(metadata, TwitchChatMessageMetadata):
                await self._send_reply(metadata.message, response.text)
            else:
                await self._send_message(response.text)

    @override
    async def send_broadcast(self, message: BroadcastMessage) -> None:
        if not self._twitch_chat_client.is_ready():
            logging.warning("Twitch chat client is not ready. Cannot send broadcast message.")
            return
        if not await self._is_channel_live():
            truncated: Final = f"'{message.text[:20]}'{'...' if len(message.text) > 20 else '.'}"
            logging.warning(
                f"Channel '{self._channel}' is not live. Will not send broadcast message with contents {truncated}"
            )
            return
        logging.info(f"Sending broadcast message to Twitch chat: {message.text}")
        await self._send_message(message.text)

    @override
    async def post_live_notification(self, notification: LiveNotification) -> None:
        raise NotImplementedError

    async def send_message(self, text: str) -> None:
        """Sends a message to the channel's chat right away (e.g. about a channel point redemption)."""
        await self._send_message(text)

    @override
    async def react_to_raid(self, message: BroadcastMessage) -> None:
        await self._send_message(message.text)

    @override
    async def shoutout(self, command: ShoutoutCommand) -> None:
        await self._twitch_chat_client.twitch.send_a_shoutout(
            from_broadcaster_id=command.from_broadcaster_id,
            to_broadcaster_id=command.to_broadcaster_id,
            moderator_id=self._bot_user.id,
        )

    @property
    def bot_user_id(self) -> str:
        """The Twitch user ID of the bot's account."""
        return self._bot_user.id

    @property
    @override
    def platform(self) -> ChatPlatform:
        return ChatPlatform.TWITCH

    @override
    def should_show_dictionary_explanation(self, word: str, chat_message: ChatMessage) -> bool:
        last_shown: Final = self._dictionary_last_shown.get(word)
        if last_shown is None:
            return True
        return (time.monotonic() - last_shown) >= self._dictionary_cooldown_seconds()

    @override
    def record_dictionary_explanation_shown(self, word: str, chat_message: ChatMessage) -> None:
        self._dictionary_last_shown[word] = time.monotonic()

    def _dictionary_cooldown_seconds(self) -> float:
        value: Final = self._app_state.database.retrieve_configuration_setting_or_default(
            ConfigurationSettingKind.DICTIONARY_TWITCH_COOLDOWN_SECONDS,
            str(TwitchChat._DEFAULT_DICTIONARY_COOLDOWN_SECONDS),
        )
        return float(value)

    async def _on_ready(self, ready_event: EventData) -> None:
        logging.info(f"Twitch chat client is ready. Going to join channel '{self._channel}'...")
        await ready_event.chat.join_room(self._channel)
        logging.info(f"Twitch chat client has joined channel '{self._channel}'.")

    def _on_message_deleted(self, event: MessageDeletedEvent) -> None:
        # The chat client runs its own event loop: the database is used on the bot's.
        self._app_loop.call_soon_threadsafe(on_message_deleted, self._app_state.database, event.message_id)

    def _on_chat_cleared(self, event: ClearChatEvent) -> None:
        self._app_loop.call_soon_threadsafe(
            on_chat_cleared, self._app_state.database, event.banned_user_id, event.duration
        )

    async def _on_message(self, message: TwitchChatMessage) -> None:
        facts: Final = twitch_badge_facts_of(
            login=message.user.name,
            channel=self._channel,
            is_moderator=message.user.mod,
            is_vip=message.user.vip,
            is_subscriber=message.user.subscriber,
            badges=_tag_dict(getattr(message.user, "badges", None)),
            badge_info=_tag_dict(getattr(message.user, "badge_info", None)),
        )
        self._app_loop.call_soon_threadsafe(
            self._message_queue.put_nowait,
            ChatMessage(
                text=message.text,
                sender_name=message.user.name,
                sender_chat=self,
                sender_permission_level=twitch_permission_level(facts),
                meta_data=TwitchChatMessageMetadata(message=message),
                sender=ChatUser(
                    platform=ChatPlatform.TWITCH,
                    user_id=message.user.id,
                    login=message.user.name,
                    display_name=message.user.display_name or message.user.name,
                ),
                replied_to=replied_to_of(message),
                sender_is_subscriber=message.user.subscriber,
                sender_is_vip=message.user.vip,
                sender_facts=facts,
            ),
        )

    async def _send_message(self, message: str) -> None:
        if not self._twitch_chat_client.is_ready():
            logging.warning("Twitch chat client is not ready. Cannot send message.")
            return
        logging.info(f"Sending message to Twitch chat: {message}")
        await self._twitch_chat_client.send_message(self._channel, message)

    async def _send_reply(self, message: TwitchChatMessage, text: str) -> None:
        if not self._twitch_chat_client.is_ready():
            logging.warning("Twitch chat client is not ready. Cannot send reply.")
            return
        logging.info(f"Replying in Twitch chat: {text}")
        await message.reply(text)

    async def get_live_stream(self) -> Optional[LiveStream]:
        """The channel's stream if it is live (e.g. for the chat activity at startup), `None` if it is offline."""
        # TODO: We should use the streamer's ID here instead of the login, since they could differ.
        login: Final = self._channel.lower()
        stream: Final = await first(self._twitch_chat_client.twitch.get_streams(user_login=[login]))
        return None if stream is None else LiveStream(stream_id=stream.id, started_at=stream.started_at)

    async def get_live_streams(self, user_ids: list[str]) -> dict[str, datetime]:
        """When the streams of those channels (Twitch user IDs) that are live started, by user ID (for the live status
        of the monitored channels, #97). One request per 100 channels."""
        started_at_by_user_id: Final[dict[str, datetime]] = {}
        for start in range(0, len(user_ids), _MAX_IDS_PER_REQUEST):
            batch = user_ids[start : start + _MAX_IDS_PER_REQUEST]
            async for stream in self._twitch_chat_client.twitch.get_streams(user_id=batch, first=_MAX_IDS_PER_REQUEST):
                started_at_by_user_id[stream.user_id] = stream.started_at
        return started_at_by_user_id

    @override
    async def find_user(self, name: str, chat_message: ChatMessage) -> Optional[ChatUser]:
        login: Final = name.removeprefix("@").strip().lower()
        if not login:
            return None
        try:
            async with asyncio.timeout(_TWITCH_API_TIMEOUT_SECONDS):
                user: Final = await first(self._twitch_chat_client.twitch.get_users(logins=[login]))
        except Exception:
            logger.exception(f"Could not look up the Twitch user '{login}'.")
            return None
        if user is None:
            return None
        return ChatUser(
            platform=ChatPlatform.TWITCH,
            user_id=user.id,
            login=user.login,
            display_name=user.display_name or user.login,
        )

    @override
    async def current_stream(self) -> Optional[StreamContext]:
        login: Final = self._channel.lower()
        try:
            async with asyncio.timeout(_TWITCH_API_TIMEOUT_SECONDS):
                stream: Final = await first(self._twitch_chat_client.twitch.get_streams(user_login=[login]))
        except Exception:
            logger.exception("Could not ask Twitch about the live stream.")
            return None
        if stream is None:
            return None
        return StreamContext(
            started_at=stream.started_at,
            title=getattr(stream, "title", None) or "",
            game=getattr(stream, "game_name", None) or "",
            tags=tuple(getattr(stream, "tags", None) or ()),
        )

    async def _is_channel_live(self) -> bool:
        return await self.get_live_stream() is not None


def _tag_dict(value: object) -> Optional[dict[str, str]]:
    """twitchAPI's parsed `badges` and `badge-info` tags (e.g. `{"subscriber": "12"}`), or `None`."""
    if not isinstance(value, dict):
        return None
    return {str(key): str(item) for key, item in cast(dict[object, object], value).items()}
