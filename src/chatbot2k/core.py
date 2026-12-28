import asyncio
import logging
import time
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Sequence
from contextlib import suppress
from typing import Final
from typing import Optional
from typing import final

from twitchAPI.object.eventsub import ChannelPointsCustomRewardRedemptionAddEvent
from twitchAPI.object.eventsub import ChannelRaidEvent

from chatbot2k.app_state import AppState
from chatbot2k.automatic_shoutouts import AutomaticShoutoutHandler
from chatbot2k.broadcasters.broadcaster import Broadcaster
from chatbot2k.chat_activity import twitch_chatter_of
from chatbot2k.chats.chat import Chat
from chatbot2k.chats.discord_chat import DiscordChat
from chatbot2k.chats.twitch_chat import TwitchChat
from chatbot2k.command_handlers.clip_handler import ClipHandler
from chatbot2k.command_handlers.command_handler import CommandHandler
from chatbot2k.command_handlers.dictionary_handler import DictionaryHandler
from chatbot2k.constants import RELATIVE_SOUNDBOARD_FILES_DIRECTORY
from chatbot2k.entrance_sounds import EntranceSoundHandler
from chatbot2k.event_log import EventLog
from chatbot2k.event_scripts import create_event_script_handler
from chatbot2k.live_notifications import MonitoredStreamsManager
from chatbot2k.monitored_channel_status import MonitoredChannelStatus
from chatbot2k.quote_bans import run_ban_sync
from chatbot2k.redemptions import create_redemption_handler
from chatbot2k.redemptions import redemption_of_event
from chatbot2k.script_versions import recompile_outdated_scripts
from chatbot2k.script_versions import recompile_v3_scripts
from chatbot2k.scripting.builtins.chat import chat_message_value
from chatbot2k.types.broadcast_message import BroadcastMessage
from chatbot2k.types.chat_command import ChatCommand
from chatbot2k.types.chat_message import ChatMessage
from chatbot2k.types.chat_response import ChatResponse
from chatbot2k.types.commands import ReloadBroadcastersCommand
from chatbot2k.types.commands import RetrieveDiscordChatCommand
from chatbot2k.types.commands import SendTwitchBroadcastCommand
from chatbot2k.types.feature_flags import FormattingSupport
from chatbot2k.types.live_notification import LiveNotification
from chatbot2k.types.live_notification import LiveNotificationTextTemplate
from chatbot2k.types.live_notification import StreamLiveEvent
from chatbot2k.types.shoutout_command import ShoutoutCommand
from chatbot2k.utils.markdown import markdown_to_sanitized_html
from chatbot2k.utils.markdown import markdown_to_text

logger: Final = logging.getLogger(__name__)


@final
class _Sentinel:
    pass


async def _handle_channel_going_live(
    app_state: AppState,
    event: StreamLiveEvent,
    chats: Sequence[Chat],
) -> None:
    logger.info(f"Stream has gone live: {event.broadcaster_name} (ID = {event.broadcaster_id})")

    # If this channel is the channel of our broadcaster (which we monitor automatically), we
    # have to reset the entrance sounds and automatic shoutouts sessions.
    if event.broadcaster_login.lower() == app_state.config.twitch_channel.lower():
        app_state.entrance_sound_handler.reset_entrance_sounds_session()
        app_state.automatic_shoutout_handler.reset_automatic_shoutouts_session()

    channels: Final = app_state.database.get_live_notification_channels()
    notification_channel: Final = next(
        (channel for channel in channels if channel.broadcaster_id == event.broadcaster_id),
        None,
    )
    if notification_channel is None:
        logger.error(f"No target channel found for broadcaster {event.broadcaster_name}")
        return
    notification: Final = LiveNotification(
        event=event,
        target_channel=notification_channel.target_channel,
        text_template=LiveNotificationTextTemplate(notification_channel.text_template),
    )
    for chat in chats:
        if not chat.feature_flags.can_post_live_notifications:
            continue
        await chat.post_live_notification(notification)


async def _handle_channel_being_raided(
    app_state: AppState,
    event: ChannelRaidEvent,
    chats: Sequence[Chat],
) -> None:
    logger.info(
        f"Stream has been raided by {event.event.from_broadcaster_user_name} "
        + f"(ID = {event.event.from_broadcaster_user_id})"
    )

    action: Final = app_state.database.get_raid_event_action_by_twitch_user(
        twitch_user_id=event.event.from_broadcaster_user_id
    )

    if action is None:
        logger.info("No action configured for this raid event.")
        return

    replacements: Final = {
        "{raider_name}": event.event.from_broadcaster_user_name,
        "{raid_viewer_count}": str(event.event.viewers),
    }

    message = action.chat_message_to_send
    if message is not None:
        for placeholder, replacement in replacements.items():
            message = message.replace(placeholder, replacement)

        for chat in chats:
            if not chat.feature_flags.can_react_to_raids:
                continue
            await chat.react_to_raid(BroadcastMessage(message))

    if action.should_shoutout:
        for chat in chats:
            if not chat.feature_flags.can_shoutout:
                continue

            await chat.shoutout(
                ShoutoutCommand(
                    from_broadcaster_id=event.event.to_broadcaster_user_id,
                    to_broadcaster_id=event.event.from_broadcaster_user_id,
                )
            )

    if action.soundboard_clip_to_play is not None:
        soundboard_commands: Final = app_state.database.get_soundboard_commands()
        soundboard_command: Final = next(
            (command for command in soundboard_commands if command.name == action.soundboard_clip_to_play),
            None,
        )
        if soundboard_command is None:
            logger.error(f"Soundboard command '{action.soundboard_clip_to_play}' not found.")
            return
        clip_url: Final = f"/{RELATIVE_SOUNDBOARD_FILES_DIRECTORY.as_posix()}/{soundboard_command.filename}"
        await app_state.enqueue_soundboard_clip_url(clip_url, soundboard_command.volume)


async def _handle_send_twitch_broadcast_command(command: SendTwitchBroadcastCommand, chats: Sequence[Chat]) -> None:
    twitch_chat: Final = next((chat for chat in chats if isinstance(chat, TwitchChat)), None)
    if twitch_chat is None:
        logger.error("No Twitch chat available to send the broadcast to.")
        return
    # The message is sent as-is (without preprocessing), since it is meant for the Twitch chat only.
    # Errors (e.g. when checking whether the stream is live) must not end the command handling loop.
    try:
        await twitch_chat.send_broadcast(command.message)
    except Exception:
        logger.exception("Failed to send broadcast to Twitch chat.")


async def _recompile_outdated_scripts(app_state: AppState) -> None:
    """Compiles the scripts saved with an older language version again (see `chatbot2k.script_versions`), and loads
    the chat commands again if any changed. A failure here must not keep the bot from starting."""
    try:
        summary: Final = await recompile_outdated_scripts(app_state)
    except Exception:
        logger.exception("Compiling outdated scripts again failed.")
        return
    if summary.recompiled or summary.disabled:
        app_state.reload_command_handlers()
    # New-language scripts, with the developer flag only.
    try:
        v3_summary: Final = await recompile_v3_scripts(app_state)
    except Exception:
        logger.exception("Compiling the new-language scripts failed.")
        return
    if v3_summary.recompiled or v3_summary.disabled:
        app_state.reload_command_handlers()


async def run_main_loop(app_state: AppState) -> None:
    await _recompile_outdated_scripts(app_state)
    chats: Final[list[Chat]] = [
        await TwitchChat.create(app_state),
        await DiscordChat.create(app_state),
    ]

    queue: Final[asyncio.Queue[tuple[int, ChatMessage | BroadcastMessage | _Sentinel]]] = asyncio.Queue()
    active_participant_indices: Final[set[int]] = set(range(len(chats) + len(app_state.broadcasters)))

    async def _producer(i: int, chat_or_broadcaster: Chat | Broadcaster) -> None:
        try:
            match chat_or_broadcaster:
                case Chat():
                    async for chat_message in chat_or_broadcaster.get_message_stream():
                        await queue.put((i, chat_message))
                case Broadcaster():
                    async for broadcast_message in chat_or_broadcaster.get_broadcasts_stream():
                        await queue.put((i, broadcast_message))
        finally:
            # Either the chat or broadcaster finished or an error occurred,
            # we signal that it is done.
            await queue.put((i, _Sentinel()))

    async def _on_channel_live(event: StreamLiveEvent) -> None:
        await _handle_channel_going_live(app_state, event, chats)

    async def _on_channel_raid(event: ChannelRaidEvent) -> None:
        await _handle_channel_being_raided(app_state, event, chats)

    twitch_chat: Final = next(chat for chat in chats if isinstance(chat, TwitchChat))
    redemption_handler: Final = create_redemption_handler(app_state, send_chat_message=twitch_chat.send_message)
    event_log: Final = EventLog(database=app_state.database, changes=app_state.twitch_event_changes)
    # Records every event in the event log, and runs the event scripts.
    event_script_handler: Final = create_event_script_handler(
        app_state, event_log=event_log, send_chat_message=twitch_chat.send_message
    )
    event_script_handler.subscribe(app_state.twitch_events)
    # Counts the chat messages per stream (#366).
    app_state.chat_activity.subscribe(app_state.twitch_events)
    # Follow events update the follow dates of the user attributes (#505).
    app_state.user_attributes.subscribe(app_state.twitch_events)
    # For the admin pages: replays from the Event Log and test runs on stream (#343).
    app_state.event_script_handler = event_script_handler

    async def _on_redemption(event: ChannelPointsCustomRewardRedemptionAddEvent) -> None:
        # Every redemption goes into the event log (for the stream summary, #363), also those of unmanaged rewards.
        try:
            await event_log.record_redemption(event)
        except Exception:
            logger.exception("Recording the channel point redemption in the event log failed.")
        redemption, redeemed_at = redemption_of_event(event)
        redemption_handler.submit(redemption, redeemed_at)

    # The broadcaster tasks can not be part of the task group further below,
    # because they have to be cancelled and recreated when the configuration changes.
    broadcaster_tasks: Final[list[asyncio.Task[None]]] = []

    async def _handle_commands() -> None:
        while True:
            command = await app_state.command_queue.get()
            match command:
                case RetrieveDiscordChatCommand():
                    discord_chat = next((chat for chat in chats if isinstance(chat, DiscordChat)), None)
                    if discord_chat is None:
                        logger.error("No Discord chat available to retrieve.")
                        continue
                    await command.execute(discord_chat)
                case ReloadBroadcastersCommand():
                    logger.info("Reloading broadcasters. Cancelling existing broadcaster tasks...")
                    for task in broadcaster_tasks:
                        task.cancel()
                    logger.info("Awaiting existing broadcaster tasks to finish...")
                    with suppress(asyncio.CancelledError):
                        await asyncio.gather(*broadcaster_tasks)
                    logger.info("Cleared existing broadcaster tasks. Reloading broadcasters from configuration...")
                    broadcaster_tasks.clear()
                    for i, broadcaster in enumerate(app_state.broadcasters):
                        broadcaster_tasks.append(asyncio.create_task(_producer(i + len(chats), broadcaster)))
                case SendTwitchBroadcastCommand():
                    await _handle_send_twitch_broadcast_command(command, chats)

    monitored_streams: Final = await MonitoredStreamsManager.try_create(
        app_state, _on_channel_live, _on_channel_raid, _on_redemption
    )

    async with asyncio.TaskGroup() as task_group:
        task_group.create_task(_handle_commands())

        for i, chat in enumerate(chats):
            task_group.create_task(_producer(i, chat))

        for i, broadcaster in enumerate(app_state.broadcasters):
            broadcaster_tasks.append(asyncio.create_task(_producer(i + len(chats), broadcaster)))

        if monitored_streams is not None:
            task_group.create_task(monitored_streams.run())

        task_group.create_task(app_state.tts_player.run())
        task_group.create_task(app_state.channel_connection.run())
        task_group.create_task(redemption_handler.run())
        task_group.create_task(event_log.run())
        task_group.create_task(event_script_handler.run())
        task_group.create_task(app_state.chat_activity.run())
        # Shows the quotes of unbanned viewers again (#282).
        task_group.create_task(run_ban_sync(app_state.database, app_state.channel_connection))
        # A stream that started while the bot was down (it missed `stream.online`).
        task_group.create_task(app_state.chat_activity.check_live_stream(twitch_chat.get_live_stream))
        # When the monitored channels were live (#97).
        task_group.create_task(
            MonitoredChannelStatus(database=app_state.database, fetch_live_streams=twitch_chat.get_live_streams).run()
        )

        while active_participant_indices:
            i, chat_message = await queue.get()

            match chat_message:
                case _Sentinel():
                    active_participant_indices.discard(i)
                case ChatMessage():
                    if chats[i] is twitch_chat:
                        _count_chat_message(app_state, chat_message, bot_user_id=twitch_chat.bot_user_id)
                    _record_sender_facts(app_state, chat_message)
                    _deliver_to_waiting_scripts(
                        app_state,
                        chat_message,
                        bot_user_id=twitch_chat.bot_user_id if chats[i] is twitch_chat else None,
                    )
                    entrance_sound_to_play = (
                        None
                        if not chats[i].feature_flags.can_trigger_entrance_sounds
                        else await app_state.entrance_sound_handler.get_entrance_sound(chat_message)
                    )
                    shoutout_to_give = (
                        None
                        if not chats[i].feature_flags.can_shoutout
                        else await app_state.automatic_shoutout_handler.get_shoutout_to_give(chat_message, chats[i])
                    )

                    # Notify broadcasters about the chat message so they can react to it,
                    # e.g. by delaying the next broadcast if it was already triggered by
                    # a regular chat message.
                    for j, broadcaster in enumerate(app_state.broadcasters):
                        if j + len(chats) not in active_participant_indices:
                            # This broadcaster is not active, skip it.
                            continue
                        await broadcaster.on_chat_message_received(chat_message)
                    if not chats[i].feature_flags.regular_chat:
                        if entrance_sound_to_play is not None:
                            await entrance_sound_to_play.trigger()
                        if shoutout_to_give is not None:
                            await shoutout_to_give.trigger()
                        # This chat is not capable of processing regular chat messages.
                        continue

                    async def _callback(responses: list[ChatResponse], chat: Chat) -> None:
                        responses = _preprocess_outbound_messages_for_chat(responses, chat)
                        await chat.send_responses(responses)

                    asyncio.create_task(
                        _process_chat_message(
                            chat_message,
                            app_state,
                            _callback,
                            chats[i],
                            entrance_sound_to_play=entrance_sound_to_play,
                            shoutout_to_give=shoutout_to_give,
                        )
                    )
                case BroadcastMessage():
                    for j, chat in enumerate(chats):
                        if j not in active_participant_indices:
                            # This chat is not active, skip it.
                            continue
                        if not chat.feature_flags.broadcasting:
                            # This chat is not capable of broadcasting messages.
                            continue
                        preprocessed = _preprocess_outbound_messages_for_chat([chat_message], chat)[0]
                        await chat.send_broadcast(preprocessed)
    for task in broadcaster_tasks:
        task.cancel()
    await asyncio.gather(*broadcaster_tasks)


def _count_chat_message(app_state: AppState, chat_message: ChatMessage, *, bot_user_id: str) -> None:
    """Counts a Twitch chat message in the chat activity (#366). A failure must not keep the message from being
    processed."""
    try:
        chatter: Final = twitch_chatter_of(chat_message, bot_user_id=bot_user_id)
        if chatter is not None:
            app_state.chat_activity.count_message(chatter)
    except Exception:
        logger.exception("Counting a chat message failed.")


def _record_sender_facts(app_state: AppState, chat_message: ChatMessage) -> None:
    """Keeps what a chat message tells about its sender for the user attributes (#505). A failure must not keep the
    message from being processed."""
    try:
        app_state.user_attributes.record_chat_message(chat_message)
    except Exception:
        logger.exception("Recording the facts of a chat message's sender failed.")


def _deliver_to_waiting_scripts(app_state: AppState, chat_message: ChatMessage, *, bot_user_id: Optional[str]) -> None:
    """Hands a viewer's chat message to the runs waiting for chat (`chat.wait`, new-language scripts). The bot's own
    messages never count. A failure must not keep the message from being processed."""
    if app_state.chat_waits.waiting_count == 0:
        return
    try:
        if chat_message.sender is None or chat_message.sender.user_id == bot_user_id:
            return
        message: Final = chat_message_value(chat_message, int(time.time() * 1000))
        if message is not None:
            app_state.chat_waits.deliver(message)
    except Exception:
        logger.exception("Handing a chat message to waiting scripts failed.")


async def _may_use(app_state: AppState, command_handler: CommandHandler, chat_message: ChatMessage) -> bool:
    """Whether the sender may use the command: they belong to its audience (#505). A failing check refuses (fail
    closed)."""
    try:
        audience: Final = command_handler.audience
        return audience.is_unrestricted or await app_state.roles.permits_message(audience, chat_message)
    except Exception:
        logger.exception("Checking whether a chat command may be used failed.")
        return False


async def _process_chat_message(
    chat_message: ChatMessage,
    app_state: AppState,
    callback: Callable[[list[ChatResponse], Chat], Awaitable[None]],
    chat: Chat,
    *,
    entrance_sound_to_play: Optional[EntranceSoundHandler.EntranceSoundCommand],
    shoutout_to_give: Optional[AutomaticShoutoutHandler.AutomaticShoutoutCommand],
) -> None:
    can_trigger_entrance_sound = True
    greeted = False

    async def _greet() -> None:
        # Plays the viewer's entrance sound and gives their automatic shoutout (if any). This runs before the
        # command does: a command can wait in a lane for minutes, and the greeting must not wait with it (#493).
        nonlocal greeted
        if greeted:
            return
        greeted = True
        # A failing greeting must not keep the command from running.
        if can_trigger_entrance_sound and entrance_sound_to_play is not None:
            try:
                await entrance_sound_to_play.trigger()
            except Exception:
                logger.exception(f"Could not play the entrance sound for {chat_message.sender_name}.")
        if shoutout_to_give is not None:
            try:
                await shoutout_to_give.trigger()
            except Exception:
                logger.exception(f"Could not give the automatic shoutout to {chat_message.sender_name}.")

    try:
        logging.debug(f"Processing chat message from {chat_message.sender_name}: {chat_message.text}")
        command: Final = ChatCommand.from_chat_message(chat_message)
        if command is None:
            explanation_result: Final = app_state.dictionary.get_explanations(chat_message)  # Maybe `None`.
            if explanation_result is not None:
                await callback(explanation_result, chat)
            return None

        command_handler: Final = app_state.lookup_command(command.name)

        if command_handler is None:
            return None  # No known command.

        if not await _may_use(app_state, command_handler, chat_message):
            logging.info(f"User {chat_message.sender_name} does not have permission to use command {command.name}.")
            return None

        is_soundboard_command: Final = isinstance(command_handler, ClipHandler)
        if is_soundboard_command:
            # Do not trigger entrance sounds for soundboard commands to avoid
            # multiple sounds being triggered at the same time.
            can_trigger_entrance_sound = False

        logging.info(f"Processing command {command.name} from user {chat_message.sender_name}.")
        await _greet()
        responses: Final = await asyncio.create_task(command_handler.handle_command(command))
        # Dictionary management commands carry the affected word as a literal argument, so
        # scanning them for dictionary matches would immediately echo the entry they just
        # added, updated, or appended to.
        is_dictionary_command: Final = isinstance(command_handler, DictionaryHandler)
        dictionary_entries: Final = (
            None if is_dictionary_command else app_state.dictionary.get_explanations(chat_message)
        )
        if dictionary_entries is not None and responses is not None:
            responses.extend(dictionary_entries)

        result: Final = (
            responses
            if responses is not None
            else [
                ChatResponse(
                    text=f"Usages: {', '.join(command_handler.usages)}",
                    chat_message=chat_message,
                    attachment=None,
                )
            ]
        )

        await callback(result, chat)
        return None
    finally:
        # Messages that don't run a command (plain chat, unknown commands, missing permission) greet here.
        await _greet()


def _preprocess_outbound_messages_for_chat[T: ChatResponse | BroadcastMessage](
    messages: Sequence[T],
    chat: Chat,
) -> list[T]:
    result: list[T] = []
    for message in messages:
        match chat.feature_flags.formatting_support:
            case FormattingSupport.NONE:
                result.append(message._replace(text=markdown_to_text(message.text)))
            case FormattingSupport.HTML:
                result.append(message._replace(text=markdown_to_sanitized_html(message.text)))
            case FormattingSupport.MARKDOWN:
                result.append(message)
    return result
