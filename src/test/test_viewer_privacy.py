"""Tests for the viewer's privacy page (/viewer/privacy): showing, downloading and deleting their data."""

import asyncio
import html as html_module
import json
from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Final
from typing import Optional
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session
from sqlmodel import SQLModel

from chatbot2k import personal_data
from chatbot2k.chat_activity import ChatActivity
from chatbot2k.chat_activity import Chatter
from chatbot2k.chats.chat import Chat
from chatbot2k.database.engine import Database
from chatbot2k.database.tables import RewardRedemption
from chatbot2k.database.tables import Script
from chatbot2k.database.tables import TwitchEventRecord
from chatbot2k.dependencies import NotAuthenticatedException
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_authenticated_user
from chatbot2k.dependencies import get_authenticated_viewer
from chatbot2k.dependencies import get_common_context
from chatbot2k.routes import commands
from chatbot2k.routes import privacy
from chatbot2k.routes import viewer
from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.builtins.users import user_value
from chatbot2k.scripting.compiler.program import CompiledScript
from chatbot2k.scripting.stores import LiveStores
from chatbot2k.twitch_events.models import StreamOnlineEvent
from chatbot2k.twitch_events.models import TwitchUser
from chatbot2k.types.chat_message import ChatMessage
from chatbot2k.types.chat_message import ChatUser
from chatbot2k.types.chat_platform import ChatPlatform
from chatbot2k.types.sender_facts import TwitchBadgeFacts
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import DiscordUserInfo
from chatbot2k.types.user_info import LoginPlatform
from chatbot2k.types.user_info import UserInfo
from chatbot2k.types.user_info import Viewer
from chatbot2k.user_attributes.attributes import Account
from chatbot2k.user_attributes.attributes import UserAttributes
from chatbot2k.utils import auth as auth_utils
from chatbot2k.utils.changes import ChangeSignal
from test.scripting.fake_host import compiled_script
from test.user_attributes_fakes import FakeDiscordMembers
from test.user_attributes_fakes import FakeHelix

_VIEWER: Final = UserInfo(id="7", login="viewer", display_name="Viewer")
_BROADCASTER_ID: Final = "1"


class _AppState(SimpleNamespace):
    database: Database
    reloads: int = 0
    redemption_changes: ChangeSignal = ChangeSignal()
    twitch_event_changes: ChangeSignal = ChangeSignal()
    chat_activity: ChatActivity
    live_stores: LiveStores
    user_attributes: UserAttributes

    def reload_command_handlers(self) -> None:
        self.reloads += 1


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    database.add_or_update_twitch_token_set(
        user_id=_VIEWER.id, access_token="access", refresh_token="refresh", expires_at=2_000_000_000
    )
    yield database


@pytest.fixture
def clips(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory: Final = tmp_path / "clips"
    directory.mkdir()
    monkeypatch.setattr(personal_data, "SOUNDBOARD_FILES_DIRECTORY", directory)
    return directory


@pytest.fixture
def revoked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The access tokens revoked at Twitch."""
    tokens: Final[list[str]] = []

    async def _revoke_token(client_id: str, access_token: str) -> bool:
        tokens.append(access_token)
        return True

    monkeypatch.setattr(auth_utils, "revoke_token", _revoke_token)
    return tokens


@pytest.fixture
def broadcaster_id(monkeypatch: pytest.MonkeyPatch) -> list[Optional[str]]:
    """Who `resolve_broadcaster_id` says the broadcaster is (change the list's item to change it)."""
    current: Final[list[Optional[str]]] = [_BROADCASTER_ID]

    async def _resolve_broadcaster_id(app_state: object, user_id: str) -> Optional[str]:
        return current[0]

    monkeypatch.setattr(privacy, "resolve_broadcaster_id", _resolve_broadcaster_id)
    return current


@pytest.fixture
def app_state(database: Database) -> _AppState:
    chat_activity: Final = ChatActivity(database=database)
    return _AppState(
        database=database,
        chat_activity=chat_activity,
        user_attributes=UserAttributes(
            database=database,
            chat_activity=chat_activity,
            helix=FakeHelix(),
            discord_members=FakeDiscordMembers(),
        ),
        live_stores=LiveStores(database),
        # The roles (#505) are only reloaded after the hand-picked memberships are deleted.
        roles=SimpleNamespace(reload=lambda: None),
        config=SimpleNamespace(
            twitch_channel="the_broadcaster",
            smtp_settings=object(),
            twitch_chatbot_web_interface_client_id="id",
            discord_oauth_settings=object(),
        ),
    )


@pytest.fixture
def logged_in() -> list[Viewer]:
    """Who is logged in (change the list's item to change it): by default, `_VIEWER` with Twitch, not linked."""
    return [Viewer(logged_in_with=LoginPlatform.TWITCH, twitch=_VIEWER, discord=None)]


@pytest.fixture
def client(
    app_state: _AppState,
    clips: Path,
    revoked: list[str],
    broadcaster_id: list[Optional[str]],
    logged_in: list[Viewer],
) -> TestClient:
    def _twitch_account() -> UserInfo:
        if logged_in[0].twitch is None:
            raise NotAuthenticatedException()
        return logged_in[0].twitch

    app = FastAPI()
    app.include_router(commands.router)
    app.include_router(viewer.router)
    app.dependency_overrides[get_app_state] = lambda: app_state
    app.dependency_overrides[get_authenticated_viewer] = lambda: logged_in[0]
    app.dependency_overrides[get_authenticated_user] = _twitch_account
    app.dependency_overrides[get_common_context] = lambda: CommonContext(
        bot_name="TestBot",
        author_name="Tester",
        copyright_year=2026,
        current_user=logged_in[0].twitch,
        viewer=logged_in[0],
        profile_image_url=None,
        is_broadcaster=False,
        pending_clips_count=0,
        unread_notifications_count=0,
        total_notifications_count=0,
    )
    return TestClient(app, follow_redirects=False)


def _add_pending_clip(database: Database, clips: Path) -> int:
    (clips / "boing.mp3").write_bytes(b"clip")
    database.add_pending_soundboard_clip(
        name="boing",
        filename="boing.mp3",
        uploader_twitch_id=_VIEWER.id,
        uploader_twitch_login=_VIEWER.login,
        uploader_twitch_display_name=_VIEWER.display_name,
        may_persist_uploader_info=False,
        note="A <b>re-upload</b>",
    )
    [clip] = database.get_pending_soundboard_clips_by_twitch_user_id(twitch_user_id=_VIEWER.id)
    assert clip.id is not None
    return clip.id


def _text(response_html: str) -> str:
    return html_module.unescape(response_html)


def _section(response_html: str, test_id: str) -> str:
    """The (unescaped) HTML from the section `test_id` up to the next section of the page."""
    start: Final = response_html.index(f'data-testid="{test_id}"')
    end: Final = response_html.find("<section", start)
    return _text(response_html[start : None if end == -1 else end])


def _broadcaster_notifications(database: Database) -> list[str]:
    return [notification.message for notification in database.get_notifications(twitch_user_id=_BROADCASTER_ID)]


def test_page_without_data(client: TestClient) -> None:
    html = _text(client.get("/viewer/privacy").text)

    assert "No email address is stored." in html
    assert "No notifications are stored." in html
    assert "You have no clip suggestions waiting for review." in html
    assert "No approved clip shows your name." in html
    assert "The broadcaster hasn't set up anything for you." in html
    assert "(user ID 7)" in _section(html, "privacy-accounts")


def test_page_lists_the_data(client: TestClient, database: Database, clips: Path) -> None:
    database.upsert_user_profile(twitch_user_id=_VIEWER.id, email="me@example.com")
    database.add_notification(twitch_user_id=_VIEWER.id, message="Hello", sent_at=datetime.now(UTC))
    _add_pending_clip(database, clips)
    database.add_soundboard_command(
        name="yeet",
        filename="yeet.mp3",
        uploader_twitch_id="7",
        uploader_twitch_login="v",
        uploader_twitch_display_name="V",
    )
    database.add_automatic_shoutout(twitch_user_id=_VIEWER.id)

    html = client.get("/viewer/privacy").text

    assert "me@example.com" in _section(html, "privacy-email")
    assert "1 notification," in _section(html, "privacy-notifications")
    assert "!boing" in _section(html, "privacy-pending-clips")
    # Escaped in the page (`_section` unescapes it).
    assert "Note: A &lt;b&gt;re-upload&lt;/b&gt;" in html
    assert "Note: A <b>re-upload</b>" in _section(html, "privacy-pending-clips")
    credited_clips = _section(html, "privacy-credited-clips")
    assert "/viewer/privacy/credited-clips/remove-name?command=%21yeet" in credited_clips
    assert "Automatic shoutout" in _section(html, "privacy-broadcaster-entries")
    assert "Entrance sound" not in _section(html, "privacy-broadcaster-entries")


def test_export_is_a_json_download(client: TestClient, database: Database) -> None:
    database.upsert_user_profile(twitch_user_id=_VIEWER.id, email="me@example.com")

    response = client.get("/viewer/privacy/export")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.headers["content-disposition"] == 'attachment; filename="personal-data-viewer.json"'
    exported = response.json()
    assert exported["data"]["email"]["address"] == "me@example.com"
    assert "refresh" not in json.dumps(exported)


def test_delete_email(client: TestClient, database: Database) -> None:
    database.upsert_user_profile(twitch_user_id=_VIEWER.id, email="me@example.com")

    response = client.post("/viewer/privacy/email/delete")

    assert response.headers["location"].endswith("/viewer/privacy?message=email_deleted")
    assert database.get_user_profile(twitch_user_id=_VIEWER.id) is None
    again = client.post("/viewer/privacy/email/delete")
    assert again.headers["location"].endswith("?message=already_gone")
    assert "Email address deleted" in client.get(response.headers["location"]).text


def test_delete_notifications(client: TestClient, database: Database) -> None:
    database.add_notification(twitch_user_id=_VIEWER.id, message="Hello", sent_at=datetime.now(UTC))
    database.add_notification(twitch_user_id="8", message="Not yours", sent_at=datetime.now(UTC))

    client.post("/viewer/privacy/notifications/delete")

    assert database.get_notifications(twitch_user_id=_VIEWER.id) == []
    assert len(database.get_notifications(twitch_user_id="8")) == 1


def _add_redemption(database: Database, redemption_id: str, user_id: str) -> None:
    database.add_reward_redemption(
        RewardRedemption(
            id=redemption_id,
            twitch_reward_id="reward-1",
            reward_script_id=None,
            reward_title="Read my message",
            cost=500,
            user_id=user_id,
            user_login="viewer",
            user_display_name="Viewer",
            user_input="Hello!",
            redeemed_at=datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
            status="fulfilled",
        )
    )


def test_redemptions_are_listed_and_can_be_deleted(client: TestClient, database: Database) -> None:
    assert "No channel point redemptions are stored." in _section(
        client.get("/viewer/privacy").text, "privacy-redemptions"
    )
    _add_redemption(database, "mine", _VIEWER.id)
    _add_redemption(database, "not-mine", "8")

    section = _section(client.get("/viewer/privacy").text, "privacy-redemptions")
    assert "1 redemption of rewards that run a script" in " ".join(section.split())
    assert "deleted automatically after 30 days" in " ".join(section.split())

    response = client.post("/viewer/privacy/redemptions/delete")

    assert response.headers["location"].endswith("?message=redemptions_deleted")
    assert database.get_reward_redemptions_by_user(user_id=_VIEWER.id) == []
    assert len(database.get_reward_redemptions_by_user(user_id="8")) == 1
    again = client.post("/viewer/privacy/redemptions/delete")
    assert again.headers["location"].endswith("?message=already_gone")


def _add_twitch_event(database: Database, message_id: str, user_id: str) -> None:
    database.add_twitch_event(
        TwitchEventRecord(
            message_id=message_id,
            kind="follow",
            occurred_at=datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
            user_id=user_id,
            user_login="viewer",
            user_display_name="Viewer",
            raw_payload="{}",
        )
    )


def test_twitch_events_are_listed_and_can_be_deleted(
    client: TestClient, database: Database, app_state: _AppState
) -> None:
    assert "No Twitch events are stored." in _section(client.get("/viewer/privacy").text, "privacy-twitch-events")
    _add_twitch_event(database, "mine", _VIEWER.id)
    _add_twitch_event(database, "mine-too", _VIEWER.id)
    _add_twitch_event(database, "not-mine", "8")

    section = " ".join(_section(client.get("/viewer/privacy").text, "privacy-twitch-events").split())
    assert "2 events in the channel with your Twitch name" in section
    assert "deleted automatically after 30 days" in section
    version = app_state.twitch_event_changes.version

    response = client.post("/viewer/privacy/twitch-events/delete")

    assert response.headers["location"].endswith("?message=twitch_events_deleted")
    assert database.get_twitch_events_by_user(user_id=_VIEWER.id) == []
    assert len(database.get_twitch_events_by_user(user_id="8")) == 1
    assert app_state.twitch_event_changes.version == version + 1
    # The anonymous statistics stay.
    assert [statistic.count for statistic in database.get_twitch_event_daily_statistics()] == [3]
    again = client.post("/viewer/privacy/twitch-events/delete")
    assert again.headers["location"].endswith("?message=already_gone")


def _chat_in_a_live_stream(app_state: _AppState, *, messages: int, user_id: str = _VIEWER.id) -> None:
    """The viewer chats in a stream that is live (the counts are only in memory)."""
    activity: Final = app_state.chat_activity
    if activity.current_or_last_stream() is None:
        asyncio.run(
            activity.stream_started(
                StreamOnlineEvent(
                    message_id="online-1",
                    timestamp=datetime.now(UTC),
                    broadcaster=TwitchUser(user_id=_BROADCASTER_ID, login="the_broadcaster", display_name="B"),
                    stream_id="stream-1",
                    stream_type="live",
                    started_at=datetime.now(UTC),
                )
            )
        )
    for _ in range(messages):
        activity.count_message(Chatter(user_id=user_id, login="viewer", display_name="Viewer"))


def test_chat_activity_is_listed_and_can_be_deleted(
    client: TestClient, database: Database, app_state: _AppState
) -> None:
    assert "No chat message counts are stored." in _section(client.get("/viewer/privacy").text, "privacy-chat-activity")
    _chat_in_a_live_stream(app_state, messages=3)
    _chat_in_a_live_stream(app_state, messages=2, user_id="8")

    # The page shows the counts of the current stream up to now.
    section = " ".join(_section(client.get("/viewer/privacy").text, "privacy-chat-activity").split())
    assert "3 messages in 1 stream" in section
    assert "deleted automatically 30 days after your last message" in section
    assert "Your total of all streams: 3 messages in 1 stream" in section
    assert "deleted automatically 365 days after your last message" in section

    response = client.post("/viewer/privacy/chat-activity/delete")

    assert response.headers["location"].endswith("?message=chat_activity_deleted")
    assert database.get_twitch_chatter_counts_by_user(user_id=_VIEWER.id) == []
    assert database.get_chatter_total(platform="TWITCH", user_id=_VIEWER.id) is None
    assert app_state.chat_activity.chatter_total(ChatPlatform.TWITCH, _VIEWER.id) is None
    assert app_state.chat_activity.total_messages(ChatPlatform.TWITCH, "8") == 2
    assert [chatter.user.user_id for chatter in app_state.chat_activity.top_chatters(5)] == ["8"]
    # The anonymous total stays.
    stream = app_state.chat_activity.current_or_last_stream()
    assert stream is not None and stream.messages == 5
    again = client.post("/viewer/privacy/chat-activity/delete")
    assert again.headers["location"].endswith("?message=already_gone")


def test_the_export_has_the_chat_activity_up_to_now(client: TestClient, app_state: _AppState) -> None:
    _chat_in_a_live_stream(app_state, messages=2)

    exported = client.get("/viewer/privacy/export").json()

    assert [activity["messages"] for activity in exported["data"]["chat_activity"]] == [2]
    assert exported["data"]["chat_total"]["messages"] == 2
    assert exported["data"]["chat_total"]["streams"] == 1


def test_delete_pending_clip(client: TestClient, database: Database, clips: Path) -> None:
    clip_id = _add_pending_clip(database, clips)

    response = client.post(f"/viewer/privacy/pending-clips/{clip_id}/delete")

    assert response.headers["location"].endswith("?message=clip_deleted")
    assert database.get_pending_soundboard_clips_by_twitch_user_id(twitch_user_id=_VIEWER.id) == []
    assert not (clips / "boing.mp3").exists()


def test_remove_clip_credit_reloads_the_clips(client: TestClient, database: Database, app_state: _AppState) -> None:
    database.add_soundboard_command(
        name="yeet",
        filename="yeet.mp3",
        uploader_twitch_id="7",
        uploader_twitch_login="v",
        uploader_twitch_display_name="V",
    )

    response = client.post("/viewer/privacy/credited-clips/remove-name", params={"command": "!yeet"})

    assert response.headers["location"].endswith("?message=credit_removed")
    assert database.get_soundboard_commands_by_uploader(twitch_user_id=_VIEWER.id) == []
    assert [command.name for command in database.get_soundboard_commands()] == ["yeet"]
    assert app_state.reloads == 1


def test_deleting_a_broadcaster_entry_tells_the_broadcaster(client: TestClient, database: Database) -> None:
    database.add_automatic_shoutout(twitch_user_id=_VIEWER.id)

    response = client.post("/viewer/privacy/broadcaster-entries/automatic-shoutout/delete")

    assert response.headers["location"].endswith("?message=entry_deleted")
    assert database.get_automatic_shoutout_by_twitch_user_id(twitch_user_id=_VIEWER.id) is None
    [message] = _broadcaster_notifications(database)
    assert "Viewer (viewer, user ID 7) deleted the automatic shoutout you set up for them" in message
    assert "don't set it up again" in message


def _helpers_role(database: Database) -> int:
    role = database.add_role(
        key="Helpers", name="Helpers", description="", rule_source="users.hand_picked(user)", now=datetime.now(UTC)
    )
    assert role.id is not None
    return role.id


def test_leaving_a_hand_picked_role_tells_the_broadcaster(client: TestClient, database: Database) -> None:
    role_id = _helpers_role(database)
    database.add_role_member(
        role_id=role_id, platform="TWITCH", user_id=_VIEWER.id, user_name="Viewer", now=datetime.now(UTC)
    )

    response = client.post("/viewer/privacy/role-memberships/delete", params={"role_id": role_id, "platform": "twitch"})

    assert response.headers["location"].endswith("?message=role_membership_deleted")
    assert database.get_role_members() == []
    [message] = _broadcaster_notifications(database)
    assert (
        "The Twitch user Viewer (viewer, user ID 7) deleted their membership in the role Helpers you set up for them"
        in message
    )
    # Gone already: nobody is told again.
    response = client.post("/viewer/privacy/role-memberships/delete", params={"role_id": role_id, "platform": "twitch"})
    assert response.headers["location"].endswith("?message=already_gone")
    assert len(_broadcaster_notifications(database)) == 1


def test_a_discord_account_leaving_a_role_is_named_as_discord_user(
    client: TestClient, database: Database, logged_in: list[Viewer]
) -> None:
    discord = DiscordUserInfo(id="123456789012345678", username="disco", display_name="Disco")
    logged_in[0] = Viewer(logged_in_with=LoginPlatform.DISCORD, twitch=None, discord=discord)
    role_id = _helpers_role(database)
    database.add_role_member(
        role_id=role_id, platform="DISCORD", user_id=discord.id, user_name="Disco", now=datetime.now(UTC)
    )

    client.post("/viewer/privacy/role-memberships/delete", params={"role_id": role_id, "platform": "discord"})

    [message] = _broadcaster_notifications(database)
    assert (
        "The Discord user Disco (disco, user ID 123456789012345678) deleted their membership in the role Helpers"
        in (message)
    )


def test_delete_everything_tells_the_broadcaster_about_role_memberships(client: TestClient, database: Database) -> None:
    role_id = _helpers_role(database)
    database.add_role_member(
        role_id=role_id, platform="TWITCH", user_id=_VIEWER.id, user_name="Viewer", now=datetime.now(UTC)
    )
    database.add_automatic_shoutout(twitch_user_id=_VIEWER.id)

    client.post("/viewer/privacy/delete-everything", data={"confirm_login": "viewer"})

    assert database.get_role_members() == []
    [message] = _broadcaster_notifications(database)
    assert "including the automatic shoutout and their membership in the role Helpers you set up" in message


def test_the_broadcaster_isnt_told_about_their_own_entries(
    client: TestClient, database: Database, broadcaster_id: list[Optional[str]]
) -> None:
    broadcaster_id[0] = _VIEWER.id
    database.add_automatic_shoutout(twitch_user_id=_VIEWER.id)

    client.post("/viewer/privacy/broadcaster-entries/automatic-shoutout/delete")

    assert database.get_notifications(twitch_user_id=_VIEWER.id) == []


def test_unknown_broadcaster_entry_is_rejected(client: TestClient) -> None:
    assert client.post("/viewer/privacy/broadcaster-entries/bogus/delete").status_code == 422


def test_delete_everything(
    client: TestClient, database: Database, clips: Path, revoked: list[str], app_state: _AppState
) -> None:
    database.upsert_user_profile(twitch_user_id=_VIEWER.id, email="me@example.com")
    _add_pending_clip(database, clips)
    _chat_in_a_live_stream(app_state, messages=2)
    database.add_automatic_shoutout(twitch_user_id=_VIEWER.id)
    database.add_raid_event_action(
        twitch_user_id=_VIEWER.id, chat_message_to_send="Hi", soundboard_clip_to_play=None, should_shoutout=False
    )
    attributes: Final = app_state.user_attributes
    attributes.record_chat_message(
        ChatMessage(
            text="Hi",
            sender_name=_VIEWER.login,
            sender_chat=cast(Chat, None),
            meta_data=None,
            sender=ChatUser(ChatPlatform.TWITCH, _VIEWER.id, _VIEWER.login, _VIEWER.display_name),
            sender_facts=TwitchBadgeFacts(
                is_broadcaster=False,
                is_moderator=False,
                is_vip=False,
                is_subscriber=True,
                sub_tier=1,
                sub_months=4,
                is_founder=False,
            ),
        )
    )
    subject: Final = attributes.subject_of_account(Account(ChatPlatform.TWITCH, _VIEWER.id))
    assert attributes.sub_months(subject).value == 4

    response = client.post("/viewer/privacy/delete-everything", data={"confirm_login": " VIEWER "})

    assert response.status_code == 200
    assert "Your data has been deleted" in _section(response.text, "data-deleted")
    assert 'session=""' in response.headers["set-cookie"] or "Max-Age=0" in response.headers["set-cookie"]
    assert revoked == ["access"]
    assert database.get_twitch_token_set(user_id=_VIEWER.id) is None
    data = personal_data.collect_personal_data(
        database, Viewer(logged_in_with=LoginPlatform.TWITCH, twitch=_VIEWER, discord=None)
    )
    assert data.email is None and data.pending_clips == [] and data.broadcaster_entries == []
    assert app_state.chat_activity.top_chatters(5) == []
    assert app_state.chat_activity.chatter_total(ChatPlatform.TWITCH, _VIEWER.id) is None
    # What was kept in memory from Twitch is forgotten.
    assert not attributes.sub_months(subject).is_available
    assert app_state.reloads == 1
    [message] = _broadcaster_notifications(database)
    assert "deleted all of their data, including the automatic shoutout and the raid reaction" in message
    assert "don't set them up again" in message


def test_delete_everything_without_broadcaster_entries_tells_nobody(client: TestClient, database: Database) -> None:
    client.post("/viewer/privacy/delete-everything", data={"confirm_login": " VIEWER "})

    assert _broadcaster_notifications(database) == []


def test_delete_everything_needs_the_twitch_name(client: TestClient, database: Database, revoked: list[str]) -> None:
    database.upsert_user_profile(twitch_user_id=_VIEWER.id, email="me@example.com")

    for typed in ({}, {"confirm_login": ""}, {"confirm_login": "someone"}):
        response = client.post("/viewer/privacy/delete-everything", data=typed)

        assert response.status_code == 303
        assert response.headers["location"].endswith("?message=not_confirmed")
    assert database.get_user_profile(twitch_user_id=_VIEWER.id) is not None
    assert database.get_twitch_token_set(user_id=_VIEWER.id) is not None
    assert revoked == []
    assert "Nothing was deleted" in _text(client.get("/viewer/privacy?message=not_confirmed").text)


def test_page_shows_dates(client: TestClient, database: Database, clips: Path) -> None:
    _add_pending_clip(database, clips)
    database.add_notification(twitch_user_id=_VIEWER.id, message="Old", sent_at=datetime(2026, 1, 2, 12, tzinfo=UTC))
    database.add_notification(twitch_user_id=_VIEWER.id, message="New", sent_at=datetime(2026, 3, 4, 12, tzinfo=UTC))

    html = _text(client.get("/viewer/privacy").text)

    assert "from Jan 2, 2026 to Mar 4, 2026." in _section(html, "privacy-notifications")
    assert "Uploaded " in _section(html, "privacy-pending-clips")
    assert "the broadcaster gets a notification with your Twitch name" in _section(html, "privacy-not-listed")


_DISCORD: Final = DiscordUserInfo(id="900", username="viewer_dc", display_name="Viewer on Discord")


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


def _log_in_with_discord(database: Database, logged_in: list[Viewer], *, linked: bool) -> None:
    database.add_or_update_discord_login(
        discord_user_id=_DISCORD.id,
        username=_DISCORD.username,
        display_name=_DISCORD.display_name,
        logged_in_at=datetime.now(UTC),
    )
    logged_in[0] = Viewer(logged_in_with=LoginPlatform.DISCORD, twitch=_VIEWER if linked else None, discord=_DISCORD)


def test_discord_only_page(client: TestClient, database: Database, logged_in: list[Viewer]) -> None:
    _log_in_with_discord(database, logged_in, linked=False)

    html = _text(client.get("/viewer/privacy").text)

    accounts = _section(html, "privacy-accounts")
    assert "Viewer on Discord" in accounts and "You're logged in with it" in accounts
    assert "?link=1" not in accounts and 'href="/viewer/accounts"' in accounts
    assert "These belong to a Twitch account" in _section(html, "privacy-no-twitch")
    assert 'data-testid="privacy-email"' not in html
    # The Twitch features aren't in the navigation.
    assert "/viewer/notifications" not in html


def test_twitch_features_need_a_twitch_account(client: TestClient, database: Database, logged_in: list[Viewer]) -> None:
    _log_in_with_discord(database, logged_in, linked=False)

    assert client.post("/viewer/privacy/notifications/delete").status_code == 401
    assert client.get("/viewer/").headers["location"].endswith("/viewer/privacy")


def test_linked_discord_login_shows_the_twitch_data(
    client: TestClient, database: Database, logged_in: list[Viewer]
) -> None:
    database.upsert_user_profile(twitch_user_id=_VIEWER.id, email="me@example.com")
    _link(database)
    _log_in_with_discord(database, logged_in, linked=True)

    html = _text(client.get("/viewer/privacy").text)

    assert "Connected to your Twitch account" not in _section(html, "privacy-accounts")
    assert "Connected to your Discord account" in _section(html, "privacy-accounts")
    assert "me@example.com" in _section(html, "privacy-email")
    assert 'data-confirm-text="viewer_dc"' in html


def test_delete_everything_covers_both_linked_accounts(
    client: TestClient, database: Database, logged_in: list[Viewer], revoked: list[str]
) -> None:
    database.upsert_user_profile(twitch_user_id=_VIEWER.id, email="me@example.com")
    _link(database)
    _log_in_with_discord(database, logged_in, linked=True)

    response = client.post("/viewer/privacy/delete-everything", data={"confirm_login": "viewer_dc"})

    assert response.status_code == 200
    assert database.get_account_link(twitch_user_id=_VIEWER.id) is None
    assert database.get_discord_login(discord_user_id=_DISCORD.id) is None
    assert database.get_user_profile(twitch_user_id=_VIEWER.id) is None
    # The Twitch login (on another device) ends, too.
    assert database.get_twitch_token_set(user_id=_VIEWER.id) is None
    assert revoked == ["access"]


def _add_quote(database: Database, *, platform: str, user_id: str, text: str, creator_id: str = "8") -> int:
    from chatbot2k.database.tables import Quote

    quote: Final = database.add_quote(
        Quote(
            status="approved",
            chat_platform=platform,
            quoted_platform=platform,
            quoted_user_id=user_id,
            quoted_login="viewer",
            quoted_display_name="Viewer",
            creator_platform=platform,
            creator_user_id=creator_id,
            creator_login="someone",
            creator_display_name="Someone",
            original_text=text,
            created_at=datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
        )
    )
    assert quote.id is not None
    return quote.id


def test_quotes_are_listed_escaped_and_deletable(client: TestClient, database: Database) -> None:
    quote_id: Final = _add_quote(database, platform="twitch", user_id=_VIEWER.id, text="<script>x</script> wow")
    _add_quote(database, platform="twitch", user_id="8", text="by someone else", creator_id=_VIEWER.id)

    page: Final = client.get("/viewer/privacy").text

    assert "&lt;script&gt;x&lt;/script&gt; wow" in page
    quotes: Final = _section(page, "privacy-quotes")
    assert f"#{quote_id}" in quotes and "by someone else" not in quotes
    assert "You created 1 quote (#2)" in " ".join(quotes.split())
    response: Final = client.post(f"/viewer/privacy/quotes/{quote_id}/delete")
    assert response.status_code == 303 and "quote_deleted" in response.headers["location"]
    assert database.get_quote(id_=quote_id) is None
    # Not someone else's quote.
    assert "already_gone" in client.post("/viewer/privacy/quotes/2/delete").headers["location"]
    assert database.get_quote(id_=2) is not None


def test_a_discord_only_viewer_sees_and_deletes_their_quotes(
    client: TestClient, database: Database, logged_in: list[Viewer]
) -> None:
    _log_in_with_discord(database, logged_in, linked=False)
    quote_id: Final = _add_quote(database, platform="discord", user_id=_DISCORD.id, text="said on discord")

    assert "said on discord" in _section(client.get("/viewer/privacy").text, "privacy-quotes")
    client.post(f"/viewer/privacy/quotes/{quote_id}/delete")

    assert database.get_quote(id_=quote_id) is None


# --- Values of per-user stores of scripts (#521) ---


def _add_points(app_state: _AppState) -> CompiledScript:
    """A script `test` with a per-user store, in which the viewer and someone else have points (not saved yet)."""
    with Session(app_state.database._engine) as session:  # type: ignore[reportPrivateUsage]
        session.add(Script(name="test", source_code="", script_json="{}"))
        session.commit()
    compiled: Final = compiled_script("store points: per User Int = 0;\nfunction main() {}")
    stores: Final = app_state.live_stores.for_script(compiled)
    stores.set("points", user_value(Platform.TWITCH, _VIEWER.id, _VIEWER.login, "<b>Viewer</b>"), 42)
    stores.set("points", user_value(Platform.TWITCH, "8", "other", "Other"), 7)
    return compiled


def test_store_values_are_listed_and_deletable(client: TestClient, app_state: _AppState) -> None:
    compiled: Final = _add_points(app_state)

    page: Final = client.get("/viewer/privacy").text
    values: Final = _section(page, "privacy-store-values")

    assert "&lt;b&gt;Viewer&lt;/b&gt;" in page
    assert "test.points</span>: 42" in values and "<b>Viewer</b> on Twitch" in values
    assert ": 7" not in values
    url: Final = "/viewer/privacy/store-values/delete?script=test&store=points&platform=twitch"
    response: Final = client.post(url)
    assert response.status_code == 303 and "store_value_deleted" in response.headers["location"]
    stores: Final = app_state.live_stores.for_script(compiled)
    assert stores.get("points", user_value(Platform.TWITCH, _VIEWER.id, "", "")) == 0  # Also forgotten in memory.
    assert stores.get("points", user_value(Platform.TWITCH, "8", "", "")) == 7
    assert "already_gone" in client.post(url).headers["location"]
    assert "No script values of you are stored." in client.get("/viewer/privacy").text


def test_delete_everything_deletes_the_store_values(
    client: TestClient, app_state: _AppState, revoked: list[str]
) -> None:
    compiled: Final = _add_points(app_state)

    client.post("/viewer/privacy/delete-everything", data={"confirm_login": _VIEWER.login})

    app_state.live_stores.flush()
    rows: Final = app_state.database.get_user_store_values(script_name="test", store_name="points")
    assert [row.user_id for row in rows] == ["8"]
    stores: Final = app_state.live_stores.for_script(compiled)
    assert stores.get("points", user_value(Platform.TWITCH, _VIEWER.id, "", "")) == 0
