import asyncio
import logging
import re
import time
from collections import defaultdict
from collections.abc import AsyncGenerator
from collections.abc import Sequence
from typing import TYPE_CHECKING
from typing import Any
from typing import Final
from typing import NamedTuple
from typing import Optional
from typing import Self
from typing import final
from typing import override

import discord
from discord import Client
from discord import Message

from chatbot2k.chats.chat import Chat
from chatbot2k.models.discord_chat_message_metadata import DiscordChatMessageMetadata
from chatbot2k.types.broadcast_message import BroadcastMessage
from chatbot2k.types.chat_message import ChatMessage
from chatbot2k.types.chat_message import ChatUser
from chatbot2k.types.chat_message import RepliedToMessage
from chatbot2k.types.chat_platform import ChatPlatform
from chatbot2k.types.chat_response import ChatAttachment
from chatbot2k.types.chat_response import ChatResponse
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from chatbot2k.types.feature_flags import FeatureFlags
from chatbot2k.types.feature_flags import FormattingSupport
from chatbot2k.types.live_notification import LiveNotification
from chatbot2k.types.permission_level import PermissionLevel
from chatbot2k.types.sender_facts import DiscordMemberFacts
from chatbot2k.types.sender_facts import as_utc
from chatbot2k.types.sender_facts import discord_permission_level
from chatbot2k.types.shoutout_command import ShoutoutCommand
from chatbot2k.utils.discord_markup import strip_discord_hidden_text

if TYPE_CHECKING:
    from chatbot2k.app_state import AppState

logger: Final = logging.getLogger(__name__)

# A mention of a user, e.g. "<@123>" (or "<@!123>", from older clients).
_MENTION: Final = re.compile(r"<@!?(\d+)>")

# Upload limit of Discord for guilds without boosts (and for DMs).
_DEFAULT_FILESIZE_LIMIT: Final = 10 * 1024 * 1024


# This is just a helper type because of how this module is structured. It is
# almost identical to the `ChatMessage` type, but it's only missing the
# `sender_chat` field, because this cannot be known inside the
# `_DiscordClient` class.
@final
class DiscordChatMessage(NamedTuple):
    text: str
    sender_name: str
    sender_permission_level: PermissionLevel
    meta_data: Any  # Platform-specific metadata.
    sender: Optional[ChatUser] = None
    replied_to: Optional[RepliedToMessage] = None
    sender_facts: Optional[DiscordMemberFacts] = None

    def to_chat_message(self, sender_chat: Chat) -> ChatMessage:
        return ChatMessage(
            text=self.text,
            sender_name=self.sender_name,
            sender_chat=sender_chat,
            sender_permission_level=self.sender_permission_level,
            meta_data=self.meta_data,
            sender=self.sender,
            replied_to=self.replied_to,
            sender_facts=self.sender_facts,
        )


def discord_user_of(user: discord.User | discord.Member) -> ChatUser:
    return ChatUser(
        platform=ChatPlatform.DISCORD,
        user_id=str(user.id),
        login=user.name,
        display_name=user.display_name,
    )


def discord_member_facts_of(member: discord.Member) -> DiscordMemberFacts:
    """What the bot knows about a member of its server."""
    return DiscordMemberFacts(
        role_ids=frozenset(str(role.id) for role in member.roles if not role.is_default()),
        is_administrator=member.guild_permissions.administrator,
        member_since=as_utc(member.joined_at),
        is_booster=member.premium_since is not None,
    )


def combined_member_facts(facts: Sequence[DiscordMemberFacts]) -> Optional[DiscordMemberFacts]:
    """One user's member facts in several servers of the bot, as one: all roles, administrator or booster in any, and
    the earliest join. `None` without any."""
    if not facts:
        return None
    joins: Final = [fact.member_since for fact in facts if fact.member_since is not None]
    return DiscordMemberFacts(
        role_ids=frozenset(role_id for fact in facts for role_id in fact.role_ids),
        is_administrator=any(fact.is_administrator for fact in facts),
        member_since=min(joins) if joins else None,
        is_booster=any(fact.is_booster for fact in facts),
    )


def find_discord_user(message: Message, name: str) -> Optional[ChatUser]:
    """The user that `name` means in the context of a Discord message: a mention in it ("<@123>"), or a name (with or
    without "@") of a member the client knows in the message's server or of a user the message mentions."""
    mention: Final = _MENTION.fullmatch(name.strip())
    if mention is not None:
        user_id: Final = int(mention.group(1))
        return next((discord_user_of(user) for user in message.mentions if user.id == user_id), None)
    as_written: Final = name.strip().removeprefix("@")
    wanted: Final = as_written.lower()
    if not wanted:
        return None
    if message.guild is not None:
        member: Final = message.guild.get_member_named(as_written)
        if member is not None:
            return discord_user_of(member)
    return next(
        (
            discord_user_of(user)
            for user in message.mentions
            if wanted in (user.name.lower(), user.display_name.lower())
        ),
        None,
    )


async def replied_to_of(message: Message) -> Optional[RepliedToMessage]:
    """The message that a Discord message replies to. Discord usually sends it along; otherwise it is fetched."""
    reference: Final = message.reference
    if reference is None or reference.message_id is None:
        return None
    parent = reference.resolved if isinstance(reference.resolved, Message) else reference.cached_message
    if parent is None:
        try:
            parent = await message.channel.fetch_message(reference.message_id)
        except discord.DiscordException:
            logger.warning(f"Could not fetch the Discord message {reference.message_id} that a message replies to.")
            return None
    return RepliedToMessage(
        message_id=str(parent.id),
        author=discord_user_of(parent.author),
        # Mentions as names (e.g. "@someone" instead of "<@123>").
        text=parent.clean_content,
    )


@final
class DiscordNotReadyError(Exception):
    """The bot isn't connected to Discord (yet)."""


@final
class _DiscordClient(Client):
    def __init__(
        self,
        *,
        intents: discord.Intents,
        chat_message_queue: asyncio.Queue[DiscordChatMessage],
        moderator_role_id: Optional[int],
    ) -> None:
        super().__init__(intents=intents)
        self._chat_message_queue: Final = chat_message_queue
        self._moderator_role_id: Final = moderator_role_id

    async def on_ready(self) -> None:
        logging.info(f"Connected to Discord as user {self.user}.")

    async def on_message(self, message: Message) -> None:
        if message.author == self.user:
            return
        facts: Final = discord_member_facts_of(message.author) if isinstance(message.author, discord.Member) else None
        await self._chat_message_queue.put(
            DiscordChatMessage(
                text=message.content,
                sender_name=message.author.name,
                sender_permission_level=discord_permission_level(facts, moderator_role_id=self._moderator_role_id),
                meta_data=DiscordChatMessageMetadata(message=message),
                sender=discord_user_of(message.author),
                replied_to=await replied_to_of(message),
                sender_facts=facts,
            )
        )


@final
class DiscordChat(Chat):
    _DEFAULT_DICTIONARY_COOLDOWN_MESSAGES = 20

    @final
    class _Passkey: ...

    def __init__(
        self,
        client: _DiscordClient,
        chat_message_queue: asyncio.Queue[DiscordChatMessage],
        discord_token: str,
        app_state: "AppState",
        _: _Passkey,
    ) -> None:
        super().__init__(
            FeatureFlags(
                regular_chat=True,
                broadcasting=False,
                formatting_support=FormattingSupport.MARKDOWN,
                can_post_live_notifications=True,
                can_react_to_raids=False,
                can_shoutout=False,
                can_trigger_soundboard=False,
                can_post_soundboard_clips=True,
                can_trigger_entrance_sounds=False,
                supports_giveaways=False,
            )
        )
        self._client: Final = client
        self._chat_message_queue: Final = chat_message_queue
        self._client_task: Optional[asyncio.Task[None]] = None
        self._discord_token: Final = discord_token
        self._text_channels_by_name: dict[str, discord.TextChannel] = {}
        self._app_state: Final = app_state
        # Per-channel, so cooldowns are independent between Discord channels.
        self._dictionary_message_counts: Final[defaultdict[int, int]] = defaultdict(int)
        self._dictionary_last_shown: Final[defaultdict[int, dict[str, int]]] = defaultdict(dict)

    @classmethod
    async def create(cls, app_state: "AppState") -> Self:
        intents: Final = discord.Intents.default()
        intents.message_content = True
        chat_message_queue: Final[asyncio.Queue[DiscordChatMessage]] = asyncio.Queue()

        client: Final = _DiscordClient(
            intents=intents,
            chat_message_queue=chat_message_queue,
            moderator_role_id=app_state.config.discord_moderator_role_id,
        )
        instance: Final = cls(
            client,
            chat_message_queue,
            app_state.config.discord_token,
            app_state,
            DiscordChat._Passkey(),
        )
        await instance._ensure_started()
        return instance

    @override
    async def get_message_stream(self) -> AsyncGenerator[ChatMessage]:
        await self._ensure_started()
        while True:
            discord_chat_message = await self._chat_message_queue.get()
            metadata = discord_chat_message.meta_data
            if isinstance(metadata, DiscordChatMessageMetadata):
                # Counted regardless of whether the message ends up triggering a dictionary
                # explanation, since this is what the Discord message-count cooldown counts against.
                self._dictionary_message_counts[metadata.message.channel.id] += 1
            yield discord_chat_message.to_chat_message(self)

    @override
    async def send_responses(self, responses: Sequence[ChatResponse]) -> None:
        for response in responses:
            metadata = response.chat_message.meta_data
            if not isinstance(metadata, DiscordChatMessageMetadata):
                logging.error("Response metadata is not of type DiscordChatMessageMetadata. Unable to respond.")
                continue
            try:
                if response.attachment is not None:
                    await DiscordChat._send_attachment(metadata.message, response.text, response.attachment)
                elif response.is_reply:
                    await metadata.message.reply(response.text)
                else:
                    await metadata.message.channel.send(response.text)
            except Exception as e:
                try:
                    await metadata.message.channel.send(f"Unable to send message: {e}")
                except Exception:
                    logging.error(f"Unable to send error message to channel: {e}")

    @staticmethod
    async def _send_attachment(message: Message, text: str, attachment: ChatAttachment) -> None:
        try:
            file_size: Final = attachment.path.stat().st_size
        except OSError:
            logger.error(f"Unable to post attachment: File '{attachment.path}' does not exist or is unreadable.")
            return
        # Not all channels belong to a guild (e.g. direct messages), so fall back to the default limit.
        size_limit: Final = message.guild.filesize_limit if message.guild is not None else _DEFAULT_FILESIZE_LIMIT
        if file_size > size_limit:
            logger.info(
                f"Clip '{attachment.path.name}' ({file_size} bytes) exceeds the upload limit of "
                + f"{size_limit} bytes; posting a link instead."
            )
            link_message: Final = f"{text}\n{attachment.url}" if text else attachment.url
            await message.channel.send(link_message)
            return
        await message.channel.send(content=text or None, file=discord.File(attachment.path))

    @override
    async def send_broadcast(self, message: BroadcastMessage) -> None:
        raise NotImplementedError

    @override
    async def post_live_notification(self, notification: LiveNotification) -> None:
        await self._ensure_started()
        channel = self._text_channels_by_name.get(notification.target_channel)
        if channel is None:
            # Maybe the channels have changed since we last checked or have not been collected yet;
            # refresh the list.
            self._refresh_writable_text_channels()
            channel = self._text_channels_by_name.get(notification.target_channel)

        if channel is None:
            logger.error(
                f"Unable to post live notification: No writable channel named '{notification.target_channel}' found."
            )
            return

        content: Final = notification.render_text()
        stream_url: Final = f"https://twitch.tv/{notification.event.broadcaster_login}"
        embed: Final = discord.Embed(
            title=f"{notification.event.broadcaster_name} is now live on Twitch!",
            url=stream_url,
            description=notification.event.stream_title,  # Maybe `None`.
        )

        if notification.event.game_name is not None:
            embed.add_field(name="Game", value=notification.event.game_name, inline=True)

        if notification.event.thumbnail_url is not None:
            thumbnail = notification.event.thumbnail_url.format(width=1280, height=720)
            # Cache-bust so Discord updates the image across posts.
            thumbnail = f"{thumbnail}?t={int(time.time())}"
            embed.set_image(url=thumbnail)

        view: Final = discord.ui.View()
        view.add_item(
            discord.ui.Button(
                label="Watch Stream",
                style=discord.ButtonStyle.link,
                url=stream_url,
            )
        )

        try:
            await channel.send(
                content=content,
                embed=embed,
                view=view,
            )
        except Exception as e:
            logger.exception(f"Unable to post live notification to channel '{notification.target_channel}': {e}")

    @override
    async def react_to_raid(self, message: BroadcastMessage) -> None:
        raise NotImplementedError

    @override
    async def shoutout(self, command: ShoutoutCommand) -> None:
        raise NotImplementedError

    @property
    @override
    def platform(self) -> ChatPlatform:
        return ChatPlatform.DISCORD

    @override
    def should_show_dictionary_explanation(self, word: str, chat_message: ChatMessage) -> bool:
        metadata = chat_message.meta_data
        if not isinstance(metadata, DiscordChatMessageMetadata):
            return True
        channel_id: Final = metadata.message.channel.id
        last_shown_count: Final = self._dictionary_last_shown[channel_id].get(word)
        if last_shown_count is None:
            return True
        messages_since: Final = self._dictionary_message_counts[channel_id] - last_shown_count
        return messages_since >= self._dictionary_cooldown_messages()

    @override
    def record_dictionary_explanation_shown(self, word: str, chat_message: ChatMessage) -> None:
        metadata = chat_message.meta_data
        if not isinstance(metadata, DiscordChatMessageMetadata):
            return
        channel_id: Final = metadata.message.channel.id
        self._dictionary_last_shown[channel_id][word] = self._dictionary_message_counts[channel_id]

    @override
    def dictionary_text(self, chat_message: ChatMessage) -> str:
        # Words in spoilers and code aren't explained (#503): an explanation would reveal the spoiler, and code isn't
        # prose.
        return strip_discord_hidden_text(chat_message.text)

    @override
    async def find_user(self, name: str, chat_message: ChatMessage) -> Optional[ChatUser]:
        metadata: Final = chat_message.meta_data
        if not isinstance(metadata, DiscordChatMessageMetadata):
            return None
        return find_discord_user(metadata.message, name)

    def _dictionary_cooldown_messages(self) -> int:
        value: Final = self._app_state.database.retrieve_configuration_setting_or_default(
            ConfigurationSettingKind.DICTIONARY_DISCORD_COOLDOWN_MESSAGES,
            str(DiscordChat._DEFAULT_DICTIONARY_COOLDOWN_MESSAGES),
        )
        return int(value)

    async def fetch_member_facts(self, user_id: str) -> Optional[DiscordMemberFacts]:
        """A user's member facts in the bot's servers (combined if it is in several, see `combined_member_facts`);
        `None` if the user is in none of them. Asks Discord over HTTP if the member isn't cached (no privileged intent
        needed). Raises `DiscordNotReadyError` before the bot is connected, and Discord's errors."""
        await self._ensure_started()
        if not self._client.is_ready():
            raise DiscordNotReadyError
        facts: Final[list[DiscordMemberFacts]] = []
        for guild in self._client.guilds:
            member = guild.get_member(int(user_id))
            if member is None:
                try:
                    member = await guild.fetch_member(int(user_id))
                except discord.NotFound:
                    continue
            facts.append(discord_member_facts_of(member))
        return combined_member_facts(facts)

    def list_writable_text_channels(self) -> list[discord.TextChannel]:
        """The text channels the bot can see and post in, in all its guilds (fresh from the client's cache)."""
        return [
            channel
            for channel in self._client.get_all_channels()
            if isinstance(channel, discord.TextChannel) and _can_post(channel)
        ]

    async def send_to_channel(self, channel_id: int, text: str, *, allow_pings: bool = False) -> bool:
        """Posts the text to the text channel with the ID (for 'discord_send'). Mentions don't ping anyone, except
        @everyone, @here and roles with `allow_pings`. Returns whether it worked: not if the bot isn't connected, can't
        see the channel or isn't allowed to post there."""
        if not self._client.is_ready():
            logger.warning(f"Unable to post to the Discord channel {channel_id}: not connected to Discord.")
            return False
        channel: Final = self._client.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            logger.warning(f"Unable to post to the Discord channel {channel_id}: no such text channel.")
            return False
        try:
            mentions = (
                discord.AllowedMentions(everyone=True, roles=True, users=False)
                if allow_pings
                else discord.AllowedMentions.none()
            )
            await channel.send(text, allowed_mentions=mentions)
        except discord.DiscordException:
            logger.exception(f"Unable to post to the Discord channel #{channel.name} ({channel_id}).")
            return False
        return True

    def get_writable_text_channels(self, *, force_refresh: bool) -> dict[str, discord.TextChannel]:
        if not self._text_channels_by_name or force_refresh:
            self._refresh_writable_text_channels()
        # Return a copy to prevent external mutation.
        return self._text_channels_by_name.copy()

    async def _ensure_started(self) -> None:
        if self._client_task is None or self._client_task.done():
            self._client_task = asyncio.create_task(self._client.start(self._discord_token))

    def _refresh_writable_text_channels(self) -> None:
        text_channels_by_name: Final[dict[str, discord.TextChannel]] = {}
        for channel in self._client.get_all_channels():
            if not isinstance(channel, discord.TextChannel) or not _can_post(channel):
                continue
            if channel.name in text_channels_by_name:
                logging.warning(
                    f"Multiple writable text channels with the name '{channel.name}' found. Using one arbitrarily."
                )
            text_channels_by_name[channel.name] = channel
        self._text_channels_by_name = text_channels_by_name


def _can_post(channel: discord.TextChannel) -> bool:
    permissions: Final = channel.permissions_for(channel.guild.me)
    return permissions.view_channel and permissions.send_messages
