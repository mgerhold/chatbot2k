"""Tests for `chatbot2k.personal_data`: what the privacy page collects, exports and deletes."""

import json
import re
from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import Final

import pytest
from sqlmodel import Session
from sqlmodel import SQLModel

from chatbot2k import personal_data
from chatbot2k.database.engine import ChatterTotalIncrement
from chatbot2k.database.engine import Database
from chatbot2k.database.engine import TwitchUserVariants
from chatbot2k.database.tables import RewardRedemption
from chatbot2k.database.tables import Script
from chatbot2k.database.tables import TwitchChatterCount
from chatbot2k.database.tables import TwitchEventRecord
from chatbot2k.database.tables import TwitchEventScriptRun
from chatbot2k.database.tables import UserStoreValue
from chatbot2k.personal_data import NOT_PERSONAL_DATA_COLUMNS
from chatbot2k.personal_data import PERSONAL_DATA_COLUMNS
from chatbot2k.personal_data import BroadcasterEntry
from chatbot2k.personal_data import ChatActivityData
from chatbot2k.personal_data import ChatTotalData
from chatbot2k.personal_data import EventScriptRunData
from chatbot2k.personal_data import RedemptionData
from chatbot2k.personal_data import StoreValueData
from chatbot2k.personal_data import TwitchEventData
from chatbot2k.personal_data import collect_personal_data
from chatbot2k.personal_data import delete_broadcaster_entry
from chatbot2k.personal_data import delete_pending_clip
from chatbot2k.personal_data import delete_personal_data
from chatbot2k.personal_data import delete_store_value_of_user
from chatbot2k.personal_data import export_personal_data
from chatbot2k.personal_data import remove_clip_credit
from chatbot2k.types.user_info import DiscordUserInfo
from chatbot2k.types.user_info import LoginPlatform
from chatbot2k.types.user_info import UserInfo
from chatbot2k.types.user_info import Viewer

_VIEWER: Final = UserInfo(id="7", login="viewer", display_name="Viewer")
_OTHER: Final = UserInfo(id="8", login="other", display_name="Other")
_DISCORD: Final = DiscordUserInfo(id="900", username="viewer_dc", display_name="Viewer on Discord")


def _as_viewer(user: UserInfo) -> Viewer:
    """Logged in with this Twitch account (not linked)."""
    return Viewer(logged_in_with=LoginPlatform.TWITCH, twitch=user, discord=None)


# Column names that suggest data about a user.
_USER_DATA_COLUMN: Final = re.compile(
    r"user_id|twitch_id|broadcaster_id|login|username|display_name|email|uploader|user_input$|review_text$"
    + r"|user_message$|raw_payload$|note$|^quoted_|^creator_|^original_text$|^edited_text$|^decided_by$"
)


@pytest.fixture
def clips(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory: Final = tmp_path / "clips"
    directory.mkdir()
    monkeypatch.setattr(personal_data, "SOUNDBOARD_FILES_DIRECTORY", directory)
    return directory


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


def _add_everything(database: Database, clips: Path, user: UserInfo) -> None:
    """One of each kind of personal data for `user`."""
    database.add_or_update_twitch_token_set(
        user_id=user.id, access_token="access", refresh_token="refresh", expires_at=2_000_000_000
    )
    database.upsert_user_profile(twitch_user_id=user.id, email=f"{user.login}@example.com")
    database.add_email_verification_token(
        token=f"token-{user.id}", twitch_user_id=user.id, created_at=datetime.now(UTC)
    )
    database.add_notification(twitch_user_id=user.id, message="Hello", sent_at=datetime.now(UTC))
    (clips / f"pending-{user.id}.mp3").write_bytes(b"clip")
    database.add_pending_soundboard_clip(
        name=f"pending{user.id}",
        filename=f"pending-{user.id}.mp3",
        uploader_twitch_id=user.id,
        uploader_twitch_login=user.login,
        uploader_twitch_display_name=user.display_name,
        may_persist_uploader_info=True,
        note=f"A note from {user.login}",
    )
    database.add_soundboard_command(
        name=f"approved{user.id}",
        filename=f"approved-{user.id}.mp3",
        uploader_twitch_id=user.id,
        uploader_twitch_login=user.login,
        uploader_twitch_display_name=user.display_name,
    )
    (clips / f"entrance-{user.id}.mp3").write_bytes(b"clip")
    database.add_entrance_sound(twitch_user_id=user.id, filename=f"entrance-{user.id}.mp3")
    database.add_automatic_shoutout(twitch_user_id=user.id)
    database.add_raid_event_action(
        twitch_user_id=user.id, chat_message_to_send="Welcome!", soundboard_clip_to_play=None, should_shoutout=True
    )
    database.add_live_notification_channel(broadcaster_id=user.id, text_template="Live!", target_channel="#streams")
    database.add_reward_redemption(
        RewardRedemption(
            id=f"redemption-{user.id}",
            twitch_reward_id="reward-1",
            reward_script_id=None,
            reward_title="Read my message",
            cost=500,
            user_id=user.id,
            user_login=user.login,
            user_display_name=user.display_name,
            user_input=f"Hello from {user.login}",
            redeemed_at=datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
            status="refunded",
            reason="Too long.",
        )
    )
    database.add_twitch_event(
        TwitchEventRecord(
            message_id=f"cheer-{user.id}",
            kind="cheer",
            occurred_at=datetime(2026, 12, 20, 13, 0, tzinfo=UTC),
            user_id=user.id,
            user_login=user.login,
            user_display_name=user.display_name,
            bits=100,
            user_message=f"Cheer100 from {user.login}",
            raw_payload=json.dumps({"user_id": user.id, "bits": 100}),
        )
    )
    database.add_event_script_run(
        TwitchEventScriptRun(
            message_id=f"cheer-{user.id}",
            script_name="cheer-alert",
            started_at=datetime(2026, 12, 20, 13, 0, 1, tzinfo=UTC),
            finished_at=datetime(2026, 12, 20, 13, 0, 2, tzinfo=UTC),
            output=f"Thanks, {user.login}!",
        )
    )
    database.add_event_script_run(
        TwitchEventScriptRun(
            message_id=f"cheer-{user.id}",
            script_name="cheer-alert",
            started_at=datetime(2026, 12, 20, 14, 0, 1, tzinfo=UTC),
            finished_at=datetime(2026, 12, 20, 14, 0, 2, tzinfo=UTC),
            output=f"Thanks again, {user.login}!",
            replayed_at=datetime(2026, 12, 20, 14, 0, tzinfo=UTC),
        )
    )
    # Both users chatted in the same stream.
    stream = database.start_twitch_stream(
        twitch_stream_id="stream-1", started_at=datetime(2026, 12, 20, 12, tzinfo=UTC)
    )
    assert stream.id is not None
    database.end_twitch_stream(stream.id, ended_at=datetime(2026, 12, 20, 15, tzinfo=UTC))
    database.save_twitch_stream_chat_activity(
        stream.id,
        message_count=stream.message_count + 5,
        last_message_at=datetime(2026, 12, 20, 14, 30, tzinfo=UTC),
        chatters=[
            TwitchChatterCount(
                stream_id=stream.id,
                user_id=user.id,
                user_login=user.login,
                user_display_name=user.display_name,
                message_count=5,
                last_message_at=datetime(2026, 12, 20, 14, 30, tzinfo=UTC),
            )
        ],
        totals=[
            ChatterTotalIncrement(
                platform="TWITCH",
                user_id=user.id,
                user_login=user.login,
                user_display_name=user.display_name,
                messages=5,
                streams=1,
                first_message_at=datetime(2026, 12, 20, 12, 10, tzinfo=UTC),
                last_message_at=datetime(2026, 12, 20, 14, 30, tzinfo=UTC),
            )
        ],
    )


def test_every_column_with_user_data_is_handled() -> None:
    """A new column with data about a user has to be shown and deleted on the privacy page (or be explained)."""
    columns: Final = {
        f"{table.name}.{column.name}"
        for table in SQLModel.metadata.tables.values()
        for column in table.columns
        if _USER_DATA_COLUMN.search(column.name)
    }
    known: Final = PERSONAL_DATA_COLUMNS | NOT_PERSONAL_DATA_COLUMNS.keys()

    assert columns - known == set(), "Add these columns to PERSONAL_DATA_COLUMNS or NOT_PERSONAL_DATA_COLUMNS."
    assert known - columns == set(), "These columns don't exist (anymore)."


def test_nothing_stored(database: Database) -> None:
    data = collect_personal_data(database, _as_viewer(_VIEWER))

    assert data.twitch is not None and data.twitch.login_expires_at is None
    assert data.discord is None and data.link is None
    assert data.email is None
    assert data.notifications == data.pending_clips == data.credited_clips == []
    assert data.redemptions == []
    assert data.twitch_events == []
    assert data.chat_activity == []
    assert data.chat_total is None
    assert data.broadcaster_entries == []


def test_collects_everything_and_only_the_users_data(database: Database, clips: Path) -> None:
    _add_everything(database, clips, _VIEWER)
    _add_everything(database, clips, _OTHER)
    # The raid reaction for all users isn't about this user.
    database.add_raid_event_action(
        twitch_user_id=TwitchUserVariants.ALL_USERS,
        chat_message_to_send="Hi, everyone!",
        soundboard_clip_to_play=None,
        should_shoutout=False,
    )

    data = collect_personal_data(database, _as_viewer(_VIEWER))

    assert data.twitch is not None and data.twitch.login_expires_at is not None
    assert data.email is not None
    assert (data.email.address, data.email.is_verified, data.email.open_verification_links) == (
        "viewer@example.com",
        False,
        1,
    )
    assert [notification.message for notification in data.notifications] == ["Hello"]
    assert [clip.command for clip in data.pending_clips] == ["!pending7"]
    assert data.pending_clips[0].note == f"A note from {_VIEWER.login}"
    assert data.pending_clips[0].uploaded_at is not None
    assert data.credited_clips[0].uploaded_at is None  # Its file doesn't exist.
    assert data.entrance_sound is not None and data.entrance_sound.uploaded_at is not None
    assert [clip.command for clip in data.credited_clips] == ["!approved7"]
    assert data.entrance_sound is not None and data.entrance_sound.filename == "entrance-7.mp3"
    assert data.automatic_shoutout
    assert data.raid_action is not None and data.raid_action.chat_message == "Welcome!"
    assert data.live_notification is not None and data.live_notification.target_channel == "#streams"
    assert data.redemptions == [
        RedemptionData(
            reward="Read my message",
            text="Hello from viewer",
            redeemed_at=datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
            outcome="refunded",
            refund_reason="Too long.",
        )
    ]
    assert data.twitch_events == [
        TwitchEventData(
            kind="cheer",
            occurred_at=datetime(2026, 12, 20, 13, 0, tzinfo=UTC),
            tier=None,
            months=None,
            gift_total=None,
            bits=100,
            viewers=None,
            message="Cheer100 from viewer",
            raw_payload=json.dumps({"user_id": "7", "bits": 100}),
            outcome=None,
            script_runs=[
                EventScriptRunData(
                    script="cheer-alert",
                    started_at=datetime(2026, 12, 20, 13, 0, 1, tzinfo=UTC),
                    output="Thanks, viewer!",
                    error=None,
                ),
                EventScriptRunData(
                    script="cheer-alert",
                    started_at=datetime(2026, 12, 20, 14, 0, 1, tzinfo=UTC),
                    replayed_at=datetime(2026, 12, 20, 14, 0, tzinfo=UTC),
                    output="Thanks again, viewer!",
                    error=None,
                ),
            ],
        )
    ]
    assert data.chat_activity == [
        ChatActivityData(
            stream_started_at=datetime(2026, 12, 20, 12, tzinfo=UTC),
            stream_ended_at=datetime(2026, 12, 20, 15, tzinfo=UTC),
            messages=5,
            last_message_at=datetime(2026, 12, 20, 14, 30, tzinfo=UTC),
            login="viewer",
            display_name="Viewer",
        )
    ]
    assert data.chat_total == ChatTotalData(
        messages=5,
        streams=1,
        first_message_at=datetime(2026, 12, 20, 12, 10, tzinfo=UTC),
        last_message_at=datetime(2026, 12, 20, 14, 30, tzinfo=UTC),
        login="viewer",
        display_name="Viewer",
    )
    assert data.broadcaster_entries == list(BroadcasterEntry)


def test_export_leaves_out_the_login_tokens(database: Database, clips: Path) -> None:
    _add_everything(database, clips, _VIEWER)

    exported = json.loads(export_personal_data(database, _as_viewer(_VIEWER)))

    assert exported["data"]["twitch"]["user_id"] == "7"
    assert exported["data"]["email"]["address"] == "viewer@example.com"
    assert exported["notes"]
    assert [event["message"] for event in exported["data"]["twitch_events"]] == ["Cheer100 from viewer"]
    assert [activity["messages"] for activity in exported["data"]["chat_activity"]] == [5]
    assert exported["data"]["chat_total"]["messages"] == 5
    assert exported["data"]["twitch"]["login_expires_at"]
    assert '"access"' not in json.dumps(exported)
    assert '"refresh"' not in json.dumps(exported)


def test_delete_pending_clip_deletes_the_file_and_only_own_clips(database: Database, clips: Path) -> None:
    _add_everything(database, clips, _VIEWER)
    _add_everything(database, clips, _OTHER)
    [other_clip] = collect_personal_data(database, _as_viewer(_OTHER)).pending_clips
    [own_clip] = collect_personal_data(database, _as_viewer(_VIEWER)).pending_clips

    assert delete_pending_clip(database, _VIEWER.id, other_clip.id) is None
    assert delete_pending_clip(database, _VIEWER.id, own_clip.id) == "pending7"

    assert collect_personal_data(database, _as_viewer(_VIEWER)).pending_clips == []
    assert not (clips / "pending-7.mp3").exists()
    assert (clips / "pending-8.mp3").exists()


def test_remove_clip_credit_keeps_the_clip(database: Database, clips: Path) -> None:
    _add_everything(database, clips, _VIEWER)

    assert not remove_clip_credit(database, _VIEWER.id, "!approved8")
    assert remove_clip_credit(database, _VIEWER.id, "!approved7")

    [command] = [command for command in database.get_soundboard_commands() if command.name == "approved7"]
    assert (command.uploader_twitch_id, command.uploader_twitch_login, command.uploader_twitch_display_name) == (
        None,
        None,
        None,
    )


@pytest.mark.parametrize("entry", list(BroadcasterEntry))
def test_delete_broadcaster_entry(database: Database, clips: Path, entry: BroadcasterEntry) -> None:
    _add_everything(database, clips, _VIEWER)

    assert delete_broadcaster_entry(database, _VIEWER.id, entry)
    assert not delete_broadcaster_entry(database, _VIEWER.id, entry)

    remaining = collect_personal_data(database, _as_viewer(_VIEWER)).broadcaster_entries
    assert remaining == [other for other in BroadcasterEntry if other != entry]


def test_entrance_sound_file_is_deleted(database: Database, clips: Path) -> None:
    _add_everything(database, clips, _VIEWER)

    delete_broadcaster_entry(database, _VIEWER.id, BroadcasterEntry.ENTRANCE_SOUND)

    assert not (clips / "entrance-7.mp3").exists()


def test_delete_personal_data_deletes_everything_but_the_tokens(database: Database, clips: Path) -> None:
    _add_everything(database, clips, _VIEWER)
    _add_everything(database, clips, _OTHER)
    other_before = collect_personal_data(database, _as_viewer(_OTHER))

    deleted_entries = delete_personal_data(database, _as_viewer(_VIEWER))

    assert deleted_entries == list(BroadcasterEntry)
    data = collect_personal_data(database, _as_viewer(_VIEWER))
    # Revoked by the caller, after telling the broadcaster.
    assert data.twitch is not None and data.twitch.login_expires_at is not None
    assert data.email is None
    assert data.notifications == data.pending_clips == data.credited_clips == []
    assert data.redemptions == []
    assert data.twitch_events == []
    # The anonymous daily statistics stay.
    assert [statistic.count for statistic in database.get_twitch_event_daily_statistics()] == [2]
    assert data.chat_activity == []
    assert data.chat_total is None
    assert database.get_chatter_total(platform="TWITCH", user_id=_OTHER.id) is not None
    # The anonymous total of the stream stays.
    stream = database.get_latest_twitch_stream()
    assert stream is not None and stream.message_count == 10
    assert data.broadcaster_entries == []
    assert database.get_email_verification_tokens_by_twitch_user_id(twitch_user_id=_VIEWER.id) == []
    assert "approved7" in {command.name for command in database.get_soundboard_commands()}
    assert sorted(path.name for path in clips.iterdir()) == ["entrance-8.mp3", "pending-8.mp3"]
    assert collect_personal_data(database, _as_viewer(_OTHER)) == other_before


def _link(database: Database) -> None:
    database.add_account_link(
        twitch_user_id=_VIEWER.id,
        twitch_login=_VIEWER.login,
        twitch_display_name=_VIEWER.display_name,
        discord_user_id=_DISCORD.id,
        discord_username=_DISCORD.username,
        discord_display_name=_DISCORD.display_name,
        linked_at=datetime.now(UTC),
    )


def test_discord_only(database: Database) -> None:
    database.add_or_update_discord_login(
        discord_user_id=_DISCORD.id,
        username=_DISCORD.username,
        display_name=_DISCORD.display_name,
        logged_in_at=datetime.now(UTC),
    )

    data = collect_personal_data(database, Viewer(logged_in_with=LoginPlatform.DISCORD, twitch=None, discord=_DISCORD))

    assert data.twitch is None and data.link is None
    assert data.discord is not None and data.discord.logged_in_at is not None
    assert data.email is None and data.notifications == []


def test_linked_accounts_show_both(database: Database, clips: Path) -> None:
    _add_everything(database, clips, _VIEWER)
    _link(database)
    viewer = Viewer(logged_in_with=LoginPlatform.DISCORD, twitch=_VIEWER, discord=_DISCORD)

    data = collect_personal_data(database, viewer)

    assert data.twitch is not None and data.discord is not None and data.link is not None
    assert [clip.command for clip in data.pending_clips] == ["!pending7"]


def test_delete_personal_data_unlinks_the_accounts(database: Database, clips: Path) -> None:
    _add_everything(database, clips, _VIEWER)
    _link(database)

    delete_personal_data(database, Viewer(logged_in_with=LoginPlatform.DISCORD, twitch=_VIEWER, discord=_DISCORD))

    assert database.get_account_link(twitch_user_id=_VIEWER.id) is None
    assert database.get_user_profile(twitch_user_id=_VIEWER.id) is None


def test_an_account_can_only_be_linked_once(database: Database) -> None:
    _link(database)
    _link(database)  # The same two accounts again: fine.

    try:
        database.add_account_link(
            twitch_user_id=_OTHER.id,
            twitch_login=_OTHER.login,
            twitch_display_name=_OTHER.display_name,
            discord_user_id=_DISCORD.id,
            discord_username=_DISCORD.username,
            discord_display_name=_DISCORD.display_name,
            linked_at=datetime.now(UTC),
        )
    except ValueError:
        pass
    else:
        pytest.fail("The Discord account was linked to a second Twitch account.")


# --- Values of per-user stores of scripts (#521) ---


def _add_store_values(database: Database) -> None:
    with Session(database._engine) as session:  # type: ignore[reportPrivateUsage]
        session.add(Script(name="points", source_code="", script_json="{}"))
        session.commit()
    rows: Final = [
        ("twitch", _VIEWER.id, _VIEWER.login, _VIEWER.display_name, "5"),
        ("discord", _DISCORD.id, _DISCORD.username, _DISCORD.display_name, "2"),
        ("twitch", _OTHER.id, _OTHER.login, _OTHER.display_name, "9"),
        ("discord", _VIEWER.id, "same_id_on_discord", "Someone else", "1"),  # Same ID, other platform: not the viewer.
    ]
    database.write_store_values(
        user_values=[
            UserStoreValue(
                script_name="points",
                store_name="points",
                platform=platform,
                user_id=user_id,
                login=login,
                display_name=name,
                value_json=value,
            )
            for platform, user_id, login, name, value in rows
        ]
    )


_LINKED: Final = Viewer(logged_in_with=LoginPlatform.TWITCH, twitch=_VIEWER, discord=_DISCORD)


def test_store_values_of_both_accounts_are_collected(database: Database) -> None:
    _add_store_values(database)

    data = collect_personal_data(database, _LINKED)

    assert data.store_values == [
        StoreValueData(
            script="points", store="points", platform="twitch", login="viewer", display_name="Viewer", value="5"
        ),
        StoreValueData(
            script="points",
            store="points",
            platform="discord",
            login="viewer_dc",
            display_name="Viewer on Discord",
            value="2",
        ),
    ]
    assert '"store_values"' in export_personal_data(database, _LINKED)
    discord_only = Viewer(logged_in_with=LoginPlatform.DISCORD, twitch=None, discord=_DISCORD)
    assert [value.value for value in collect_personal_data(database, discord_only).store_values] == ["2"]


def test_one_store_value_can_be_deleted(database: Database) -> None:
    _add_store_values(database)

    assert not delete_store_value_of_user(
        database, _as_viewer(_VIEWER), script="points", store="points", platform="discord"
    )
    assert delete_store_value_of_user(database, _as_viewer(_VIEWER), script="points", store="points", platform="twitch")
    assert not delete_store_value_of_user(
        database, _as_viewer(_VIEWER), script="points", store="points", platform="twitch"
    )

    assert collect_personal_data(database, _as_viewer(_VIEWER)).store_values == []
    assert len(database.get_user_store_values(script_name="points", store_name="points")) == 3


def test_delete_personal_data_deletes_the_store_values_of_both_accounts(database: Database) -> None:
    _add_store_values(database)

    delete_personal_data(database, _LINKED)

    remaining = database.get_user_store_values(script_name="points", store_name="points")
    assert sorted((row.platform, row.user_id) for row in remaining) == [("discord", _VIEWER.id), ("twitch", _OTHER.id)]
