"""The LIVE badge in the app bar of every page (#96): shown to every visitor while the broadcaster's Twitch stream is
live, linking to the channel, with the uptime in its tooltip.

The source is the stream tracking of the chat activity (#366, `chatbot2k.chat_activity`): a stream is live while it is
open in the `twitchstream` table (from `stream.online` to `stream.offline`; the startup live check also catches streams
that started or ended while the bot was down). The page renders the badge (`CommonContext.live_badge`); then it follows
the server-sent events of `/stream/events` (`ChatActivity.stream_changes`) and reloads it from `/stream/badge`
(`frontend/components/live-reload.js`). `frontend/components/live-badge.js` keeps the uptime current.
"""

from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Final
from typing import Optional

from chatbot2k.chat_activity import MAX_STREAM_DURATION
from chatbot2k.database.engine import Database
from chatbot2k.types.template_contexts import LiveBadge


def format_uptime(uptime: timedelta) -> str:
    """How long a stream has been live, e.g. "1 h 23 min", "5 min" or "less than a minute" (like
    `frontend/components/live-badge.js`)."""
    minutes: Final = max(0, int(uptime.total_seconds() // 60))
    hours, rest = divmod(minutes, 60)
    if hours > 0:
        return f"{hours} h {rest} min"
    if rest > 0:
        return f"{rest} min"
    return "less than a minute"


def live_since(database: Database, *, now: Optional[datetime] = None) -> Optional[datetime]:
    """When the broadcaster's current stream started, `None` while no stream is live. An open stream that started longer
    ago than Twitch allows a stream to last ended while the bot was down (see `ChatActivity`)."""
    now = datetime.now(UTC) if now is None else now
    for stream in database.get_open_twitch_streams():
        started_at = (
            stream.started_at if stream.started_at.tzinfo is not None else stream.started_at.replace(tzinfo=UTC)
        )
        if now - started_at < MAX_STREAM_DURATION:
            return started_at
    return None


def live_badge(database: Database, *, channel: str, now: Optional[datetime] = None) -> Optional[LiveBadge]:
    """The LIVE badge for the broadcaster's `channel` (its Twitch login), `None` while no stream is live."""
    now = datetime.now(UTC) if now is None else now
    started_at: Final = live_since(database, now=now)
    if started_at is None:
        return None
    return LiveBadge(
        started_at_iso=started_at.isoformat(),
        uptime=format_uptime(now - started_at),
        channel_url=f"https://twitch.tv/{channel.lower()}",
    )
