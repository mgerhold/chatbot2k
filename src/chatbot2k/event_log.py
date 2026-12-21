"""The event log (#339): every Twitch event of the broadcaster's channel is recorded (`TwitchEventRecord`), for the
admin page "Event Log" and later the event history widget (#354), the stream summary (#363) and replays (#343).

Every event of the dispatcher (`AppState.twitch_events`) is recorded with `EventLog.record`: by the event scripts'
handler (`chatbot2k.event_scripts`), which records an event before it runs the event's scripts, so that the scripts'
outcome can be stored with it (or by `EventLog.subscribe` without event scripts). Events are personal data
(they name the viewer): they are deleted after `EVENT_RETENTION_DAYS`, and listed, exported and deleted on the privacy
page. Each event is also counted in the anonymous daily statistics (`TwitchEventDailyStatistic`) when it is recorded,
which are kept for good.
"""

import asyncio
import json
import logging
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.database.engine import Database
from chatbot2k.database.tables import TwitchEventRecord
from chatbot2k.twitch_events.dispatcher import TwitchEventDispatcher
from chatbot2k.twitch_events.models import CheerEvent
from chatbot2k.twitch_events.models import FollowEvent
from chatbot2k.twitch_events.models import GiftSubsEvent
from chatbot2k.twitch_events.models import HypeTrainBeginEvent
from chatbot2k.twitch_events.models import HypeTrainEndEvent
from chatbot2k.twitch_events.models import HypeTrainEvent
from chatbot2k.twitch_events.models import HypeTrainProgressEvent
from chatbot2k.twitch_events.models import RaidEvent
from chatbot2k.twitch_events.models import ResubMessageEvent
from chatbot2k.twitch_events.models import StreamOfflineEvent
from chatbot2k.twitch_events.models import StreamOnlineEvent
from chatbot2k.twitch_events.models import SubscribeEvent
from chatbot2k.twitch_events.models import TwitchEvent
from chatbot2k.twitch_events.models import TwitchEventKind
from chatbot2k.utils.changes import ChangeSignal

logger: Final = logging.getLogger(__name__)

# How long events are kept (for the broadcaster, and the viewer's privacy page). The daily statistics are kept for good.
EVENT_RETENTION_DAYS: Final = 30
# How often old events are deleted.
PURGE_INTERVAL_SECONDS: Final = 60 * 60

# The kinds of events, as the filter of the admin page names them.
KIND_LABELS: Final = {
    TwitchEventKind.FOLLOW: "Follows",
    TwitchEventKind.SUBSCRIBE: "Subs",
    TwitchEventKind.RESUB_MESSAGE: "Resubs",
    TwitchEventKind.GIFT_SUBS: "Gift subs",
    TwitchEventKind.CHEER: "Cheers",
    TwitchEventKind.RAID: "Raids",
    TwitchEventKind.HYPE_TRAIN_BEGIN: "Hype train started",
    TwitchEventKind.HYPE_TRAIN_PROGRESS: "Hype train progress",
    TwitchEventKind.HYPE_TRAIN_END: "Hype train ended",
    TwitchEventKind.STREAM_ONLINE: "Stream went live",
    TwitchEventKind.STREAM_OFFLINE: "Stream went offline",
}

# The keys of a hype train payload that name viewers (v1 and v2). They are left out of the stored payload: hype train
# events have no user, so the privacy page couldn't find (and delete) them.
_HYPE_TRAIN_CONTRIBUTOR_KEYS: Final = ("top_contributions", "last_contribution")


def stored_payload(event: TwitchEvent) -> str:
    """The raw payload as it is stored: as Twitch sent it, but without the contributors of hype trains."""
    if not isinstance(event, HypeTrainEvent):
        return event.raw_payload
    try:
        payload: Final[object] = json.loads(event.raw_payload)
    except ValueError:
        return "{}"
    if not isinstance(payload, dict):
        return "{}"
    return json.dumps({key: value for key, value in payload.items() if key not in _HYPE_TRAIN_CONTRIBUTOR_KEYS})  # type: ignore[reportUnknownVariableType]


def record_of_event(event: TwitchEvent) -> TwitchEventRecord:
    """The row of the event log for the event."""
    record: Final = TwitchEventRecord(
        message_id=event.message_id,
        kind=event.kind.value,
        occurred_at=event.timestamp.astimezone(UTC),
        user_id=None if event.user is None else event.user.user_id,
        user_login=None if event.user is None else event.user.login,
        user_display_name=None if event.user is None else event.user.display_name,
        raw_payload=stored_payload(event),
    )
    match event:
        case SubscribeEvent():
            record.tier = event.tier
        case ResubMessageEvent():
            record.tier = event.tier
            record.months = event.cumulative_months
            record.user_message = event.message
        case GiftSubsEvent():
            record.tier = event.tier
            record.gift_total = event.total
        case CheerEvent():
            record.bits = event.bits
            record.user_message = event.message
        case RaidEvent():
            record.viewers = event.viewers
        case HypeTrainBeginEvent() | HypeTrainProgressEvent() | HypeTrainEndEvent():
            record.level = event.level
        case FollowEvent() | StreamOnlineEvent() | StreamOfflineEvent():
            pass
        case _:
            pass
    return record


def describe(record: TwitchEventRecord) -> str:
    """What happened, as a sentence without the full stop, e.g. "alice cheered 100 bits"."""
    who: Final = record.user_display_name or "Anonymous"
    tier: Final = "" if record.tier is None else f" (Tier {record.tier})"
    match record.kind:
        case TwitchEventKind.FOLLOW:
            return f"{who} followed"
        case TwitchEventKind.SUBSCRIBE:
            verb = "got a gifted sub" if _is_gift(record) else "subscribed"
            return f"{who} {verb}{tier}"
        case TwitchEventKind.RESUB_MESSAGE:
            months = "" if record.months is None else f" for {record.months} month{_plural(record.months)}"
            return f"{who} resubscribed{months}{tier}"
        case TwitchEventKind.GIFT_SUBS:
            total = record.gift_total or 0
            return f"{who} gifted {total} sub{_plural(total)}{tier}"
        case TwitchEventKind.CHEER:
            bits = record.bits or 0
            return f"{who} cheered {bits} bit{_plural(bits)}"
        case TwitchEventKind.RAID:
            viewers = record.viewers or 0
            return f"{who} raided with {viewers} viewer{_plural(viewers)}"
        case TwitchEventKind.HYPE_TRAIN_BEGIN:
            return "A hype train started"
        case TwitchEventKind.HYPE_TRAIN_PROGRESS:
            return "The hype train is at level " + str(record.level or 1)
        case TwitchEventKind.HYPE_TRAIN_END:
            return "The hype train ended at level " + str(record.level or 1)
        case TwitchEventKind.STREAM_ONLINE:
            return "The stream went live"
        case TwitchEventKind.STREAM_OFFLINE:
            return "The stream went offline"
        case _:
            return f"{record.kind} by {who}"


def kind_label(kind: str) -> str:
    try:
        return KIND_LABELS[TwitchEventKind(kind)]
    except ValueError:
        return kind


def _is_gift(record: TwitchEventRecord) -> bool:
    """Whether a sub was gifted (`channel.subscribe` sends one per recipient of gift subs)."""
    try:
        payload: Final[object] = json.loads(record.raw_payload)
    except ValueError:
        return False
    return isinstance(payload, dict) and payload.get("is_gift") is True  # type: ignore[reportUnknownMemberType]


def _plural(count: int) -> str:
    return "" if count == 1 else "s"


@final
class EventLog:
    """Records the Twitch events, and deletes the old ones."""

    def __init__(
        self,
        *,
        database: Database,
        changes: ChangeSignal,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._database: Final = database
        self._changes: Final = changes
        self._now: Final = now

    def subscribe(self, dispatcher: TwitchEventDispatcher) -> Callable[[], None]:
        """Records every event the dispatcher passes on. Returns a function that ends the subscription."""
        return dispatcher.subscribe(TwitchEvent, self._record)

    async def record(self, event: TwitchEvent) -> bool:
        """Records the event (once per message ID; quick, as dispatcher handlers have to be). Returns `False` if it was
        recorded before."""
        if not self._database.add_twitch_event(record_of_event(event)):
            return False
        self._changes.notify()
        return True

    async def _record(self, event: TwitchEvent) -> None:
        await self.record(event)

    def purge(self) -> int:
        """Deletes the events older than `EVENT_RETENTION_DAYS`. Returns how many there were."""
        deleted: Final = self._database.purge_twitch_events(
            occurred_before=self._now() - timedelta(days=EVENT_RETENTION_DAYS)
        )
        if deleted:
            self._changes.notify()
        return deleted

    async def run(self, *, interval_seconds: Optional[float] = None) -> None:
        """Deletes old events at startup and then regularly."""
        while True:
            try:
                self.purge()
            except Exception:
                logger.exception("Deleting old Twitch events failed.")
            await asyncio.sleep(PURGE_INTERVAL_SECONDS if interval_seconds is None else interval_seconds)
