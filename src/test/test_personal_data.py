"""Tests for `chatbot2k.personal_data`: what the privacy page collects, exports and deletes."""

import json
import re
from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import Final

import pytest
from sqlmodel import SQLModel

from chatbot2k import personal_data
from chatbot2k.database.engine import Database
from chatbot2k.database.engine import TwitchUserVariants
from chatbot2k.personal_data import NOT_PERSONAL_DATA_COLUMNS
from chatbot2k.personal_data import PERSONAL_DATA_COLUMNS
from chatbot2k.personal_data import BroadcasterEntry
from chatbot2k.personal_data import collect_personal_data
from chatbot2k.personal_data import delete_broadcaster_entry
from chatbot2k.personal_data import delete_pending_clip
from chatbot2k.personal_data import delete_personal_data
from chatbot2k.personal_data import export_personal_data
from chatbot2k.personal_data import remove_clip_credit
from chatbot2k.types.user_info import UserInfo

_VIEWER: Final = UserInfo(id="7", login="viewer", display_name="Viewer")
_OTHER: Final = UserInfo(id="8", login="other", display_name="Other")

# Column names that suggest data about a user.
_USER_DATA_COLUMN: Final = re.compile(r"user_id|twitch_id|broadcaster_id|login|display_name|email|uploader")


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
    data = collect_personal_data(database, _VIEWER)

    assert data.login is None
    assert data.email is None
    assert data.notifications == data.pending_clips == data.credited_clips == []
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

    data = collect_personal_data(database, _VIEWER)

    assert data.login is not None
    assert data.email is not None
    assert (data.email.address, data.email.is_verified, data.email.open_verification_links) == (
        "viewer@example.com",
        False,
        1,
    )
    assert [notification.message for notification in data.notifications] == ["Hello"]
    assert [clip.command for clip in data.pending_clips] == ["!pending7"]
    assert data.pending_clips[0].uploaded_at is not None
    assert data.credited_clips[0].uploaded_at is None  # Its file doesn't exist.
    assert data.entrance_sound is not None and data.entrance_sound.uploaded_at is not None
    assert [clip.command for clip in data.credited_clips] == ["!approved7"]
    assert data.entrance_sound is not None and data.entrance_sound.filename == "entrance-7.mp3"
    assert data.automatic_shoutout
    assert data.raid_action is not None and data.raid_action.chat_message == "Welcome!"
    assert data.live_notification is not None and data.live_notification.target_channel == "#streams"
    assert data.broadcaster_entries == list(BroadcasterEntry)


def test_export_leaves_out_the_login_tokens(database: Database, clips: Path) -> None:
    _add_everything(database, clips, _VIEWER)

    exported = json.loads(export_personal_data(database, _VIEWER))

    assert exported["data"]["twitch_user_id"] == "7"
    assert exported["data"]["email"]["address"] == "viewer@example.com"
    assert exported["notes"]
    assert "access" not in json.dumps(exported["data"]["login"])
    assert "refresh" not in json.dumps(exported["data"]["login"])


def test_delete_pending_clip_deletes_the_file_and_only_own_clips(database: Database, clips: Path) -> None:
    _add_everything(database, clips, _VIEWER)
    _add_everything(database, clips, _OTHER)
    [other_clip] = collect_personal_data(database, _OTHER).pending_clips
    [own_clip] = collect_personal_data(database, _VIEWER).pending_clips

    assert delete_pending_clip(database, _VIEWER.id, other_clip.id) is None
    assert delete_pending_clip(database, _VIEWER.id, own_clip.id) == "pending7"

    assert collect_personal_data(database, _VIEWER).pending_clips == []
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

    remaining = collect_personal_data(database, _VIEWER).broadcaster_entries
    assert remaining == [other for other in BroadcasterEntry if other != entry]


def test_entrance_sound_file_is_deleted(database: Database, clips: Path) -> None:
    _add_everything(database, clips, _VIEWER)

    delete_broadcaster_entry(database, _VIEWER.id, BroadcasterEntry.ENTRANCE_SOUND)

    assert not (clips / "entrance-7.mp3").exists()


def test_delete_personal_data_deletes_everything_but_the_tokens(database: Database, clips: Path) -> None:
    _add_everything(database, clips, _VIEWER)
    _add_everything(database, clips, _OTHER)
    other_before = collect_personal_data(database, _OTHER)

    deleted_entries = delete_personal_data(database, _VIEWER.id)

    assert deleted_entries == list(BroadcasterEntry)
    data = collect_personal_data(database, _VIEWER)
    assert data.login is not None  # Revoked by the caller, after telling the broadcaster.
    assert data.email is None
    assert data.notifications == data.pending_clips == data.credited_clips == []
    assert data.broadcaster_entries == []
    assert database.get_email_verification_tokens_by_twitch_user_id(twitch_user_id=_VIEWER.id) == []
    assert "approved7" in {command.name for command in database.get_soundboard_commands()}
    assert sorted(path.name for path in clips.iterdir()) == ["entrance-8.mp3", "pending-8.mp3"]
    assert collect_personal_data(database, _OTHER) == other_before
