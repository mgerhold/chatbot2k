"""When the monitored channels were live (#97): the other Twitch channels the bot announces on Discord when they go live
(Live Notifications). Shown on the admin's Live Notifications page only: "Live now", or "Last live 3 days ago" with the
exact time as a tooltip, which helps when picking a raid target.

Stored per channel (`LiveNotificationChannel.live_since` and `.last_live_at`) from two sources:

- **`stream.online`** of the channel (the bot subscribes to it anyway, for the notification): marks it live right away,
  with the stream's start (`MonitoredStreamsManager`, production only).
- **A regular live check** (`MonitoredChannelStatus.run`, every `CHECK_INTERVAL_SECONDS`): one Get Streams request per
  100 channels says which channels are live. A live channel's "last live" becomes now; a channel that isn't live
  anymore is offline from then on, so its "last live" is the end of its stream to within the interval.

Why not `stream.offline` subscriptions for the monitored channels: they would double the channels' EventSub
subscriptions and only work in production (webhooks), and a `stream.offline` the bot misses while it is down (or a
restart) would leave a channel "live" for good, so a regular check would be needed anyway. The check alone is simpler,
heals itself, and costs Twitch one request every few minutes.
"""

import asyncio
import logging
from collections.abc import Awaitable
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from datetime import tzinfo
from typing import Final
from typing import Optional
from typing import final

from babel.dates import format_datetime
from babel.dates import format_timedelta

from chatbot2k.database.engine import Database
from chatbot2k.database.tables import LiveNotificationChannel

logger: Final = logging.getLogger(__name__)

# How often the bot asks Twitch which monitored channels are live.
CHECK_INTERVAL_SECONDS: Final = 5.0 * 60.0
# Twitch's API can report a stream a little after its `stream.online`: a channel the bot saw live more recently than
# this stays live when a check doesn't report it.
OFFLINE_GRACE: Final = timedelta(minutes=3)

# Asks Twitch which of the channels (user IDs) are live: when their streams started, by user ID.
type FetchLiveStreams = Callable[[list[str]], Awaitable[dict[str, datetime]]]


@final
class MonitoredChannelStatus:
    """Keeps the live status of the monitored channels up to date (see the module's description)."""

    def __init__(
        self,
        *,
        database: Database,
        fetch_live_streams: FetchLiveStreams,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._database: Final = database
        self._fetch_live_streams: Final = fetch_live_streams
        self._now: Final = now

    async def check(self) -> None:
        """Asks Twitch which monitored channels are live and stores it. If asking fails, a warning is logged and
        nothing changes."""
        broadcaster_ids: Final = [channel.broadcaster_id for channel in self._database.get_live_notification_channels()]
        if not broadcaster_ids:
            return
        try:
            live: Final = await self._fetch_live_streams(broadcaster_ids)
        except Exception as exception:
            logger.warning(f"Could not ask Twitch which monitored channels are live ({type(exception).__name__}).")
            return
        self._database.update_live_notification_channels_live_status(
            live_since_by_broadcaster_id={
                broadcaster_id: started_at.astimezone(UTC) for broadcaster_id, started_at in live.items()
            },
            now=self._now().astimezone(UTC),
            offline_grace=OFFLINE_GRACE,
        )

    async def run(self, *, interval_seconds: float = CHECK_INTERVAL_SECONDS) -> None:
        """Checks at startup and then every `interval_seconds`."""
        while True:
            try:
                await self.check()
            except Exception:
                logger.exception("Checking which monitored channels are live failed.")
            await asyncio.sleep(interval_seconds)


def record_stream_online(database: Database, *, broadcaster_id: str, started_at: datetime) -> None:
    """A monitored channel's `stream.online`: it is live from `started_at` on. Other channels are ignored."""
    database.record_live_notification_channel_live(
        broadcaster_id=broadcaster_id, started_at=started_at.astimezone(UTC), now=datetime.now(UTC)
    )


@final
@dataclass(frozen=True, kw_only=True)
class ChannelLiveStatus:
    """How the Live Notifications page shows when a channel was live."""

    is_live: bool
    # "Live now", "Last live 3 days ago" or "Not seen live yet".
    text: str
    # The exact time ("Live since …" / "Last live …"), `None` if the channel wasn't seen live yet.
    tooltip: Optional[str]
    # The time as ISO 8601 (for `<time datetime>`), `None` if the channel wasn't seen live yet.
    iso: Optional[str]
    # For sorting by "last live", most recent first: live channels (by the start of their stream), then the others by
    # when they were last live, then those that weren't seen live yet (0). POSIX seconds.
    sort_key: float


# Added to the sort key of live channels, so they sort before all offline ones.
_LIVE_SORT_OFFSET: Final = 1e10


def channel_live_status(
    channel: LiveNotificationChannel, *, now: datetime, timezone: tzinfo, locale: str
) -> ChannelLiveStatus:
    """When the channel was live, for the Live Notifications page (in the broadcaster's time zone and locale)."""
    if channel.live_since is not None:
        live_since: Final = _as_utc(channel.live_since)
        return ChannelLiveStatus(
            is_live=True,
            text="Live now",
            tooltip=f"Live since {_format(live_since, timezone, locale)}",
            iso=live_since.isoformat(),
            sort_key=_LIVE_SORT_OFFSET + live_since.timestamp(),
        )
    if channel.last_live_at is None:
        return ChannelLiveStatus(is_live=False, text="Not seen live yet", tooltip=None, iso=None, sort_key=0.0)
    last_live_at: Final = _as_utc(channel.last_live_at)
    # In English, like the rest of the page (the exact time in the tooltip follows the broadcaster's locale).
    ago: Final = (
        "just now"
        if now - last_live_at < timedelta(minutes=1)
        else format_timedelta(last_live_at - now, add_direction=True, locale="en")
    )
    return ChannelLiveStatus(
        is_live=False,
        text=f"Last live {ago}",
        tooltip=f"Last live {_format(last_live_at, timezone, locale)}",
        iso=last_live_at.isoformat(),
        sort_key=last_live_at.timestamp(),
    )


def _format(moment: datetime, timezone: tzinfo, locale: str) -> str:
    return format_datetime(moment.astimezone(timezone), format="medium", locale=locale)


def _as_utc(timestamp: datetime) -> datetime:
    """SQLite returns the stored UTC timestamps without a time zone."""
    return timestamp.replace(tzinfo=UTC) if timestamp.tzinfo is None else timestamp
