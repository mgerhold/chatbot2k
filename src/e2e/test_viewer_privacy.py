"""End-to-end tests for the viewer's privacy page (/viewer/privacy)."""

import json
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import Final

from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.database.engine import ChatterTotalIncrement
from chatbot2k.database.tables import RewardRedemption
from chatbot2k.database.tables import TwitchChatterCount
from chatbot2k.types.user_info import DiscordUserInfo
from chatbot2k.types.user_info import LoginPlatform
from chatbot2k.types.user_info import Viewer
from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.server import BROADCASTER
from e2e.server import E2EAppState


def test_shows_the_data_and_downloads_it(page: Page, data: E2EData, tmp_path: Path) -> None:
    data.database.upsert_user_profile(twitch_user_id=BROADCASTER.id, email="me@example.com")
    data.add_notification("Your clip “!bonk” has been approved!")
    data.add_pending_clip("boing", own=True)
    data.database.add_automatic_shoutout(twitch_user_id=BROADCASTER.id)
    page.goto("/viewer/privacy")

    expect(page.get_by_role("heading", name="Privacy", exact=True)).to_be_visible()
    expect(page.get_by_test_id("privacy-email")).to_contain_text("me@example.com")
    expect(page.get_by_test_id("privacy-notifications")).to_contain_text("1 notification,")
    expect(page.get_by_test_id("privacy-pending-clips")).to_contain_text("!boing")
    expect(page.get_by_test_id("privacy-broadcaster-entries")).to_contain_text("Automatic shoutout")
    expect(page.get_by_role("link", name="Privacy").first).to_have_attribute("aria-current", "page")
    assert_accessible(page)

    with page.expect_download() as download_info:
        page.get_by_role("link", name="Download as JSON").click()
    download = download_info.value
    assert download.suggested_filename == f"personal-data-{BROADCASTER.login}.json"
    target = tmp_path / download.suggested_filename
    download.save_as(target)
    exported = json.loads(target.read_text())
    assert exported["data"]["email"]["address"] == "me@example.com"
    assert [clip["command"] for clip in exported["data"]["pending_clips"]] == ["!boing"]


def test_delete_one_entry(page: Page, data: E2EData) -> None:
    data.add_pending_clip("boing", own=True)
    data.add_pending_clip("gong", own=True)
    page.goto("/viewer/privacy")
    clips = page.get_by_test_id("privacy-pending-clips")

    clips.get_by_role("button", name="Delete").first.click()
    dialog = page.get_by_role("dialog", name="Delete !boing?")
    expect(dialog).to_be_visible()
    assert_accessible(page)
    dialog.get_by_role("button", name="Delete").click()

    expect(page.get_by_test_id("privacy-notice")).to_contain_text("Clip suggestion deleted")
    expect(clips).not_to_contain_text("!boing")
    expect(clips).to_contain_text("!gong")


def test_delete_a_quote(page: Page, data: E2EData) -> None:
    quote_id = data.add_quote("I <b>never</b> said that", own=True)
    data.add_quote("someone else's words")
    page.goto("/viewer/privacy")
    quotes = page.get_by_test_id("privacy-quotes")
    expect(quotes).to_contain_text(f"#{quote_id} “I <b>never</b> said that”")
    expect(quotes).not_to_contain_text("someone else's words")

    quotes.get_by_role("button", name="Delete").click()
    dialog = page.get_by_role("dialog", name=f"Delete quote #{quote_id}?")
    expect(dialog).to_be_visible()
    assert_accessible(page)
    dialog.get_by_role("button", name="Delete").click()

    expect(page.get_by_test_id("privacy-notice")).to_contain_text("Quote deleted")
    expect(quotes).to_contain_text("No quotes of you are stored.")


def test_delete_redemptions(page: Page, data: E2EData) -> None:
    data.database.add_reward_redemption(
        RewardRedemption(
            id="redemption-1",
            twitch_reward_id="reward-1",
            reward_script_id=None,
            reward_title="Read my message",
            cost=500,
            user_id=BROADCASTER.id,
            user_login=BROADCASTER.login,
            user_display_name=BROADCASTER.display_name,
            user_input="Hello!",
            redeemed_at=datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
            status="fulfilled",
        )
    )
    page.goto("/viewer/privacy")
    redemptions = page.get_by_test_id("privacy-redemptions")
    expect(redemptions).to_contain_text("1 redemption of rewards that run a script")

    redemptions.get_by_role("button", name="Delete all").click()
    dialog = page.get_by_role("dialog", name="Delete your redemptions?")
    expect(dialog).to_be_visible()
    assert_accessible(page)
    dialog.get_by_role("button", name="Delete all").click()

    expect(page.get_by_test_id("privacy-notice")).to_contain_text("Channel point redemptions deleted")
    expect(redemptions).to_contain_text("No channel point redemptions are stored.")


def test_delete_chat_activity(page: Page, data: E2EData) -> None:
    stream = data.database.start_twitch_stream(
        twitch_stream_id="stream-1", started_at=datetime(2026, 12, 20, 18, 0, tzinfo=UTC)
    )
    assert stream.id is not None
    data.database.end_twitch_stream(stream.id, ended_at=datetime(2026, 12, 20, 21, 0, tzinfo=UTC))
    data.database.save_twitch_stream_chat_activity(
        stream.id,
        message_count=12,
        last_message_at=datetime(2026, 12, 20, 20, 0, tzinfo=UTC),
        chatters=[
            TwitchChatterCount(
                stream_id=stream.id,
                user_id=BROADCASTER.id,
                user_login=BROADCASTER.login,
                user_display_name=BROADCASTER.display_name,
                message_count=7,
                last_message_at=datetime(2026, 12, 20, 20, 0, tzinfo=UTC),
            )
        ],
        totals=[
            ChatterTotalIncrement(
                platform="TWITCH",
                user_id=BROADCASTER.id,
                user_login=BROADCASTER.login,
                user_display_name=BROADCASTER.display_name,
                messages=40,
                streams=6,
                first_message_at=datetime(2026, 11, 1, 18, 0, tzinfo=UTC),
                last_message_at=datetime(2026, 12, 20, 20, 0, tzinfo=UTC),
            )
        ],
    )
    page.goto("/viewer/privacy")
    chat_activity = page.get_by_test_id("privacy-chat-activity")
    expect(chat_activity).to_contain_text("7 messages in 1 stream")
    expect(page.get_by_test_id("privacy-chat-total")).to_contain_text(
        "Your total of all streams: 40 messages in 6 streams"
    )

    chat_activity.get_by_role("button", name="Delete all").click()
    dialog = page.get_by_role("dialog", name="Delete your chat message counts?")
    expect(dialog).to_be_visible()
    assert_accessible(page)
    dialog.get_by_role("button", name="Delete all").click()

    expect(page.get_by_test_id("privacy-notice")).to_contain_text("Chat message counts deleted")
    expect(chat_activity).to_contain_text("No chat message counts are stored.")
    latest = data.database.get_latest_twitch_stream()
    assert latest is not None and latest.message_count == 12
    assert data.database.get_chatter_total(platform="TWITCH", user_id=BROADCASTER.id) is None


def test_remove_name_from_an_approved_clip(page: Page, data: E2EData) -> None:
    data.database.add_soundboard_command(
        name="yeet",
        filename="yeet.wav",
        uploader_twitch_id=BROADCASTER.id,
        uploader_twitch_login=BROADCASTER.login,
        uploader_twitch_display_name=BROADCASTER.display_name,
    )
    page.goto("/viewer/privacy")
    section = page.get_by_test_id("privacy-credited-clips")

    section.get_by_role("button", name="Remove name").click()
    page.get_by_role("dialog", name="Remove your name from !yeet?").get_by_role("button", name="Remove name").click()

    expect(page.get_by_test_id("privacy-notice")).to_contain_text("Name removed")
    expect(section).to_contain_text("No approved clip shows your name.")
    assert [command.name for command in data.database.get_soundboard_commands()] == ["yeet"]


def test_delete_everything(page: Page, data: E2EData) -> None:
    data.database.upsert_user_profile(twitch_user_id=BROADCASTER.id, email="me@example.com")
    data.add_notification("Hello")
    data.add_pending_clip("boing", own=True)
    data.add_entrance_sound(BROADCASTER.id)
    page.goto("/viewer/privacy")

    page.get_by_role("button", name="Delete everything").click()
    dialog = page.get_by_role("dialog", name="Delete everything?")
    expect(dialog).to_be_visible()
    confirm = dialog.get_by_role("button", name="Delete everything")
    expect(confirm).to_be_disabled()
    assert_accessible(page)

    name = dialog.get_by_label(f"Type {BROADCASTER.login} to confirm")
    name.fill("someone else")
    expect(confirm).to_be_disabled()
    name.fill(BROADCASTER.login.upper())
    expect(confirm).to_be_enabled()
    confirm.click()

    expect(page.get_by_role("heading", name="Your data has been deleted")).to_be_visible()
    assert_accessible(page)
    assert data.database.get_user_profile(twitch_user_id=BROADCASTER.id) is None
    assert data.database.get_notifications(twitch_user_id=BROADCASTER.id) == []
    assert data.database.get_pending_soundboard_clips_by_twitch_user_id(twitch_user_id=BROADCASTER.id) == []
    assert data.database.get_entrance_sound_by_twitch_user_id(twitch_user_id=BROADCASTER.id) is None


def test_delete_everything_dialog_starts_over_when_reopened(page: Page, data: E2EData) -> None:
    page.goto("/viewer/privacy")
    page.get_by_role("button", name="Delete everything").click()
    dialog = page.get_by_role("dialog", name="Delete everything?")
    dialog.get_by_label(f"Type {BROADCASTER.login} to confirm").fill(BROADCASTER.login)
    expect(dialog.get_by_role("button", name="Delete everything")).to_be_enabled()

    dialog.get_by_role("button", name="Cancel").click()
    page.get_by_role("button", name="Delete everything").click()

    expect(dialog.get_by_label(f"Type {BROADCASTER.login} to confirm")).to_have_value("")
    expect(dialog.get_by_role("button", name="Delete everything")).to_be_disabled()


_DISCORD: Final = DiscordUserInfo(id="900", username="streamer_dc", display_name="Streamer on Discord")


def _link(data: E2EData) -> None:
    data.database.add_account_link(
        twitch_user_id=BROADCASTER.id,
        twitch_login=BROADCASTER.login,
        twitch_display_name=BROADCASTER.display_name,
        discord_user_id=_DISCORD.id,
        discord_username=_DISCORD.username,
        discord_display_name=_DISCORD.display_name,
        linked_at=datetime.now(UTC),
    )


def _sign_in_with_discord(e2e_state: E2EAppState, data: E2EData, *, linked: bool) -> None:
    data.database.add_or_update_discord_login(
        discord_user_id=_DISCORD.id,
        username=_DISCORD.username,
        display_name=_DISCORD.display_name,
        logged_in_at=datetime.now(UTC),
    )
    e2e_state.viewer = Viewer(
        logged_in_with=LoginPlatform.DISCORD, twitch=BROADCASTER if linked else None, discord=_DISCORD
    )


def test_discord_login_without_twitch_account(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    _sign_in_with_discord(e2e_state, data, linked=False)
    page.goto("/viewer/privacy")

    accounts = page.get_by_test_id("privacy-accounts")
    expect(accounts.get_by_test_id("account-discord")).to_contain_text("Streamer on Discord")
    expect(accounts.get_by_role("link", name="Manage connected accounts")).to_have_attribute("href", "/viewer/accounts")
    expect(page.get_by_test_id("privacy-no-twitch")).to_be_visible()
    expect(page.get_by_test_id("privacy-email")).to_have_count(0)
    expect(page.get_by_role("link", name="Suggest clips")).to_have_count(0)
    expect(page.get_by_test_id("notification-bell")).to_have_count(0)
    assert_accessible(page)

    page.get_by_role("button", name="Delete everything").click()
    dialog = page.get_by_role("dialog", name="Delete everything?")
    dialog.get_by_label(f"Type {_DISCORD.username} to confirm").fill(_DISCORD.username)
    dialog.get_by_role("button", name="Delete everything").click()

    expect(page.get_by_role("heading", name="Your data has been deleted")).to_be_visible()
    assert data.database.get_discord_login(discord_user_id=_DISCORD.id) is None


def test_linked_discord_login_shows_the_twitch_data(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    data.database.upsert_user_profile(twitch_user_id=BROADCASTER.id, email="me@example.com")
    _link(data)
    _sign_in_with_discord(e2e_state, data, linked=True)
    page.goto("/viewer/privacy")

    expect(page.get_by_test_id("account-twitch")).to_contain_text("Connected to your Discord account")
    expect(page.get_by_test_id("privacy-email")).to_contain_text("me@example.com")
    expect(page.get_by_role("link", name="Suggest clips").first).to_be_visible()
    assert_accessible(page)
