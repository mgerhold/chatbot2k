"""Chat activity (#366): how many chat messages the viewers send, for the scripts (the planned v3 built-ins
`chat.messages_since(time)` and `chat.top_chatters(count)`) and the stream summary (#363).

Only the Twitch chat counts ("stream" means the Twitch stream), and not the bot's own messages, nor the text inputs of
channel point redemptions, which Twitch also posts to the chat (see `twitch_chatter_of`). The main loop
(`chatbot2k.core`) passes every other Twitch chat message to `ChatActivity.count_message`.

- **Messages since a time** (all viewers): the times of the messages are kept in memory, for the last
  `MESSAGES_SINCE_WINDOW` (also while the stream is offline). They aren't stored, so after a restart only the messages
  since then count.
- **Per stream** (from `stream.online` to `stream.offline`, as the event log knows them, #339): a `TwitchStream` with
  the number of messages of all viewers (anonymous, kept for good), and a `TwitchChatterCount` per viewer and stream.
  The counts are kept in memory and stored every `PERSIST_INTERVAL_SECONDS`, at the end of the stream and when the bot
  stops. After a restart during a stream, the stored counts of the stream are loaded and counting goes on (the messages
  since the last time they were stored are lost if the bot crashed). At startup, the bot also asks Twitch whether the
  channel is live (`check_live_stream`), so a stream that started while the bot was down is counted from then on, and
  a stream that ended while the bot was down is ended.
  Messages while no stream is live only count for "messages since".
- **All of time** (#593, for the role rules of the permission system, #505): a `ChatterTotal` per viewer adds up the
  same messages over all streams, with the number of streams the viewer chatted in (+1 on their first counted message
  in a stream; a restart during a stream doesn't count it again, because its counts are loaded) and the times of their
  first and last message. What is added to it is kept in memory and stored together with the counts of the stream, in
  one transaction. Read by `chatter_total` (the attribute providers of the permission system).
- **Live badge:** the open stream is also what the web UI's LIVE badge shows (#96, `chatbot2k.live_badge`);
  `stream_changes` tells it when a stream starts or ends.
- **Personal data:** the counts per viewer are deleted `CHAT_ACTIVITY_RETENTION_DAYS` after the viewer's last message in
  the stream, and listed, exported and deleted on the privacy page (`chatbot2k.personal_data`). Deleting them
  (`forget_viewer`) also forgets them in memory; the streams' totals stay. The all-time totals are deleted
  `CHAT_TOTALS_RETENTION_DAYS` after the viewer's last message, and with the counts on the privacy page.
"""

import asyncio
import logging
from bisect import bisect_left
from collections.abc import Awaitable
from collections.abc import Callable
from dataclasses import dataclass
from dataclasses import field
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.database.engine import ChatterTotalIncrement
from chatbot2k.database.engine import Database
from chatbot2k.database.tables import TwitchChatterCount
from chatbot2k.database.tables import TwitchStream
from chatbot2k.event_log import EVENT_RETENTION_DAYS
from chatbot2k.models.twitch_chat_message_metadata import TwitchChatMessageMetadata
from chatbot2k.twitch_events.dispatcher import TwitchEventDispatcher
from chatbot2k.twitch_events.models import StreamOfflineEvent
from chatbot2k.twitch_events.models import StreamOnlineEvent
from chatbot2k.types.chat_message import ChatMessage
from chatbot2k.types.chat_platform import ChatPlatform
from chatbot2k.utils.changes import ChangeSignal

logger: Final = logging.getLogger(__name__)

# How long the counts per viewer and stream are kept, like the events of the event log. The streams' totals are kept.
CHAT_ACTIVITY_RETENTION_DAYS: Final = EVENT_RETENTION_DAYS
# How long a viewer's all-time total is kept after their last message (12 months).
CHAT_TOTALS_RETENTION_DAYS: Final = 365
# How far back `messages_since` counts.
MESSAGES_SINCE_WINDOW: Final = timedelta(hours=24)
# How often the counts of the current stream are stored.
PERSIST_INTERVAL_SECONDS: Final = 60.0
# How often old counts are deleted.
PURGE_INTERVAL_SECONDS: Final = 60.0 * 60.0
# Twitch ends a stream after 48 hours. A stream without an end that started longer ago than this when the bot starts
# ended while the bot was down (it missed `stream.offline`).
MAX_STREAM_DURATION: Final = timedelta(hours=48)
# At startup, Twitch can report a stream that just started as offline for a little while. An open stream that started
# longer ago than this when Twitch reports the channel as offline ended while the bot was down.
STARTUP_OFFLINE_GRACE: Final = timedelta(minutes=10)


@final
@dataclass(frozen=True, kw_only=True)
class Chatter:
    """A viewer in the Twitch chat."""

    user_id: str
    login: str
    display_name: str


@final
@dataclass(frozen=True, kw_only=True)
class ChatterCount:
    """How many messages a viewer sent in a stream (the v3 record `ChatterCount`)."""

    user: Chatter
    messages: int


@final
@dataclass(frozen=True, kw_only=True)
class ChatterTotal:
    """A viewer's chat messages of all time (counted only while a stream is live)."""

    messages: int
    # In how many streams the viewer sent at least one message.
    streams: int
    first_message_at: datetime
    last_message_at: datetime


@final
@dataclass(frozen=True, kw_only=True)
class StreamChatActivity:
    """The chat messages of all viewers in a stream."""

    started_at: datetime
    # `None` while the stream is live.
    ended_at: Optional[datetime]
    messages: int


@final
@dataclass(frozen=True, kw_only=True)
class LiveStream:
    """The broadcaster's stream that Twitch reports as live."""

    # Twitch's ID of the stream (the same as in `stream.online`).
    stream_id: str
    started_at: datetime


def twitch_chatter_of(chat_message: ChatMessage, *, bot_user_id: Optional[str]) -> Optional[Chatter]:
    """Who sent the chat message, if it counts: a Twitch chat message that isn't from the bot (`bot_user_id`) and isn't
    the text input of a channel point redemption."""
    metadata: Final[object] = chat_message.meta_data
    if not isinstance(metadata, TwitchChatMessageMetadata) or metadata.is_redemption:
        return None
    user: Final = metadata.message.user
    if bot_user_id is not None and user.id == bot_user_id:
        return None
    return Chatter(user_id=user.id, login=user.name, display_name=user.display_name or user.name)


@dataclass(kw_only=True)
class _Tally:
    chatter: Chatter
    messages: int
    last_message_at: datetime


@dataclass(kw_only=True)
class _TotalIncrement:
    """What is added to a viewer's all-time total, since it was stored last."""

    chatter: Chatter
    messages: int
    streams: int
    first_message_at: datetime
    last_message_at: datetime


@dataclass(kw_only=True)
class _CurrentStream:
    id: int
    twitch_stream_id: str
    started_at: datetime
    messages: int
    last_message_at: Optional[datetime]
    tallies: dict[str, _Tally] = field(default_factory=dict[str, _Tally])
    # The user IDs whose tallies changed since they were stored last.
    changed: set[str] = field(default_factory=set[str])
    # Whether `messages` changed since it was stored last.
    is_total_changed: bool = False
    # What is added to the viewers' all-time totals, by user ID, since they were stored last.
    total_increments: dict[str, _TotalIncrement] = field(default_factory=dict[str, _TotalIncrement])


@final
class ChatActivity:
    """Counts the Twitch chat messages: in memory, and stored per stream and viewer."""

    def __init__(
        self,
        *,
        database: Database,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        messages_since_window: timedelta = MESSAGES_SINCE_WINDOW,
    ) -> None:
        self._database: Final = database
        self._now: Final = now
        self._messages_since_window: Final = messages_since_window
        # The times of the messages in the window (POSIX seconds), oldest first. Old ones are dropped when the counts
        # are stored (`persist`), and before `messages_since` counts.
        self._message_times: Final[list[float]] = []
        self._stream: Optional[_CurrentStream] = None
        # The stream that was live when the bot stopped is loaded on first use (the tables may not exist before).
        self._is_restored = False
        self._stream_changes: Final = ChangeSignal()

    @property
    def stream_changes(self) -> ChangeSignal:
        """Notified whenever a stream starts or ends (for the LIVE badge, #96)."""
        return self._stream_changes

    # The API for the scripts and the stream summary.

    def messages_since(self, time: datetime) -> int:
        """How many messages all viewers sent since `time` (included). Only messages of the last
        `MESSAGES_SINCE_WINDOW` and since the bot started count; a time in the future gives 0."""
        self._drop_old_message_times()
        return len(self._message_times) - bisect_left(self._message_times, time.timestamp())

    def top_chatters(self, count: int) -> list[ChatterCount]:
        """The `count` viewers with the most messages in the current stream, or in the last one while no stream is
        live (as far as the counts are still kept). The most messages first; ties by name."""
        if count <= 0:
            return []
        self._restore()
        counts: Final = self._current_counts() if self._stream is not None else self._last_stream_counts()
        return sorted(
            counts, key=lambda count: (-count.messages, count.user.display_name.casefold(), count.user.user_id)
        )[:count]

    def find_chatter(self, name: str) -> Optional[Chatter]:
        """A viewer who chatted in the current stream, by login or display name (case-insensitive; the latest message
        first). Only the counts in memory: the stored ones are searched by `Database.find_known_twitch_user`."""
        self._restore()
        stream: Final = self._stream
        if stream is None:
            return None
        wanted: Final = name.lower()
        found: Final = [
            tally
            for tally in stream.tallies.values()
            if wanted in (tally.chatter.login.lower(), tally.chatter.display_name.lower())
        ]
        return max(found, key=lambda tally: tally.last_message_at).chatter if found else None

    def chatter_total(self, platform: ChatPlatform, user_id: str) -> Optional[ChatterTotal]:
        """A viewer's chat messages of all time, up to now (`None` if they sent none that counted, or their total was
        deleted). Only the Twitch chat counts, so on other platforms it is always `None`."""
        if platform != ChatPlatform.TWITCH:
            return None
        self._restore()
        stored: Final = self._database.get_chatter_total(platform=platform.name, user_id=user_id)
        increment: Final = None if self._stream is None else self._stream.total_increments.get(user_id)
        parts: Final[list[ChatterTotal]] = []
        if stored is not None:
            parts.append(
                ChatterTotal(
                    messages=stored.message_count,
                    streams=stored.stream_count,
                    first_message_at=_as_utc(stored.first_message_at),
                    last_message_at=_as_utc(stored.last_message_at),
                )
            )
        if increment is not None:
            parts.append(
                ChatterTotal(
                    messages=increment.messages,
                    streams=increment.streams,
                    first_message_at=increment.first_message_at,
                    last_message_at=increment.last_message_at,
                )
            )
        if not parts:
            return None
        return ChatterTotal(
            messages=sum(part.messages for part in parts),
            streams=sum(part.streams for part in parts),
            first_message_at=min(part.first_message_at for part in parts),
            last_message_at=max(part.last_message_at for part in parts),
        )

    def total_messages(self, platform: ChatPlatform, user_id: str) -> int:
        """How many chat messages a viewer sent of all time (0 without any; see `chatter_total`)."""
        total: Final = self.chatter_total(platform, user_id)
        return 0 if total is None else total.messages

    def current_or_last_stream(self) -> Optional[StreamChatActivity]:
        """The messages in the current stream, or in the last one while no stream is live. `None` before the first
        stream."""
        self._restore()
        if self._stream is not None:
            return StreamChatActivity(started_at=self._stream.started_at, ended_at=None, messages=self._stream.messages)
        stream: Final = self._database.get_latest_twitch_stream()
        if stream is None:
            return None
        return StreamChatActivity(
            started_at=_as_utc(stream.started_at),
            ended_at=None if stream.ended_at is None else _as_utc(stream.ended_at),
            messages=stream.message_count,
        )

    # Counting.

    def subscribe(self, dispatcher: TwitchEventDispatcher) -> Callable[[], None]:
        """Follows the streams (`stream.online` and `stream.offline`). Returns a function that ends the
        subscriptions."""
        unsubscribers: Final = (
            dispatcher.subscribe(StreamOnlineEvent, self.stream_started),
            dispatcher.subscribe(StreamOfflineEvent, self.stream_ended),
        )

        def unsubscribe() -> None:
            for unsubscriber in unsubscribers:
                unsubscriber()

        return unsubscribe

    def count_message(self, chatter: Chatter) -> None:
        """Counts a chat message the viewer sent just now (quick: nothing is stored here)."""
        self._restore()
        now: Final = self._now().astimezone(UTC)
        timestamp: Final = now.timestamp()
        # The clock can go back a little (e.g. NTP); the times have to stay sorted for `messages_since`.
        self._message_times.append(max(timestamp, self._message_times[-1]) if self._message_times else timestamp)
        stream: Final = self._stream
        if stream is None:
            return
        stream.messages += 1
        stream.last_message_at = now
        stream.is_total_changed = True
        tally: Final = stream.tallies.get(chatter.user_id)
        is_first_in_stream: Final = tally is None
        if tally is None:
            stream.tallies[chatter.user_id] = _Tally(chatter=chatter, messages=1, last_message_at=now)
        else:
            tally.chatter = chatter
            tally.messages += 1
            tally.last_message_at = now
        stream.changed.add(chatter.user_id)
        increment: Final = stream.total_increments.get(chatter.user_id)
        if increment is None:
            stream.total_increments[chatter.user_id] = _TotalIncrement(
                chatter=chatter,
                messages=1,
                streams=1 if is_first_in_stream else 0,
                first_message_at=now,
                last_message_at=now,
            )
        else:
            increment.chatter = chatter
            increment.messages += 1
            increment.streams += 1 if is_first_in_stream else 0
            increment.last_message_at = now

    async def stream_started(self, event: StreamOnlineEvent) -> None:
        """Starts counting the messages of a stream."""
        self._start_stream(twitch_stream_id=event.stream_id, started_at=event.started_at)

    async def check_live_stream(self, fetch_live_stream: Callable[[], Awaitable[Optional[LiveStream]]]) -> None:
        """At startup: asks Twitch whether the channel is live (`fetch_live_stream`), so a stream that started while
        the bot was down (it missed `stream.online`) is counted from now on. A stream that is still open in the database
        is ended if Twitch reports a newer one. If Twitch reports the channel as offline, an open stream that started
        more than `STARTUP_OFFLINE_GRACE` ago is ended (the bot missed its `stream.offline`); a newer one stays (Twitch
        can report a stream that just started a little late). If asking fails, a warning is logged and nothing
        changes."""
        try:
            live: Final = await fetch_live_stream()
        except Exception as exception:
            logger.warning(f"Could not ask Twitch whether the channel is live ({type(exception).__name__}).")
            return
        self._restore()
        if live is None:
            stream = self._stream
            if stream is not None and self._now() - stream.started_at > STARTUP_OFFLINE_GRACE:
                logger.info("The stream ended while the bot was down.")
                self._end_current_stream(ended_at=stream.last_message_at or stream.started_at)
            return
        if self._stream is not None and live.started_at.astimezone(UTC) <= self._stream.started_at:
            # The same stream (or an older one, which Twitch can't report as live).
            return
        self._start_stream(twitch_stream_id=live.stream_id, started_at=live.started_at)

    async def stream_ended(self, event: StreamOfflineEvent) -> None:
        """Stores the counts of the current stream and ends it."""
        self._restore()
        if self._stream is not None:
            self._end_current_stream(ended_at=event.timestamp.astimezone(UTC))

    # Storing and deleting.

    def persist(self) -> None:
        """Stores the counts of the current stream that changed since the last time."""
        self._drop_old_message_times()
        stream: Final = self._stream
        if stream is None or (not stream.changed and not stream.is_total_changed):
            return
        changed: Final = [stream.tallies[user_id] for user_id in stream.changed if user_id in stream.tallies]
        if not self._database.save_twitch_stream_chat_activity(
            stream.id,
            message_count=stream.messages,
            last_message_at=stream.last_message_at,
            chatters=[_row_of(stream.id, tally) for tally in changed],
            totals=[_increment_row_of(increment) for increment in stream.total_increments.values()],
        ):
            logger.warning("The current stream's record is gone; its chat messages aren't stored any longer.")
            self._stream = None
            return
        stream.changed.clear()
        stream.is_total_changed = False
        stream.total_increments.clear()

    def forget_viewer(self, user_id: str) -> bool:
        """Deletes a Twitch viewer's counts and their all-time total, stored and in memory (the streams' totals stay).
        Returns whether there were any."""
        self._restore()
        stream: Final = self._stream
        was_counted: Final = stream is not None and stream.tallies.pop(user_id, None) is not None
        if stream is not None:
            stream.changed.discard(user_id)
            stream.total_increments.pop(user_id, None)
        deleted: Final = self._database.delete_twitch_chatter_counts_by_user(user_id=user_id)
        deleted_totals: Final = self._database.delete_chatter_totals_by_user(
            platform=ChatPlatform.TWITCH.name, user_id=user_id
        )
        return was_counted or deleted > 0 or deleted_totals > 0

    def purge(self) -> int:
        """Deletes the counts per viewer older than `CHAT_ACTIVITY_RETENTION_DAYS` and the all-time totals older than
        `CHAT_TOTALS_RETENTION_DAYS`. Returns how many there were."""
        now: Final = self._now().astimezone(UTC)
        counts: Final = self._database.purge_twitch_chatter_counts(
            last_message_before=now - timedelta(days=CHAT_ACTIVITY_RETENTION_DAYS)
        )
        totals: Final = self._database.purge_chatter_totals(
            last_message_before=now - timedelta(days=CHAT_TOTALS_RETENTION_DAYS)
        )
        return counts + totals

    async def run(
        self,
        *,
        persist_interval_seconds: float = PERSIST_INTERVAL_SECONDS,
        purge_interval_seconds: float = PURGE_INTERVAL_SECONDS,
    ) -> None:
        """Stores the counts regularly (and when the bot stops), and deletes old ones at startup and then regularly."""
        loop: Final = asyncio.get_running_loop()
        next_purge = loop.time()
        try:
            while True:
                if loop.time() >= next_purge:
                    try:
                        self.purge()
                    except Exception:
                        logger.exception("Deleting old chat activity failed.")
                    next_purge = loop.time() + purge_interval_seconds
                await asyncio.sleep(persist_interval_seconds)
                try:
                    self.persist()
                except Exception:
                    logger.exception("Storing the chat activity failed.")
        finally:
            try:
                self.persist()
            except Exception:
                logger.exception("Storing the chat activity at shutdown failed.")

    # Internals.

    def _restore(self) -> None:
        """Loads the stream that was live when the bot stopped (once). Streams the bot missed the end of are ended."""
        if self._is_restored:
            return
        self._is_restored = True
        open_streams: Final = self._database.get_open_twitch_streams()
        now: Final = self._now()
        for index, stream in enumerate(open_streams):
            if stream.id is None:
                continue
            if index == 0 and now - _as_utc(stream.started_at) < MAX_STREAM_DURATION:
                self._stream = self._load(stream)
                logger.info("Counting the chat messages of the live stream on.")
                continue
            ended_at = stream.last_message_at or stream.started_at
            self._database.end_twitch_stream(stream.id, ended_at=_as_utc(ended_at))

    def _load(self, stream: TwitchStream) -> _CurrentStream:
        if stream.id is None:
            raise ValueError("A stored stream has an ID.")
        return _CurrentStream(
            id=stream.id,
            twitch_stream_id=stream.twitch_stream_id,
            started_at=_as_utc(stream.started_at),
            messages=stream.message_count,
            last_message_at=None if stream.last_message_at is None else _as_utc(stream.last_message_at),
            tallies={
                row.user_id: _Tally(
                    chatter=Chatter(user_id=row.user_id, login=row.user_login, display_name=row.user_display_name),
                    messages=row.message_count,
                    last_message_at=_as_utc(row.last_message_at),
                )
                for row in self._database.get_twitch_chatter_counts(stream_id=stream.id)
            },
        )

    def _start_stream(self, *, twitch_stream_id: str, started_at: datetime) -> None:
        self._restore()
        if self._stream is not None:
            if self._stream.twitch_stream_id == twitch_stream_id:
                return
            # The bot missed the end of the stream before.
            self._end_current_stream(ended_at=self._stream.last_message_at or self._stream.started_at)
        stored: Final = self._database.start_twitch_stream(
            twitch_stream_id=twitch_stream_id, started_at=started_at.astimezone(UTC)
        )
        self._stream = self._load(stored)
        logger.info("Counting the chat messages of the live stream.")
        self._stream_changes.notify()

    def _end_current_stream(self, *, ended_at: datetime) -> None:
        stream: Final = self._stream
        if stream is None:
            return
        self.persist()
        self._database.end_twitch_stream(stream.id, ended_at=ended_at)
        self._stream = None
        logger.info("Stopped counting the chat messages of the stream that ended.")
        self._stream_changes.notify()

    def _current_counts(self) -> list[ChatterCount]:
        stream: Final = self._stream
        if stream is None:
            return []
        return [ChatterCount(user=tally.chatter, messages=tally.messages) for tally in stream.tallies.values()]

    def _last_stream_counts(self) -> list[ChatterCount]:
        stream: Final = self._database.get_latest_twitch_stream()
        if stream is None or stream.id is None:
            return []
        return [
            ChatterCount(
                user=Chatter(user_id=row.user_id, login=row.user_login, display_name=row.user_display_name),
                messages=row.message_count,
            )
            for row in self._database.get_twitch_chatter_counts(stream_id=stream.id)
        ]

    def _drop_old_message_times(self) -> None:
        oldest: Final = (self._now() - self._messages_since_window).timestamp()
        old: Final = bisect_left(self._message_times, oldest)
        if old:
            del self._message_times[:old]


def _row_of(stream_id: int, tally: _Tally) -> TwitchChatterCount:
    return TwitchChatterCount(
        stream_id=stream_id,
        user_id=tally.chatter.user_id,
        user_login=tally.chatter.login,
        user_display_name=tally.chatter.display_name,
        message_count=tally.messages,
        last_message_at=tally.last_message_at.astimezone(UTC),
    )


def _increment_row_of(increment: _TotalIncrement) -> ChatterTotalIncrement:
    return ChatterTotalIncrement(
        platform=ChatPlatform.TWITCH.name,
        user_id=increment.chatter.user_id,
        user_login=increment.chatter.login,
        user_display_name=increment.chatter.display_name,
        messages=increment.messages,
        streams=increment.streams,
        first_message_at=increment.first_message_at.astimezone(UTC),
        last_message_at=increment.last_message_at.astimezone(UTC),
    )


def _as_utc(timestamp: datetime) -> datetime:
    """SQLite returns the stored UTC timestamps without a time zone."""
    return timestamp.replace(tzinfo=UTC) if timestamp.tzinfo is None else timestamp
