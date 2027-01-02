from dataclasses import dataclass
from datetime import date
from datetime import datetime
from typing import Optional
from typing import final

from greenery import Pattern  # type: ignore[reportMissingTypeStubs]
from sqlalchemy import BigInteger
from sqlalchemy import Boolean
from sqlalchemy import Column
from sqlalchemy import Float
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import String
from sqlalchemy import Text
from sqlalchemy import UniqueConstraint
from sqlalchemy import text
from sqlmodel import Field
from sqlmodel import Relationship

from chatbot2k.database.metadata import SQLModel
from chatbot2k.script_triggers import reward_script_name
from chatbot2k.translation_key import TranslationKey
from chatbot2k.utils.regular_expressions import parse_regular_expression


@final
class ConfigurationSetting(SQLModel, table=True):
    key: str = Field(primary_key=True)
    value: str


@final
class StaticCommand(SQLModel, table=True):
    name: str = Field(primary_key=True)
    response: str

    @property
    def regular_expression(self) -> Pattern:
        return parse_regular_expression(self.name)


@final
class Parameter(SQLModel, table=True):
    command_name: str = Field(
        sa_column=Column(
            "command_name",
            String,
            ForeignKey("parameterizedcommand.name", ondelete="CASCADE"),
            primary_key=True,
        )
    )
    name: str = Field(primary_key=True)

    command: "ParameterizedCommand" = Relationship(back_populates="parameters")


@final
class ParameterizedCommand(SQLModel, table=True):
    name: str = Field(primary_key=True, index=True)
    response: str

    parameters: list[Parameter] = Relationship(
        back_populates="command",
        sa_relationship_kwargs={"cascade": "all, delete-orphan"},
    )

    @property
    def regular_expression(self) -> Pattern:
        return parse_regular_expression(self.name)


@final
class SoundboardCommand(SQLModel, table=True):
    name: str = Field(primary_key=True)
    filename: str
    volume: float = Field(
        default=1.0,
        ge=0.0,
        le=1.0,
        sa_column=Column(Float, nullable=False, server_default=text("1.0")),
    )
    uploader_twitch_id: Optional[str] = Field(default=None)
    uploader_twitch_login: Optional[str] = Field(default=None)
    uploader_twitch_display_name: Optional[str] = Field(default=None)
    # Where the clip's video shows on the overlay: the JSON of `chatbot2k.types.clip_placement.ClipPlacement` (#457;
    # `None`: the whole canvas).
    placement: Optional[str] = Field(default=None)

    @property
    def regular_expression(self) -> Pattern:
        return parse_regular_expression(self.name)


@final
class Broadcast(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    interval_seconds: int
    message: str
    alias_command: Optional[str]


@final
class Constant(SQLModel, table=True):
    name: str = Field(primary_key=True)
    text: str


@final
class DictionaryEntry(SQLModel, table=True):
    word: str = Field(primary_key=True)
    explanation: str


@final
class Translation(SQLModel, table=True):
    key: TranslationKey = Field(primary_key=True)
    value: str


@final
class Script(SQLModel, table=True):
    """A script (#337). Its triggers (`ScriptTrigger`) decide when it runs: a script can have several triggers, and
    several scripts can have the same trigger.

    `name` is the script's name (snake_case, spec §5.8): its stores are keyed by it, and other scripts call it by it
    (`scripts.<name>(…)`).
    """

    name: str = Field(primary_key=True)
    source_code: str  # Original source code (or the URL it was fetched from).
    # Whether the public Commands page shows the code of the script's chat commands (an editor setting, not part of
    # the script). Scripts added from chat get the default: public for viewer scripts, hidden otherwise.
    is_code_public: bool = Field(default=True, sa_column_kwargs={"server_default": text("1")})
    # Why the script is disabled: the error of compiling its source code again at startup after the language changed
    # (see `chatbot2k.script_versions`). Its triggers don't fire and other scripts can't call it. `None` while it
    # compiles; saving the script with code that compiles clears it.
    compile_error: Optional[str] = None
    # Whether the broadcaster switched the script off (#431), from the list on the Scripts page: its triggers don't fire
    # (its chat commands answer like unknown ones, its reward is paused on Twitch, it doesn't run for events) and other
    # scripts can't call it. Test runs in its editor still work, and its stores keep their values. Independent of
    # `compile_error` (broken, not switched off by the broadcaster).
    is_switched_off: bool = Field(default=False, sa_column_kwargs={"server_default": text("0")})
    # Where the stacks of the old language's block editor were and which blocks were collapsed (#436, JSON). The block
    # editor of the new language doesn't use it.
    blocks_layout: Optional[str] = None
    # How the script's runs wait for each other (#342, a `RunMode` value of `chatbot2k.lanes`, an editor setting):
    # "parallel" (the default: every run starts at once), "queue" (wait for the runs before it in its lane) or
    # "drop_if_busy" (don't run while its lane is busy). `lane` is the lane's name; `None` for "parallel".
    run_mode: str = Field(default="parallel", sa_column_kwargs={"server_default": text("'parallel'")})
    lane: Optional[str] = None
    # The scripting language of `source_code` (see `chatbot2k.script_versions`): 2 for the old language, 3 for the new
    # one (#491; the compiled form is rebuilt from the source and cached in memory). Since the switch-over (#530), every
    # script is written in the new language: the old one doesn't run anymore, and its engine is gone (#531).
    language_version: int = Field(default=2, sa_column_kwargs={"server_default": text("2")})
    # Settings of new-language scripts (spec §5.1); old-language scripts ignore them. `permission`: who may run the
    # script from chat and call it ("viewer", "moderator" or "broadcaster"; a string, so that a role fits later, #505).
    permission: str = Field(default="viewer", sa_column_kwargs={"server_default": text("'viewer'")})
    may_control_obs: bool = Field(default=False, sa_column_kwargs={"server_default": text("0")})
    # What the switch-over to the new language (#530, `chatbot2k.scripting.migration.switch_over`) converted: the old
    # source, the old name and the old store rows (JSON), for reference and the downgrade (`None`: not converted).
    # Dropped in a later release.
    legacy_source: Optional[str] = None
    legacy_name: Optional[str] = None
    legacy_stores: Optional[str] = None
    # The review notes of the conversion (JSON, a list of texts), shown until the script is saved once (spec §9.1
    # step 4); `None`: nothing to review.
    migration_notes: Optional[str] = None
    # The alert (#349, `chatbot2k.alerts`) whose code generation wrote the script (`None`: written by hand, or by an
    # alert converted to a script). Such a script is read-only: saving it in an editor is refused; publishing the alert
    # writes it.
    managed_by_alert_id: Optional[str] = Field(
        default=None,
        sa_column=Column(
            "managed_by_alert_id",
            String,
            ForeignKey("stage_alert.id", ondelete="SET NULL", use_alter=True),
            nullable=True,
        ),
    )

    stores: list["ScriptStore"] = Relationship(
        back_populates="script",
        sa_relationship_kwargs={"cascade": "all, delete-orphan"},
    )
    triggers: list["ScriptTrigger"] = Relationship(
        back_populates="script",
        sa_relationship_kwargs={"cascade": "all, delete-orphan"},
    )


@final
class LaneLimits(SQLModel, table=True):
    """The limits of a lane (#342), changed on the Lanes page. Lanes without a row have the defaults
    (`chatbot2k.lanes.DEFAULT_LANE_LIMITS`). A lane exists as long as a script names it; the row stays when no script
    does anymore, so the limits come back with the lane."""

    name: str = Field(primary_key=True)
    # How many runs may wait in the lane; further runs are dropped.
    max_waiting_runs: int
    # How long a run may wait in the lane before it is dropped.
    max_age_seconds: int


@final
class ScriptStore(SQLModel, table=True):
    """Represents a store (persistent variable) for a script.

    Primary key is the combination of `script_name` and `store_name`.
    `value_json` holds the store's type and its current value (`chatbot2k.scripting.stores`).
    """

    script_name: str = Field(
        sa_column=Column(
            "script_name",
            String,
            ForeignKey("script.name", ondelete="CASCADE"),
            primary_key=True,
        )
    )
    store_name: str = Field(primary_key=True)
    value_json: str

    script: Script = Relationship(back_populates="stores")


@final
class UserStoreValue(SQLModel, table=True):
    """One user's value of a per-user store (`store points: per User Int = 0;`) of a new-language script (#491, spec
    §5.6). The store's type and initial value are in its `ScriptStore` row. Kept until deleted (privacy page, store
    inspector, `store.reset`). The user's login and display name are those of the last write (for `store.top`)."""

    __table_args__ = (Index("ix_userstorevalue_platform_user_id", "platform", "user_id"),)

    script_name: str = Field(
        sa_column=Column(
            "script_name",
            String,
            ForeignKey("script.name", ondelete="CASCADE"),
            primary_key=True,
        )
    )
    store_name: str = Field(primary_key=True)
    platform: str = Field(primary_key=True)  # "twitch" or "discord".
    user_id: str = Field(primary_key=True)
    login: str
    display_name: str
    value_json: str  # The value as JSON, for the store's type (`chatbot2k.scripting.stores`).


@final
class ScriptTrigger(SQLModel, table=True):
    """What starts a script: a chat command, a channel point reward, ... (`TriggerKind`). New kinds of triggers (e.g.
    Twitch events or daemons) are rows with their own `kind`, using `argument` for what they react to."""

    # A random hex ID. For a reward trigger, also the ID that redemptions point to (`RewardRedemption.reward_script_id`,
    # from when rewards and their scripts were one thing, which is why the IDs were kept).
    id: str = Field(primary_key=True)
    script_name: str = Field(
        sa_column=Column(
            "script_name",
            String,
            ForeignKey("script.name", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    # A `TriggerKind` value: "command", "reward" or "event".
    kind: str
    # What the trigger reacts to. Chat commands: the command, without "!" (a name or a regular expression, e.g.
    # "hello|hi"). Rewards: `None` (their settings are in `RewardTrigger`). Twitch events: the event's kind (a
    # `TwitchEventKind` value, e.g. "follow").
    argument: Optional[str] = None

    script: Script = Relationship(back_populates="triggers")

    @property
    def regular_expression(self) -> Pattern:
        """The command of a chat command trigger, as a pattern."""
        return parse_regular_expression(self.argument or "")


@final
class RewardTrigger(SQLModel, table=True):
    """The channel point reward of a reward trigger: the broadcaster's reward on Twitch, managed by the bot. The
    settings are those of the reward on Twitch (`twitch_reward_id`)."""

    trigger_id: str = Field(
        sa_column=Column(
            "trigger_id",
            String,
            ForeignKey("scripttrigger.id", ondelete="CASCADE"),
            primary_key=True,
        )
    )
    title: str
    cost: int
    prompt: str
    background_color: str  # "#RRGGBB"
    is_user_input_required: bool
    global_cooldown_seconds: Optional[int]
    max_per_stream: Optional[int]
    max_per_user_per_stream: Optional[int]
    is_enabled: bool  # Visible to viewers.
    is_paused: bool  # Visible, but can't be redeemed.
    # `None` while the reward doesn't exist on Twitch (e.g. it was deleted there).
    twitch_reward_id: Optional[str]
    created_at: datetime
    # The checks of the viewer's text before the script runs (#303). Longer texts are refunded (`None`: no limit).
    max_input_length: Optional[int] = None
    # Whether texts with blocked terms are refunded (and uncertain ones wait for a moderator).
    check_terms: bool = Field(default=True, sa_column_kwargs={"server_default": text("1")})
    # Whether links and noise (long runs of digits or symbols) are removed before the script gets the text.
    remove_links: bool = Field(default=True, sa_column_kwargs={"server_default": text("1")})
    remove_noise: bool = Field(default=True, sa_column_kwargs={"server_default": text("1")})
    # Whether the bot paused the reward because TTS was turned off (`!tts off`), so it resumes the reward when TTS is
    # turned on again. Rewards the broadcaster paused stay paused.
    is_paused_for_tts: bool = Field(default=False, sa_column_kwargs={"server_default": text("0")})
    # Whether the bot paused the reward on Twitch because its script was switched off (#431, `Script.is_switched_off`),
    # so it resumes the reward when the script is switched on. Rewards that were paused before stay paused.
    is_paused_while_off: bool = Field(default=False, sa_column_kwargs={"server_default": text("0")})


@final
@dataclass
class RewardScript:
    """Not a table: a reward trigger with its reward (`RewardTrigger`) and the script it starts (`Script`), as the
    reward code works with them. `id` is the trigger's ID. Saved with `Database.add_reward_script()` and
    `Database.update_reward_script()`."""

    id: str
    title: str
    cost: int
    prompt: str
    background_color: str  # "#RRGGBB"
    is_user_input_required: bool
    global_cooldown_seconds: Optional[int]
    max_per_stream: Optional[int]
    max_per_user_per_stream: Optional[int]
    is_enabled: bool  # Visible to viewers.
    is_paused: bool  # Visible, but can't be redeemed.
    source_code: str
    # `None` while the reward doesn't exist on Twitch (e.g. it was deleted there).
    twitch_reward_id: Optional[str]
    created_at: datetime
    max_input_length: Optional[int] = None
    check_terms: bool = True
    remove_links: bool = True
    remove_noise: bool = True
    is_paused_for_tts: bool = False
    is_paused_while_off: bool = False
    # The name of the script (`Script.name`). Empty: the name of a new reward script (`reward_script_name`).
    script_name: str = ""
    # Why the script is disabled (`Script.compile_error`), `None` while it compiles. Not saved from here.
    compile_error: Optional[str] = None
    # Whether the script is switched off (`Script.is_switched_off`). Not saved from here.
    is_switched_off: bool = False
    # Whether the switch-over converted the script and nobody saved it since (`Script.migration_notes`). Not saved
    # from here.
    is_converted: bool = False
    # How the script's runs wait for each other (`Script.run_mode`, `Script.lane`). Not saved from here (see
    # `Database.set_script_run_settings()`).
    run_mode: str = "parallel"
    lane: Optional[str] = None
    # The script's language (`Script.language_version`). Not saved from here (see `chatbot2k.script_versions`).
    language_version: int = 2

    def __post_init__(self) -> None:
        if not self.script_name:
            self.script_name = reward_script_name(self.id)


@final
class TwitchTokenSet(SQLModel, table=True):
    """Represents a set of Twitch tokens for API access."""

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: str
    access_token: str
    refresh_token: str
    expires_at: int  # Unix timestamp of expiration time.


@final
class LiveNotificationChannel(SQLModel, table=True):
    """Represents a Twitch channel to be monitored for notifications when going live."""

    id: Optional[int] = Field(default=None, primary_key=True)
    broadcaster_id: str
    text_template: str
    target_channel: str  # Name of the channel (usually on Discord) to send the notification to.
    # When the channel's current stream started (#97; `None` while it is offline, as far as the bot knows). Set by its
    # `stream.online` and by the regular live check (`chatbot2k.monitored_channel_status`).
    live_since: Optional[datetime] = None
    # The last time the bot saw the channel live (`None`: never). While it is live, updated by every live check, so
    # after the stream it is the end of the stream (to within the check's interval).
    last_live_at: Optional[datetime] = None


@final
class PendingSoundboardClip(SQLModel, table=True):
    """Represents a pending soundboard clip upload."""

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str
    filename: str
    uploader_twitch_id: str
    uploader_twitch_login: str
    uploader_twitch_display_name: str
    may_persist_uploader_info: bool
    # The uploader's note for whoever reviews the clip (#125; `None`: none). Not taken over when the clip is approved.
    note: Optional[str] = Field(default=None)


@final
class EntranceSound(SQLModel, table=True):
    """Represents an entrance sound configuration for a Twitch user."""

    twitch_user_id: str = Field(primary_key=True)
    filename: str
    # Where the clip's video shows on the overlay: the JSON of `chatbot2k.types.clip_placement.ClipPlacement` (#457;
    # `None`: the whole canvas).
    placement: Optional[str] = Field(default=None)


@final
class AutomaticShoutout(SQLModel, table=True):
    """Represents a Twitch user configured to receive an automatic shoutout."""

    twitch_user_id: str = Field(primary_key=True)


@final
class CachedSourceCode(SQLModel, table=True):
    """Represents cached source code for scripts to optimize performance."""

    url: str = Field(primary_key=True)
    source_code: str


@final
class ReceivedTwitchMessage(SQLModel, table=True):
    """Represents a record of received Twitch messages to prevent duplicate processing."""

    message_id: str = Field(primary_key=True)
    timestamp: datetime


@final
class UserProfile(SQLModel, table=True):
    """Represents a user profile with customizable settings."""

    twitch_user_id: str = Field(primary_key=True)
    email: Optional[str] = None
    email_is_verified: bool = False
    # The tab the script editors open with ("blocks" or "code", #436): the one used last. `None`: "code".
    script_editor_view: Optional[str] = None


@final
class EmailVerificationToken(SQLModel, table=True):
    """Represents an email verification token for user profiles."""

    token: str = Field(primary_key=True)
    twitch_user_id: str
    created_at: datetime


@final
class Notification(SQLModel, table=True):
    """Represents a notification that has been sent to a user."""

    id: Optional[int] = Field(default=None, primary_key=True)
    twitch_user_id: str
    message: str  # HTML (user-provided values must be escaped).
    sent_at: datetime
    has_been_read: bool


@final
class RaidEventAction(SQLModel, table=True):
    """Represents an action to be taken when a raid event occurs."""

    id: Optional[int] = Field(default=None, primary_key=True)
    twitch_user_id: Optional[str] = Field(unique=True)
    chat_message_to_send: Optional[str]
    soundboard_clip_to_play: Optional[str] = Field(
        sa_column=Column(
            ForeignKey(
                "soundboardcommand.name",
                ondelete="SET NULL",
                onupdate="CASCADE",
            ),
            nullable=True,
        )
    )
    should_shoutout: bool


@final
class DiscordLogin(SQLModel, table=True):
    """A Discord user who is logged in to the web interface. Logging out deletes it, which ends their sessions on
    every device (like `TwitchTokenSet` for Twitch logins). Discord's tokens aren't kept: they are revoked right
    after the login."""

    discord_user_id: str = Field(primary_key=True)
    username: str
    display_name: str
    logged_in_at: datetime


@final
class AccountLink(SQLModel, table=True):
    """A Twitch and a Discord account of the same person. Each account can be linked to one other account.

    The names are those of the last login (or of the linking), to show the other account in the web interface."""

    twitch_user_id: str = Field(primary_key=True)
    twitch_login: str
    twitch_display_name: str
    discord_user_id: str = Field(unique=True, index=True)
    discord_username: str
    discord_display_name: str
    linked_at: datetime


@final
class TwitchChannelConnection(SQLModel, table=True):
    """The broadcaster's Twitch account, connected to the bot's own Twitch app (`TWITCH_CLIENT_ID`), so that the bot
    can manage channel point rewards and their redemptions. There is at most one row."""

    id: int = Field(default=1, primary_key=True)
    twitch_user_id: str
    twitch_login: str
    access_token: str
    refresh_token: str
    scopes: str  # Separated by spaces.
    connected_at: datetime
    last_validated_at: datetime
    last_refreshed_at: Optional[datetime]
    # Set when the authorization was revoked or expired: the broadcaster has to connect again.
    error: Optional[str]


@final
class RewardRedemption(SQLModel, table=True):
    """A viewer's redemption of the reward of a reward trigger, and what the bot did with it. Kept for a while, so the
    broadcaster can see what happened (see `REDEMPTION_RETENTION_DAYS`)."""

    id: str = Field(primary_key=True)  # The redemption's ID on Twitch.
    twitch_reward_id: str
    # The ID of the reward trigger (`ScriptTrigger.id`; before #337, of the reward script, whose ID the trigger kept).
    # `None` if the reward trigger was deleted since.
    reward_script_id: Optional[str]
    reward_title: str
    cost: int
    user_id: str = Field(index=True)
    user_login: str
    user_display_name: str
    user_input: str
    redeemed_at: datetime = Field(index=True)
    # A `RedemptionStatus` value: "running", "held" (waiting for a moderator), "fulfilled" or "refunded".
    status: str
    # Why the redemption was refunded, as the viewer is told.
    reason: Optional[str] = None
    # What went wrong, for the broadcaster (e.g. a script error, or Twitch not accepting the status).
    error: Optional[str] = None
    finished_at: Optional[datetime] = None
    # The last text a moderator was asked about (the viewer's text, or one the script asked about), why, until when a
    # moderator can decide, and what they decided (a `ReviewDecision` value).
    review_text: Optional[str] = None
    review_reason: Optional[str] = None
    review_deadline: Optional[datetime] = None
    review_decision: Optional[str] = None
    # Whether the script asked (`moderator_review`): then the script can't continue after a restart of the bot.
    is_review_by_script: bool = Field(default=False, sa_column_kwargs={"server_default": text("0")})
    # The moderator who allowed or refused the text (their Twitch display name).
    review_decided_by: Optional[str] = None


@final
class ModerationTerm(SQLModel, table=True):
    """A term of the text moderation (see `chatbot2k.moderation.checks`)."""

    id: Optional[int] = Field(default=None, primary_key=True)
    term: str = Field(unique=True)
    # A `TermMatch` value: "word" or "anywhere".
    match: str
    # A `TermAction` value: "block", "review" or "allow".
    action: str
    # The language of the bundled list it was imported from, or `None` if it was added by hand.
    language: Optional[str] = None
    created_at: datetime
    # Imported from the channel's blocked terms on Twitch (#314): a later import removes it if it's gone there.
    is_from_twitch: bool = Field(default=False, sa_column_kwargs={"server_default": text("0")})


@final
class ModeratorActivity(SQLModel, table=True):
    """Something a moderator (or the broadcaster) did during a stream, e.g. approving a clip or turning TTS off. Shown
    in the moderator area, so everyone sees who did what. Kept for a while (see `MODERATOR_ACTIVITY_RETENTION_DAYS`)."""

    id: Optional[int] = Field(default=None, primary_key=True)
    happened_at: datetime = Field(index=True)
    # `None` if done in a chat (the chat message doesn't tell the Twitch user ID on every platform).
    moderator_twitch_user_id: Optional[str] = Field(default=None, index=True)
    moderator_name: str
    # A `ModeratorActivitySource` value: "web" or "chat".
    source: str
    # What they did, as a sentence without the subject, e.g. "approved the clip !hello". Doesn't name viewers.
    description: str


@final
class MixerChannelSetting(SQLModel, table=True):
    """The master strip of the audio mixer: fader and mute (see `chatbot2k.mixer` for the ranges). Without a row it
    has the defaults (0 dB, not muted). (Until #435 there was a row per kind of sound, too; the migration of #435 turned
    those into layers.)"""

    # "master".
    channel: str = Field(primary_key=True)
    input_gain_db: float = 0.0
    # The fader, as linear gain: 0.0 (off) up to `chatbot2k.mixer.MAX_VOLUME` (+6 dB).
    volume: float
    is_muted: bool
    is_soloed: bool = False


@final
class MixerEffectChain(SQLModel, table=True):
    """The effects of a strip of the audio mixer (#398), in signal order. A strip without a row has the default chain
    (one limiter, bypassed: `chatbot2k.mixer.default_effects`); an empty list means the broadcaster removed them all.
    (Until #398, each strip had one limiter, in the table `limitersetting`.)"""

    # The strip's key (`chatbot2k.mixer`): "master", "layer-<id>" or "group-<id>".
    channel: str = Field(primary_key=True)
    # The JSON of the list of `chatbot2k.mixer.EffectSettings`.
    effects_json: str


@final
class MixerGroup(SQLModel, table=True):
    """A group of the audio mixer (#435): a bus that layers feed, with a strip of its own; it feeds the master. See
    `chatbot2k.mixer`."""

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(unique=True)
    position: int
    # A symbol in static/icons.svg (`chatbot2k.mixer.STRIP_ICONS`).
    icon: str
    input_gain_db: float = 0.0
    # The fader, as linear gain (0.0 is off, up to +6 dB).
    volume: float = 1.0
    is_muted: bool = False
    is_soloed: bool = False
    # Where it goes (#398): "master", "none" (silent) or a side-chain target, the key of a compressor ("<strip>/<id>").
    output: str = Field(default="master", sa_column=Column(String, nullable=False, server_default=text("'master'")))


@final
class TwitchEventRecord(SQLModel, table=True):
    """A Twitch event of the broadcaster's channel (#339), as the dispatcher passed it on (see
    `chatbot2k.event_log`). Kept for a while (see `EVENT_RETENTION_DAYS`); the anonymous daily statistics
    (`TwitchEventDailyStatistic`) are kept for good."""

    # Twitch's message ID: the same for repeated deliveries of the event, which are recorded once.
    message_id: str = Field(primary_key=True)
    # A `TwitchEventKind` value, e.g. "follow" or "cheer".
    kind: str = Field(index=True)
    # When Twitch sent the notification (UTC).
    occurred_at: datetime = Field(index=True)
    # The viewer (or broadcaster, for raids) who caused the event. `None` for anonymous gifts and cheers, and for
    # events without one (hype trains, stream online/offline).
    user_id: Optional[str] = Field(default=None, index=True)
    user_login: Optional[str] = None
    user_display_name: Optional[str] = None
    # The amounts, for the kinds that have them: the sub tier (1, 2 or 3), the months subscribed in total (resubs),
    # the number of gifted subs, the bits cheered, the raiders, and the hype train's level.
    tier: Optional[int] = None
    months: Optional[int] = None
    gift_total: Optional[int] = None
    bits: Optional[int] = None
    viewers: Optional[int] = None
    level: Optional[int] = None
    # The viewer's text (resub messages and cheers).
    user_message: Optional[str] = None
    # The notification's `event` object as Twitch sent it (JSON), without the hype train contributors (see
    # `chatbot2k.event_log.stored_payload`).
    raw_payload: str
    # What the event scripts did with the event (#340): an `EventScriptsOutcome` value, e.g. "skipped (late)". `None`
    # if no script reacts to the event. The runs themselves are `TwitchEventScriptRun`s.
    outcome: Optional[str] = None


@final
class TwitchEventScriptRun(SQLModel, table=True):
    """A run of an event script for a Twitch event (#340), and how it ended. Deleted with its event."""

    id: Optional[int] = Field(default=None, primary_key=True)
    message_id: str = Field(
        sa_column=Column(
            "message_id",
            String,
            ForeignKey("twitcheventrecord.message_id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    # The script's name (`Script.name`). Not a foreign key: the run stays in the log when the script is deleted.
    script_name: str
    started_at: datetime
    # `None` while the script runs.
    finished_at: Optional[datetime] = None
    # What the script printed (`None` if nothing, or if it failed).
    output: Optional[str] = None
    # Why it failed or timed out, and the line of the script that ran then (if known).
    error: Optional[str] = None
    error_line: Optional[int] = None
    # When the broadcaster replayed the event (#418): the same for all runs of one replay. `None` for the runs when the
    # event came in.
    replayed_at: Optional[datetime] = None
    # Warnings of the run, one per line (#348: e.g. an asset that doesn't exist, so the overlay skipped it). `None` if
    # there were none.
    warnings: Optional[str] = None


@final
class TwitchEventDailyStatistic(SQLModel, table=True):
    """How many events of a kind came in on a day (UTC), with the bits, gifted subs and raiders among them. Anonymous
    (no names or IDs), so they are kept for good, for statistics and recaps (#339)."""

    day: date = Field(primary_key=True)
    # A `TwitchEventKind` value.
    kind: str = Field(primary_key=True)
    count: int = 0
    bits: int = 0
    gift_subs: int = 0
    raid_viewers: int = 0


@final
class TwitchStream(SQLModel, table=True):
    """A stream of the broadcaster's Twitch channel, from `stream.online` to `stream.offline`, with the number of chat
    messages in it (#366, see `chatbot2k.chat_activity`). Anonymous (no names or IDs of viewers), so it is kept for
    good; the messages per viewer are `TwitchChatterCount`s."""

    id: Optional[int] = Field(default=None, primary_key=True)
    # Twitch's ID of the stream (`stream.online`).
    twitch_stream_id: str = Field(unique=True)
    started_at: datetime = Field(index=True)
    # `None` while the stream is live. If the bot missed `stream.offline`, the time of the last message in the stream
    # (or `started_at`, without any).
    ended_at: Optional[datetime] = None
    # The chat messages of all viewers in the stream (not the bot's own), also of viewers who deleted their data.
    message_count: int = 0
    # When the last of them was sent (`None` without any).
    last_message_at: Optional[datetime] = None


@final
class TwitchChatterCount(SQLModel, table=True):
    """How many chat messages a viewer sent in a stream (#366). Personal data: deleted after
    `CHAT_ACTIVITY_RETENTION_DAYS` (counted from their last message in the stream), and listed, exported and deleted
    on the privacy page."""

    stream_id: int = Field(
        sa_column=Column(
            "stream_id",
            Integer,
            ForeignKey("twitchstream.id", ondelete="CASCADE"),
            primary_key=True,
        )
    )
    user_id: str = Field(primary_key=True, index=True)
    # The viewer's names as of their last message in the stream.
    user_login: str
    user_display_name: str
    message_count: int = 0
    last_message_at: datetime = Field(index=True)


@final
class ChatterTotal(SQLModel, table=True):
    """A viewer's chat messages of all time (#593, for the role rules of the permission system, #505): the same
    messages as the `TwitchChatterCount`s (only while a stream is live), added up over all streams. Personal data:
    deleted `CHAT_TOTALS_RETENTION_DAYS` after the viewer's last message, and listed, exported and deleted on the
    privacy page. See `chatbot2k.chat_activity`."""

    # `ChatPlatform.TWITCH.name` (only the Twitch chat counts for now).
    platform: str = Field(primary_key=True)
    user_id: str = Field(primary_key=True)
    # The viewer's names as of their last message.
    user_login: str
    user_display_name: str
    message_count: int = 0
    # In how many streams the viewer sent at least one message.
    stream_count: int = 0
    first_message_at: datetime
    last_message_at: datetime = Field(index=True)


@final
class StageLayer(SQLModel, table=True):
    """A layer of the Stage (#346): a plane of the overlay that shows elements (alerts, widgets) and plays sounds. The
    layers are drawn in the order of `position` (0 at the bottom). See `chatbot2k.stage.layers`."""

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(unique=True)
    position: int
    is_visible: bool = True
    # The layer's strip in the audio mixer (#435): the layers are its input channels. `volume` is the fader, as linear
    # gain (0.0 is off, 1.0 is 0 dB, up to +6 dB).
    input_gain_db: float = Field(default=0.0, sa_column=Column(Float, nullable=False, server_default=text("0")))
    volume: float = 1.0
    is_muted: bool = False
    is_soloed: bool = Field(default=False, sa_column=Column(Boolean, nullable=False, server_default=text("0")))
    # The strip's icon: a symbol in static/icons.svg (`chatbot2k.mixer.STRIP_ICONS`).
    icon: str = Field(default="layers", sa_column=Column(String, nullable=False, server_default=text("'layers'")))
    # The group its strip feeds (`None`: the master).
    group_id: Optional[int] = Field(
        default=None,
        sa_column=Column("group_id", Integer, ForeignKey("mixergroup.id", ondelete="SET NULL"), nullable=True),
    )
    # Whether its sounds stay audible while it's hidden (#433): a hidden layer mutes its sounds, unless the broadcaster
    # unmuted it while it was hidden. Muting it while it's hidden sets this back.
    plays_while_hidden: bool = Field(default=False, sa_column=Column(Boolean, nullable=False, server_default=text("0")))
    # Its strip's sends into groups (#398): the JSON of the list of `chatbot2k.mixer.SendSettings`.
    sends_json: str = Field(default="[]", sa_column=Column(Text, nullable=False, server_default=text("'[]'")))


@final
class StageSoundRoute(SQLModel, table=True):
    """Which layer a kind of sound (and, for alerts, the elements) goes to (#346): the routing table of the audio mixer
    (#435). A kind without a row plays on no layer: straight into the master (elements: above every layer, always
    visible)."""

    # A `SoundKind` value, e.g. "tts".
    sound_kind: str = Field(primary_key=True)
    layer_id: int = Field(
        sa_column=Column(
            "layer_id", Integer, ForeignKey("stagelayer.id", ondelete="CASCADE"), nullable=False, index=True
        )
    )


@final
class StageElement(SQLModel, table=True):
    """An element on the overlay that a script made persistent (#347): it stays after the script has ended, also when
    the bot restarts, until a script or the Stage page removes it. See `chatbot2k.stage.elements`."""

    # The element's handle, as scripts see it.
    id: str = Field(primary_key=True)
    # The element as the overlay gets it (`chatbot2k.stage.elements.ElementShow`, JSON).
    data: str
    created_at: datetime


@final
class DiscordScriptChannel(SQLModel, table=True):
    """A Discord channel that scripts post to with 'discord_send' (#367), by a name configured in the admin area, so
    that scripts never contain Discord channel IDs."""

    # Lowercase letters, digits, '-' and '_' (see `chatbot2k.discord_messages.channel_name_error`).
    name: str = Field(primary_key=True)
    # Discord's channel ID (a snowflake: up to 64 bits).
    discord_channel_id: int = Field(sa_column=Column(BigInteger, nullable=False))
    # The channel's name on Discord when it was chosen, to show it while Discord isn't reachable.
    discord_channel_name: str
    # Whether @everyone, @here and role mentions ping (opt-in). Mentions of users never do.
    allow_pings: bool = Field(default=False, sa_column_kwargs={"server_default": text("0")})


@final
class StageAsset(SQLModel, table=True):
    """A file the overlay shows or plays (#348): an image, GIF, video, sound or font that the broadcaster uploaded,
    referred to by its ID from alerts, templates and scripts (#704). See `chatbot2k.stage.assets`."""

    # The fixed ID (#704): `as_` and lowercase letters and digits (`chatbot2k.stage.assets.new_asset_id`; the bundled
    # assets have known ones, `BUNDLED_ASSETS`). It never changes.
    id: str = Field(primary_key=True)
    # The label people see, unique and editable: lowercase letters, digits, '-' and '_' (see
    # `chatbot2k.stage.assets.asset_name_error`).
    name: str = Field(unique=True)
    # An `AssetKind` value, e.g. "sound".
    kind: str
    # The file's name in `STAGE_ASSETS_DIRECTORY`. A new one for every upload, so that browsers (OBS) never use a
    # replaced file from their cache.
    filename: str
    size_bytes: int
    description: str = ""
    uploaded_at: datetime
    # How long it plays (#683): a sound's or video's length, one loop of a GIF (`chatbot2k.stage.asset_lengths`).
    # `None`: it has no length (images, fonts, still GIFs) or it couldn't be measured.
    length_ms: Optional[int] = None
    # Whether `length_ms` was measured (assets uploaded before #683 are measured once at startup).
    length_measured: bool = Field(default=False, sa_column_kwargs={"server_default": text("0")})
    # The SHA-256 of the file (#700, hex), to find an upload of the same file (`chatbot2k.stage.asset_hashes`).
    # `None`: uploaded before #700 and not hashed yet (that happens once at startup), or its file is missing.
    sha256: Optional[str] = Field(default=None, index=True)


@final
class StoredTemplate(SQLModel, table=True):
    """A template the broadcaster made (#578, for the alert editor #349), next to the built-in ones in code. See
    `chatbot2k.stage.stored_templates`. Its name never shadows a built-in template's."""

    __tablename__ = "stage_template"  # pyright: ignore[reportAssignmentType]

    # The template's name (`StageTemplate.name`: lowercase letters, digits, '-' and '_').
    name: str = Field(primary_key=True)
    # The JSON of the `chatbot2k.stage.templates.StageTemplate`, its timeline (#577) included.
    data: str
    created_at: datetime
    updated_at: datetime
    # The alert (#349) whose code generation made it (`None`: made by hand, or by an alert converted to a script).
    managed_by_alert_id: Optional[str] = Field(
        default=None,
        sa_column=Column(
            "managed_by_alert_id",
            String,
            ForeignKey("stage_alert.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )


@final
class StageAlert(SQLModel, table=True):
    """An alert made with the alert editor (#349, see `chatbot2k.alerts`): its draft and its published document (JSON
    of `chatbot2k.alerts.document.AlertDocument`). Deleted when the alert is deleted or converted to a script."""

    __tablename__ = "stage_alert"  # pyright: ignore[reportAssignmentType]

    # `al_…`, as in the document.
    id: str = Field(primary_key=True)
    # The document's name (unique, case doesn't matter; checked by the service).
    name: str = Field(unique=True)
    # A `TwitchEventKind` value; it never changes (a copy to another event is a new alert).
    event_kind: str
    # The draft at the history's pointer, and that revision's number (what operations' `base_revision` must be).
    draft_json: str
    draft_revision: int
    # The published document and the revision it was published from (`None`: never published).
    published_json: Optional[str] = None
    published_revision: Optional[int] = None
    # The script code generation wrote (A5).
    script_name: Optional[str] = Field(
        default=None,
        sa_column=Column("script_name", String, ForeignKey("script.name", ondelete="SET NULL"), nullable=True),
    )
    created_at: datetime
    updated_at: datetime


@final
class StageAlertRevision(SQLModel, table=True):
    """A snapshot of an alert's draft after an operation (#349): its undo and redo history. The last 100 revisions are
    kept, and every published one."""

    __tablename__ = "stage_alert_revision"  # pyright: ignore[reportAssignmentType]

    alert_id: str = Field(
        sa_column=Column("alert_id", String, ForeignKey("stage_alert.id", ondelete="CASCADE"), primary_key=True)
    )
    # Counts up from 1 per alert; numbers are never used again.
    revision: int = Field(primary_key=True)
    # The revision it was made from (what undo goes back to); `None` for the first one.
    parent_revision: Optional[int] = None
    document_json: str
    # The operation that made it: `{"op": …, "args": …, "summary": …}`.
    operation_json: str
    # Who made it: "ui", "assistant" or "mcp".
    author: str
    is_published: bool = False
    created_at: datetime


@final
class Quote(SQLModel, table=True):
    """A quote of something someone said in chat or on stream (#282, see `chatbot2k.quotes`). Personal data of the
    quoted person (deleted with their data) and of its creator (who is removed from it when they delete their data).

    IDs are never used again (`AUTOINCREMENT`), also not those of deleted quotes: `!quote 12` always means the same
    quote."""

    __table_args__ = {"sqlite_autoincrement": True}

    id: Optional[int] = Field(default=None, primary_key=True)
    # A `QuoteStatus` value: "pending", "approved" or "rejected".
    status: str = Field(index=True)
    # The chat it was created in (a `QuotePlatform` value: "twitch" or "discord").
    chat_platform: str
    # The quoted person: their platform, user ID there (`None` if unknown, e.g. the broadcaster while the channel isn't
    # connected) and names when the quote was created (names can change).
    quoted_platform: str
    quoted_user_id: Optional[str] = Field(default=None, index=True)
    quoted_login: str
    quoted_display_name: str
    # Who created the quote. All `None` after they deleted their data (the quote stays).
    creator_platform: Optional[str] = None
    creator_user_id: Optional[str] = Field(default=None, index=True)
    creator_login: Optional[str] = None
    creator_display_name: Optional[str] = None
    # What was said, as it was written (or typed in by the creator), and as a moderator corrected it (`None`: not
    # corrected). The corrected text is the one that is shown.
    original_text: str
    edited_text: Optional[str] = None
    # The ID of the quoted chat message, if it was quoted by replying to it.
    message_id: Optional[str] = Field(default=None, index=True)
    created_at: datetime
    # The stream at that time (Twitch only, while live): seconds since it started, its title, game and tags (JSON
    # list).
    stream_offset_seconds: Optional[int] = None
    stream_title: Optional[str] = None
    stream_game: Optional[str] = None
    stream_tags: Optional[str] = None
    # The moderator (or broadcaster) who approved or rejected it (their name), and when.
    decided_by: Optional[str] = None
    decided_at: Optional[datetime] = None
    # Hidden while the quoted person is banned from the Twitch channel; shown again after an unban.
    is_hidden_while_banned: bool = Field(default=False, sa_column_kwargs={"server_default": text("0")})


@final
class Role(SQLModel, table=True):
    """A role of the permission system (#505): who has it is decided by its rule, a v3 expression over the user
    (`chatbot2k.scripting.rules`). Settings (`CommandAudience`) and grants (`PermissionGrant`) store its ID. The
    broadcaster is a hard-coded role, not a row. See `chatbot2k.roles`."""

    id: Optional[int] = Field(default=None, primary_key=True)
    # The variant of the generated `Role` enum (UpperCamelCase, e.g. `Regulars`).
    key: str = Field(unique=True)
    name: str
    description: str = ""
    rule_source: str
    # Counts the changes (for conflict detection when editing, R6).
    revision: int = 1
    created_at: datetime
    updated_at: datetime


@final
class RoleMember(SQLModel, table=True):
    """A hand-picked member of a role (N2): the rule refers to the list with `users.hand_picked(user)`."""

    __table_args__ = (UniqueConstraint("role_id", "platform", "user_id"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    role_id: int = Field(
        sa_column=Column("role_id", Integer, ForeignKey("role.id", ondelete="CASCADE"), nullable=False, index=True)
    )
    # `ChatPlatform.TWITCH.name` or `ChatPlatform.DISCORD.name`.
    platform: str
    user_id: str
    # The user's name when they were added (names can change).
    user_name: str
    added_at: datetime


@final
class CommandAudience(SQLModel, table=True):
    """Who may use a chat command (#505): `kind` is "none" (no restriction), "role" (`role_id`) or "broadcaster". See
    `chatbot2k.roles.audiences`."""

    command_key: str = Field(primary_key=True)
    kind: str
    role_id: Optional[int] = Field(
        default=None, sa_column=Column("role_id", Integer, ForeignKey("role.id", ondelete="RESTRICT"), nullable=True)
    )


@final
class PermissionGrant(SQLModel, table=True):
    """The role that holds a named permission (#505, `chatbot2k.roles.permissions`). Without a row, only the
    broadcaster holds it."""

    permission_key: str = Field(primary_key=True)
    role_id: int = Field(
        sa_column=Column("role_id", Integer, ForeignKey("role.id", ondelete="RESTRICT"), nullable=False)
    )
