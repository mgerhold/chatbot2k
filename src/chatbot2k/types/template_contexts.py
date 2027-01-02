import hashlib
from datetime import datetime
from enum import StrEnum
from typing import Any
from typing import Literal
from typing import Optional
from typing import final
from urllib.parse import quote

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import computed_field

from chatbot2k.mixer import EffectSettings
from chatbot2k.moderation.reviews import ADMIN_REVIEWS_PATH
from chatbot2k.personal_data import PersonalData
from chatbot2k.roles.permissions import MODERATOR_AREA_PAGES
from chatbot2k.roles.permissions import Permission
from chatbot2k.types.clip_placement import ClipPlacement
from chatbot2k.types.user_info import LoginPlatform
from chatbot2k.types.user_info import UserInfo
from chatbot2k.types.user_info import Viewer


@final
class LiveBadge(BaseModel):
    """The LIVE badge in the app bar (#96), while the broadcaster's Twitch stream is live."""

    model_config = ConfigDict(frozen=True)

    # When the stream started (ISO 8601; the badge's script keeps the uptime in its tooltip current).
    started_at_iso: str
    # How long the stream has been live, e.g. "1 h 23 min".
    uptime: str
    channel_url: str


class CommonContext(BaseModel):
    model_config = ConfigDict(frozen=True)

    bot_name: str
    author_name: str
    copyright_year: int
    # The Twitch account of whoever is logged in (see `get_current_user`).
    current_user: Optional[UserInfo]
    profile_image_url: Optional[str]
    is_broadcaster: bool
    pending_clips_count: int
    unread_notifications_count: int
    total_notifications_count: int
    # Whoever is logged in, with Twitch or Discord (`None` if nobody is).
    viewer: Optional[Viewer] = None
    # The account the viewer can still connect (offered in the account menu): Twitch, or Discord if logging in with it
    # is set up. `None` if nobody is logged in or both accounts are connected.
    connectable_platform: Optional[LoginPlatform] = None
    # The broadcaster logged in with Discord (linked to their Twitch account): the admin area needs a Twitch login.
    admin_needs_twitch_login: bool = False
    # The named permissions whoever is logged in holds (#505; all of them for the broadcaster, see
    # `chatbot2k.roles.web`). Templates ask e.g. `"tts.control" in permissions`.
    permissions: frozenset[Permission] = frozenset()
    # The LIVE badge in the app bar (#96; `None` while the stream is offline). See `chatbot2k.live_badge`.
    live_badge: Optional[LiveBadge] = None
    # Quotes waiting for a moderator's approval (#282).
    pending_quotes_count: int = 0

    @computed_field
    @property
    def moderator_area_page(self) -> Optional[str]:
        """The first page of the moderator area whoever is logged in may open (a route name; `None`: none of them)."""
        return next((page for page, permission in MODERATOR_AREA_PAGES if permission in self.permissions), None)


@final
class ErrorContext(CommonContext):
    model_config = ConfigDict(frozen=True)

    error_detail: str
    status_code: int = 500


@final
class LoginContext(CommonContext):
    model_config = ConfigDict(frozen=True)

    twitch_login_url: str
    # `None` if logging in with Discord isn't set up.
    discord_login_url: Optional[str] = None


@final
class Command(BaseModel):
    model_config = ConfigDict(frozen=True)

    aliases: list[str]
    description: str
    required_permission_level: str


@final
class DictionaryEntry(BaseModel):
    model_config = ConfigDict(frozen=True)

    word: str
    explanation: str


@final
class Constant(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    text: str


@final
class ScriptCommandData(BaseModel):
    model_config = ConfigDict(frozen=True)

    command: str
    aliases: list[str]
    # `None` if the code isn't public (or couldn't be fetched from its URL).
    source_code: Optional[str]
    source_code_url: Optional[str]
    # The script's "show code publicly" setting.
    is_code_public: bool = True
    # The badge of commands above viewer level ("Mods", "Broadcaster").
    permission_badge: Optional[str] = None

    @computed_field
    @property
    def dom_id(self) -> str:
        """A stable HTML id for the script's card (command names may contain characters ids can't)."""
        return "script-" + hashlib.sha256(self.command.lower().encode()).hexdigest()[:12]


@final
class SoundboardCommand(BaseModel):
    model_config = ConfigDict(frozen=True)

    command: str
    aliases: list[str]
    clip_url: str
    uploader_twitch_login: Optional[str]
    uploader_twitch_display_name: Optional[str]
    volume: float
    uploaded_at: Optional[datetime] = None
    # Upload date in the configured locale, e.g. "17 Jun 2026".
    uploaded_at_display: Optional[str] = None
    # How the clip player shows the file (see `get_clip_media()`).
    media: Literal["audio", "video"] = "audio"
    format: str = ""
    playable: bool = True
    # Where a video shows on the overlay (`None`: the whole canvas, #432).
    placement: Optional[ClipPlacement] = None
    # Who may play it in chat (#505, R7; `chatbot2k.roles.audiences.audience_text`). Only in the admin area.
    audience: str = "none"

    @computed_field
    @property
    def dom_id(self) -> str:
        """A stable HTML id for the clip's row (command names can contain characters that aren't valid in CSS
        selectors)."""
        return "clip-" + hashlib.sha256(self.command.lower().encode()).hexdigest()[:12]

    @computed_field
    @property
    def url_name(self) -> str:
        """The command name as a URL path segment. Names can be regular expressions, e.g. "bonk(s|ed)?", and a "?"
        or "#" would otherwise end the path."""
        return quote(self.command, safe="")


@final
class SoundboardSortBy(StrEnum):
    NAME = "name"
    DATE = "date"


@final
class SortOrder(StrEnum):
    ASC = "asc"
    DESC = "desc"


@final
class MainPageSection(StrEnum):
    COMMANDS = "commands"
    CONSTANTS = "constants"
    SCRIPTS = "scripts"
    DICTIONARY = "dictionary"
    SOUNDBOARD = "soundboard"


@final
class MainPageContext(CommonContext):
    model_config = ConfigDict(frozen=True)

    commands: list[Command]
    dictionary_entries: list[DictionaryEntry]
    constants: list[Constant]
    script_commands: list[ScriptCommandData]
    soundboard_commands: list[SoundboardCommand]
    active_section: MainPageSection
    sort_by: SoundboardSortBy
    order: SortOrder
    is_soundboard_enabled: bool


@final
class AdminDashboardActivePage(StrEnum):
    OVERVIEW = "overview"
    GENERAL_SETTINGS = "general_settings"
    CONSTANTS = "constants"
    BROADCASTS = "broadcasts"
    LIVE_NOTIFICATIONS = "live_notifications"
    DISCORD_CHANNELS = "discord_channels"
    SOUNDBOARD = "soundboard"
    PENDING_CLIPS = "pending_clips"
    ENTRANCE_SOUNDS = "entrance_sounds"
    AUTOMATIC_SHOUTOUTS = "automatic_shoutouts"
    EVENT_ACTIONS = "event_actions"
    EVENT_LOG = "event_log"
    TWITCH_CHANNEL = "twitch_channel"
    SCRIPTS = "scripts"
    TEXT_MODERATION = "text_moderation"
    COMPONENTS = "components"
    MIXER = "mixer"
    STAGE = "stage"
    ASSETS = "assets"
    ALERTS = "alerts"
    ROLES = "roles"
    PERMISSIONS = "permissions"
    CHAT_COMMANDS = "chat_commands"
    # The pages shared with the moderator area (#495): the same values as there (`ModerationActivePage`).
    TTS_QUEUE = "tts_queue"
    LANES = "lanes"
    QUOTES = "quotes"


class AdminContext(CommonContext):
    model_config = ConfigDict(frozen=True)

    active_page: AdminDashboardActivePage


@final
class SettingField(BaseModel):
    """One field of the General Settings form."""

    model_config = ConfigDict(frozen=True)

    name: str  # The form field's name.
    label: str
    help: str
    # "switch": on/off, with the value "true" or "false".
    input: Literal["text", "number", "timezone", "locale", "switch", "select"]
    value: str
    error: Optional[str] = None
    minimum: Optional[int] = None
    unit: Optional[str] = None  # Shown after number fields, e.g. "seconds".
    # The choices of a "select": (value, label).
    options: list[tuple[str, str]] = []


@final
class SettingsGroup(BaseModel):
    model_config = ConfigDict(frozen=True)

    title: str
    description: str
    fields: list[SettingField]


@final
class AdminGeneralSettingsContext(AdminContext):
    model_config = ConfigDict(frozen=True)

    groups: list[SettingsGroup]
    available_timezones: list[str]
    available_locales: list[tuple[str, str]]


@final
class AdminConstantsContext(AdminContext):
    model_config = ConfigDict(frozen=True)

    constants: list[Constant]


@final
class Broadcast(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: int
    interval_seconds: int
    interval_display: str  # E.g. "every 30 min".
    message: str
    preview: str  # The rendered message (e.g. with constants replaced).
    preview_html: str  # The rendered message, formatted as Markdown (sanitized HTML).
    alias_command: Optional[str]


@final
class AdminBroadcastsContext(AdminContext):
    model_config = ConfigDict(frozen=True)

    broadcasts: list[Broadcast]
    static_commands: list[str]


@final
class LiveNotificationChannel(BaseModel):
    model_config = ConfigDict(frozen=True)

    notification_channel_id: int
    broadcaster_name: str
    broadcaster_id: str
    broadcaster_profile_image_url: str
    broadcaster_twitch_url: str
    text_template: str
    target_channel: str
    # When the channel was live (#97, see `chatbot2k.monitored_channel_status.ChannelLiveStatus`).
    is_live: bool = False
    live_status: str = "Not seen live yet"
    live_status_tooltip: Optional[str] = None
    live_status_iso: Optional[str] = None
    live_sort_key: float = 0.0


@final
class AdminLiveNotificationsContext(AdminContext):
    model_config = ConfigDict(frozen=True)

    channels: list[LiveNotificationChannel]
    discord_text_channels: Optional[list[str]]


@final
class DiscordScriptChannelEntry(BaseModel):
    """A Discord channel that scripts post to with 'discord_send', by its name (Discord Channels page)."""

    model_config = ConfigDict(frozen=True)

    name: str
    # As text, since the IDs are too large for JavaScript's numbers.
    discord_channel_id: str
    # Empty if it isn't known (entered by ID while Discord wasn't reachable).
    discord_channel_name: str
    # Whether @everyone, @here and role mentions ping.
    allow_pings: bool = False


@final
class AdminDiscordChannelsContext(AdminContext):
    model_config = ConfigDict(frozen=True)

    channels: list[DiscordScriptChannelEntry]


@final
class AssetEntry(BaseModel):
    """An asset of the Stage (#348) on the Assets page."""

    model_config = ConfigDict(frozen=True)

    # The fixed ID (#704).
    id: str
    name: str
    # An `AssetKind` value.
    kind: str
    kind_label: str
    url: str
    # E.g. "PNG".
    format: str
    size_label: str
    # How long it plays, e.g. "2.1 s" (empty: no length, e.g. an image).
    length_label: str = ""
    description: str


@final
class AssetKindLimit(BaseModel):
    """The formats and the largest file of a kind of asset (Assets page)."""

    model_config = ConfigDict(frozen=True)

    label: str
    formats: str
    max_megabytes: int


@final
class AdminAssetsContext(AdminContext):
    model_config = ConfigDict(frozen=True)

    assets: list[AssetEntry]
    limits: list[AssetKindLimit]
    # The `accept` attribute of the file input.
    accept: str
    max_upload_bytes: int
    max_name_length: int


@final
class AlertListEntry(BaseModel):
    """An alert on the Alerts page (#349). `is_enabled`: whether its script plays (`None`: never published)."""

    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    event: str
    event_label: str
    variant_count: int
    lane: str
    run_mode: str
    is_published: bool
    has_unpublished_changes: bool
    is_enabled: Optional[bool]


@final
class AdminAlertsContext(AdminContext):
    model_config = ConfigDict(frozen=True)

    alerts: list[AlertListEntry]
    # E.g. "2 alerts react to follows": all of them play.
    warnings: list[str]
    # The event kinds of the "New alert" form: (value, label).
    event_kinds: list[tuple[str, str]]


@final
class AdminAlertEditorContext(AdminContext):
    """The alert editor (#349): `editor` is what `admin/partials/alert_editor.html` shows (see
    `chatbot2k.routes.admin_alerts`)."""

    model_config = ConfigDict(frozen=True)

    editor: dict[str, Any]


@final
class MixerChoice(BaseModel):
    """An option of a routing choice on the mixer page (#398): grayed out (`is_disabled`) if it would make a loop."""

    model_config = ConfigDict(frozen=True)

    value: str
    label: str
    is_disabled: bool = False


@final
class MixerSendControl(BaseModel):
    """A send of a layer's strip (#398, see `chatbot2k.mixer.SendSettings`)."""

    model_config = ConfigDict(frozen=True)

    id: int
    group_id: int
    group_name: str
    level_db: float
    is_on: bool
    # "pre_fader" or "post_fader".
    tap: str
    # The groups it can go into (its own included), grayed out where it would loop.
    target_choices: list[MixerChoice]


@final
class MixerChannelControl(BaseModel):
    """A strip of the audio mixer (#435: a layer, a group or the master; see `chatbot2k.mixer`), on the mixer page and
    the admin overview."""

    model_config = ConfigDict(frozen=True)

    # The strip's key: "master", "layer-<id>" or "group-<id>".
    channel: str
    # "master", "layer" or "group".
    kind: str
    label: str
    # The name of its icon in static/icons.svg.
    icon: str
    input_gain_db: float
    # The fader, as linear gain.
    volume: float
    # Whether its mute button shows it muted (for a layer also while it's hidden, #433).
    is_muted: bool
    # A hidden layer (#433).
    is_hidden: bool = False
    # A hidden, silent layer: the mute button is grayed out (unmuting plays it while hidden).
    is_muted_while_hidden: bool = False
    is_soloed: bool
    # Its effect chain, in signal order (#398).
    effects: list[EffectSettings]
    # For the strips of the mixer page (see `chatbot2k.utils.desk_fader`).
    fader_position: float
    fader_label: str
    input_gain_label: str
    # A layer: the group it feeds (`None`: the master).
    group_id: Optional[int] = None
    # A layer: the kinds of sound routed to it (their names).
    sources: list[str] = []
    # A layer: the groups it can go into, grayed out where it would loop (#398).
    group_choices: list[MixerChoice] = []
    # A layer: its sends, and the groups a new send can go into (#398).
    sends: list[MixerSendControl] = []
    send_choices: list[MixerChoice] = []
    # A group: where it goes ("master", "none" or a side-chain target's effect key), and the choices (#398).
    output: str = "master"
    output_choices: list[MixerChoice] = []


@final
class MixerRouteRow(BaseModel):
    """A row of the mixer's routing table (#435): where a kind of sound goes."""

    model_config = ConfigDict(frozen=True)

    kind: str
    label: str
    icon: str
    # `None`: straight to the master.
    layer_id: Optional[int]


@final
class MixerGroupRow(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: int
    name: str


@final
class MixerLayerOutputRow(BaseModel):
    """A layer in the "Add group" dialog of the mixer page (#456): where it goes now (`group_name`: `None` for the
    master)."""

    model_config = ConfigDict(frozen=True)

    id: int
    name: str
    group_name: Optional[str]


@final
class AdminSectionSummary(BaseModel):
    """One admin section on the overview: its name, link and how many entries it has (e.g. 3 "clips")."""

    model_config = ConfigDict(frozen=True)

    # The page key of the menu entry (see `chatbot2k.admin_navigation`).
    page: str
    label: str
    route_name: str
    # `None` for sections without entries, which show only `unit` (e.g. "connected").
    count: Optional[int]
    unit: str


@final
class AdminSectionGroup(BaseModel):
    """The section tiles of one group of the admin menu, for the overview."""

    model_config = ConfigDict(frozen=True)

    label: str
    sections: list[AdminSectionSummary]


@final
class RedemptionCard(BaseModel):
    """A channel point redemption in the list of the Scripts page (rewards)."""

    model_config = ConfigDict(frozen=True)

    id: str
    reward_title: str
    user_display_name: str
    user_input: str
    redeemed_at: str  # Formatted for the broadcaster's locale and time zone.
    redeemed_at_iso: str
    # A `RedemptionStatus` value: "running", "held", "fulfilled" or "refunded".
    status: str
    # Why it was refunded, as the viewer was told.
    reason: Optional[str]
    # What went wrong, for the broadcaster.
    error: Optional[str]
    # Why a moderator was asked, and what they decided (a `ReviewDecision` value).
    review_reason: Optional[str] = None
    review_decision: Optional[str] = None
    # The moderator who allowed or refused the text.
    review_decided_by: Optional[str] = None


@final
class EventScriptRunCard(BaseModel):
    """A run of an event script for an event in the list of the Event Log page (#340)."""

    model_config = ConfigDict(frozen=True)

    script_name: str
    is_running: bool
    # What the script printed (`None`: nothing).
    output: Optional[str]
    # Why it failed, with the line of the script that ran then (if known).
    error: Optional[str]
    error_line: Optional[int]
    # E.g. assets that don't exist (#348).
    warnings: list[str] = []


@final
class EventReplayCard(BaseModel):
    """A replay of an event in the list of the Event Log page (#418): when it started, and the runs it started."""

    model_config = ConfigDict(frozen=True)

    replayed_at: str  # Formatted for the broadcaster's locale and time zone.
    replayed_at_iso: str
    runs: list[EventScriptRunCard]


@final
class TwitchEventCard(BaseModel):
    """A Twitch event in the list of the Event Log page."""

    model_config = ConfigDict(frozen=True)

    message_id: str
    # A `TwitchEventKind` value (or "redemption"), and how the filter calls it.
    kind: str
    kind_label: str
    # What happened, e.g. "alice cheered 100 bits".
    description: str
    # The viewer's text (resubs and cheers).
    message: Optional[str]
    occurred_at: str  # Formatted for the broadcaster's locale and time zone.
    occurred_at_iso: str
    # What the event scripts did with it (#340): an `EventScriptsOutcome` value, and its runs of event scripts.
    outcome: Optional[str]
    runs: list[EventScriptRunCard] = []
    # The replays by the broadcaster (#343, #418), after the runs when the event came in, the oldest first.
    replays: list[EventReplayCard] = []
    # Whether it can be replayed (not redemptions, which no event script reacts to).
    is_replayable: bool = True


@final
class AdminEventLogContext(AdminContext):
    model_config = ConfigDict(frozen=True)

    # The kind shown (`None`: all), and the kinds to choose from: (value, label).
    kind_filter: Optional[str]
    kinds: list[tuple[str, str]]
    events: list[TwitchEventCard]
    retention_days: int


@final
class RewardScriptCard(BaseModel):
    """A reward script in the list of the admin page."""

    model_config = ConfigDict(frozen=True)

    id: str
    title: str
    cost: int
    background_color: str
    # "hidden", "visible" or "paused" (on Twitch).
    visibility: Literal["hidden", "visible", "paused"]
    # A `SyncState` value.
    sync: str
    # The settings that differ on Twitch.
    differences: list[str]
    # Whether the script reads texts out (calls 'tts_say'), so the reward is paused while TTS is off.
    is_tts: bool = False
    # Whether the bot paused the reward because TTS is off.
    is_paused_for_tts: bool = False
    # Why the script is disabled (`Script.compile_error`): it doesn't compile anymore after a change of the language.
    compile_error: Optional[str] = None
    # Whether the script is switched off (#431, `Script.is_switched_off`).
    is_switched_off: bool = False
    # Whether the switch-over to the new language converted the script and nobody saved it since
    # (`Script.migration_notes`): the card asks to review it.
    is_converted: bool = False
    # Whether the bot paused the reward because the script is switched off.
    is_paused_while_off: bool = False
    # The name of the reward's script (`Script.name`), for switching it off and on.
    script_name: str = ""

    # Whether the card has the Run button (#491: a new-language script that compiles).
    can_run: bool = False

    @computed_field
    @property
    def dom_id(self) -> str:
        """The HTML id of the reward's card (replaced after switching the script off or on)."""
        return f"reward-script-{self.id}"


@final
class CommandScriptCard(BaseModel):
    """A script with chat command triggers in the list of the Scripts page."""

    model_config = ConfigDict(frozen=True)

    script_name: str
    # The commands, with "!".
    commands: list[str]
    # Who may run it from chat, above viewer level ("Mods", "Broadcaster").
    permission_badge: Optional[str]
    is_code_public: bool
    # Whether the code is fetched from a URL.
    is_from_url: bool
    # Why the script is disabled (`Script.compile_error`): it doesn't compile anymore after a change of the language.
    compile_error: Optional[str] = None
    # Whether the script is switched off (#431, `Script.is_switched_off`).
    is_switched_off: bool = False
    # Whether the switch-over to the new language converted the script and nobody saved it since
    # (`Script.migration_notes`): the card asks to review it.
    is_converted: bool = False

    # Whether the card has the Run button (#491: a new-language script that compiles).
    can_run: bool = False

    @computed_field
    @property
    def dom_id(self) -> str:
        """A stable HTML id for the script's card (script names may contain characters ids can't)."""
        return "command-script-" + hashlib.sha256(self.script_name.encode()).hexdigest()[:12]


@final
class EventScriptTemplateCard(BaseModel):
    """A template for new event scripts (#436, `chatbot2k.event_script_templates`) in "New from template"."""

    model_config = ConfigDict(frozen=True)

    id: str
    title: str
    description: str
    # The kinds of events it reacts to, as the Event Log's filter names them (e.g. "Follows").
    events: list[str]


@final
class EventScriptCard(BaseModel):
    """A script with Twitch event triggers in the list of the Scripts page (#340)."""

    model_config = ConfigDict(frozen=True)

    script_name: str
    # The kinds of events it reacts to, as the Event Log's filter names them (e.g. "Follows").
    events: list[str]
    # Why the script is disabled (`Script.compile_error`): it doesn't compile anymore after a change of the language.
    compile_error: Optional[str] = None
    # Whether the script is switched off (#431, `Script.is_switched_off`).
    is_switched_off: bool = False
    # Whether the switch-over to the new language converted the script and nobody saved it since
    # (`Script.migration_notes`): the card asks to review it.
    is_converted: bool = False

    # Whether the card has the Run button (#491: a new-language script that compiles).
    can_run: bool = False
    # The ID of the alert that generated the script (#349, `Script.managed_by_alert_id`): the card shows "Alert", and
    # the script opens read-only.
    alert: Optional[str] = None

    @computed_field
    @property
    def dom_id(self) -> str:
        """A stable HTML id for the script's card (script names may contain characters ids can't)."""
        return "event-script-" + hashlib.sha256(self.script_name.encode()).hexdigest()[:12]


@final
class ScriptFilterTab(BaseModel):
    """A tab of the filter by trigger kind on the Scripts page."""

    model_config = ConfigDict(frozen=True)

    # A `TriggerKind` value, or `None` for all scripts.
    trigger: Optional[str]
    label: str
    count: int


@final
class AdminScriptsContext(AdminContext):
    """The Scripts page (#337): all scripts, or those with one kind of trigger (`trigger_filter`). The reward fields
    are only filled when rewards are shown."""

    model_config = ConfigDict(frozen=True)

    # A `TriggerKind` value, or `None` for all scripts.
    trigger_filter: Optional[str]
    filters: list[ScriptFilterTab]
    command_scripts: list[CommandScriptCard] = []
    event_scripts: list[EventScriptCard] = []
    # "New from template" (#436), when event scripts are shown.
    event_script_templates: list[EventScriptTemplateCard] = []
    reward_scripts: list[RewardScriptCard] = []
    # The latest redemptions, the newest first.
    redemptions: list[RedemptionCard] = []
    redemption_retention_days: int = 0
    is_channel_connected: bool = False
    # All custom rewards of the channel, or `None` if Twitch couldn't be asked.
    total_rewards: Optional[int] = None
    max_rewards: int = 0
    # Why Twitch couldn't be asked.
    error: Optional[str] = None
    # Whether there are terms for the text moderation (without any, texts aren't really checked).
    has_terms: bool = True
    # Whether TTS is on (`!tts on` / `!tts off`).
    is_tts_enabled: bool = True
    # The page for uncertain texts: the TTS queue of the admin workspace.
    reviews_path: str = ADMIN_REVIEWS_PATH


@final
class ModerationTermCard(BaseModel):
    """A term in the list of the text moderation page."""

    model_config = ConfigDict(frozen=True)

    id: int
    term: str
    # A `TermMatch` value.
    match: str
    # A `TermAction` value.
    action: str
    # Imported from the channel's blocked terms on Twitch.
    is_from_twitch: bool = False
    # The name of the language of the bundled list it was imported from, or `None` if it was added by hand.
    language: Optional[str]


@final
class ModerationLanguageCard(BaseModel):
    """A bundled term list that can be imported."""

    model_config = ConfigDict(frozen=True)

    code: str
    name: str
    term_count: int
    imported_count: int


@final
class TwitchModerationCard(BaseModel):
    """The channel's own moderation on Twitch (#314), on the text moderation page."""

    model_config = ConfigDict(frozen=True)

    is_connected: bool
    # Whether the bot may read the blocked terms, and asks AutoMod (otherwise reconnecting grants it).
    can_import: bool
    uses_automod: bool
    imported_count: int


@final
class AdminTextModerationContext(AdminContext):
    model_config = ConfigDict(frozen=True)

    languages: list[ModerationLanguageCard]
    twitch: TwitchModerationCard
    max_term_length: int
    max_try_length: int
    # The page for uncertain texts: the TTS queue of the admin workspace.
    reviews_path: str = ADMIN_REVIEWS_PATH


@final
class ReviewCard(BaseModel):
    """A redemption that waits for a moderator's decision."""

    model_config = ConfigDict(frozen=True)

    id: str
    reward_title: str
    user_display_name: str
    # The text the moderator decides about.
    text: str
    # Why the check wasn't sure (e.g. the term and what was found).
    reason: str
    # `None` if unknown.
    minutes_left: Optional[int]
    # Whether the bot is waiting for the decision right now (not e.g. while it restarts).
    is_waiting: bool


@final
class TtsQueueCard(BaseModel):
    """A text in the moderators' view of the TTS queue."""

    model_config = ConfigDict(frozen=True)

    id: str
    text: str
    # `None` for texts that don't come from a redemption.
    user_display_name: Optional[str]
    reward_title: Optional[str]
    # E.g. "Sentence 2 of 4" (only for the text being read out).
    progress: Optional[str] = None
    # A `TtsOutcome` value, for finished texts.
    outcome: Optional[str] = None
    skipped_by: Optional[str] = None
    # When it was queued, or finished (for finished texts), formatted.
    time: str


@final
class TtsQueueView(BaseModel):
    """Everything the TTS queue page shows (and reloads when something changes)."""

    model_config = ConfigDict(frozen=True)

    is_enabled: bool
    playing: Optional[TtsQueueCard]
    waiting: list[TtsQueueCard]
    recent: list[TtsQueueCard]
    reviews: list[ReviewCard]


@final
class LaneRunCard(BaseModel):
    """A run in a lane (#342), on the Lanes page."""

    model_config = ConfigDict(frozen=True)

    id: str
    script_name: str
    # What started it, e.g. "!hello", "Reward “Hydrate”", "Event: follow".
    trigger: str
    user: Optional[str]
    # When it started waiting (or started, for the running run), formatted.
    time: str


@final
class LaneCard(BaseModel):
    """A lane on the Lanes page: what runs and what waits."""

    model_config = ConfigDict(frozen=True)

    name: str
    running: Optional[LaneRunCard]
    waiting: list[LaneRunCard]
    max_waiting_runs: int
    max_age_seconds: int
    # The scripts in the lane, with their run modes ("Queue", "Drop if busy").
    scripts: list[tuple[str, str]]


@final
class DroppedRunCard(BaseModel):
    """A run that was dropped from its lane, or cancelled when its lane was cleared."""

    model_config = ConfigDict(frozen=True)

    script_name: str
    trigger: str
    user: Optional[str]
    message: str
    time: str


@final
class LanesView(BaseModel):
    """What the Lanes page shows live (and reloads when something changes)."""

    model_config = ConfigDict(frozen=True)

    lanes: list[LaneCard]
    recent_drops: list[DroppedRunCard]


@final
class LaneLimitsForm(BaseModel):
    """The limits of a lane in the Lanes page's "Limits" section, as entered, with the errors by field name."""

    model_config = ConfigDict(frozen=True)

    name: str
    max_waiting_runs: str
    max_age_seconds: str
    is_default: bool
    errors: dict[str, str] = {}


@final
class ModerationActivePage(StrEnum):
    """The pages of the moderator area (#320)."""

    DASHBOARD = "dashboard"
    # The same value as on the broadcaster's page: both use `admin/pending_clips.html`.
    PENDING_CLIPS = "pending_clips"
    TTS_QUEUE = "tts_queue"
    LANES = "lanes"
    QUOTES = "quotes"


class ModerationContext(CommonContext):
    model_config = ConfigDict(frozen=True)

    active_page: ModerationActivePage
    # Texts that wait for a moderator (the badge of the TTS queue).
    held_texts_count: int = 0


class WorkspacePageContext(ModerationContext):
    """A page shown in the moderator area and in the broadcaster's admin workspace (#495): the template extends
    `layout`. `active_page` has the same value as the admin workspace's (`AdminDashboardActivePage`)."""

    model_config = ConfigDict(frozen=True)

    layout: str = "moderation/base.html"
    eyebrow: str


@final
class ModerationTtsContext(WorkspacePageContext):
    model_config = ConfigDict(frozen=True)

    queue: TtsQueueView


@final
class ModerationLanesContext(WorkspacePageContext):
    model_config = ConfigDict(frozen=True)

    lanes: LanesView
    limits: list[LaneLimitsForm]
    default_max_waiting_runs: int
    default_max_age_seconds: int


@final
class QuoteCard(BaseModel):
    """A quote on the Quotes page (#282). Texts and names are escaped by the template."""

    model_config = ConfigDict(frozen=True)

    id: int
    # "pending", "approved" or "rejected".
    status: str
    # The text that is shown (the corrected one, if any), and the original if it was corrected.
    text: str
    original_text: Optional[str]
    quoted_name: str
    # "Twitch" or "Discord".
    quoted_platform: str
    # `None` after the creator deleted their data.
    creator_name: Optional[str]
    created_at: str  # Formatted for the broadcaster's locale and time zone.
    # Where it was created: "Twitch" or "Discord".
    chat: str
    # The stream when it was created, e.g. "1:23:45 into “Coding” (Software)" (`None` if not on stream).
    stream: Optional[str]
    # Who approved or rejected it.
    decided_by: Optional[str]
    is_hidden_while_banned: bool


@final
class QuotesNotice(BaseModel):
    model_config = ConfigDict(frozen=True)

    tone: Literal["success", "info", "warning", "danger"]
    title: str


@final
class QuotesPageContext(WorkspacePageContext):
    model_config = ConfigDict(frozen=True)

    pending: list[QuoteCard]
    quotes: list[QuoteCard]
    # How many quotes match the search and the status filter (more than `quotes` if there are too many to show).
    total: int
    search: str
    # "" (all), "pending", "approved" or "rejected".
    status: str
    notice: Optional[QuotesNotice] = None


@final
class ModeratorActivityEntry(BaseModel):
    """A line of "Who did what" in the moderator area."""

    model_config = ConfigDict(frozen=True)

    moderator_name: str
    # "web" or "chat".
    source: str
    description: str
    happened_at: str  # Formatted for the broadcaster's locale and time zone.
    happened_at_iso: str


@final
class ModerationDashboardContext(ModerationContext):
    model_config = ConfigDict(frozen=True)

    is_soundboard_enabled: bool
    is_tts_enabled: bool
    redemptions: list[RedemptionCard]
    activities: list[ModeratorActivityEntry]
    activity_retention_days: int


@final
class PageNotice(BaseModel):
    """An inline banner at the top of a page, e.g. the result of an action after a redirect."""

    model_config = ConfigDict(frozen=True)

    tone: Literal["info", "success", "warning", "danger"]
    title: str
    message: Optional[str] = None


@final
class ChannelConnectionDetail(BaseModel):
    model_config = ConfigDict(frozen=True)

    label: str
    value: str
    # Set for dates, for the `<time>` element.
    iso: Optional[str] = None


@final
class AdminTwitchChannelContext(AdminContext):
    model_config = ConfigDict(frozen=True)

    # A `ChannelConnectionState` value.
    state: str
    channel: str
    details: list[ChannelConnectionDetail]
    error: Optional[str]
    notice: Optional[PageNotice]
    # The URL to register with the bot's Twitch app (shown while connecting isn't set up), with a placeholder host.
    callback_url: str
    # Permissions the connection lacks that features would like (e.g. `moderation:read`): reconnecting grants them.
    missing_optional_scopes: list[str] = []
    # What they are for, e.g. "moderator:read:blocked_terms: import your channel's blocked terms ...".
    missing_optional_scope_purposes: list[str] = []


@final
class AdminOverviewContext(AdminContext):
    model_config = ConfigDict(frozen=True)

    section_groups: list[AdminSectionGroup]
    is_soundboard_enabled: bool
    mixer_channels: list[MixerChannelControl]
    # The scripts disabled because they don't compile anymore (see `chatbot2k.script_versions`): (name, error).
    disabled_scripts: list[tuple[str, str]] = []


@final
class AdminMixerContext(AdminContext):
    """The mixer page (#392, #435): a strip per layer (the top one first), then the groups, then the master."""

    model_config = ConfigDict(frozen=True)

    mixer_channels: list[MixerChannelControl]
    routes: list[MixerRouteRow]
    groups: list[MixerGroupRow]
    # (layer id, name), the top one first.
    layer_choices: list[tuple[int, str]]
    # The layers (the top one first) and where they go, for the "Add group" dialog (#456).
    layer_outputs: list[MixerLayerOutputRow]
    # The icons a strip can have.
    strip_icons: list[str]
    max_group_name_length: int
    max_groups: int
    # The dB scale beside the faders: (label, position in % of the travel, whether it's 0 dB).
    fader_scale: list[tuple[str, float, bool]]
    # The "Add effect" menu (#398): (type, name, description).
    effect_menu: list[tuple[str, str, str]]
    # The name of each type of effect.
    effect_labels: dict[str, str]
    max_effects: int
    # How many sends a layer can have (#398).
    max_sends: int


@final
class StageLayerRow(BaseModel):
    """A layer on the Stage page (#346)."""

    model_config = ConfigDict(frozen=True)

    id: int
    name: str
    is_visible: bool
    # Linear gain, 0.0 to 1.0.
    volume: float
    # Whether its mute button shows it as muted: the broadcaster's mute, or hidden (#433).
    is_muted: bool
    # Hidden and silent: the mute button shows it muted and grayed out, but unmuting plays it while it stays hidden.
    is_muted_while_hidden: bool
    is_top: bool
    is_bottom: bool
    # The kinds of sound that play on it (their names, e.g. "TTS").
    routed_kinds: list[str]


@final
class StageSoundRouteRow(BaseModel):
    """Which layer a kind of sound plays on (`None`: no layer)."""

    model_config = ConfigDict(frozen=True)

    kind: str
    label: str
    layer_id: Optional[int]
    help: Optional[str] = None


@final
class StageOverlayStatusView(BaseModel):
    """The overlays connected to the server (not counting the Stage page's previews)."""

    model_config = ConfigDict(frozen=True)

    count: int
    # What they render with, e.g. ["WebGL"].
    renderers: list[str]
    is_rendering_unavailable: bool
    renderer_errors: list[str]


@final
class StageTemplateRow(BaseModel):
    """A template elements are made from (#347), for the Stage page's test form."""

    model_config = ConfigDict(frozen=True)

    name: str
    description: str
    duration_seconds: float


@final
class StageElementRow(BaseModel):
    """A persistent element on the overlay (#347)."""

    model_config = ConfigDict(frozen=True)

    id: str
    template: str
    text: str
    # `None`: above every layer.
    layer_name: Optional[str]


@final
class StageElementsView(BaseModel):
    """The elements on the overlay right now (#347)."""

    model_config = ConfigDict(frozen=True)

    persistent: list[StageElementRow]
    # Elements of running scripts (and tests), which leave on their own.
    showing_count: int


@final
class AdminStageContext(AdminContext):
    """The Stage page (#346)."""

    model_config = ConfigDict(frozen=True)

    # The overlay's full URL with its key (only the broadcaster sees it).
    overlay_url: str
    # The same with the key masked: shown until "Reveal" is pressed (#430).
    masked_overlay_url: str
    # The preview's (relative) URL.
    preview_url: str
    overlay_status: StageOverlayStatusView
    # The top layer first.
    layers: list[StageLayerRow]
    sound_routes: list[StageSoundRouteRow]
    max_layer_name_length: int
    templates: list[StageTemplateRow]
    enter_animations: list[str]
    max_text_length: int
    elements: StageElementsView


@final
class AdminSoundboardContext(AdminContext):
    model_config = ConfigDict(frozen=True)

    soundboard_commands: list[SoundboardCommand]
    existing_commands: list[str]
    sort_by: SoundboardSortBy
    order: SortOrder
    is_soundboard_enabled: bool


@final
class PendingClip(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: int
    command: str
    clip_url: str
    may_persist_uploader_info: bool
    # The uploader's note for the reviewer (#125).
    note: Optional[str] = None
    uploader_twitch_login: str
    uploader_twitch_display_name: str
    # "audio" or "video", e.g. "MP3", and whether browsers can play the file (see `get_clip_media()`).
    media: Literal["audio", "video"]
    format: str
    playable: bool


@final
class AdminPendingClipsContext(AdminContext):
    model_config = ConfigDict(frozen=True)

    pending_clips: list[PendingClip]
    existing_commands: list[str]
    # The page is shown in the broadcaster's area and in the moderators' (#320).
    layout: str = "admin/base.html"
    eyebrow: str = "Broadcaster / Live"


@final
class EntranceSound(BaseModel):
    model_config = ConfigDict(frozen=True)

    twitch_user_id: str
    twitch_display_name: str
    twitch_profile_image_url: str
    twitch_url: str
    clip_url: str
    # How the clip player shows the file (see `get_clip_media()`).
    media: Literal["audio", "video"] = "audio"
    format: str = ""
    playable: bool = True
    # Where a video shows on the overlay (`None`: the whole canvas, #432).
    placement: Optional[ClipPlacement] = None


@final
class AdminEntranceSoundsContext(AdminContext):
    model_config = ConfigDict(frozen=True)

    entrance_sounds: list[EntranceSound]


@final
class AutomaticShoutout(BaseModel):
    model_config = ConfigDict(frozen=True)

    twitch_user_id: str
    twitch_display_name: str
    twitch_profile_image_url: str
    twitch_url: str


@final
class AdminAutomaticShoutoutsContext(AdminContext):
    model_config = ConfigDict(frozen=True)

    automatic_shoutouts: list[AutomaticShoutout]


@final
class ViewerDashboardActivePage(StrEnum):
    NOTIFICATIONS = "notifications"
    SOUNDBOARD = "soundboard"
    PROFILE = "profile"
    ACCOUNTS = "accounts"
    PRIVACY = "privacy"


class ViewerContext(CommonContext):
    model_config = ConfigDict(frozen=True)

    active_page: ViewerDashboardActivePage


@final
class Notification(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: int
    twitch_user_id: str
    message: str
    sent_at: datetime
    # The full date and time (configured time zone and locale) and how long ago, e.g. "3 hours ago".
    sent_at_display: str
    sent_ago: str
    has_been_read: bool


@final
class ViewerNotificationsContext(ViewerContext):
    model_config = ConfigDict(frozen=True)

    notifications: list[Notification]


@final
class ProfileNotice(BaseModel):
    """A message at the top of the profile page, e.g. "Check your inbox"."""

    model_config = ConfigDict(frozen=True)

    tone: Literal["info", "success", "warning", "danger"]
    title: str
    text: Optional[str] = None


@final
class ViewerProfileContext(ViewerContext):
    model_config = ConfigDict(frozen=True)

    email: Optional[str]
    email_is_verified: bool
    notice: Optional[ProfileNotice] = None
    # After an invalid submission: what was entered, and why it can't be used.
    email_value: Optional[str] = None
    email_error: Optional[str] = None


@final
class PrivacyPageDates(BaseModel):
    """Dates on the privacy page, e.g. "Jun 14, 2026". Only for entries that have one."""

    model_config = ConfigDict(frozen=True)

    # By clip ID.
    pending_clips: dict[int, str]
    # By command, e.g. "!yeet".
    credited_clips: dict[str, str]
    entrance_sound: Optional[str]
    oldest_notification: Optional[str]
    newest_notification: Optional[str]
    oldest_redemption: Optional[str]
    newest_redemption: Optional[str]
    oldest_twitch_event: Optional[str] = None
    newest_twitch_event: Optional[str] = None
    # When the first and the last stream with counted chat messages started.
    oldest_chat_activity: Optional[str] = None
    newest_chat_activity: Optional[str] = None
    # The first and the last message of the all-time chat total (#593).
    first_chat_message: Optional[str] = None
    last_chat_message: Optional[str] = None
    # By quote ID (the quotes of the viewer and the ones they created).
    quotes: dict[int, str] = {}


@final
class ViewerPrivacyContext(ViewerContext):
    model_config = ConfigDict(frozen=True)

    data: PersonalData
    dates: PrivacyPageDates
    # What is kept after deleting (see `KEPT_AFTER_DELETION`).
    kept_after_deletion: list[str]
    redemption_retention_days: int
    event_retention_days: int
    chat_activity_retention_days: int
    chat_totals_retention_days: int
    # The same as `viewer`, which is optional in every other context.
    logged_in_viewer: Viewer
    notice: Optional[ProfileNotice] = None


@final
class ViewerAccountsContext(ViewerContext):
    model_config = ConfigDict(frozen=True)

    # The same as `viewer`, which is optional in every other context.
    logged_in_viewer: Viewer
    # Whether logging in with Discord (and so connecting a Discord account) is set up.
    discord_login_available: bool
    notice: Optional[ProfileNotice] = None


@final
class BroadcasterEntriesDeletedContext(BaseModel):
    """Tells the broadcaster that a viewer deleted entries the broadcaster had set up for them."""

    model_config = ConfigDict(frozen=True)

    viewer_display_name: str
    viewer_login: str
    viewer_id: str
    # The viewer's account: "Twitch", or "Discord" (a hand-picked role membership of a Discord account, #505).
    viewer_platform: str = "Twitch"
    # E.g. "the entrance sound and the automatic shoutout".
    entries: str
    several_entries: bool
    # Whether the viewer deleted all of their data (and not only these entries).
    deleted_everything: bool


@final
class BroadcasterEntriesDeletedEmailContext(BaseModel):
    model_config = ConfigDict(frozen=True)

    broadcaster_name: str
    viewer_display_name: str
    viewer_login: str
    viewer_id: str
    viewer_platform: str = "Twitch"
    entries: str
    several_entries: bool
    deleted_everything: bool
    bot_name: str


@final
class ViewerSoundboardContext(ViewerContext):
    model_config = ConfigDict(frozen=True)

    max_pending_clips: int
    max_pending_clips_per_user: int
    total_pending_clips: int
    user_pending_clips_count: int
    user_can_upload: bool
    pending_clips: list[PendingClip]
    # Whether the user's uploads are added right away, without review (#134: moderators, if the broadcaster allows it).
    skips_review: bool = False


@final
class ClipAddedWithoutReviewContext(BaseModel):
    """The broadcaster's notification when a moderator's clip skipped the review (#134)."""

    model_config = ConfigDict(frozen=True)

    moderator_display_name: str
    command_name: str
    soundboard_url: str


@final
class ClipAddedWithoutReviewEmailContext(BaseModel):
    model_config = ConfigDict(frozen=True)

    broadcaster_name: str
    moderator_display_name: str
    moderator_id: str
    command_name: str
    soundboard_url: str
    bot_name: str


@final
class NewPendingClipEmailContext(BaseModel):
    model_config = ConfigDict(frozen=True)

    broadcaster_name: str
    uploader_display_name: str
    uploader_id: str
    command_name: str
    dashboard_url: str
    bot_name: str


@final
class VerifyEmailContext(BaseModel):
    model_config = ConfigDict(frozen=True)

    user_name: str
    verification_link: str
    bot_name: str


@final
class ClipApprovedContext(BaseModel):
    model_config = ConfigDict(frozen=True)

    suggested_command: str
    approved_command: str


@final
class NewPendingClipContext(BaseModel):
    model_config = ConfigDict(frozen=True)

    uploader_display_name: str
    command_name: str
    pending_clips_url: str


@final
class ClipRejectedContext(BaseModel):
    model_config = ConfigDict(frozen=True)

    suggested_command: str
    reason: Optional[str]


@final
class ClipApprovedEmailContext(BaseModel):
    model_config = ConfigDict(frozen=True)

    user_name: str
    suggested_command: str
    approved_command: str
    bot_name: str


@final
class ClipRejectedEmailContext(BaseModel):
    model_config = ConfigDict(frozen=True)

    user_name: str
    suggested_command: str
    reason: Optional[str]
    bot_name: str


@final
class RaidEventUserInfo(BaseModel):
    model_config = ConfigDict(frozen=True)

    twitch_user_id: str
    twitch_user_login: str
    twitch_display_name: str
    twitch_profile_image_url: str
    twitch_url: str


@final
class RaidEventAction(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: int
    twitch_user_info: Optional[RaidEventUserInfo]
    chat_message_to_send: Optional[str]
    soundboard_clip_to_play: Optional[str]
    should_shoutout: bool

    @property
    def is_general_entry(self) -> bool:
        return self.twitch_user_info is None


@final
class AdminEventActionsContext(AdminContext):
    model_config = ConfigDict(frozen=True)

    raid_event_actions: list[RaidEventAction]
    soundboard_commands: list[str]
    has_general_entry: bool
