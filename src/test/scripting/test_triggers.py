"""`Trigger` values and their payloads (spec §5.2, §5.3): commands, chat messages, redemptions, Twitch events, called
runs and daemons, `User` values from Twitch and Discord identities, and runs that match on the trigger."""

from collections.abc import Sequence
from dataclasses import replace
from datetime import timedelta
from typing import Any
from typing import Final

import pytest

from chatbot2k.script_runs.redemptions import Redemption
from chatbot2k.scripting.builtins.chat import chat_message_value
from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.builtins.users import user_value
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.catalogue.triggers import trigger_enum
from chatbot2k.scripting.runtime.runs import CalledStart
from chatbot2k.scripting.runtime.runs import ChatPatternStart
from chatbot2k.scripting.runtime.runs import CommandStart
from chatbot2k.scripting.runtime.runs import DaemonStart
from chatbot2k.scripting.runtime.runs import EventStart
from chatbot2k.scripting.runtime.runs import RewardStart
from chatbot2k.scripting.runtime.values import NONE
from chatbot2k.scripting.runtime.values import EnumValue
from chatbot2k.scripting.runtime.values import RecordValue
from chatbot2k.scripting.runtime.values import Timestamp
from chatbot2k.scripting.runtime.values import UserValue
from chatbot2k.scripting.triggers import command_call_value
from chatbot2k.scripting.triggers import event_value
from chatbot2k.scripting.triggers import record_value
from chatbot2k.scripting.triggers import redemption_value
from chatbot2k.scripting.triggers import script_call_value
from chatbot2k.scripting.triggers import trigger_value
from chatbot2k.twitch_events.models import CheerEvent
from chatbot2k.twitch_events.models import FollowEvent
from chatbot2k.twitch_events.models import GiftSubsEvent
from chatbot2k.twitch_events.models import HypeTrainBeginEvent
from chatbot2k.twitch_events.models import HypeTrainEndEvent
from chatbot2k.twitch_events.models import HypeTrainProgressEvent
from chatbot2k.twitch_events.models import RaidEvent
from chatbot2k.twitch_events.models import ResubMessageEvent
from chatbot2k.twitch_events.models import StreamOfflineEvent
from chatbot2k.twitch_events.models import StreamOnlineEvent
from chatbot2k.twitch_events.models import SubscribeEvent
from chatbot2k.twitch_events.models import TwitchEvent
from chatbot2k.twitch_events.models import TwitchUser
from chatbot2k.types.chat_platform import ChatPlatform
from chatbot2k.types.permission_level import PermissionLevel
from test.scripting.v3_runs import NOW
from test.scripting.v3_runs import NOW_MS
from test.scripting.v3_runs import FakeChat
from test.scripting.v3_runs import chat_message
from test.scripting.v3_runs import command
from test.scripting.v3_runs import prepare
from test.scripting.v3_runs import run

BROADCASTER: Final = TwitchUser(user_id="9", login="streamer", display_name="Streamer")
VIEWER: Final = TwitchUser(user_id="1", login="ann", display_name="Ann")
LATER: Final = NOW + timedelta(minutes=5)


def fields(record: object) -> dict[str, object]:
    assert isinstance(record, RecordValue)
    return {field.name: value for field, value in zip(record.record_type.fields, record, strict=True)}


def user_fields(user: object) -> tuple[object, ...]:
    """`(key, platform, id, login, name, level)` with the enums as variant names."""
    assert isinstance(user, UserValue)
    return tuple(value.variant.name if isinstance(value, EnumValue) else value for value in user)


def variant(value: object) -> str:
    assert isinstance(value, EnumValue)
    return value.variant.name


# --- `User` values ---


@pytest.mark.parametrize(
    ("level", "vip", "expected"),
    [
        (PermissionLevel.VIEWER, False, "Regular"),
        (PermissionLevel.VIEWER, True, "Vip"),
        (PermissionLevel.MODERATOR, False, "Moderator"),
        (PermissionLevel.ADMIN, False, "Broadcaster"),
    ],
)
def test_users_from_twitch_chat_have_their_badges_level(level: PermissionLevel, vip: bool, expected: str) -> None:
    record: Final = chat_message_value(chat_message("hi", level=level, vip=vip), NOW_MS)
    assert record is not None
    assert user_fields(record[0]) == ("twitch:1", "Twitch", "1", "ann", "Ann", expected)


def test_users_from_discord() -> None:
    message: Final = chat_message(
        "hi", chat=FakeChat(ChatPlatform.DISCORD), user_id="987", login="dora", name="Dora", level=PermissionLevel.ADMIN
    )
    record: Final = chat_message_value(message, NOW_MS)
    assert record is not None
    assert user_fields(record[0]) == ("discord:987", "Discord", "987", "dora", "Dora", "Broadcaster")
    assert fields(record)["text"] == "hi"
    assert fields(record)["time"] == Timestamp(NOW_MS)


def test_users_of_events_and_redemptions_are_regular_except_the_broadcaster() -> None:
    _, follow = event_value(
        FollowEvent(message_id="m", timestamp=NOW, broadcaster=BROADCASTER, user=VIEWER, followed_at=NOW)
    )
    assert user_fields(fields(follow)["user"])[5] == "Regular"
    _, raid = event_value(
        RaidEvent(message_id="m", timestamp=NOW, broadcaster=BROADCASTER, user=BROADCASTER, viewers=1)
    )
    assert user_fields(fields(raid)["user"])[5] == "Broadcaster"


# --- Payloads of the non-event kinds ---


def test_command_call() -> None:
    user: Final = user_value(Platform.TWITCH, "1", "ann", "Ann")
    call: Final = command_call_value(name="!Give", user=user, text="!Give @bob 5", arguments="@bob 5", time_ms=NOW_MS)
    assert fields(call) == {
        "name": "give",
        "user": user,
        "text": "!Give @bob 5",
        "arguments": "@bob 5",
        "time": Timestamp(NOW_MS),
    }


def test_redemption() -> None:
    redemption: Final = Redemption(
        redemption_id="r1",
        reward_id="w1",
        reward_title="TTS",
        cost=500,
        user_id="1",
        user_login="ann",
        user_display_name="Ann",
        user_input="hello",
        user_input_raw="hello https://x.example",
    )
    record: Final = fields(redemption_value(redemption, redeemed_at=NOW, broadcaster_login="Streamer"))
    assert user_fields(record.pop("user")) == ("twitch:1", "Twitch", "1", "ann", "Ann", "Regular")
    assert record == {
        "reward": "TTS",
        "cost": 500,
        "input": "hello",
        "input_raw": "hello https://x.example",
        "time": Timestamp(NOW_MS),
    }
    own: Final = replace(redemption, user_login="streamer", user_input_raw="")
    own_record: Final = fields(redemption_value(own, redeemed_at=NOW, broadcaster_login="Streamer"))
    assert user_fields(own_record["user"])[5] == "Broadcaster"
    assert own_record["input_raw"] == "hello"  # Without a raw text, the text as cleaned.


def test_script_call() -> None:
    caller: Final = user_value(Platform.DISCORD, "5", "eve", "Eve")
    assert fields(script_call_value(script="raid_alert", caller=caller)) == {"script": "raid_alert", "caller": caller}
    assert fields(script_call_value(script="timer", caller=None)) == {"script": "timer", "caller": NONE}


def test_records_need_every_field() -> None:
    with pytest.raises(ValueError, match="fields"):
        record_value("ChatMessage", text="x")


# --- Event records (§5.3) ---

_COMMON: Final[dict[str, Any]] = {"message_id": "m1", "timestamp": NOW, "broadcaster": BROADCASTER}


def event_fields(event: TwitchEvent) -> tuple[TriggerKind, dict[str, object]]:
    kind, record = event_value(event)
    values: Final = fields(record)
    user: Final = values.get("user")
    if isinstance(user, UserValue):
        values["user"] = user_fields(user)[4]  # The display name is enough here.
    assert values.pop("time") == Timestamp(NOW_MS)
    return kind, values


def test_follow_event() -> None:
    assert event_fields(FollowEvent(**_COMMON, user=VIEWER, followed_at=NOW)) == (TriggerKind.FOLLOW, {"user": "Ann"})


def test_subscribe_event() -> None:
    assert event_fields(SubscribeEvent(**_COMMON, user=VIEWER, tier=2, is_gift=True)) == (
        TriggerKind.SUBSCRIBE,
        {"user": "Ann", "tier": 2, "is_gift": True},
    )


def test_resub_message_event() -> None:
    event: Final = ResubMessageEvent(
        **_COMMON,
        user=VIEWER,
        tier=1,
        message="Hi https://spam.com/x there",
        cumulative_months=12,
        streak_months=None,
        duration_months=3,
    )
    kind, values = event_fields(event)
    assert kind is TriggerKind.RESUB_MESSAGE
    assert values == {
        "user": "Ann",
        "tier": 1,
        "message": values["message"],
        "message_raw": "Hi https://spam.com/x there",
        "months": 12,
        "streak_months": NONE,
        "duration_months": 3,
    }
    assert "https" not in str(values["message"])
    _, shared = event_fields(replace(event, streak_months=4))
    assert shared["streak_months"] == 4


def test_gift_subs_event_anonymous_and_not() -> None:
    anonymous: Final = GiftSubsEvent(**_COMMON, total=5, tier=1, is_anonymous=True, cumulative_total=None)
    assert event_fields(anonymous) == (
        TriggerKind.GIFT_SUBS,
        {"user": NONE, "tier": 1, "gift_count": 5, "cumulative_gift_count": NONE, "recipients": ()},
    )
    _, values = event_fields(replace(anonymous, user=VIEWER, is_anonymous=False, cumulative_total=20))
    assert values["user"] == "Ann"
    assert values["cumulative_gift_count"] == 20


def test_cheer_event_without_cheermotes() -> None:
    kind, values = event_fields(
        CheerEvent(**_COMMON, user=None, bits=100, message="Cheer100 great stream", is_anonymous=True)
    )
    assert kind is TriggerKind.CHEER
    assert values == {"user": NONE, "bits": 100, "message": "great stream", "message_raw": "Cheer100 great stream"}


def test_raid_event() -> None:
    assert event_fields(RaidEvent(**_COMMON, user=VIEWER, viewers=42)) == (
        TriggerKind.RAID,
        {"user": "Ann", "viewers": 42},
    )


def test_hype_train_events() -> None:
    train: Final[dict[str, Any]] = {
        "hype_train_id": "h",
        "level": 2,
        "total": 700,
        "top_contributions": (),
        "started_at": NOW,
        "is_shared_train": False,
    }
    kind, begin = event_fields(
        HypeTrainBeginEvent(
            **_COMMON,
            **train,
            train_type="golden_kappa",
            progress=200,
            goal=500,
            expires_at=LATER,
            all_time_high_level=5,
            all_time_high_total=9000,
        )
    )
    assert kind is TriggerKind.HYPE_TRAIN_BEGIN
    assert variant(begin.pop("train_type")) == "GoldenKappa"
    assert begin == {
        "level": 2,
        "points": 700,
        "progress": 200,
        "goal": 500,
        "all_time_high_level": 5,
        "all_time_high_points": 9000,
        "is_shared_train": False,
        "started_at": Timestamp(NOW_MS),
        "expires_at": Timestamp(NOW_MS + 300_000),
    }
    kind, progress = event_fields(
        HypeTrainProgressEvent(**_COMMON, **train, train_type="treasure", progress=1, goal=2, expires_at=LATER)
    )
    assert kind is TriggerKind.HYPE_TRAIN_PROGRESS
    assert variant(progress["train_type"]) == "Treasure"
    kind, end = event_fields(
        HypeTrainEndEvent(**_COMMON, **train, train_type="something_new", ended_at=LATER, cooldown_ends_at=LATER)
    )
    assert kind is TriggerKind.HYPE_TRAIN_END
    assert variant(end.pop("train_type")) == "Regular"  # An unknown type: the regular one.
    assert set(end) == {"level", "points", "is_shared_train", "started_at", "ended_at", "cooldown_ends_at"}


def test_stream_events() -> None:
    kind, online = event_fields(StreamOnlineEvent(**_COMMON, stream_id="s", stream_type="watch_party", started_at=NOW))
    assert kind is TriggerKind.STREAM_ONLINE
    assert variant(online["stream_type"]) == "WatchParty"
    assert event_fields(StreamOfflineEvent(**_COMMON)) == (TriggerKind.STREAM_OFFLINE, {})


# --- `Trigger` values ---


def test_trigger_values_need_a_matching_trigger_and_payload() -> None:
    trigger: Final = trigger_enum([TriggerKind.COMMAND, TriggerKind.DAEMON])
    assert trigger is not None
    assert variant(trigger_value(trigger, TriggerKind.DAEMON)) == "Daemon"
    with pytest.raises(ValueError, match="no trigger of the kind `follow`"):
        trigger_value(trigger, TriggerKind.FOLLOW, record_value("FollowEvent", user=NONE, time=Timestamp(0)))
    with pytest.raises(ValueError, match="carries"):
        trigger_value(trigger, TriggerKind.COMMAND)


# --- Runs that match on the trigger (§5.2) ---

_EVENTS_SCRIPT: Final = """\
function main(trigger: Trigger) {
    match trigger {
        Trigger::Follow(event) => log("follow {event.user} {event.time}"),
        Trigger::Cheer(event) => log("{event.user?.name ?? "anonymous"} cheered {event.bits}: {event.message}"),
        Trigger::StreamOffline(_) => log("offline, caller {run.caller()?.name ?? "none"}"),
    }
}
"""


def logged(kinds: Sequence[TriggerKind], source: str, start: object, **kwargs: object) -> tuple[str, ...]:
    result: Final = run(prepare(source, kinds), start, **kwargs)  # type: ignore[arg-type]
    assert result.error is None, result.error
    assert result.ran
    return result.log


def test_event_runs_get_their_records() -> None:
    kinds: Final = (TriggerKind.FOLLOW, TriggerKind.CHEER, TriggerKind.STREAM_OFFLINE)
    follow: Final = FollowEvent(**_COMMON, user=VIEWER, followed_at=NOW)
    assert logged(kinds, _EVENTS_SCRIPT, EventStart(event=follow)) == ("follow Ann 2025-12-25 14:03:07 UTC",)
    cheer: Final = CheerEvent(**_COMMON, user=None, bits=5, message="Cheer5 hi", is_anonymous=True)
    assert logged(kinds, _EVENTS_SCRIPT, EventStart(event=cheer)) == ("anonymous cheered 5: hi",)
    assert logged(kinds, _EVENTS_SCRIPT, EventStart(event=StreamOfflineEvent(**_COMMON))) == ("offline, caller none",)


def test_an_event_the_script_has_no_trigger_for_is_refused() -> None:
    with pytest.raises(ValueError, match="no trigger of the kind `raid`"):
        run(
            prepare(_EVENTS_SCRIPT, (TriggerKind.FOLLOW, TriggerKind.CHEER, TriggerKind.STREAM_OFFLINE)),
            EventStart(event=RaidEvent(**_COMMON, user=VIEWER, viewers=3)),
        )


def test_command_runs_get_the_command_call() -> None:
    source: Final = """\
function main(trigger: Trigger, n: Int) {
    let Trigger::Command(call) = trigger;
    log("{call.name}|{call.user}|{call.text}|{call.arguments}|{n}|{run.caller()?.name ?? "-"}");
}
"""
    start: Final = CommandStart(command=command("!Count  7", login="bob", name="Bob"), time_ms=NOW_MS)
    assert logged([TriggerKind.COMMAND], source, start) == ("count|Bob|!Count  7|7|7|Bob",)


def test_scripts_without_a_trigger_parameter_still_run() -> None:
    assert logged(
        [TriggerKind.COMMAND], 'function main() { log("ran"); }', CommandStart(command=command("!x"), time_ms=0)
    ) == ("ran",)


def test_chat_pattern_runs_get_the_message() -> None:
    source: Final = """\
function main(trigger: Trigger) {
    let Trigger::ChatPattern(message) = trigger;
    log("{message.user.name}: {message.text} ({message.user.level})");
}
"""
    start: Final = ChatPatternStart(message=chat_message("hello there", vip=True), time_ms=NOW_MS)
    assert logged([TriggerKind.CHAT_PATTERN], source, start) == ("Ann: hello there (Vip)",)


def test_reward_runs_get_the_redemption() -> None:
    source: Final = """\
function main(trigger: Trigger) ~> Decision {
    let Trigger::Reward(r) = trigger;
    log("{r.user} redeemed {r.reward} for {r.cost}: {r.input}");
    Decision::Fulfill
}
"""
    redemption: Final = Redemption(
        redemption_id="r",
        reward_id="w",
        reward_title="Hydrate",
        cost=100,
        user_id="1",
        user_login="ann",
        user_display_name="Ann",
        user_input="",
    )
    assert logged([TriggerKind.REWARD], source, RewardStart(redemption=redemption, redeemed_at=NOW)) == (
        "Ann redeemed Hydrate for 100: ",
    )


def test_called_runs_get_the_script_call_and_their_arguments() -> None:
    source: Final = """\
function main(trigger: Trigger, target: User) {
    let Trigger::Called(call) = trigger;
    log("{call.script} {call.caller?.name ?? "-"} {target} {run.caller()?.name ?? "-"}");
}
"""
    caller: Final = user_value(Platform.TWITCH, "1", "ann", "Ann")
    target: Final = user_value(Platform.TWITCH, "2", "bob", "Bob")
    start: Final = CalledStart(script="raid_alert", caller=caller, platform=Platform.TWITCH, arguments=(target,))
    assert logged([TriggerKind.CALLED], source, start) == ("raid_alert Ann Bob Ann",)


def test_daemon_runs_have_the_broadcaster_as_caller() -> None:
    source: Final = """\
function main(trigger: Trigger) {
    match trigger { Trigger::Daemon => log("daemon for {run.caller()?.name ?? "-"}") }
}
"""
    broadcaster: Final = user_value(Platform.TWITCH, "9", "streamer", "Streamer", "Broadcaster")
    assert logged([TriggerKind.DAEMON], source, DaemonStart(broadcaster=broadcaster)) == ("daemon for Streamer",)
