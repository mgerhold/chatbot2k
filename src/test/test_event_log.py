"""Tests for the event log (#339): every Twitch event is recorded once, counted in the anonymous daily statistics,
deleted after the retention time, and listed on the admin page "Event Log" (filtered by kind)."""

import json
from collections.abc import Iterator
from datetime import UTC
from datetime import date
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from typing import Final
from typing import Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.database.tables import TwitchEventScriptRun
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.event_log import EVENT_RETENTION_DAYS
from chatbot2k.event_log import REDEMPTION_KIND
from chatbot2k.event_log import EventLog
from chatbot2k.event_log import describe
from chatbot2k.event_log import is_replayable
from chatbot2k.event_log import kind_label
from chatbot2k.event_log import record_of_event
from chatbot2k.event_log import record_of_redemption
from chatbot2k.event_log import redemption_reward
from chatbot2k.event_scripts import ReplayError
from chatbot2k.personal_data import collect_personal_data
from chatbot2k.personal_data import export_personal_data
from chatbot2k.routes import admin
from chatbot2k.routes import admin_event_log
from chatbot2k.routes import commands as commands_routes
from chatbot2k.routes import moderation
from chatbot2k.routes import viewer
from chatbot2k.twitch_events.dispatcher import TwitchEventDispatcher
from chatbot2k.twitch_events.models import CheerEvent
from chatbot2k.twitch_events.models import FollowEvent
from chatbot2k.twitch_events.models import GiftSubsEvent
from chatbot2k.twitch_events.models import HypeTrainBeginEvent
from chatbot2k.twitch_events.models import HypeTrainContribution
from chatbot2k.twitch_events.models import HypeTrainEndEvent
from chatbot2k.twitch_events.models import HypeTrainProgressEvent
from chatbot2k.twitch_events.models import RaidEvent
from chatbot2k.twitch_events.models import ResubMessageEvent
from chatbot2k.twitch_events.models import StreamOfflineEvent
from chatbot2k.twitch_events.models import StreamOnlineEvent
from chatbot2k.twitch_events.models import SubscribeEvent
from chatbot2k.twitch_events.models import TwitchEvent
from chatbot2k.twitch_events.models import TwitchUser
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import LoginPlatform
from chatbot2k.types.user_info import UserInfo
from chatbot2k.types.user_info import Viewer
from chatbot2k.utils.changes import ChangeSignal
from test.fake_redemption_notifications import redemption_notification
from test.html_helpers import find_all_by_test_id

_NOW: Final = datetime(2026, 12, 21, 18, 0, 0, tzinfo=UTC)
_BROADCASTER: Final = TwitchUser(user_id="1337", login="cool_user", display_name="Cool_User")
_VIEWER: Final = TwitchUser(user_id="1234", login="cool_viewer", display_name="Cool_Viewer")
_RAIDER: Final = TwitchUser(user_id="555", login="raider", display_name="Raider")


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


@pytest.fixture
def changes() -> ChangeSignal:
    return ChangeSignal()


@pytest.fixture
def event_log(database: Database, changes: ChangeSignal) -> EventLog:
    return EventLog(database=database, changes=changes, now=lambda: _NOW)


def _follow(message_id: str = "follow-1", *, at: datetime = _NOW, user: TwitchUser = _VIEWER) -> FollowEvent:
    return FollowEvent(
        message_id=message_id,
        timestamp=at,
        broadcaster=_BROADCASTER,
        user=user,
        raw_payload=json.dumps({"user_id": user.user_id}),
        followed_at=at,
    )


def _cheer(message_id: str, bits: int, *, anonymous: bool = False, at: datetime = _NOW) -> CheerEvent:
    return CheerEvent(
        message_id=message_id,
        timestamp=at,
        broadcaster=_BROADCASTER,
        user=None if anonymous else _VIEWER,
        raw_payload=json.dumps({"bits": bits, "is_anonymous": anonymous}),
        bits=bits,
        message=f"Cheer{bits} nice",
        is_anonymous=anonymous,
    )


def _gift(message_id: str, total: int, *, anonymous: bool = False) -> GiftSubsEvent:
    return GiftSubsEvent(
        message_id=message_id,
        timestamp=_NOW,
        broadcaster=_BROADCASTER,
        user=None if anonymous else _VIEWER,
        raw_payload="{}",
        total=total,
        tier=1,
        is_anonymous=anonymous,
        cumulative_total=None,
    )


def _raid(message_id: str, viewers: int) -> RaidEvent:
    return RaidEvent(
        message_id=message_id, timestamp=_NOW, broadcaster=_BROADCASTER, user=_RAIDER, raw_payload="{}", viewers=viewers
    )


def _contribution() -> HypeTrainContribution:
    return HypeTrainContribution(user=_VIEWER, type="bits", total=500)


def _hype_train_payload() -> str:
    return json.dumps(
        {
            "id": "train-1",
            "level": 2,
            "top_contributions": [{"user_id": "1234", "user_login": "cool_viewer", "type": "bits", "total": 500}],
            "last_contribution": {"user_id": "1234", "user_login": "cool_viewer", "type": "bits", "total": 500},
        }
    )


def _every_kind() -> list[TwitchEvent]:
    hype_train: Final = {
        "timestamp": _NOW,
        "broadcaster": _BROADCASTER,
        "raw_payload": _hype_train_payload(),
        "hype_train_id": "train-1",
        "level": 2,
        "total": 1500,
        "top_contributions": (_contribution(),),
        "started_at": _NOW,
        "train_type": "regular",
        "is_shared_train": False,
    }
    return [
        _follow(),
        SubscribeEvent(
            message_id="sub-1",
            timestamp=_NOW,
            broadcaster=_BROADCASTER,
            user=_VIEWER,
            raw_payload=json.dumps({"is_gift": False}),
            tier=2,
            is_gift=False,
        ),
        ResubMessageEvent(
            message_id="resub-1",
            timestamp=_NOW,
            broadcaster=_BROADCASTER,
            user=_VIEWER,
            tier=1,
            message="Love the stream",
            cumulative_months=12,
            streak_months=None,
            duration_months=1,
        ),
        _gift("gift-1", 5),
        _cheer("cheer-1", 100),
        _raid("raid-1", 42),
        HypeTrainBeginEvent(
            message_id="train-begin",
            progress=500,
            goal=1000,
            expires_at=_NOW,
            all_time_high_level=3,
            all_time_high_total=5000,
            **hype_train,  # type: ignore[arg-type]
        ),
        HypeTrainProgressEvent(
            message_id="train-progress",
            progress=600,
            goal=1000,
            expires_at=_NOW,
            **hype_train,  # type: ignore[arg-type]
        ),
        HypeTrainEndEvent(
            message_id="train-end",
            ended_at=_NOW,
            cooldown_ends_at=_NOW,
            **hype_train,  # type: ignore[arg-type]
        ),
        StreamOnlineEvent(
            message_id="online-1",
            timestamp=_NOW,
            broadcaster=_BROADCASTER,
            stream_id="stream-1",
            stream_type="live",
            started_at=_NOW,
        ),
        StreamOfflineEvent(message_id="offline-1", timestamp=_NOW, broadcaster=_BROADCASTER),
    ]


@pytest.mark.asyncio
async def test_every_kind_is_recorded(database: Database, event_log: EventLog, changes: ChangeSignal) -> None:
    dispatcher: Final = TwitchEventDispatcher()
    event_log.subscribe(dispatcher)

    for event in _every_kind():
        await dispatcher.publish(event)

    records: Final = {record.message_id: record for record in database.get_recent_twitch_events(limit=100)}
    assert len(records) == len(_every_kind())
    assert changes.version == len(_every_kind())
    follow: Final = records["follow-1"]
    assert (follow.kind, follow.user_id, follow.user_login, follow.user_display_name) == (
        "follow",
        "1234",
        "cool_viewer",
        "Cool_Viewer",
    )
    assert follow.occurred_at.replace(tzinfo=UTC) == _NOW
    assert json.loads(follow.raw_payload) == {"user_id": "1234"}
    assert follow.outcome is None
    assert records["sub-1"].tier == 2
    resub: Final = records["resub-1"]
    assert (resub.tier, resub.months, resub.user_message) == (1, 12, "Love the stream")
    assert (records["gift-1"].gift_total, records["gift-1"].tier) == (5, 1)
    assert (records["cheer-1"].bits, records["cheer-1"].user_message) == (100, "Cheer100 nice")
    assert (records["raid-1"].viewers, records["raid-1"].user_login) == (42, "raider")
    assert [records[key].level for key in ("train-begin", "train-progress", "train-end")] == [2, 2, 2]
    for key in ("train-begin", "train-progress", "train-end", "online-1", "offline-1"):
        assert records[key].user_id is None


def test_hype_train_contributors_are_not_stored() -> None:
    hype_train_event: Final = next(event for event in _every_kind() if isinstance(event, HypeTrainBeginEvent))

    payload: Final = json.loads(record_of_event(hype_train_event).raw_payload)

    assert payload == {"id": "train-1", "level": 2}


@pytest.mark.asyncio
async def test_anonymous_gifts_and_cheers_are_stored_without_a_user(database: Database, event_log: EventLog) -> None:
    await event_log.record(_gift("gift-1", 3, anonymous=True))
    await event_log.record(_cheer("cheer-1", 50, anonymous=True))

    records: Final = database.get_recent_twitch_events(limit=10)
    assert [record.user_id for record in records] == [None, None]
    assert {describe(record) for record in records} == {
        "Anonymous gifted 3 subs (Tier 1)",
        "Anonymous cheered 50 bits",
    }


@pytest.mark.asyncio
async def test_repeated_deliveries_are_recorded_once(
    database: Database, event_log: EventLog, changes: ChangeSignal
) -> None:
    await event_log.record(_cheer("cheer-1", 100))
    # E.g. after a restart, when the dispatcher doesn't remember the message ID anymore.
    await event_log.record(_cheer("cheer-1", 100))

    assert len(database.get_recent_twitch_events(limit=10)) == 1
    assert changes.version == 1
    statistics: Final = database.get_twitch_event_daily_statistics()
    assert [(statistic.count, statistic.bits) for statistic in statistics] == [(1, 100)]


@pytest.mark.asyncio
async def test_daily_statistics_count_per_kind_and_day(database: Database, event_log: EventLog) -> None:
    yesterday: Final = _NOW - timedelta(days=1)
    await event_log.record(_cheer("cheer-1", 100))
    await event_log.record(_cheer("cheer-2", 50, anonymous=True))
    await event_log.record(_cheer("cheer-3", 10, at=yesterday))
    await event_log.record(_gift("gift-1", 5))
    await event_log.record(_gift("gift-2", 1, anonymous=True))
    await event_log.record(_raid("raid-1", 42))
    await event_log.record(_follow("follow-1"))

    statistics: Final = [
        (statistic.day, statistic.kind, statistic.count, statistic.bits, statistic.gift_subs, statistic.raid_viewers)
        for statistic in database.get_twitch_event_daily_statistics()
    ]
    assert statistics == [
        (date(2026, 12, 20), "cheer", 1, 10, 0, 0),
        (date(2026, 12, 21), "cheer", 2, 150, 0, 0),
        (date(2026, 12, 21), "follow", 1, 0, 0, 0),
        (date(2026, 12, 21), "gift_subs", 2, 0, 6, 0),
        (date(2026, 12, 21), "raid", 1, 0, 0, 42),
    ]
    assert [statistic.kind for statistic in database.get_twitch_event_daily_statistics(since=date(2026, 12, 21))] == [
        "cheer",
        "follow",
        "gift_subs",
        "raid",
    ]
    assert [statistic.kind for statistic in database.get_twitch_event_daily_statistics(until=date(2026, 12, 20))] == [
        "cheer"
    ]


@pytest.mark.asyncio
async def test_old_events_are_deleted_but_the_statistics_stay(
    database: Database, event_log: EventLog, changes: ChangeSignal
) -> None:
    old: Final = _NOW - timedelta(days=EVENT_RETENTION_DAYS, minutes=1)
    recent: Final = _NOW - timedelta(days=EVENT_RETENTION_DAYS - 1)
    await event_log.record(_cheer("old", 100, at=old))
    await event_log.record(_cheer("recent", 10, at=recent))
    version: Final = changes.version

    assert event_log.purge() == 1

    assert [record.message_id for record in database.get_recent_twitch_events(limit=10)] == ["recent"]
    assert sum(statistic.bits for statistic in database.get_twitch_event_daily_statistics()) == 110
    assert changes.version == version + 1
    # Nothing to delete: nothing changes.
    assert event_log.purge() == 0
    assert changes.version == version + 1


def test_the_outcome_of_the_event_scripts_can_be_stored(database: Database) -> None:
    database.add_twitch_event(record_of_event(_follow()))

    assert database.set_twitch_event_outcome("follow-1", "skipped (late)")
    assert not database.set_twitch_event_outcome("unknown", "skipped (late)")

    record: Final = database.get_twitch_event("follow-1")
    assert record is not None and record.outcome == "skipped (late)"


def test_deleting_a_users_events_keeps_the_others_and_the_statistics(database: Database) -> None:
    database.add_twitch_event(record_of_event(_follow("mine")))
    database.add_twitch_event(record_of_event(_follow("other", user=_RAIDER)))
    database.add_twitch_event(record_of_event(_cheer("anonymous", 5, anonymous=True)))

    assert database.delete_twitch_events_by_user(user_id=_VIEWER.user_id) == 1

    assert {record.message_id for record in database.get_recent_twitch_events(limit=10)} == {"other", "anonymous"}
    assert database.get_twitch_events_by_user(user_id=_VIEWER.user_id) == []
    assert sum(statistic.count for statistic in database.get_twitch_event_daily_statistics()) == 3


@pytest.mark.parametrize(
    ("event", "expected"),
    [
        (_follow(), "Cool_Viewer followed"),
        (_raid("raid-1", 1), "Raider raided with 1 viewer"),
        (_cheer("cheer-1", 1), "Cool_Viewer cheered 1 bit"),
        (_gift("gift-1", 1), "Cool_Viewer gifted 1 sub (Tier 1)"),
        (StreamOfflineEvent(message_id="offline", timestamp=_NOW, broadcaster=_BROADCASTER), "The stream went offline"),
    ],
)
def test_describe(event: TwitchEvent, expected: str) -> None:
    assert describe(record_of_event(event)) == expected


def test_describe_the_other_kinds() -> None:
    descriptions: Final = [describe(record_of_event(event)) for event in _every_kind()]

    assert descriptions == [
        "Cool_Viewer followed",
        "Cool_Viewer subscribed (Tier 2)",
        "Cool_Viewer resubscribed for 12 months (Tier 1)",
        "Cool_Viewer gifted 5 subs (Tier 1)",
        "Cool_Viewer cheered 100 bits",
        "Raider raided with 42 viewers",
        "A hype train started",
        "The hype train is at level 2",
        "The hype train ended at level 2",
        "The stream went live",
        "The stream went offline",
    ]
    gifted: Final = record_of_event(
        SubscribeEvent(
            message_id="sub-gift",
            timestamp=_NOW,
            broadcaster=_BROADCASTER,
            user=_VIEWER,
            raw_payload=json.dumps({"is_gift": True}),
            tier=1,
            is_gift=True,
        )
    )
    assert describe(gifted) == "Cool_Viewer got a gifted sub (Tier 1)"


# The admin page.

_BROADCASTER_USER: Final = UserInfo(id="1337", login="cool_user", display_name="Cool_User")


class _AppState:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.twitch_event_changes = ChangeSignal()
        self.event_script_handler = None


def _client(database: Database, handler: Optional[object] = None) -> TestClient:
    app = FastAPI()
    app.include_router(admin.router)
    app.include_router(moderation.router)
    app.include_router(viewer.router)
    app.include_router(commands_routes.router)
    app.dependency_overrides[get_app_state] = lambda: _AppState(database)
    app.dependency_overrides[get_broadcaster_user] = lambda: _BROADCASTER_USER
    app.dependency_overrides[admin_event_log.get_event_script_handler] = lambda: handler
    app.dependency_overrides[get_common_context] = lambda: CommonContext(
        bot_name="TestBot",
        author_name="Tester",
        copyright_year=2026,
        current_user=_BROADCASTER_USER,
        profile_image_url=None,
        is_broadcaster=True,
        pending_clips_count=0,
        unread_notifications_count=0,
        total_notifications_count=0,
    )
    return TestClient(app, follow_redirects=False)


def _record(database: Database, *events: TwitchEvent) -> None:
    for event in events:
        database.add_twitch_event(record_of_event(event))


def test_the_page_lists_the_latest_events_first(database: Database) -> None:
    _record(
        database,
        _follow("follow-1", at=_NOW - timedelta(minutes=2)),
        _cheer("cheer-1", 100, at=_NOW - timedelta(minutes=1)),
        _cheer("cheer-2", 5, anonymous=True),
    )

    response: Final = _client(database).get("/admin/event-log")

    assert response.status_code == 200
    assert ">Event Log</h1>" in response.text
    events: Final = find_all_by_test_id(response.text, "event")
    assert [event["data-message-id"] for event in events] == ["cheer-2", "cheer-1", "follow-1"]
    assert "Anonymous cheered 5 bits" in response.text
    assert "“Cheer100 nice”" in response.text
    # The page is the current one in the navigation.
    assert 'href="/admin/event-log" aria-current="page"' in response.text


def test_the_page_says_when_there_are_no_events(database: Database) -> None:
    response: Final = _client(database).get("/admin/event-log")

    assert find_all_by_test_id(response.text, "event") == []
    assert "No events yet" in response.text


def test_the_page_filters_by_kind(database: Database) -> None:
    _record(database, _follow("follow-1"), _cheer("cheer-1", 100), _raid("raid-1", 3))
    client: Final = _client(database)

    page: Final = client.get("/admin/event-log", params={"kind": "cheer"})
    assert [event["data-kind"] for event in find_all_by_test_id(page.text, "event")] == ["cheer"]
    assert '<option value="cheer" selected>' in page.text

    events: Final = client.get("/admin/event-log/events", params={"kind": "raid"})
    assert events.status_code == 200
    assert [event["data-kind"] for event in find_all_by_test_id(events.text, "event")] == ["raid"]

    empty: Final = client.get("/admin/event-log/events", params={"kind": "hype_train_end"})
    assert find_all_by_test_id(empty.text, "event") == []
    assert "No events of this kind" in empty.text

    # An unknown kind (or none) shows every event.
    for params in ({"kind": "nonsense"}, {}):
        response = client.get("/admin/event-log/events", params=params)
        assert len(find_all_by_test_id(response.text, "event")) == 3


def test_the_outcome_is_shown(database: Database) -> None:
    _record(database, _follow())
    database.set_twitch_event_outcome("follow-1", "skipped (late)")

    response: Final = _client(database).get("/admin/event-log")

    assert "skipped (late)" in response.text


def test_the_runs_of_the_event_scripts_are_shown(database: Database) -> None:
    _record(database, _follow())
    database.set_twitch_event_outcome("follow-1", "failed")
    for name, output, error, line, finished in (
        ("thanks", "Thanks, Cool_Viewer!", None, None, True),
        ("broken", None, "Events have no field 'nope'.", 3, True),
        ("slow", None, None, None, False),
    ):
        database.add_event_script_run(
            TwitchEventScriptRun(
                message_id="follow-1",
                script_name=name,
                started_at=_NOW,
                finished_at=_NOW if finished else None,
                output=output,
                error=error,
                error_line=line,
            )
        )

    response: Final = _client(database).get("/admin/event-log")

    (outcome,) = find_all_by_test_id(response.text, "event-outcome")
    assert outcome["data-outcome"] == "failed"
    assert "A script failed" in response.text
    assert len(find_all_by_test_id(response.text, "event-script-run")) == 3
    assert "Output: Thanks, Cool_Viewer!" in response.text
    assert "failed in line 3" in response.text
    assert "Events have no field &#39;nope&#39;." in response.text
    assert "is running…" in response.text


def test_replayed_runs_are_marked_and_follow_the_first_runs(database: Database) -> None:
    _record(database, _follow())
    database.set_twitch_event_outcome("follow-1", "ran")
    first_replay: Final = _NOW + timedelta(minutes=5)
    second_replay: Final = _NOW + timedelta(minutes=10)
    # Added out of order: the list sorts them by the time of the replay, after the first runs.
    for output, replayed_at in (("second replay", second_replay), ("first", None), ("first replay", first_replay)):
        start = replayed_at or _NOW
        database.add_event_script_run(
            TwitchEventScriptRun(
                message_id="follow-1",
                script_name="thanks",
                started_at=start,
                finished_at=start,
                output=output,
                replayed_at=replayed_at,
            )
        )

    response: Final = _client(database).get("/admin/event-log")

    replays: Final = find_all_by_test_id(response.text, "event-replay")
    assert len(replays) == 2
    text: Final = response.text
    assert text.index("Output: first<") < text.index("Output: first replay") < text.index("Output: second replay")
    first_replay_markup: Final = text[text.index('data-testid="event-replay"') :]
    assert first_replay_markup.index("Replay") < first_replay_markup.index("Output: first replay")
    assert f'datetime="{first_replay.isoformat()}"' in text
    assert f'datetime="{second_replay.isoformat()}"' in text


def test_the_retention_is_explained(database: Database) -> None:
    response: Final = _client(database).get("/admin/event-log")

    assert f"Events are kept for {EVENT_RETENTION_DAYS} days" in response.text


def test_the_overview_counts_the_events(database: Database) -> None:
    _record(database, _follow("follow-1"), _cheer("cheer-1", 1))

    assert database.count_twitch_events() == 2


# Replays (#343).

_HTMX: Final = {"HX-Request": "true"}


class _Handler:
    """Stands in for the event script handler: records the replays."""

    def __init__(self, *, started: bool = True, error: Optional[str] = None) -> None:
        self.replayed: list[str] = []
        self._started = started
        self._error = error

    def replay(self, message_id: str) -> bool:
        if self._error is not None:
            raise ReplayError(self._error)
        self.replayed.append(message_id)
        return self._started


def _add_script(database: Database, name: str, kind: str) -> None:
    database.add_event_script(name=name, source_code="PRINT 'x';", script_json="{}", stores=[], event_kinds=[kind])


def test_every_event_can_be_replayed(database: Database) -> None:
    _record(database, _follow("follow-1"), _cheer("cheer-1", 1))

    response: Final = _client(database).get("/admin/event-log")

    buttons: Final = find_all_by_test_id(response.text, "replay-event")
    assert [button["hx-get"] for button in buttons] == [
        "/admin/event-log/replay?message_id=cheer-1",
        "/admin/event-log/replay?message_id=follow-1",
    ]
    assert 'id="replay-dialog"' in response.text


def test_the_replay_dialog_names_the_scripts_that_run(database: Database) -> None:
    _record(database, _follow("follow-1"))
    _add_script(database, "follow-alert", "follow")
    _add_script(database, "cheer-alert", "cheer")

    response: Final = _client(database).get("/admin/event-log/replay?message_id=follow-1", headers=_HTMX)

    assert response.status_code == 200
    assert "Replay this event?" in response.text
    assert "Cool_Viewer followed" in response.text
    assert "follow-alert" in response.text
    assert "cheer-alert" not in response.text
    assert "real effects" in response.text
    (confirm,) = find_all_by_test_id(response.text, "confirm-replay")
    assert "disabled" not in confirm


def test_the_replay_dialog_says_when_no_script_reacts(database: Database) -> None:
    _record(database, _follow("follow-1"))

    response: Final = _client(database).get("/admin/event-log/replay?message_id=follow-1", headers=_HTMX)

    assert "No event script reacts to this kind of event" in response.text
    (confirm,) = find_all_by_test_id(response.text, "confirm-replay")
    assert "disabled" in confirm
    assert _client(database).get("/admin/event-log/replay?message_id=gone", headers=_HTMX).status_code == 404


def test_replaying_runs_the_scripts_and_closes_the_dialog(database: Database) -> None:
    handler: Final = _Handler()

    response: Final = _client(database, handler).post(
        "/admin/event-log/replay", data={"message_id": "follow-1"}, headers=_HTMX
    )

    assert response.status_code == 200
    assert handler.replayed == ["follow-1"]
    assert "closeDialogs" in response.headers["HX-Trigger"]
    assert "Replaying the event" in response.headers["HX-Trigger"]


def test_a_replay_without_scripts_says_so(database: Database) -> None:
    response: Final = _client(database, _Handler(started=False)).post(
        "/admin/event-log/replay", data={"message_id": "follow-1"}, headers=_HTMX
    )

    assert "No event script reacts" in response.headers["HX-Trigger"]


def test_a_replay_that_cannot_run_shows_why(database: Database) -> None:
    refused: Final = _client(database, _Handler(error="The event's scripts are still running.")).post(
        "/admin/event-log/replay", data={"message_id": "follow-1"}, headers=_HTMX
    )
    assert refused.status_code == 409
    assert "still running" in refused.headers["HX-Trigger"]

    without_bot: Final = _client(database).post(
        "/admin/event-log/replay", data={"message_id": "follow-1"}, headers=_HTMX
    )
    assert without_bot.status_code == 503
    assert "The bot isn" in without_bot.headers["HX-Trigger"]


# Channel point redemptions (#363): recorded for every reward, shown without a Replay button.


@pytest.mark.asyncio
async def test_redemptions_are_recorded_once_without_the_viewers_text(
    database: Database, event_log: EventLog, changes: ChangeSignal
) -> None:
    notification: Final = redemption_notification(
        message_id="redeem-1", at=_NOW, user=_VIEWER, title="Hydrate", user_input="my secret text"
    )
    version: Final = changes.version

    assert await event_log.record_redemption(notification)
    # Twitch delivers it again with the same message ID.
    assert not await event_log.record_redemption(notification)

    assert changes.version == version + 1
    [record] = database.get_recent_twitch_events(limit=10)
    assert record.kind == REDEMPTION_KIND
    assert record.message_id == "redeem-1"
    assert record.occurred_at.replace(tzinfo=UTC) == _NOW
    assert (record.user_id, record.user_login, record.user_display_name) == ("1234", "cool_viewer", "Cool_Viewer")
    assert record.user_message is None
    assert "my secret text" not in record.raw_payload
    assert json.loads(record.raw_payload)["reward"] == {"id": "reward-hydrate", "title": "Hydrate", "cost": 100}
    assert redemption_reward(record) == ("reward-hydrate", "Hydrate")
    assert describe(record) == "Cool_Viewer redeemed “Hydrate”"
    assert kind_label(REDEMPTION_KIND) == "Redemptions"
    assert not is_replayable(REDEMPTION_KIND)
    [statistic] = database.get_twitch_event_daily_statistics()
    assert (statistic.kind, statistic.count) == (REDEMPTION_KIND, 1)


def test_a_redemption_without_a_reward_is_described_anyway() -> None:
    record: Final = record_of_redemption(
        message_id="redeem-1", occurred_at=_NOW, payload={"user_id": "1234", "user_name": "Cool_Viewer"}
    )

    assert redemption_reward(record) is None
    assert describe(record) == "Cool_Viewer redeemed a reward"


@pytest.mark.asyncio
async def test_redemptions_are_deleted_like_the_other_events(database: Database, event_log: EventLog) -> None:
    await event_log.record_redemption(
        redemption_notification(
            message_id="old", at=_NOW - timedelta(days=EVENT_RETENTION_DAYS, minutes=1), user=_VIEWER
        )
    )
    await event_log.record_redemption(redemption_notification(message_id="recent", at=_NOW, user=_VIEWER))
    await event_log.record_redemption(redemption_notification(message_id="other", at=_NOW, user=_RAIDER))

    assert event_log.purge() == 1
    viewer: Final = Viewer(
        logged_in_with=LoginPlatform.TWITCH,
        twitch=UserInfo(id=_VIEWER.user_id, login=_VIEWER.login, display_name=_VIEWER.display_name),
        discord=None,
    )
    [listed] = collect_personal_data(database, viewer).twitch_events
    assert listed.kind == REDEMPTION_KIND
    assert "Hydrate" in export_personal_data(database, viewer)

    assert database.delete_twitch_events_by_user(user_id=_VIEWER.user_id) == 1
    assert [record.message_id for record in database.get_recent_twitch_events(limit=10)] == ["other"]


@pytest.mark.asyncio
async def test_the_page_lists_redemptions_without_a_replay_button(database: Database, event_log: EventLog) -> None:
    _record(database, _follow("follow-1", at=_NOW - timedelta(minutes=1)))
    await event_log.record_redemption(redemption_notification(message_id="redeem-1", at=_NOW, user=_VIEWER))
    client: Final = _client(database)

    page: Final = client.get("/admin/event-log")
    events: Final = find_all_by_test_id(page.text, "event")
    assert [event["data-kind"] for event in events] == [REDEMPTION_KIND, "follow"]
    assert "Cool_Viewer redeemed “Hydrate”" in page.text
    assert '<option value="redemption"' in page.text
    assert len(find_all_by_test_id(page.text, "replay-event")) == 1

    filtered: Final = client.get("/admin/event-log/events", params={"kind": REDEMPTION_KIND})
    assert [event["data-kind"] for event in find_all_by_test_id(filtered.text, "event")] == [REDEMPTION_KIND]

    dialog: Final = client.get("/admin/event-log/replay", params={"message_id": "redeem-1"})
    assert dialog.status_code == 409
