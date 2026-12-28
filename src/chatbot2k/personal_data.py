"""Everything the bot stores about a user: collected, exported and deleted by the privacy page (/viewer/privacy).

When a table gets a column with data about a user, add it to `PERSONAL_DATA_COLUMNS` and handle it in
`collect_personal_data` and `delete_personal_data`, or add it to `NOT_PERSONAL_DATA_COLUMNS` with the reason.
A test (test_personal_data.py) fails for every column that looks like user data and is in neither of them.
"""

import logging
from datetime import UTC
from datetime import datetime
from enum import StrEnum
from typing import Final
from typing import Optional
from typing import final

from pydantic import BaseModel
from pydantic import ConfigDict

from chatbot2k.chat_activity import CHAT_ACTIVITY_RETENTION_DAYS
from chatbot2k.chat_activity import CHAT_TOTALS_RETENTION_DAYS
from chatbot2k.constants import SOUNDBOARD_FILES_DIRECTORY
from chatbot2k.database.engine import Database
from chatbot2k.database.tables import TwitchEventScriptRun
from chatbot2k.event_log import EVENT_RETENTION_DAYS
from chatbot2k.moderator_activity import MODERATOR_ACTIVITY_RETENTION_DAYS
from chatbot2k.redemptions import REDEMPTION_RETENTION_DAYS
from chatbot2k.types.chat_platform import ChatPlatform
from chatbot2k.types.user_info import DiscordUserInfo
from chatbot2k.types.user_info import Viewer

logger: Final = logging.getLogger(__name__)

# "table.column" of every column that holds data about a user, and is shown, exported and deleted here.
PERSONAL_DATA_COLUMNS: Final = frozenset(
    {
        "twitchtokenset.user_id",
        "userprofile.twitch_user_id",
        "userprofile.email",
        "userprofile.email_is_verified",
        "emailverificationtoken.twitch_user_id",
        "notification.twitch_user_id",
        "pendingsoundboardclip.uploader_twitch_id",
        "pendingsoundboardclip.uploader_twitch_login",
        "pendingsoundboardclip.uploader_twitch_display_name",
        "pendingsoundboardclip.may_persist_uploader_info",
        "pendingsoundboardclip.note",
        "soundboardcommand.uploader_twitch_id",
        "soundboardcommand.uploader_twitch_login",
        "soundboardcommand.uploader_twitch_display_name",
        "entrancesound.twitch_user_id",
        "automaticshoutout.twitch_user_id",
        "raideventaction.twitch_user_id",
        "livenotificationchannel.broadcaster_id",
        "discordlogin.discord_user_id",
        "discordlogin.username",
        "discordlogin.display_name",
        "accountlink.twitch_user_id",
        "accountlink.twitch_login",
        "accountlink.twitch_display_name",
        "accountlink.discord_user_id",
        "accountlink.discord_username",
        "accountlink.discord_display_name",
        "rewardredemption.user_id",
        "rewardredemption.user_login",
        "rewardredemption.user_display_name",
        "rewardredemption.user_input",
        "rewardredemption.review_text",
        "twitcheventrecord.user_id",
        "twitcheventrecord.user_login",
        "twitcheventrecord.user_display_name",
        "twitcheventrecord.user_message",
        "twitcheventrecord.raw_payload",
        "twitchchattercount.user_id",
        "twitchchattercount.user_login",
        "twitchchattercount.user_display_name",
        "chattertotal.user_id",
        "chattertotal.user_login",
        "chattertotal.user_display_name",
        "quote.quoted_platform",
        "quote.quoted_user_id",
        "quote.quoted_login",
        "quote.quoted_display_name",
        "quote.original_text",
        "quote.edited_text",
        "quote.creator_platform",
        "quote.creator_user_id",
        "quote.creator_login",
        "quote.creator_display_name",
        "userstorevalue.user_id",
        "userstorevalue.login",
        "userstorevalue.display_name",
        "rolemember.user_id",
    }
)

# Columns that look like user data, but aren't, with the reason.
_CHANNEL_CONNECTION_REASON: Final = (
    "The broadcaster's own channel, connected to the bot in the admin area (Twitch Channel), where the broadcaster "
    + "can disconnect it, which deletes it."
)
_MODERATOR_ACTIVITY_REASON: Final = (
    "What a moderator did in their role (e.g. approving a clip), so the broadcaster and the other moderators see who "
    + f"did what. Kept for {MODERATOR_ACTIVITY_RETENTION_DAYS} days, also after the moderator deletes their data (see "
    + "`KEPT_AFTER_DELETION`)."
)
NOT_PERSONAL_DATA_COLUMNS: Final[dict[str, str]] = {
    "twitchchannelconnection.twitch_user_id": _CHANNEL_CONNECTION_REASON,
    "twitchchannelconnection.twitch_login": _CHANNEL_CONNECTION_REASON,
    "moderatoractivity.moderator_twitch_user_id": _MODERATOR_ACTIVITY_REASON,
    "quote.decided_by": (
        "The name of the moderator who approved or rejected a quote, in their role. Kept with the quote, also after "
        + "the moderator deletes their data (see `KEPT_AFTER_DELETION`)."
    ),
}

# Data about a user that is deliberately kept after "Delete everything", with the reason. Shown on the privacy page.
KEPT_AFTER_DELETION: Final = (
    "When you delete something the broadcaster set up for you, the broadcaster gets a notification with your Twitch "
    + "name and user ID, so they know not to set it up again. It stays in the broadcaster's notifications.",
    "If you are a moderator: what you did in the moderator area or with the moderator chat commands (e.g. approving a "
    + "clip) is shown there with your Twitch name, so everyone sees who did what. It is deleted automatically after "
    + f"{MODERATOR_ACTIVITY_RETENTION_DAYS} days.",
    "If you are a moderator: your name stays on the quotes you approved or rejected, as long as the quotes exist.",
    "Quotes you created stay (they are what someone else said), but without your name and user ID.",
)

_NOTES: Final = (
    "Twitch login tokens aren't part of this export because they are secrets. They are deleted when you log out.",
    "Discord login tokens aren't stored: they are revoked right after you log in with Discord.",
    "Uploaded clip files aren't part of this export, only their file names.",
    "The texts of chat messages aren't stored (except quoted ones), only how many you sent in the channel's Twitch "
    + "chat per stream. These "
    + f"counts are deleted automatically {CHAT_ACTIVITY_RETENTION_DAYS} days after your last message in the stream. "
    + "The total of all viewers' messages per stream is kept, without names or IDs. Your total of all streams (how "
    + "many messages, in how many streams) is deleted automatically "
    + f"{CHAT_TOTALS_RETENTION_DAYS} days after your last message.",
    "The server log records the Twitch or Discord user ID of every login.",
    "To check who may use what, the bot asks Twitch and Discord about you (e.g. whether you follow or subscribe, "
    + "your Discord roles) and keeps the answers in memory for up to a day. They are never stored, so they aren't "
    + "part of this export, and they are forgotten when you delete everything.",
    "Custom commands can store values that mention your name. Ask the broadcaster if you want them removed.",
    f"Channel point redemptions are deleted automatically after {REDEMPTION_RETENTION_DAYS} days.",
    f"Twitch events (e.g. follows, subs, cheers and raids) are deleted automatically after {EVENT_RETENTION_DAYS} "
    + "days. Anonymous daily statistics (how many there were) are kept, without names or IDs.",
    "Quotes you created only list their IDs here: their texts are what someone else said.",
    *KEPT_AFTER_DELETION,
)


@final
class BroadcasterEntry(StrEnum):
    """Something the broadcaster set up for a user. The broadcaster is notified when the user deletes it."""

    ENTRANCE_SOUND = "entrance-sound"
    AUTOMATIC_SHOUTOUT = "automatic-shoutout"
    RAID_ACTION = "raid-action"
    LIVE_NOTIFICATION = "live-notification"

    @property
    def description(self) -> str:
        """How the entry is called in a sentence, e.g. "the entrance sound"."""
        match self:
            case BroadcasterEntry.ENTRANCE_SOUND:
                return "the entrance sound"
            case BroadcasterEntry.AUTOMATIC_SHOUTOUT:
                return "the automatic shoutout"
            case BroadcasterEntry.RAID_ACTION:
                return "the raid reaction"
            case BroadcasterEntry.LIVE_NOTIFICATION:
                return "the live notification"


@final
class TwitchAccountData(BaseModel):
    model_config = ConfigDict(frozen=True)

    user_id: str
    login: str
    display_name: str
    # Until when the stored login tokens are valid; `None` if there are none (e.g. logged in with Discord).
    login_expires_at: Optional[datetime]


@final
class DiscordAccountData(BaseModel):
    model_config = ConfigDict(frozen=True)

    user_id: str
    username: str
    display_name: str
    # When they last logged in with Discord; `None` if they aren't logged in with it.
    logged_in_at: Optional[datetime]


@final
class AccountLinkData(BaseModel):
    model_config = ConfigDict(frozen=True)

    linked_at: datetime


@final
class EmailData(BaseModel):
    model_config = ConfigDict(frozen=True)

    address: str
    is_verified: bool
    open_verification_links: int


@final
class NotificationData(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: int
    sent_at: datetime
    message: str
    has_been_read: bool


@final
class PendingClipData(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: int
    command: str
    filename: str
    name_visible: bool
    # The uploader's note for the reviewer (#125).
    note: Optional[str] = None
    # The clip file's last change, as the upload time (`None` if the file is missing).
    uploaded_at: Optional[datetime]


@final
class CreditedClipData(BaseModel):
    model_config = ConfigDict(frozen=True)

    command: str
    uploaded_at: Optional[datetime]


@final
class EntranceSoundData(BaseModel):
    model_config = ConfigDict(frozen=True)

    filename: str
    uploaded_at: Optional[datetime]


@final
class RaidActionData(BaseModel):
    model_config = ConfigDict(frozen=True)

    chat_message: Optional[str]
    soundboard_clip: Optional[str]
    shoutout: bool


@final
class LiveNotificationData(BaseModel):
    model_config = ConfigDict(frozen=True)

    target_channel: str
    text_template: str


@final
class RedemptionData(BaseModel):
    """A channel point redemption of a reward that runs a script."""

    model_config = ConfigDict(frozen=True)

    reward: str
    text: str
    redeemed_at: datetime
    # "running", "held" (waiting for a moderator), "fulfilled" or "refunded".
    outcome: str
    refund_reason: Optional[str]
    # The text a moderator was asked about (the viewer's text, or one the reward script made of it), and what they
    # decided ("allowed", "refused" or "timeout").
    reviewed_text: Optional[str] = None
    review_decision: Optional[str] = None


@final
class EventScriptRunData(BaseModel):
    """What an event script did for a Twitch event the user caused."""

    model_config = ConfigDict(frozen=True)

    script: str
    started_at: datetime
    # When the broadcaster replayed the event, if this run was part of a replay (#418).
    replayed_at: Optional[datetime] = None
    # What the script printed, or why it failed.
    output: Optional[str]
    error: Optional[str]


@final
class TwitchEventData(BaseModel):
    """A Twitch event the user caused in the broadcaster's channel (e.g. a follow, a sub, a cheer or a raid)."""

    model_config = ConfigDict(frozen=True)

    kind: str
    occurred_at: datetime
    tier: Optional[int]
    months: Optional[int]
    gift_total: Optional[int]
    bits: Optional[int]
    viewers: Optional[int]
    message: Optional[str]
    # The notification as Twitch sent it (JSON).
    raw_payload: str
    # What the event scripts did with it.
    outcome: Optional[str]
    script_runs: list[EventScriptRunData] = []


@final
class ChatActivityData(BaseModel):
    """How many messages the user sent in the Twitch chat during a stream of the channel (#366)."""

    model_config = ConfigDict(frozen=True)

    stream_started_at: datetime
    # `None` while the stream is live.
    stream_ended_at: Optional[datetime]
    messages: int
    last_message_at: datetime
    # The user's names as of their last message in the stream.
    login: str
    display_name: str


@final
class ChatTotalData(BaseModel):
    """How many messages the user sent in the Twitch chat during all streams of the channel together (#593)."""

    model_config = ConfigDict(frozen=True)

    messages: int
    streams: int
    first_message_at: datetime
    last_message_at: datetime
    # The user's names as of their last message.
    login: str
    display_name: str


@final
class QuoteData(BaseModel):
    """A quote of something the user said (#282)."""

    model_config = ConfigDict(frozen=True)

    id: int
    # "pending", "approved" or "rejected".
    status: str
    text: str
    # As a moderator corrected it, if they did.
    edited_text: Optional[str]
    created_at: datetime
    # The user's account the quote is of ("twitch" or "discord"), and their names then.
    platform: str
    login: str
    display_name: str
    # The ID of the quoted chat message, if it was quoted by replying to it.
    message_id: Optional[str]
    # Hidden while the user is banned from the Twitch channel.
    hidden_while_banned: bool


@final
class CreatedQuoteData(BaseModel):
    """A quote the user created (of what someone else said, so only the quote's ID and when)."""

    model_config = ConfigDict(frozen=True)

    id: int
    status: str
    created_at: datetime
    # The user's account they created it with ("twitch" or "discord"), and their names then.
    platform: str
    login: Optional[str]
    display_name: Optional[str]


@final
class StoreValueData(BaseModel):
    """A value a script keeps for the user (a per-user store of a script, e.g. points)."""

    model_config = ConfigDict(frozen=True)

    script: str
    store: str
    # The user's account it belongs to ("twitch" or "discord"), and their names when it was last changed.
    platform: str
    login: str
    display_name: str
    # The value as JSON.
    value: str


@final
class RoleMembershipData(BaseModel):
    """A role the broadcaster hand-picked the user for (#505), e.g. "Helpers"."""

    model_config = ConfigDict(frozen=True)

    role_id: int
    role: str
    # The user's account that is the member ("twitch" or "discord"), and their name when they were added.
    platform: str
    name: str
    added_at: datetime


@final
class PersonalData(BaseModel):
    model_config = ConfigDict(frozen=True)

    # The accounts of the viewer: the one they logged in with, and the linked one. The data below is all keyed by
    # the Twitch account (empty without one).
    twitch: Optional[TwitchAccountData]
    discord: Optional[DiscordAccountData]
    link: Optional[AccountLinkData]
    email: Optional[EmailData]
    notifications: list[NotificationData]
    pending_clips: list[PendingClipData]
    credited_clips: list[CreditedClipData]
    entrance_sound: Optional[EntranceSoundData]
    automatic_shoutout: bool
    raid_action: Optional[RaidActionData]
    live_notification: Optional[LiveNotificationData]
    redemptions: list[RedemptionData]
    twitch_events: list[TwitchEventData]
    # The newest stream first.
    chat_activity: list[ChatActivityData] = []
    # The messages of all streams together (#593).
    chat_total: Optional[ChatTotalData] = None
    # Of both accounts (Twitch and Discord), the oldest first.
    quotes: list[QuoteData] = []
    created_quotes: list[CreatedQuoteData] = []
    # Values scripts keep per user, of both accounts, by script and store.
    store_values: list[StoreValueData] = []
    # The roles the user was hand-picked for, of both accounts.
    role_memberships: list[RoleMembershipData] = []

    @property
    def broadcaster_entries(self) -> list[BroadcasterEntry]:
        """The entries the broadcaster set up for this user."""
        present: Final = {
            BroadcasterEntry.ENTRANCE_SOUND: self.entrance_sound is not None,
            BroadcasterEntry.AUTOMATIC_SHOUTOUT: self.automatic_shoutout,
            BroadcasterEntry.RAID_ACTION: self.raid_action is not None,
            BroadcasterEntry.LIVE_NOTIFICATION: self.live_notification is not None,
        }
        return [entry for entry, is_present in present.items() if is_present]


@final
class PersonalDataExport(BaseModel):
    """The JSON download of the privacy page."""

    model_config = ConfigDict(frozen=True)

    exported_at: datetime
    notes: list[str]
    data: PersonalData


def collect_personal_data(database: Database, viewer: Viewer) -> PersonalData:
    twitch: Final = viewer.twitch
    discord: Final = viewer.discord
    if twitch is None:
        return _collect_discord_only(database, viewer)
    user_id: Final = twitch.id
    token_set: Final = database.get_twitch_token_set(user_id=user_id)
    profile: Final = database.get_user_profile(twitch_user_id=user_id)
    verification_tokens: Final = database.get_email_verification_tokens_by_twitch_user_id(twitch_user_id=user_id)
    entrance_sound: Final = database.get_entrance_sound_by_twitch_user_id(twitch_user_id=user_id)
    raid_action: Final = database.get_raid_event_action_for_twitch_user_only(twitch_user_id=user_id)
    live_notification: Final = database.get_live_notification_channel_by_broadcaster_id(broadcaster_id=user_id)
    twitch_events: Final = database.get_twitch_events_by_user(user_id=user_id)
    runs: Final[dict[str, list[TwitchEventScriptRun]]] = {}
    for run in database.get_event_script_runs(record.message_id for record in twitch_events):
        runs.setdefault(run.message_id, []).append(run)
    return PersonalData(
        twitch=TwitchAccountData(
            user_id=user_id,
            login=twitch.login,
            display_name=twitch.display_name,
            login_expires_at=(None if token_set is None else datetime.fromtimestamp(token_set.expires_at, tz=UTC)),
        ),
        discord=None if discord is None else _discord_account(database, discord),
        link=_link(database, twitch_user_id=user_id),
        email=(
            None
            if profile is None or profile.email is None
            else EmailData(
                address=profile.email,
                is_verified=profile.email_is_verified,
                open_verification_links=len(verification_tokens),
            )
        ),
        notifications=[
            NotificationData(
                id=notification.id,
                sent_at=_as_utc(notification.sent_at),
                message=notification.message,
                has_been_read=notification.has_been_read,
            )
            for notification in database.get_notifications(twitch_user_id=user_id)
            if notification.id is not None
        ],
        pending_clips=[
            PendingClipData(
                id=clip.id,
                command=f"!{clip.name}",
                filename=clip.filename,
                name_visible=clip.may_persist_uploader_info,
                note=clip.note,
                uploaded_at=_uploaded_at(clip.filename),
            )
            for clip in database.get_pending_soundboard_clips_by_twitch_user_id(twitch_user_id=user_id)
            if clip.id is not None
        ],
        credited_clips=[
            CreditedClipData(command=f"!{command.name}", uploaded_at=_uploaded_at(command.filename))
            for command in database.get_soundboard_commands_by_uploader(twitch_user_id=user_id)
        ],
        entrance_sound=(
            None
            if entrance_sound is None
            else EntranceSoundData(
                filename=entrance_sound.filename,
                uploaded_at=_uploaded_at(entrance_sound.filename),
            )
        ),
        automatic_shoutout=database.get_automatic_shoutout_by_twitch_user_id(twitch_user_id=user_id) is not None,
        raid_action=(
            None
            if raid_action is None
            else RaidActionData(
                chat_message=raid_action.chat_message_to_send,
                soundboard_clip=raid_action.soundboard_clip_to_play,
                shoutout=raid_action.should_shoutout,
            )
        ),
        live_notification=(
            None
            if live_notification is None
            else LiveNotificationData(
                target_channel=live_notification.target_channel,
                text_template=live_notification.text_template,
            )
        ),
        redemptions=[
            RedemptionData(
                reward=redemption.reward_title,
                text=redemption.user_input,
                redeemed_at=_as_utc(redemption.redeemed_at),
                outcome=redemption.status,
                refund_reason=redemption.reason,
                reviewed_text=redemption.review_text,
                review_decision=redemption.review_decision,
            )
            for redemption in database.get_reward_redemptions_by_user(user_id=user_id)
        ],
        twitch_events=[
            TwitchEventData(
                kind=record.kind,
                occurred_at=_as_utc(record.occurred_at),
                tier=record.tier,
                months=record.months,
                gift_total=record.gift_total,
                bits=record.bits,
                viewers=record.viewers,
                message=record.user_message,
                raw_payload=record.raw_payload,
                outcome=record.outcome,
                script_runs=[
                    EventScriptRunData(
                        script=run.script_name,
                        started_at=_as_utc(run.started_at),
                        replayed_at=None if run.replayed_at is None else _as_utc(run.replayed_at),
                        output=run.output,
                        error=run.error,
                    )
                    for run in runs.get(record.message_id, [])
                ],
            )
            for record in twitch_events
        ],
        chat_activity=[
            ChatActivityData(
                stream_started_at=_as_utc(stream.started_at),
                stream_ended_at=None if stream.ended_at is None else _as_utc(stream.ended_at),
                messages=count.message_count,
                last_message_at=_as_utc(count.last_message_at),
                login=count.user_login,
                display_name=count.user_display_name,
            )
            for count, stream in database.get_twitch_chatter_counts_by_user(user_id=user_id)
        ],
        chat_total=_chat_total_of(database, user_id),
        quotes=_quotes_of(database, viewer),
        created_quotes=_quotes_created_by(database, viewer),
        store_values=_store_values_of(database, viewer),
        role_memberships=_role_memberships_of(database, viewer),
    )


def export_personal_data(database: Database, viewer: Viewer) -> str:
    """The user's data as JSON, for the download."""
    return PersonalDataExport(
        exported_at=datetime.now(UTC),
        notes=list(_NOTES),
        data=collect_personal_data(database, viewer),
    ).model_dump_json(indent=2)


def delete_email(database: Database, user_id: str) -> bool:
    """Delete the email address (and its verification links). Returns whether there was one."""
    try:
        database.delete_user_profile(twitch_user_id=user_id)
    except KeyError:
        return False
    return True


def delete_pending_clip(database: Database, user_id: str, clip_id: int) -> Optional[str]:
    """Delete one of the user's clip suggestions and its file. Returns the clip's name, or `None` if the user has no
    clip suggestion with this ID."""
    clip: Final = next(
        (
            clip
            for clip in database.get_pending_soundboard_clips_by_twitch_user_id(twitch_user_id=user_id)
            if clip.id == clip_id
        ),
        None,
    )
    if clip is None:
        return None
    try:
        database.remove_pending_soundboard_clip(id_=clip_id)
    except KeyError:
        return None
    _delete_file(clip.filename)
    return clip.name


def remove_clip_credit(database: Database, user_id: str, command_name: str) -> bool:
    """Remove the user's name from one approved soundboard clip. Returns whether the clip named them.

    The clip handlers have the uploader in memory, so the caller has to reload them afterwards."""
    return bool(
        database.remove_uploader_from_soundboard_commands(twitch_user_id=user_id, name=command_name.removeprefix("!"))
    )


def delete_broadcaster_entry(database: Database, user_id: str, entry: BroadcasterEntry) -> bool:
    """Delete something the broadcaster set up for the user. Returns whether it existed."""
    try:
        match entry:
            case BroadcasterEntry.ENTRANCE_SOUND:
                entrance_sound: Final = database.get_entrance_sound_by_twitch_user_id(twitch_user_id=user_id)
                database.delete_entrance_sound(twitch_user_id=user_id)
                if entrance_sound is not None:
                    _delete_file(entrance_sound.filename)
            case BroadcasterEntry.AUTOMATIC_SHOUTOUT:
                database.delete_automatic_shoutout(twitch_user_id=user_id)
            case BroadcasterEntry.RAID_ACTION:
                database.delete_raid_event_action(twitch_user_id=user_id)
            case BroadcasterEntry.LIVE_NOTIFICATION:
                database.remove_live_notification_channel(broadcaster_id=user_id)
    except KeyError:
        return False
    return True


def _accounts(viewer: Viewer) -> list[tuple[str, str]]:
    """The viewer's accounts as `(platform, user ID)`, as quotes store them."""
    accounts: Final[list[tuple[str, str]]] = []
    if viewer.twitch is not None:
        accounts.append(("twitch", viewer.twitch.id))
    if viewer.discord is not None:
        accounts.append(("discord", viewer.discord.id))
    return accounts


def account_id(viewer: Viewer, platform: str) -> Optional[str]:
    """The viewer's user ID on `platform` ("twitch" or "discord"), if they have an account there."""
    return dict(_accounts(viewer)).get(platform)


def _quotes_of(database: Database, viewer: Viewer) -> list[QuoteData]:
    quotes: Final = [
        quote
        for platform, user_id in _accounts(viewer)
        for quote in database.get_quotes_of_user(platform=platform, user_id=user_id)
    ]
    return [
        QuoteData(
            id=quote.id,
            status=quote.status,
            text=quote.original_text,
            edited_text=quote.edited_text,
            created_at=_as_utc(quote.created_at),
            platform=quote.quoted_platform,
            login=quote.quoted_login,
            display_name=quote.quoted_display_name,
            message_id=quote.message_id,
            hidden_while_banned=quote.is_hidden_while_banned,
        )
        for quote in sorted(quotes, key=lambda quote: quote.id or 0)
        if quote.id is not None
    ]


def _quotes_created_by(database: Database, viewer: Viewer) -> list[CreatedQuoteData]:
    quotes: Final = [
        quote
        for platform, user_id in _accounts(viewer)
        for quote in database.get_quotes_created_by(platform=platform, user_id=user_id)
    ]
    return [
        CreatedQuoteData(
            id=quote.id,
            status=quote.status,
            created_at=_as_utc(quote.created_at),
            platform=quote.creator_platform or "",
            login=quote.creator_login,
            display_name=quote.creator_display_name,
        )
        for quote in sorted(quotes, key=lambda quote: quote.id or 0)
        if quote.id is not None
    ]


def _store_values_of(database: Database, viewer: Viewer) -> list[StoreValueData]:
    return [
        StoreValueData(
            script=row.script_name,
            store=row.store_name,
            platform=row.platform,
            login=row.login,
            display_name=row.display_name,
            value=row.value_json,
        )
        for platform, user_id in _accounts(viewer)
        for row in database.get_user_store_values_by_user(platform=platform, user_id=user_id)
    ]


def delete_store_value_of_user(database: Database, viewer: Viewer, *, script: str, store: str, platform: str) -> bool:
    """Delete one value a script keeps for the viewer (of their Twitch or Discord account). Returns whether there was
    one. The caller also forgets it in memory (`LiveStores.forget_user_value`)."""
    user_id: Final = account_id(viewer, platform)
    if user_id is None:
        return False
    return database.delete_user_store_value(script_name=script, store_name=store, platform=platform, user_id=user_id)


def _role_memberships_of(database: Database, viewer: Viewer) -> list[RoleMembershipData]:
    names: Final = {role.id: role.name for role in database.get_roles()}
    return [
        RoleMembershipData(
            role_id=member.role_id,
            role=names.get(member.role_id, str(member.role_id)),
            platform=platform,
            name=member.user_name,
            added_at=_as_utc(member.added_at),
        )
        for platform, user_id in _accounts(viewer)
        for member in database.get_role_members_by_user(platform=platform.upper(), user_id=user_id)
    ]


def role_membership_description(role_name: str) -> str:
    """How a hand-picked role membership is called in the broadcaster's notification."""
    return f"their membership in the role {role_name}"


def delete_role_membership_of_user(database: Database, viewer: Viewer, *, role_id: int, platform: str) -> bool:
    """Removes the viewer (their Twitch or Discord account) from a role's hand-picked members. Returns whether they
    were one. The caller reloads the roles (`RoleService.reload`)."""
    user_id: Final = account_id(viewer, platform)
    if user_id is None:
        return False
    return database.delete_role_members_by_user(platform=platform.upper(), user_id=user_id, role_id=role_id) > 0


def delete_quote_of_user(database: Database, viewer: Viewer, quote_id: int) -> bool:
    """Delete one quote of what the viewer said (its ID isn't used again). Returns whether there was one."""
    quote: Final = database.get_quote(id_=quote_id)
    if quote is None or (quote.quoted_platform, quote.quoted_user_id) not in _accounts(viewer):
        return False
    return database.delete_quote(id_=quote_id)


def _delete_quote_data(database: Database, viewer: Viewer) -> None:
    """Deletes the quotes of what the viewer said, and removes them from the quotes they created."""
    for platform, user_id in _accounts(viewer):
        database.delete_quotes_of_user(platform=platform, user_id=user_id)
        database.remove_creator_from_quotes(platform=platform, user_id=user_id)


def delete_personal_data(database: Database, viewer: Viewer) -> list[BroadcasterEntry]:
    """Delete everything stored about the viewer (both accounts, if linked) and unlink the accounts, except their
    logins: the caller ends them last, because the Twitch tokens are needed to find out who the broadcaster is.
    Approved clips are kept without the user's name. Returns the deleted entries the broadcaster had set up, so the
    broadcaster can be told about them.

    The clip handlers have the uploader in memory, so the caller has to reload them afterwards."""
    _delete_quote_data(database, viewer)
    # The caller also forgets them in memory (`LiveStores.forget_user`).
    for platform, account_id in _accounts(viewer):
        database.delete_user_store_values_by_user(platform=platform, user_id=account_id)
        # The caller reloads the roles (`RoleService.reload`).
        database.delete_role_members_by_user(platform=platform.upper(), user_id=account_id)
    if viewer.twitch is not None:
        database.delete_account_link(twitch_user_id=viewer.twitch.id)
    elif viewer.discord is not None:
        database.delete_account_link(discord_user_id=viewer.discord.id)
    if viewer.twitch is None:
        return []
    user_id: Final = viewer.twitch.id
    delete_email(database, user_id)
    database.delete_notifications(twitch_user_id=user_id)
    for clip in database.get_pending_soundboard_clips_by_twitch_user_id(twitch_user_id=user_id):
        if clip.id is not None:
            delete_pending_clip(database, user_id, clip.id)
    database.remove_uploader_from_soundboard_commands(twitch_user_id=user_id)
    database.delete_reward_redemptions_by_user(user_id=user_id)
    database.delete_twitch_events_by_user(user_id=user_id)
    # The caller also forgets the counts of the current stream in memory (`ChatActivity.forget_viewer`).
    database.delete_twitch_chatter_counts_by_user(user_id=user_id)
    database.delete_chatter_totals_by_user(platform=ChatPlatform.TWITCH.name, user_id=user_id)
    return [entry for entry in BroadcasterEntry if delete_broadcaster_entry(database, user_id, entry)]


def _collect_discord_only(database: Database, viewer: Viewer) -> PersonalData:
    """Without a Twitch account, there is only the Discord login."""
    if viewer.discord is None:
        raise ValueError("A viewer has a Twitch or a Discord account.")
    return PersonalData(
        twitch=None,
        discord=_discord_account(database, viewer.discord),
        link=None,
        email=None,
        notifications=[],
        pending_clips=[],
        credited_clips=[],
        entrance_sound=None,
        automatic_shoutout=False,
        raid_action=None,
        live_notification=None,
        redemptions=[],
        twitch_events=[],
        quotes=_quotes_of(database, viewer),
        created_quotes=_quotes_created_by(database, viewer),
        store_values=_store_values_of(database, viewer),
        role_memberships=_role_memberships_of(database, viewer),
    )


def _chat_total_of(database: Database, twitch_user_id: str) -> Optional[ChatTotalData]:
    total: Final = database.get_chatter_total(platform=ChatPlatform.TWITCH.name, user_id=twitch_user_id)
    if total is None:
        return None
    return ChatTotalData(
        messages=total.message_count,
        streams=total.stream_count,
        first_message_at=_as_utc(total.first_message_at),
        last_message_at=_as_utc(total.last_message_at),
        login=total.user_login,
        display_name=total.user_display_name,
    )


def _discord_account(database: Database, discord: DiscordUserInfo) -> DiscordAccountData:
    login: Final = database.get_discord_login(discord_user_id=discord.id)
    return DiscordAccountData(
        user_id=discord.id,
        username=discord.username,
        display_name=discord.display_name,
        logged_in_at=None if login is None else _as_utc(login.logged_in_at),
    )


def _link(database: Database, *, twitch_user_id: str) -> Optional[AccountLinkData]:
    link: Final = database.get_account_link(twitch_user_id=twitch_user_id)
    return None if link is None else AccountLinkData(linked_at=_as_utc(link.linked_at))


def _as_utc(timestamp: datetime) -> datetime:
    """SQLite returns the stored UTC timestamps without a time zone."""
    return timestamp.replace(tzinfo=UTC) if timestamp.tzinfo is None else timestamp


def _uploaded_at(filename: str) -> Optional[datetime]:
    """The clip file's last change, as its upload time (like `get_soundboard_clip_uploaded_at`, which can't be
    imported here: its module imports the template contexts, which import this module)."""
    try:
        return datetime.fromtimestamp((SOUNDBOARD_FILES_DIRECTORY / filename).stat().st_mtime, tz=UTC)
    except OSError:
        return None


def _delete_file(filename: str) -> None:
    file_path: Final = SOUNDBOARD_FILES_DIRECTORY / filename
    try:
        file_path.unlink(missing_ok=True)
    except OSError:
        logger.exception(f"Failed to delete file {file_path}")
