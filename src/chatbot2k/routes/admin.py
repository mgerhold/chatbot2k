import logging
import math
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from typing import Annotated
from typing import Any
from typing import Final
from typing import Literal
from typing import NamedTuple
from typing import Optional
from typing import Self
from typing import final
from uuid import uuid4

from fastapi import APIRouter
from fastapi import Depends
from fastapi import File
from fastapi import Form
from fastapi import HTTPException
from fastapi import UploadFile
from pydantic import BaseModel
from pydantic import ValidationError
from starlette.datastructures import FormData
from starlette.requests import Request
from starlette.responses import RedirectResponse
from starlette.responses import Response
from starlette.templating import Jinja2Templates

from chatbot2k.admin_navigation import ADMIN_NAV_GROUPS
from chatbot2k.app_state import AppState
from chatbot2k.broadcasters.utils import render_broadcast_message
from chatbot2k.builtins import get_timezone_and_locale
from chatbot2k.channel_connection import ChannelConnectionState
from chatbot2k.constants import RELATIVE_SOUNDBOARD_FILES_DIRECTORY
from chatbot2k.constants import SOUNDBOARD_FILES_DIRECTORY
from chatbot2k.database.engine import TwitchUserVariants
from chatbot2k.database.engine import placement_of
from chatbot2k.database.tables import EntranceSound as DbEntranceSound
from chatbot2k.database.tables import PendingSoundboardClip
from chatbot2k.database.tables import SoundboardCommand as DbSoundboardCommand
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_templates
from chatbot2k.dependencies import require
from chatbot2k.mixer import SoundKind
from chatbot2k.models.soundboard_event import ClipPreview
from chatbot2k.models.soundboard_event import ClipPreviewEvent
from chatbot2k.moderator_activity import Moderator
from chatbot2k.moderator_activity import record_moderator_activity
from chatbot2k.monitored_channel_status import channel_live_status
from chatbot2k.quotes import DEFAULT_QUOTE_COOLDOWN_SECONDS
from chatbot2k.roles.audiences import Audience
from chatbot2k.roles.audiences import audience_text
from chatbot2k.roles.audiences import user_command_key
from chatbot2k.roles.permissions import Permission
from chatbot2k.roles.settings import parse_audience_choice
from chatbot2k.routes import admin_alerts
from chatbot2k.routes import admin_assets
from chatbot2k.routes import admin_components
from chatbot2k.routes import admin_discord_channels
from chatbot2k.routes import admin_event_log
from chatbot2k.routes import admin_mixer
from chatbot2k.routes import admin_permissions
from chatbot2k.routes import admin_reward_scripts
from chatbot2k.routes import admin_roles
from chatbot2k.routes import admin_scripts
from chatbot2k.routes import admin_stage
from chatbot2k.routes import admin_text_moderation
from chatbot2k.routes import admin_twitch_channel
from chatbot2k.routes import admin_visual_scripts
from chatbot2k.routes import moderation_lanes
from chatbot2k.routes import moderation_quotes
from chatbot2k.routes import moderation_tts
from chatbot2k.routes.workspace_pages import ADMIN_LAYOUT
from chatbot2k.routes.workspace_pages import MODERATION_LAYOUT
from chatbot2k.routes.workspace_pages import redirect_back
from chatbot2k.script_runs.budget import DEFAULT_MAX_STEPS
from chatbot2k.script_versions import permission_choices
from chatbot2k.types.clip_placement import MAX_CROP_PERCENT
from chatbot2k.types.clip_placement import MAX_ROTATION
from chatbot2k.types.clip_placement import MIN_CLIP_HEIGHT
from chatbot2k.types.clip_placement import MIN_CLIP_WIDTH
from chatbot2k.types.clip_placement import ClipPlacement
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from chatbot2k.types.template_contexts import AdminAutomaticShoutoutsContext
from chatbot2k.types.template_contexts import AdminBroadcastsContext
from chatbot2k.types.template_contexts import AdminConstantsContext
from chatbot2k.types.template_contexts import AdminDashboardActivePage
from chatbot2k.types.template_contexts import AdminEntranceSoundsContext
from chatbot2k.types.template_contexts import AdminEventActionsContext
from chatbot2k.types.template_contexts import AdminGeneralSettingsContext
from chatbot2k.types.template_contexts import AdminLiveNotificationsContext
from chatbot2k.types.template_contexts import AdminOverviewContext
from chatbot2k.types.template_contexts import AdminPendingClipsContext
from chatbot2k.types.template_contexts import AdminSectionGroup
from chatbot2k.types.template_contexts import AdminSectionSummary
from chatbot2k.types.template_contexts import AdminSoundboardContext
from chatbot2k.types.template_contexts import AutomaticShoutout
from chatbot2k.types.template_contexts import Broadcast
from chatbot2k.types.template_contexts import ClipApprovedContext
from chatbot2k.types.template_contexts import ClipApprovedEmailContext
from chatbot2k.types.template_contexts import ClipRejectedContext
from chatbot2k.types.template_contexts import ClipRejectedEmailContext
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.template_contexts import Constant
from chatbot2k.types.template_contexts import EntranceSound
from chatbot2k.types.template_contexts import LiveNotificationChannel
from chatbot2k.types.template_contexts import RaidEventAction
from chatbot2k.types.template_contexts import RaidEventUserInfo
from chatbot2k.types.template_contexts import SettingField
from chatbot2k.types.template_contexts import SettingsGroup
from chatbot2k.types.template_contexts import SortOrder
from chatbot2k.types.template_contexts import SoundboardCommand
from chatbot2k.types.template_contexts import SoundboardSortBy
from chatbot2k.types.user_info import UserInfo
from chatbot2k.types.user_info import Viewer
from chatbot2k.utils.command_names import command_name_pattern_error
from chatbot2k.utils.command_names import next_free_command_name
from chatbot2k.utils.command_names import normalize_command_name
from chatbot2k.utils.discord import get_available_discord_text_channels
from chatbot2k.utils.htmx import CHANGES_SAVED_EVENT
from chatbot2k.utils.htmx import COMMAND_NAMES_CHANGED_EVENT
from chatbot2k.utils.htmx import HX_RESWAP_HEADER
from chatbot2k.utils.htmx import HX_RETARGET_HEADER
from chatbot2k.utils.htmx import PENDING_CLIPS_CHANGED_EVENT
from chatbot2k.utils.htmx import Toast
from chatbot2k.utils.htmx import ToastKind
from chatbot2k.utils.htmx import close_dialogs
from chatbot2k.utils.htmx import is_htmx_request
from chatbot2k.utils.htmx import trigger_event
from chatbot2k.utils.htmx import trigger_toast
from chatbot2k.utils.markdown import markdown_to_sanitized_html
from chatbot2k.utils.mime_types import CLIP_UPLOAD_ACCEPTED_FORMATS
from chatbot2k.utils.mime_types import get_file_extension_by_mime_type
from chatbot2k.utils.mime_types import read_uploaded_clip
from chatbot2k.utils.notifications import notify_user
from chatbot2k.utils.soundboard import format_upload_date
from chatbot2k.utils.soundboard import get_clip_media
from chatbot2k.utils.soundboard import get_soundboard_clip_uploaded_at
from chatbot2k.utils.soundboard import sort_order_to_reverse
from chatbot2k.utils.soundboard import to_pending_clip
from chatbot2k.utils.time_and_locale import get_common_locales
from chatbot2k.utils.time_and_locale import get_common_timezones
from chatbot2k.utils.twitch import TwitchUserInfo
from chatbot2k.utils.twitch import get_twitch_user_by_login
from chatbot2k.utils.twitch import get_twitch_user_info_by_ids
from chatbot2k.utils.twitch import get_twitch_user_info_by_logins
from chatbot2k.utils.volume_fader import fader_gain
from chatbot2k.utils.volume_fader import fader_position

router: Final = APIRouter(prefix="/admin", dependencies=[Depends(get_broadcaster_user)])
# What moderators can do as well (#320): served under /moderation, which checks the permission (see
# `chatbot2k.routes.moderation`). The broadcaster's pages use these routes, too.
moderator_router: Final = APIRouter()

logger: Final = logging.getLogger(__name__)

# region Overview

# The settings on the General Settings page (shown as its count on the overview).
_GENERAL_SETTINGS: Final = (
    ConfigurationSettingKind.BOT_NAME,
    ConfigurationSettingKind.AUTHOR_NAME,
    ConfigurationSettingKind.TIMEZONE,
    ConfigurationSettingKind.LOCALE,
    ConfigurationSettingKind.MAX_PENDING_SOUNDBOARD_CLIPS,
    ConfigurationSettingKind.MAX_PENDING_SOUNDBOARD_CLIPS_PER_USER,
    ConfigurationSettingKind.QUOTE_COOLDOWN_SECONDS,
    ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT,
    ConfigurationSettingKind.SCRIPT_MAX_STEPS,
    ConfigurationSettingKind.DICTIONARY_TWITCH_COOLDOWN_SECONDS,
    ConfigurationSettingKind.DICTIONARY_DISCORD_COOLDOWN_MESSAGES,
)


_CHANNEL_CONNECTION_SUMMARIES: Final = {
    ChannelConnectionState.NOT_SET_UP: "not set up",
    ChannelConnectionState.NOT_CONNECTED: "not connected",
    ChannelConnectionState.CONNECTED: "connected",
    ChannelConnectionState.NEEDS_RECONNECT: "reconnect needed",
}


def _section_summary(
    page: str,
    label: str,
    route_name: str,
    count: int,
    singular: str,
    plural: str,
) -> AdminSectionSummary:
    return AdminSectionSummary(
        page=page,
        label=label,
        route_name=route_name,
        count=count,
        unit=singular if count == 1 else plural,
    )


def _admin_section_summaries(app_state: AppState, pending_clips_count: int) -> list[AdminSectionSummary]:
    database: Final = app_state.database
    muted_channels: Final = sum(1 for channel in admin_mixer.mixer_channel_controls(database) if channel.is_muted)
    return [
        _section_summary(
            AdminDashboardActivePage.TTS_QUEUE,
            "TTS Queue",
            "admin_tts_queue",
            admin_reward_scripts.held_texts_count(app_state),
            "waiting",
            "waiting",
        ),
        _section_summary(
            AdminDashboardActivePage.MIXER, "Audio Mixer", "admin_mixer", muted_channels, "muted", "muted"
        ),
        _section_summary(
            AdminDashboardActivePage.STAGE,
            "Stage",
            "admin_stage",
            len(database.get_stage_layers()),
            "layer",
            "layers",
        ),
        _section_summary(
            AdminDashboardActivePage.ASSETS,
            "Assets",
            "admin_assets",
            len(database.get_stage_assets()),
            "asset",
            "assets",
        ),
        _section_summary(
            AdminDashboardActivePage.ALERTS,
            "Alerts",
            "admin_alerts",
            len(database.get_stage_alerts()),
            "alert",
            "alerts",
        ),
        _section_summary(
            AdminDashboardActivePage.GENERAL_SETTINGS,
            "General Settings",
            "admin_general_settings",
            len(_GENERAL_SETTINGS),
            "setting",
            "settings",
        ),
        _section_summary(
            AdminDashboardActivePage.CONSTANTS,
            "Constants",
            "admin_constants",
            len(database.get_constants()),
            "constant",
            "constants",
        ),
        _section_summary(
            AdminDashboardActivePage.BROADCASTS,
            "Broadcasts",
            "admin_broadcasts",
            len(database.get_broadcasts()),
            "message",
            "messages",
        ),
        _section_summary(
            AdminDashboardActivePage.LIVE_NOTIFICATIONS,
            "Live Notifications",
            "admin_live_notifications",
            len(database.get_live_notification_channels()),
            "rule",
            "rules",
        ),
        _section_summary(
            AdminDashboardActivePage.DISCORD_CHANNELS,
            "Discord Channels",
            "admin_discord_channels",
            len(database.get_discord_script_channels()),
            "channel",
            "channels",
        ),
        _section_summary(
            AdminDashboardActivePage.SOUNDBOARD,
            "Soundboard",
            "admin_soundboard",
            len(database.get_soundboard_commands()),
            "clip",
            "clips",
        ),
        _section_summary(
            AdminDashboardActivePage.PENDING_CLIPS,
            "Pending Clips",
            "admin_pending_clips",
            pending_clips_count,
            "pending",
            "pending",
        ),
        _section_summary(
            AdminDashboardActivePage.QUOTES,
            "Quotes",
            "admin_quotes",
            database.get_number_of_pending_quotes(),
            "waiting",
            "waiting",
        ),
        _section_summary(
            AdminDashboardActivePage.ENTRANCE_SOUNDS,
            "Entrance Sounds",
            "admin_entrance_sounds",
            len(database.get_all_entry_sounds()),
            "sound",
            "sounds",
        ),
        _section_summary(
            AdminDashboardActivePage.AUTOMATIC_SHOUTOUTS,
            "Automatic Shoutouts",
            "admin_automatic_shoutouts",
            len(database.get_all_automatic_shoutouts()),
            "user",
            "users",
        ),
        _section_summary(
            AdminDashboardActivePage.EVENT_ACTIONS,
            "Event Actions",
            "admin_event_actions",
            len(database.get_raid_event_actions()),
            "action",
            "actions",
        ),
        _section_summary(
            AdminDashboardActivePage.EVENT_LOG,
            "Event Log",
            "admin_event_log",
            database.count_twitch_events(),
            "event",
            "events",
        ),
        _section_summary(
            AdminDashboardActivePage.SCRIPTS,
            "Scripts",
            "admin_scripts",
            len(database.get_scripts()),
            "script",
            "scripts",
        ),
        _section_summary(
            AdminDashboardActivePage.TEXT_MODERATION,
            "Text Moderation",
            "admin_text_moderation",
            len(database.get_moderation_terms()),
            "term",
            "terms",
        ),
        _section_summary(
            AdminDashboardActivePage.ROLES, "Roles", "admin_roles", len(database.get_roles()), "role", "roles"
        ),
        _section_summary(
            AdminDashboardActivePage.PERMISSIONS,
            "Permissions",
            "admin_permissions",
            len(database.get_permission_grants()),
            "granted",
            "granted",
        ),
        _section_summary(
            AdminDashboardActivePage.CHAT_COMMANDS,
            "Chat Commands",
            "admin_chat_commands",
            len(database.get_static_commands()) + len(database.get_parameterized_commands()),
            "custom command",
            "custom commands",
        ),
        AdminSectionSummary(
            page=AdminDashboardActivePage.TWITCH_CHANNEL,
            label="Twitch Channel",
            route_name="admin_twitch_channel",
            count=None,
            unit=_CHANNEL_CONNECTION_SUMMARIES[app_state.channel_connection.status().state],
        ),
    ]


def _admin_section_groups(app_state: AppState, pending_clips_count: int) -> list[AdminSectionGroup]:
    """The section tiles of the overview, in the groups and order of the admin menu."""
    summaries: Final = {summary.page: summary for summary in _admin_section_summaries(app_state, pending_clips_count)}
    return [
        AdminSectionGroup(
            label=group.label,
            sections=[summaries[entry.page] for entry in group.entries if entry.page in summaries and entry.is_shown()],
        )
        for group in ADMIN_NAV_GROUPS
    ]


@router.get("/", name="admin_overview")
async def admin_overview(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    """Landing page of the admin area: live controls, session resets and a count per section."""
    context: Final = AdminOverviewContext(
        **common_context.model_dump(),
        active_page=AdminDashboardActivePage.OVERVIEW,
        section_groups=_admin_section_groups(app_state, common_context.pending_clips_count),
        is_soundboard_enabled=app_state.is_soundboard_enabled,
        mixer_channels=admin_mixer.mixer_channel_controls(app_state.database),
        disabled_scripts=[
            (script.name, script.compile_error)
            for script in app_state.database.get_scripts()
            if script.compile_error is not None
        ],
    )
    return templates.TemplateResponse(
        request=request,
        name="admin/overview.html",
        context=context.model_dump(),
    )


def _session_reset_response(
    request: Request,
    *,
    section_route: str,
    return_to: Optional[str],
    message: str,
) -> Response:
    """The answer to a session reset. With htmx: closes the confirmation dialog and shows a toast. Without:
    redirects back to the page the reset came from (the overview or the section's own page)."""
    if not is_htmx_request(request):
        target: Final = (
            "admin_overview"
            if return_to == "overview"
            else "moderation_dashboard"
            if return_to == "moderation"
            else section_route
        )
        return RedirectResponse(request.url_for(target), status_code=303)
    response: Final = Response(status_code=200)
    close_dialogs(response)
    return trigger_toast(response, Toast(kind=ToastKind.SUCCESS, message=message))


# endregion

# region General Settings


@final
@dataclass(frozen=True)
class _SettingSpec:
    kind: ConfigurationSettingKind
    name: str
    label: str
    help: str
    input: Literal["text", "number", "timezone", "locale", "switch", "select"] = "text"
    minimum: Optional[int] = None
    unit: Optional[str] = None
    default: str = ""
    # The choices of a "select": (value, label).
    options: tuple[tuple[str, str], ...] = ()


_SETTINGS_GROUPS: Final[tuple[tuple[str, str, tuple[_SettingSpec, ...]], ...]] = (
    (
        "Identity",
        "How the bot appears across the site.",
        (
            _SettingSpec(
                ConfigurationSettingKind.BOT_NAME, "bot_name", "Bot name", "Shown in the header and page titles."
            ),
            _SettingSpec(
                ConfigurationSettingKind.AUTHOR_NAME,
                "author_name",
                "Author name",
                "Your name or the name of the bot's creator, shown in the footer.",
            ),
        ),
    ),
    (
        "Localization",
        "How dates, times and numbers are shown.",
        (
            _SettingSpec(
                ConfigurationSettingKind.TIMEZONE,
                "timezone",
                "Time zone",
                "Type to search, e.g. Berlin.",
                input="timezone",
            ),
            _SettingSpec(
                ConfigurationSettingKind.LOCALE,
                "locale",
                "Locale",
                "The language and region for formatting dates, numbers and messages.",
                input="locale",
            ),
        ),
    ),
    (
        "Soundboard limits",
        "How many suggested clips can wait for your review.",
        (
            _SettingSpec(
                ConfigurationSettingKind.MAX_PENDING_SOUNDBOARD_CLIPS,
                "max_pending_soundboard_clips",
                "Pending clips in total",
                "Viewers can't suggest more clips while this many are waiting.",
                input="number",
                minimum=1,
                unit="clips",
                default="10",
            ),
            _SettingSpec(
                ConfigurationSettingKind.MAX_PENDING_SOUNDBOARD_CLIPS_PER_USER,
                "max_pending_soundboard_clips_per_user",
                "Pending clips per viewer",
                "How many clips one viewer can have waiting at the same time.",
                input="number",
                minimum=1,
                unit="clips",
                default="2",
            ),
        ),
    ),
    (
        "Quotes",
        "How often viewers can show a quote. Who can add quotes is set on the Chat Commands page (!quote add).",
        (
            _SettingSpec(
                ConfigurationSettingKind.QUOTE_COOLDOWN_SECONDS,
                "quote_cooldown_seconds",
                "Cooldown of !quote",
                "How long viewers wait after a quote was shown before !quote shows the next one. Moderators don't "
                + "wait.",
                input="number",
                minimum=0,
                unit="seconds",
                default=str(DEFAULT_QUOTE_COOLDOWN_SECONDS),
            ),
        ),
    ),
    (
        "Scripting",
        "Limits for script commands.",
        (
            _SettingSpec(
                ConfigurationSettingKind.SCRIPT_EXECUTION_TIMEOUT,
                "script_execution_timeout",
                "Time limit per script",
                "A script that runs longer is stopped.",
                input="number",
                minimum=1,
                unit="seconds",
                default="30",
            ),
            _SettingSpec(
                ConfigurationSettingKind.SCRIPT_MAX_STEPS,
                "script_max_steps",
                "Steps per script",
                "A script that takes more steps (statements, loop iterations, list elements) is stopped, e.g. an "
                + "endless recursion. Unlike the time limit, this doesn't depend on how busy the bot is.",
                input="number",
                minimum=1,
                unit="steps",
                default=str(DEFAULT_MAX_STEPS),
            ),
        ),
    ),
    (
        "Dictionary",
        "How often a word can be explained again.",
        (
            _SettingSpec(
                ConfigurationSettingKind.DICTIONARY_TWITCH_COOLDOWN_SECONDS,
                "dictionary_twitch_cooldown_seconds",
                "Cooldown on Twitch",
                "How long a word stays on cooldown after it was explained in the Twitch chat.",
                input="number",
                minimum=0,
                unit="seconds",
                default="60",
            ),
            _SettingSpec(
                ConfigurationSettingKind.DICTIONARY_DISCORD_COOLDOWN_MESSAGES,
                "dictionary_discord_cooldown_messages",
                "Cooldown on Discord",
                "How many messages must pass in a Discord channel before a word is explained there again.",
                input="number",
                minimum=0,
                unit="messages",
                default="20",
            ),
        ),
    ),
)
_SETTING_SPECS: Final = tuple(spec for _, _, specs in _SETTINGS_GROUPS for spec in specs)


def _validate_setting(spec: _SettingSpec, value: str) -> Optional[str]:
    """Why `value` can't be stored for `spec`, if it can't."""
    match spec.input:
        case "text":
            return None if value else f"Enter the {spec.label.lower()}."
        case "timezone":
            return None if value in get_common_timezones() else "Choose a time zone from the list, e.g. Europe/Berlin."
        case "locale":
            return None if value in dict(get_common_locales()) else "Choose a locale from the list."
        case "switch":
            return None
        case "select":
            return None if value in (option for option, _ in spec.options) else "Choose one of the options."
        case "number":
            minimum: Final = spec.minimum or 0
            if not value.isdigit() or int(value) < minimum:
                return f"Enter a whole number of at least {minimum}."
            return None


def _general_settings_response(
    request: Request,
    templates: Jinja2Templates,
    common_context: CommonContext,
    values: dict[str, str],
    *,
    errors: Optional[dict[str, str]] = None,
) -> Response:
    """The page, or with htmx only its form (with inline errors, 422)."""
    groups: Final = [
        SettingsGroup(
            title=title,
            description=description,
            fields=[
                SettingField(
                    name=spec.name,
                    label=spec.label,
                    help=spec.help,
                    input=spec.input,
                    value=values.get(spec.name, ""),
                    error=(errors or {}).get(spec.name),
                    minimum=spec.minimum,
                    unit=spec.unit,
                    options=list(spec.options),
                )
                for spec in specs
            ],
        )
        for title, description, specs in _SETTINGS_GROUPS
    ]
    context: Final = AdminGeneralSettingsContext(
        **common_context.model_dump(),
        active_page=AdminDashboardActivePage.GENERAL_SETTINGS,
        groups=groups,
        available_timezones=get_common_timezones(),
        available_locales=get_common_locales(),
    )
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/general_settings_form.html" if is_htmx_request(request) else "admin/general_settings.html",
        context=context.model_dump(),
        status_code=422 if errors else 200,
    )


@router.get("/general-settings", name="admin_general_settings")
async def admin_general_settings(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    """Admin dashboard general settings page - only accessible to the broadcaster."""
    values: Final = {
        spec.name: app_state.database.retrieve_configuration_setting_or_default(spec.kind, spec.default)
        for spec in _SETTING_SPECS
    }
    return _general_settings_response(request, templates, common_context, values)


@router.post("/general-settings", name="update_general_settings")
async def update_general_settings(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    """Update the general settings. Nothing is stored unless every value is valid; problems are shown next to
    their fields (422)."""
    form: Final = await request.form()
    values: Final = {
        # An unchecked switch isn't sent.
        spec.name: (str(spec.name in form).lower() if spec.input == "switch" else str(form.get(spec.name, "")).strip())
        for spec in _SETTING_SPECS
    }
    errors: Final = {
        spec.name: error for spec in _SETTING_SPECS if (error := _validate_setting(spec, values[spec.name])) is not None
    }
    if errors:
        return _general_settings_response(request, templates, common_context, values, errors=errors)

    for spec in _SETTING_SPECS:
        value = values[spec.name]
        app_state.database.store_configuration_setting(spec.kind, str(int(value)) if spec.input == "number" else value)

    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_general_settings"), status_code=303)
    response: Final = _general_settings_response(request, templates, common_context, values)
    return trigger_toast(response, Toast(kind=ToastKind.SUCCESS, message="Settings saved."))


# endregion

# region Constants


def _constants(app_state: AppState) -> list[Constant]:
    return sorted(
        (Constant(name=constant.name, text=constant.text) for constant in app_state.database.get_constants()),
        key=lambda constant: constant.name.lower(),
    )


def _find_constant(app_state: AppState, name: str) -> Optional[Constant]:
    return next((constant for constant in _constants(app_state) if constant.name == name), None)


def _validate_constant(app_state: AppState, name: str, text: str, *, old_name: Optional[str] = None) -> dict[str, str]:
    """Inline errors of the constant form: {"name" | "text": message}."""
    errors: Final[dict[str, str]] = {}
    if not name:
        errors["name"] = "Enter a name."
    elif any(character.isspace() or character in "{}" for character in name):
        errors["name"] = "Use a name without spaces or braces, e.g. DISCORD_LINK."
    elif name != old_name and _find_constant(app_state, name) is not None:
        errors["name"] = f"{{{name}}} already exists. Choose another name."
    if not text.strip():
        errors["text"] = "Enter the text."
    return errors


def _constant_editor_response(
    request: Request,
    templates: Jinja2Templates,
    *,
    constant: Optional[Constant],
    name_value: str = "",
    text_value: str = "",
    errors: Optional[dict[str, str]] = None,
) -> Response:
    """The edit sheet's content: adding (`constant=None`) or editing a constant, with inline errors (422)."""
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/constant_editor.html",
        context={
            "constant": None if constant is None else constant.model_dump(),
            "name_value": name_value if errors else (constant.name if constant else ""),
            "text_value": text_value if errors else (constant.text if constant else ""),
            "errors": errors or {},
        },
        status_code=422 if errors else 200,
    )


def _constant_list_response(
    request: Request, app_state: AppState, templates: Jinja2Templates, message: str
) -> Response:
    """After a change: the list (out of band), closing the sheet, and a toast."""
    response: Final = templates.TemplateResponse(
        request=request,
        name="admin/partials/constant_list.html",
        context={"constants": [constant.model_dump() for constant in _constants(app_state)], "oob": True},
    )
    # The sheet closes; its content stays as it is while it does.
    response.headers[HX_RESWAP_HEADER] = "none"
    close_dialogs(response)
    return trigger_toast(response, Toast(kind=ToastKind.SUCCESS, message=message))


@router.get("/constants", name="admin_constants")
async def admin_constants(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    context: Final = AdminConstantsContext(
        **common_context.model_dump(),
        active_page=AdminDashboardActivePage.CONSTANTS,
        constants=_constants(app_state),
    )
    return templates.TemplateResponse(
        request=request,
        name="admin/constants.html",
        context=context.model_dump(),
    )


@router.get("/constants/new", name="new_constant_editor")
async def new_constant_editor(
    request: Request,
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """The content of the sheet for adding a constant (loaded with htmx)."""
    return _constant_editor_response(request, templates, constant=None)


@router.get("/constants/{constant_name}/edit", name="constant_editor")
async def constant_editor(
    request: Request,
    constant_name: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """The content of the edit sheet of a constant (loaded with htmx)."""
    constant: Final = _find_constant(app_state, constant_name)
    if constant is None:
        raise HTTPException(status_code=404, detail=f"{{{constant_name}}} doesn't exist anymore.")
    return _constant_editor_response(request, templates, constant=constant)


@router.post("/constants/add", name="add_constant")
async def add_constant(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    constant_name: Annotated[str, Form()] = "",
    constant_text: Annotated[str, Form()] = "",
) -> Response:
    """Add a constant. With htmx, problems come back in the sheet (422); without, as an error page."""
    name: Final = constant_name.strip()
    errors: Final = _validate_constant(app_state, name, constant_text)
    if errors:
        if not is_htmx_request(request):
            raise HTTPException(status_code=400, detail=" ".join(errors.values()))
        return _constant_editor_response(
            request, templates, constant=None, name_value=name, text_value=constant_text, errors=errors
        )
    app_state.database.add_constant(name=name, text=constant_text)
    logger.info(f"Added constant: {name}")
    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_constants"), status_code=303)
    return _constant_list_response(request, app_state, templates, f"{{{name}}} added.")


@router.post("/constants/{old_constant_name}/update", name="update_constant")
async def update_constant(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    old_constant_name: str,
    constant_name: Annotated[str, Form()] = "",
    constant_text: Annotated[str, Form()] = "",
) -> Response:
    """Change a constant's name and text. The new values are checked before anything is changed."""
    constant: Final = _find_constant(app_state, old_constant_name)
    if constant is None:
        raise HTTPException(status_code=404, detail=f"{{{old_constant_name}}} doesn't exist anymore.")
    name: Final = constant_name.strip()
    errors: Final = _validate_constant(app_state, name, constant_text, old_name=constant.name)
    if errors:
        if not is_htmx_request(request):
            raise HTTPException(status_code=400, detail=" ".join(errors.values()))
        return _constant_editor_response(
            request, templates, constant=constant, name_value=name, text_value=constant_text, errors=errors
        )
    app_state.database.remove_constant(name=constant.name)
    app_state.database.add_constant(name=name, text=constant_text)
    logger.info(f"Updated constant: {constant.name} -> {name}")
    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_constants"), status_code=303)
    renamed: Final = f"Renamed to {{{name}}}." if name != constant.name else f"{{{name}}} saved."
    return _constant_list_response(request, app_state, templates, renamed)


@router.post("/constants/{constant_name}/delete", name="delete_constant")
async def delete_constant(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    constant_name: str,
) -> Response:
    """Delete a constant."""
    try:
        app_state.database.remove_constant(name=constant_name)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=f"{{{constant_name}}} doesn't exist anymore.") from e
    logger.info(f"Deleted constant: {constant_name}")
    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_constants"), status_code=303)
    return _constant_list_response(request, app_state, templates, f"{{{constant_name}}} deleted.")


# endregion

# region Broadcasts


class _BroadcastPreview(BaseModel):
    text: str  # The rendered message (e.g. with constants replaced).
    html: str  # The rendered message, formatted as Markdown (sanitized HTML).

    @classmethod
    def render(cls, message: str, app_state: AppState) -> Self:
        text: Final = render_broadcast_message(message, app_state)
        return cls(text=text, html=markdown_to_sanitized_html(text))


_INTERVAL_UNITS: Final = {"seconds": 1, "minutes": 60, "hours": 60 * 60}


def _split_interval(seconds: int) -> tuple[int, str]:
    """The interval in the largest unit that divides it, e.g. 1800 -> (30, "minutes")."""
    for unit, factor in reversed(_INTERVAL_UNITS.items()):
        if seconds % factor == 0:
            return seconds // factor, unit
    return seconds, "seconds"


def format_interval(seconds: int) -> str:
    """E.g. "every 30 min", "every 1 h 30 min", "every 45 s"."""
    hours, rest = divmod(seconds, 60 * 60)
    minutes, rest_seconds = divmod(rest, 60)
    parts: Final = [f"{value} {unit}" for value, unit in ((hours, "h"), (minutes, "min"), (rest_seconds, "s")) if value]
    return "every " + " ".join(parts or ["0 s"])


def _broadcasts(app_state: AppState) -> list[Broadcast]:
    broadcasts: Final[list[Broadcast]] = []
    for broadcast in app_state.database.get_broadcasts():
        if broadcast.id is None:
            continue
        preview = _BroadcastPreview.render(broadcast.message, app_state)
        broadcasts.append(
            Broadcast(
                id=broadcast.id,
                interval_seconds=broadcast.interval_seconds,
                interval_display=format_interval(broadcast.interval_seconds),
                message=broadcast.message,
                preview=preview.text,
                preview_html=preview.html,
                alias_command=broadcast.alias_command,
            )
        )
    return sorted(broadcasts, key=lambda broadcast: broadcast.id)


def _find_broadcast(app_state: AppState, broadcast_id: int) -> Broadcast:
    broadcast: Final = next((b for b in _broadcasts(app_state) if b.id == broadcast_id), None)
    if broadcast is None:
        raise HTTPException(status_code=404, detail="This broadcast doesn't exist anymore.")
    return broadcast


def _static_command_names(app_state: AppState) -> list[str]:
    return sorted(f"!{command.name}" for command in app_state.database.get_static_commands())


class _BroadcastForm(NamedTuple):
    interval_amount: str
    interval_unit: str
    message: str
    alias_command: str


def _validate_broadcast(app_state: AppState, form: _BroadcastForm) -> tuple[dict[str, str], int, Optional[str]]:
    """Inline errors ({"interval" | "message" | "alias_command": message}), the interval in seconds and the alias."""
    errors: Final[dict[str, str]] = {}
    amount: Final = form.interval_amount.strip()
    factor: Final = _INTERVAL_UNITS.get(form.interval_unit)
    if not amount.isdigit() or int(amount) < 1 or factor is None:
        errors["interval"] = "Enter a whole number of at least 1."
    if not form.message.strip():
        errors["message"] = "Enter the message."
    alias: Final = form.alias_command.strip() or None
    if alias is not None and alias not in _static_command_names(app_state):
        errors["alias_command"] = "Choose a command from the list."
    seconds: Final = int(amount) * factor if not errors.get("interval") and factor is not None else 0
    return errors, seconds, alias


def _broadcast_editor_response(
    request: Request,
    app_state: AppState,
    templates: Jinja2Templates,
    *,
    broadcast: Optional[Broadcast],
    form: Optional[_BroadcastForm] = None,
    errors: Optional[dict[str, str]] = None,
) -> Response:
    """The broadcast sheet: adding (`broadcast=None`) or editing, with inline errors (422)."""
    if form is None:
        amount, unit = _split_interval(broadcast.interval_seconds) if broadcast is not None else (30, "minutes")
        form = _BroadcastForm(
            interval_amount=str(amount),
            interval_unit=unit,
            message=broadcast.message if broadcast is not None else "",
            alias_command=(broadcast.alias_command or "") if broadcast is not None else "",
        )
    preview: Final = _BroadcastPreview.render(form.message, app_state)
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/broadcast_editor.html",
        context={
            "broadcast": None if broadcast is None else broadcast.model_dump(),
            "form": form._asdict(),
            "errors": errors or {},
            "preview": preview.model_dump(),
            "static_commands": _static_command_names(app_state),
        },
        status_code=422 if errors else 200,
    )


async def _broadcast_list_response(
    request: Request, app_state: AppState, templates: Jinja2Templates, message: str
) -> Response:
    """After a change: the broadcasters restart, the list is replaced (out of band), the sheet closes, a toast."""
    await app_state.reload_broadcasters()
    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_broadcasts"), status_code=303)
    response: Final = templates.TemplateResponse(
        request=request,
        name="admin/partials/broadcast_list.html",
        context={"broadcasts": [broadcast.model_dump() for broadcast in _broadcasts(app_state)], "oob": True},
    )
    response.headers[HX_RESWAP_HEADER] = "none"
    close_dialogs(response)
    return trigger_toast(response, Toast(kind=ToastKind.SUCCESS, message=message))


@router.get("/broadcasts", name="admin_broadcasts")
async def admin_broadcasts(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    """Admin dashboard page for managing broadcasts."""
    context: Final = AdminBroadcastsContext(
        **common_context.model_dump(),
        active_page=AdminDashboardActivePage.BROADCASTS,
        broadcasts=_broadcasts(app_state),
        static_commands=_static_command_names(app_state),
    )
    return templates.TemplateResponse(
        request=request,
        name="admin/broadcasts.html",
        context=context.model_dump(),
    )


class _BroadcastPreviewRequest(BaseModel):
    message: str


@router.post("/broadcasts/preview", name="preview_broadcast")
async def preview_broadcast(
    request_data: _BroadcastPreviewRequest,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> _BroadcastPreview:
    """Render a (possibly unsaved) broadcast message for previewing it while editing."""
    return _BroadcastPreview.render(request_data.message, app_state)


@router.get("/broadcasts/new", name="new_broadcast_editor")
async def new_broadcast_editor(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """The content of the sheet for adding a broadcast (loaded with htmx)."""
    return _broadcast_editor_response(request, app_state, templates, broadcast=None)


@router.get("/broadcasts/{broadcast_id}/edit", name="broadcast_editor")
async def broadcast_editor(
    request: Request,
    broadcast_id: int,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """The content of the edit sheet of a broadcast (loaded with htmx)."""
    return _broadcast_editor_response(request, app_state, templates, broadcast=_find_broadcast(app_state, broadcast_id))


@router.post("/broadcasts/add", name="add_broadcast")
async def add_broadcast(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    interval_amount: Annotated[str, Form()] = "",
    interval_unit: Annotated[str, Form()] = "minutes",
    message: Annotated[str, Form()] = "",
    alias_command: Annotated[str, Form()] = "",
) -> Response:
    """Add a broadcast. Problems come back in the sheet (422) with htmx, as an error page without."""
    form: Final = _BroadcastForm(interval_amount, interval_unit, message, alias_command)
    errors, seconds, alias = _validate_broadcast(app_state, form)
    if errors:
        if not is_htmx_request(request):
            raise HTTPException(status_code=400, detail=" ".join(errors.values()))
        return _broadcast_editor_response(request, app_state, templates, broadcast=None, form=form, errors=errors)
    app_state.database.add_broadcast(interval_seconds=seconds, message=message, alias_command=alias)
    logger.info(f"Added broadcast with interval {seconds}s")
    return await _broadcast_list_response(request, app_state, templates, "Broadcast added.")


@router.post("/broadcasts/{broadcast_id}/update", name="update_broadcast")
async def update_broadcast(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    broadcast_id: int,
    interval_amount: Annotated[str, Form()] = "",
    interval_unit: Annotated[str, Form()] = "minutes",
    message: Annotated[str, Form()] = "",
    alias_command: Annotated[str, Form()] = "",
) -> Response:
    """Update a broadcast."""
    broadcast: Final = _find_broadcast(app_state, broadcast_id)
    form: Final = _BroadcastForm(interval_amount, interval_unit, message, alias_command)
    errors, seconds, alias = _validate_broadcast(app_state, form)
    if errors:
        if not is_htmx_request(request):
            raise HTTPException(status_code=400, detail=" ".join(errors.values()))
        return _broadcast_editor_response(request, app_state, templates, broadcast=broadcast, form=form, errors=errors)
    app_state.database.update_broadcast(
        id_=broadcast_id, interval_seconds=seconds, message=message, alias_command=alias
    )
    logger.info(f"Updated broadcast {broadcast_id}")
    return await _broadcast_list_response(request, app_state, templates, "Broadcast saved.")


@router.post("/broadcasts/{broadcast_id}/delete", name="delete_broadcast")
async def delete_broadcast(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    broadcast_id: int,
) -> Response:
    """Delete a broadcast."""
    try:
        app_state.database.remove_broadcast(id_=broadcast_id)
    except KeyError as e:
        raise HTTPException(status_code=404, detail="This broadcast doesn't exist anymore.") from e
    logger.info(f"Deleted broadcast {broadcast_id}")
    return await _broadcast_list_response(request, app_state, templates, "Broadcast deleted.")


# endregion

# region Live Notifications


async def _live_notification_channels(app_state: AppState) -> list[LiveNotificationChannel]:
    entries: Final = app_state.database.get_live_notification_channels()
    users: Final = await get_twitch_user_info_by_ids(
        user_ids=[entry.broadcaster_id for entry in entries], app_state=app_state
    )
    timezone, locale = get_timezone_and_locale(app_state)
    now: Final = datetime.now(UTC)
    channels: Final[list[LiveNotificationChannel]] = []
    for entry in entries:
        if entry.id is None:
            continue
        user = users.get(entry.broadcaster_id)
        status = channel_live_status(entry, now=now, timezone=timezone, locale=locale)
        channels.append(
            LiveNotificationChannel(
                notification_channel_id=entry.id,
                # If Twitch doesn't know the user (anymore), show the ID instead of failing.
                broadcaster_name=user.display_name if user is not None else entry.broadcaster_id,
                broadcaster_id=entry.broadcaster_id,
                broadcaster_profile_image_url=user.profile_image_url if user is not None else "",
                broadcaster_twitch_url=f"https://twitch.tv/{user.login}" if user is not None else "",
                text_template=entry.text_template,
                target_channel=entry.target_channel,
                is_live=status.is_live,
                live_status=status.text,
                live_status_tooltip=status.tooltip,
                live_status_iso=status.iso,
                live_sort_key=status.sort_key,
            )
        )
    return sorted(channels, key=lambda channel: channel.broadcaster_name.lower())


async def _find_live_notification_channel(app_state: AppState, channel_id: int) -> LiveNotificationChannel:
    channel: Final = next(
        (c for c in await _live_notification_channels(app_state) if c.notification_channel_id == channel_id), None
    )
    if channel is None:
        raise HTTPException(status_code=404, detail="This live notification doesn't exist anymore.")
    return channel


_DEFAULT_LIVE_NOTIFICATION_TEMPLATE: Final = "{broadcaster} is live now! https://twitch.tv/{broadcaster}"


def _validate_live_notification(
    text_template: str, target_channel: str, discord_text_channels: Optional[list[str]]
) -> dict[str, str]:
    errors: Final[dict[str, str]] = {}
    if not target_channel.strip():
        errors["target_channel"] = "Choose a channel." if discord_text_channels else "Enter a channel name."
    elif discord_text_channels and target_channel not in discord_text_channels:
        errors["target_channel"] = "Choose a channel from the list."
    if not text_template.strip():
        errors["text_template"] = "Enter the message."
    return errors


async def _live_notification_editor_response(
    request: Request,
    app_state: AppState,
    templates: Jinja2Templates,
    *,
    channel: Optional[LiveNotificationChannel],
    values: Optional[dict[str, str]] = None,
    errors: Optional[dict[str, str]] = None,
    discord_text_channels: Optional[list[str]] = None,
) -> Response:
    """The live notification sheet: adding (`channel=None`) or editing, with inline errors (422)."""
    if values is None:
        values = {
            "broadcaster_name": "",
            "target_channel": channel.target_channel if channel is not None else "",
            "text_template": channel.text_template if channel is not None else _DEFAULT_LIVE_NOTIFICATION_TEMPLATE,
        }
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/live_notification_editor.html",
        context={
            "channel": None if channel is None else channel.model_dump(),
            "values": values,
            "errors": errors or {},
            "discord_text_channels": (
                discord_text_channels
                if discord_text_channels is not None
                else await get_available_discord_text_channels(app_state)
            ),
        },
        status_code=422 if errors else 200,
    )


async def _live_notification_list_response(
    request: Request, app_state: AppState, templates: Jinja2Templates, message: str
) -> Response:
    app_state.monitored_channels_changed.set()
    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_live_notifications"), status_code=303)
    channels: Final = await _live_notification_channels(app_state)
    response: Final = templates.TemplateResponse(
        request=request,
        name="admin/partials/live_notification_list.html",
        context={"channels": [channel.model_dump() for channel in channels], "oob": True},
    )
    response.headers[HX_RESWAP_HEADER] = "none"
    close_dialogs(response)
    return trigger_toast(response, Toast(kind=ToastKind.SUCCESS, message=message))


@router.get("/live-notifications", name="admin_live_notifications")
async def admin_live_notifications(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    """Admin dashboard page for managing live notifications."""
    context: Final = AdminLiveNotificationsContext(
        **common_context.model_dump(),
        active_page=AdminDashboardActivePage.LIVE_NOTIFICATIONS,
        channels=await _live_notification_channels(app_state),
        discord_text_channels=None,  # Loaded with the edit sheet.
    )
    return templates.TemplateResponse(
        request=request,
        name="admin/live_notifications.html",
        context=context.model_dump(),
    )


@router.get("/live-notifications/new", name="new_live_notification_editor")
async def new_live_notification_editor(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """The content of the sheet for adding a live notification (loaded with htmx)."""
    return await _live_notification_editor_response(request, app_state, templates, channel=None)


@router.get("/live-notifications/{channel_id}/edit", name="live_notification_editor")
async def live_notification_editor(
    request: Request,
    channel_id: int,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """The content of the edit sheet of a live notification (loaded with htmx)."""
    channel: Final = await _find_live_notification_channel(app_state, channel_id)
    return await _live_notification_editor_response(request, app_state, templates, channel=channel)


@router.post("/live-notifications/add", name="add_live_notification_channel")
async def add_live_notification_channel(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    broadcaster_name: Annotated[str, Form()] = "",
    text_template: Annotated[str, Form()] = "",
    target_channel: Annotated[str, Form()] = "",
) -> Response:
    """Add a live notification. Problems come back in the sheet (422) with htmx, as an error page without."""
    discord_text_channels: Final = await get_available_discord_text_channels(app_state)
    errors: Final = _validate_live_notification(text_template, target_channel, discord_text_channels)
    login: Final = broadcaster_name.strip().removeprefix("@").lower()
    broadcaster: Final = await get_twitch_user_by_login(login, app_state) if login else None
    if not login:
        errors["broadcaster_name"] = "Enter a Twitch username."
    elif broadcaster is None:
        errors["broadcaster_name"] = "User not found."
    elif any(entry.broadcaster_id == broadcaster.id for entry in app_state.database.get_live_notification_channels()):
        errors["broadcaster_name"] = f"Live notifications for {broadcaster.display_name} are already set up."
    if errors or broadcaster is None:
        if not is_htmx_request(request):
            raise HTTPException(status_code=400, detail=" ".join(errors.values()))
        return await _live_notification_editor_response(
            request,
            app_state,
            templates,
            channel=None,
            values={
                "broadcaster_name": broadcaster_name,
                "text_template": text_template,
                "target_channel": target_channel,
            },
            errors=errors,
            discord_text_channels=discord_text_channels,
        )
    app_state.database.add_live_notification_channel(
        broadcaster_id=broadcaster.id, text_template=text_template, target_channel=target_channel
    )
    return await _live_notification_list_response(
        request, app_state, templates, f"Live notifications for {broadcaster.display_name} added."
    )


@router.post("/live-notifications/update/{channel_id}", name="update_live_notification_channel")
async def update_live_notification_channel(
    request: Request,
    channel_id: int,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    text_template: Annotated[str, Form()] = "",
    target_channel: Annotated[str, Form()] = "",
) -> Response:
    """Change a live notification's channel and message."""
    channel: Final = await _find_live_notification_channel(app_state, channel_id)
    discord_text_channels: Final = await get_available_discord_text_channels(app_state)
    errors: Final = _validate_live_notification(text_template, target_channel, discord_text_channels)
    if errors:
        if not is_htmx_request(request):
            raise HTTPException(status_code=400, detail=" ".join(errors.values()))
        return await _live_notification_editor_response(
            request,
            app_state,
            templates,
            channel=channel,
            values={"broadcaster_name": "", "text_template": text_template, "target_channel": target_channel},
            errors=errors,
            discord_text_channels=discord_text_channels,
        )
    app_state.database.update_live_notification_channel(
        id_=channel_id, text_template=text_template, target_channel=target_channel
    )
    return await _live_notification_list_response(
        request, app_state, templates, f"Live notifications for {channel.broadcaster_name} saved."
    )


@router.post("/live-notifications/delete/{channel_id}", name="delete_live_notification_channel")
async def delete_live_notification_channel(
    request: Request,
    channel_id: int,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """Delete a live notification."""
    channel: Final = await _find_live_notification_channel(app_state, channel_id)
    app_state.database.remove_live_notification_channel(broadcaster_id=channel.broadcaster_id)
    return await _live_notification_list_response(
        request, app_state, templates, f"Live notifications for {channel.broadcaster_name} deleted."
    )


# endregion

# region Soundboard


def _to_soundboard_command(app_state: AppState, command: DbSoundboardCommand) -> SoundboardCommand:
    timezone, locale = get_timezone_and_locale(app_state)
    uploaded_at: Final = get_soundboard_clip_uploaded_at(command.filename)
    clip_media: Final = get_clip_media(command.filename)
    return SoundboardCommand(
        command=command.name,
        aliases=[],  # Not shown in the admin area.
        clip_url=f"/{RELATIVE_SOUNDBOARD_FILES_DIRECTORY.as_posix()}/{command.filename}",
        uploader_twitch_login=command.uploader_twitch_login,
        uploader_twitch_display_name=command.uploader_twitch_display_name,
        volume=command.volume,
        uploaded_at=uploaded_at,
        uploaded_at_display=format_upload_date(uploaded_at, timezone, locale),
        media=clip_media.media,
        format=clip_media.format,
        playable=clip_media.playable,
        placement=placement_of(command),
    )


def _clip_editor_context(
    app_state: AppState, clip: SoundboardCommand, *, unsaved_audience: Optional[Audience] = None
) -> dict[str, object]:
    """The edit sheet's clip, with who may play it in chat (#505, R7: stored, or as chosen if it wasn't saved), and
    the choices for that."""
    audience: Final = audience_text(unsaved_audience or app_state.roles.user_command_audience(clip.command))
    return {
        "clip": clip.model_copy(update={"audience": audience}).model_dump(),
        "audience_choices": permission_choices(app_state, audience),
    }


def _find_soundboard_command(app_state: AppState, command_name: str) -> Optional[DbSoundboardCommand]:
    return next(
        (
            command
            for command in app_state.database.get_soundboard_commands()
            if command.name.lower() == command_name.lower()
        ),
        None,
    )


@router.get("/soundboard", name="admin_soundboard")
async def admin_soundboard(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
    sort_by: SoundboardSortBy = SoundboardSortBy.NAME,
    order: SortOrder = SortOrder.ASC,
) -> Response:
    """Admin dashboard page for viewing soundboard clips."""
    unsorted_soundboard_commands: Final = [
        _to_soundboard_command(app_state, command) for command in app_state.database.get_soundboard_commands()
    ]

    reverse: Final = sort_order_to_reverse(order)
    soundboard_commands: list[SoundboardCommand]
    match sort_by:
        case SoundboardSortBy.NAME:
            soundboard_commands = sorted(
                unsorted_soundboard_commands,
                key=lambda cmd: cmd.command.lower(),
                reverse=reverse,
            )
        case SoundboardSortBy.DATE:
            soundboard_commands = sorted(
                unsorted_soundboard_commands,
                key=lambda cmd: cmd.uploaded_at or datetime.min.replace(tzinfo=UTC),
                reverse=reverse,
            )

    context: Final = AdminSoundboardContext(
        **common_context.model_dump(),
        active_page=AdminDashboardActivePage.SOUNDBOARD,
        soundboard_commands=soundboard_commands,
        existing_commands=_existing_command_names(app_state),
        sort_by=sort_by,
        order=order,
        is_soundboard_enabled=app_state.is_soundboard_enabled,
    )

    return templates.TemplateResponse(
        request=request,
        name="admin/soundboard.html",
        context=context.model_dump(),
    )


@router.get("/soundboard/edit/{command_name}", name="soundboard_clip_editor")
async def soundboard_clip_editor(
    request: Request,
    command_name: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """The content of the edit sheet of a soundboard clip (loaded with htmx)."""
    command: Final = _find_soundboard_command(app_state, command_name)
    if command is None:
        raise HTTPException(status_code=404, detail=f"!{command_name} doesn't exist anymore.")
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/soundboard_editor.html",
        context=_clip_editor_context(app_state, _to_soundboard_command(app_state, command)),
    )


_UPLOAD_FORM_VARIANTS: Final = frozenset({"inline", "sheet"})


def _upload_form_response(
    request: Request,
    templates: Jinja2Templates,
    *,
    variant: str,
    uploader_name: str,
    command_name: str = "",
    show_uploader: bool = True,
    errors: Optional[dict[str, str]] = None,
    status_code: int = 200,
) -> Response:
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/soundboard_upload_form.html",
        context={
            "variant": variant if variant in _UPLOAD_FORM_VARIANTS else "inline",
            "command_value": command_name,
            "show_uploader": show_uploader,
            "uploader_name": uploader_name,
            "errors": errors or {},
        },
        status_code=status_code,
    )


@router.post("/soundboard/upload", name="upload_soundboard_clip")
async def upload_soundboard_clip(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    current_user: Annotated[UserInfo, Depends(get_broadcaster_user)],
    command_name: Annotated[str, Form()] = "",
    file: Annotated[Optional[UploadFile], File()] = None,
    variant: Annotated[str, Form()] = "inline",
    show_uploader: Annotated[bool, Form()] = False,  # An unchecked checkbox isn't sent at all.
) -> Response:
    """Upload a new soundboard clip. With htmx, the form comes back with inline errors (422), or empty with the
    new clip added to the library. The broadcaster is stored (and shown) as the uploader only with `show_uploader`."""
    command_name = normalize_command_name(command_name)
    htmx: Final = is_htmx_request(request)
    errors: Final[dict[str, str]] = {}

    if not command_name:
        errors["command_name"] = "Enter a command name."
    elif (pattern_error := command_name_pattern_error(command_name)) is not None:
        errors["command_name"] = pattern_error
    elif command_name.lower() in _existing_command_names(app_state):
        errors["command_name"] = f"!{command_name} already exists. Choose another name."
    contents: Optional[bytes] = None
    detected_extension: Optional[str] = None
    if file is None or not file.filename:
        errors["file"] = "Choose an audio or video file."
    elif not errors:
        # Only read the file if the name is fine (the browser has to send it again anyway).
        try:
            contents = await read_uploaded_clip(file)
        except HTTPException as e:
            errors["file"] = str(e.detail)
        else:
            detected_extension = await get_file_extension_by_mime_type(contents)
            if detected_extension is None:
                errors["file"] = f"Unsupported file format. Use {CLIP_UPLOAD_ACCEPTED_FORMATS}."

    if errors or contents is None or detected_extension is None:
        if not htmx:
            raise HTTPException(status_code=400, detail=" ".join(errors.values()) or "Invalid upload")
        return _upload_form_response(
            request,
            templates,
            variant=variant,
            uploader_name=current_user.display_name,
            command_name=command_name,
            show_uploader=show_uploader,
            errors=errors,
            status_code=422,
        )

    unique_filename: Final = f"{uuid4()}{detected_extension}"
    file_path: Final = SOUNDBOARD_FILES_DIRECTORY / unique_filename
    SOUNDBOARD_FILES_DIRECTORY.mkdir(parents=True, exist_ok=True)
    try:
        file_path.write_bytes(contents)
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"Failed to save file: {e}") from e

    try:
        app_state.database.add_soundboard_command(
            name=command_name,
            filename=unique_filename,
            uploader_twitch_id=current_user.id if show_uploader else None,
            uploader_twitch_login=current_user.login if show_uploader else None,
            uploader_twitch_display_name=current_user.display_name if show_uploader else None,
        )
    except ValueError as e:
        # If database insertion fails, clean up the file.
        file_path.unlink(missing_ok=True)
        if not htmx:
            raise HTTPException(status_code=400, detail=str(e)) from e
        return _upload_form_response(
            request,
            templates,
            variant=variant,
            uploader_name=current_user.display_name,
            command_name=command_name,
            show_uploader=show_uploader,
            errors={"command_name": str(e)},
            status_code=422,
        )

    app_state.reload_command_handlers()

    if not htmx:
        return RedirectResponse(request.url_for("admin_soundboard"), status_code=303)

    command: Final = _find_soundboard_command(app_state, command_name)
    response: Final = templates.TemplateResponse(
        request=request,
        name="admin/partials/soundboard_upload_form.html",
        context={
            "variant": variant if variant in _UPLOAD_FORM_VARIANTS else "inline",
            "command_value": "",
            "uploader_name": current_user.display_name,
            "errors": {},
            # Added to the top of the library.
            "new_clip": _to_soundboard_command(app_state, command).model_dump() if command is not None else None,
        },
    )
    trigger_event(response, COMMAND_NAMES_CHANGED_EVENT, {"added": [command_name.lower()], "removed": []})
    close_dialogs(response)
    return trigger_toast(
        response,
        Toast(kind=ToastKind.SUCCESS, title=f"!{command_name} uploaded", message="It's on the soundboard now."),
    )


@router.post("/soundboard/update/{old_command_name}", name="update_soundboard_command")
async def update_soundboard_command(
    request: Request,
    old_command_name: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """Saves the edit sheet of a soundboard clip (#475): the name, the volume (`volume_db`, the fader's position) and,
    for a video, the placement. Saved with OK (`close` is sent), the sheet closes; with Apply it stays open (#485).
    With htmx, a new name brings the sheet back for the new name (and replaces the clip's row in the library);
    otherwise the sheet stays as it is and only the row is replaced. A name that can't be used brings the sheet back
    with the error and the unsaved values (422); nothing is saved then, and the sheet stays open."""
    command: Final = _find_soundboard_command(app_state, old_command_name)
    if command is None:
        raise HTTPException(status_code=404, detail=f"!{old_command_name} doesn't exist anymore.")
    old_clip: Final = _to_soundboard_command(app_state, command)
    old_audience: Final = app_state.roles.user_command_audience(command.name)
    form: Final = await request.form()
    raw_name: Final = form.get("command_name")
    volume: Final = _form_volume(form, command.volume)
    placement: Final = (
        _placement_from_form_data(form)
        if get_clip_media(command.filename).media == "video" and form.get("x") is not None
        else None
    )

    raw_audience: Final = form.get("audience")
    audience: Final = (
        parse_audience_choice(app_state.roles, raw_audience) if isinstance(raw_audience, str) else old_audience
    )

    new_command_name: Final = normalize_command_name(raw_name if isinstance(raw_name, str) else "").lower()
    is_renamed: Final = new_command_name != command.name
    error: Optional[str] = None
    if audience is None:
        error = "The role chosen for who may play the clip doesn't exist anymore. Choose again."
    elif not new_command_name:
        error = "Enter a command name."
    elif (pattern_error := command_name_pattern_error(new_command_name)) is not None:
        error = pattern_error
    elif new_command_name != command.name.lower() and new_command_name in _existing_command_names(app_state):
        error = f"!{new_command_name} already exists. Choose another name."
    elif is_renamed:
        try:
            app_state.database.update_soundboard_command_name(old_name=command.name, new_name=new_command_name)
        except (ValueError, KeyError) as e:
            error = str(e)

    if error is not None or audience is None:
        if not is_htmx_request(request):
            raise HTTPException(status_code=400, detail=error)
        # The sheet keeps what was entered (and stays "unsaved").
        unsaved: Final[dict[str, object]] = {}
        if volume is not None:
            unsaved["volume"] = volume
        if placement is not None:
            unsaved["placement"] = None if placement.is_full_screen else placement
        return templates.TemplateResponse(
            request=request,
            name="admin/partials/soundboard_editor.html",
            context={
                **_clip_editor_context(app_state, old_clip.model_copy(update=unsaved), unsaved_audience=audience),
                "name_value": new_command_name,
                "rename_error": error,
            },
            status_code=422,
        )

    saved_name: Final = new_command_name if is_renamed else command.name
    try:
        if volume is not None:
            app_state.database.update_soundboard_command_volume(name=saved_name, volume=volume)
        if placement is not None:
            app_state.database.set_soundboard_clip_placement(name=saved_name, placement=placement)
        if audience != old_audience:
            app_state.database.set_command_audiences(
                {user_command_key(saved_name): (audience.kind.value, audience.role_id)}
            )
        app_state.roles.reload_settings()
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    app_state.reload_command_handlers()

    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_soundboard"), status_code=303)

    saved: Final = _find_soundboard_command(app_state, saved_name)
    if saved is None:
        raise HTTPException(status_code=500, detail="The saved clip is missing.")
    saved_clip: Final = _to_soundboard_command(app_state, saved)
    clip: Final = saved_clip.model_dump()
    if is_renamed:
        response = templates.TemplateResponse(
            request=request,
            name="admin/partials/soundboard_editor.html",
            # Replaces the clip's row in the library.
            context={**_clip_editor_context(app_state, saved_clip), "replace_row_id": old_clip.dom_id},
        )
        trigger_event(
            response,
            COMMAND_NAMES_CHANGED_EVENT,
            {"added": [new_command_name], "removed": [command.name.lower()]},
        )
    else:
        # The sheet stays (a playing video goes on playing); the row in the library plays with the new volume.
        response = templates.TemplateResponse(
            request=request,
            name="admin/partials/soundboard_clip_row_oob.html",
            context={"clip": clip, "oob": f"outerHTML:#{old_clip.dom_id}"},
        )
        response.headers[HX_RESWAP_HEADER] = "none"
    trigger_event(response, CHANGES_SAVED_EVENT)
    if _closes_sheet(form):
        close_dialogs(response)
    return trigger_toast(response, Toast(kind=ToastKind.SUCCESS, message=f"!{new_command_name} saved."))


def _closes_sheet(form: FormData) -> bool:
    """Whether an edit sheet was saved with OK (it closes once saved) rather than Apply (it stays open; #485)."""
    return form.get("close") is not None


def _form_volume(form: FormData, saved: float) -> Optional[float]:
    """The clip's volume (linear gain) from the volume fader of the edit sheet (`volume_db`: its position in dB);
    `None` if it wasn't sent or still shows the `saved` volume (the fader's steps would change it a little)."""
    position: Final = _form_number(form, "volume_db")
    if position is None or position == fader_position(saved):
        return None
    return fader_gain(position)


# The fields of the placement editor (#432, #457). A randomized value also sends its upper end (`<name>_max`); a fixed
# one doesn't (its field is disabled).
_PLACEMENT_INTEGERS: Final = ("x", "y", "width", "height")
_CROP_EDGES: Final = ("left", "top", "right", "bottom")


def _form_number(form: FormData, name: str) -> Optional[float]:
    value: Final = form.get(name)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        number: Final = float(value.replace(",", "."))
    except ValueError:
        raise HTTPException(status_code=422, detail="Enter numbers for the placement.") from None
    if not math.isfinite(number):
        raise HTTPException(status_code=422, detail="Enter numbers for the placement.")
    return number


def _form_crop(form: FormData, suffix: str) -> Optional[dict[str, float]]:
    values: Final = {edge: _form_number(form, f"crop_{edge}{suffix}") for edge in _CROP_EDGES}
    if all(value is None for value in values.values()):
        return None
    return {edge: value or 0.0 for edge, value in values.items()}


async def _placement_from_form(request: Request) -> ClipPlacement:
    """The placement the editor sends (a dependency of the overlay previews)."""
    return _placement_from_form_data(await request.form())


def _placement_from_form_data(form: FormData) -> ClipPlacement:
    """The placement the editor sends: the box, rotation and crop, and the upper ends of the randomized values."""
    data: Final[dict[str, object]] = {}
    for name in _PLACEMENT_INTEGERS:
        value = _form_number(form, name)
        if value is None:
            raise HTTPException(status_code=422, detail="Enter X, Y, width and height of the video's box.")
        data[name] = round(value)
    for name, key in (("x_max", "x_max"), ("y_max", "y_max"), ("width_max", "width_max")):
        if (value := _form_number(form, name)) is not None:
            data[key] = round(value)
    for name in ("rotation", "rotation_max"):
        if (value := _form_number(form, name)) is not None:
            data[name] = value
    if (crop := _form_crop(form, "")) is not None:
        data["crop"] = crop
    if (crop_max := _form_crop(form, "_max")) is not None:
        data["crop_max"] = crop_max
    try:
        return ClipPlacement.model_validate(data)
    except ValidationError as e:
        model_errors: Final = [error["msg"].removeprefix("Value error, ") for error in e.errors() if not error["loc"]]
        detail: Final = (
            model_errors[0]
            if model_errors
            else (
                f"The video's box must be at least {MIN_CLIP_WIDTH}×{MIN_CLIP_HEIGHT}, with at least that much on the "
                + "1920×1080 canvas; "
                + f"the rotation between −{MAX_ROTATION:g}° and {MAX_ROTATION:g}°; "
                + f"the crop at most {MAX_CROP_PERCENT:g} % per direction."
            )
        )
        raise HTTPException(status_code=422, detail=detail) from e


async def _preview_placement(app_state: AppState, preview: ClipPreview, label: str) -> Response:
    """Plays the video on the overlays (and silently on the Stage page's preview) like a real play (#475: no frame),
    with its sound through the strip of its layer (#464). Pressed again, it plays once more, alongside."""
    await app_state.publish_overlay_event(ClipPreviewEvent(clip_preview=preview))
    if not app_state.stage.overlay_count(app_state.overlay_event_queues):
        return trigger_toast(
            Response(status_code=200),
            Toast(
                kind=ToastKind.WARNING,
                title="No overlay connected",
                message="Add the overlay URL from the Stage page as a browser source in OBS to see the preview there.",
            ),
        )
    return trigger_toast(
        Response(status_code=200),
        Toast(kind=ToastKind.INFO, message=f"Showing {label} on the overlay."),
    )


def _require_video(filename: str) -> None:
    if get_clip_media(filename).media != "video":
        raise HTTPException(status_code=400, detail="Only videos have a placement on the overlay.")


def _require_soundboard_command(app_state: AppState, command_name: str) -> DbSoundboardCommand:
    command: Final = _find_soundboard_command(app_state, command_name)
    if command is None:
        raise HTTPException(status_code=404, detail=f"!{command_name} doesn't exist anymore.")
    return command


@router.post("/soundboard/placement/{command_name}/preview", name="preview_soundboard_clip_placement")
async def preview_soundboard_clip_placement(
    request: Request,
    command_name: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    placement: Annotated[ClipPlacement, Depends(_placement_from_form)],
) -> Response:
    """Shows the video of a soundboard clip on the overlay where the editor's (unsaved) box is, with the sheet's
    (unsaved) volume."""
    command: Final = _require_soundboard_command(app_state, command_name)
    _require_video(command.filename)
    volume: Final = _form_volume(await request.form(), command.volume)
    return await _preview_placement(
        app_state,
        ClipPreview(
            clip_url=f"/{RELATIVE_SOUNDBOARD_FILES_DIRECTORY.as_posix()}/{command.filename}",
            volume=command.volume if volume is None else volume,
            sound_kind=SoundKind.SOUNDBOARD,
            placement=placement.pick(),
        ),
        f"!{command.name}",
    )


@router.post("/soundboard/play/{command_name}", name="play_soundboard_clip_on_stream")
async def play_soundboard_clip_on_stream(
    command_name: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> Response:
    """Plays a clip on the overlay (#457), a video in its placement (random values drawn anew). The broadcaster's own
    action: it plays even while the soundboard is switched off, and bypasses cooldowns and limits (htmx; the answer only
    carries a toast)."""
    command: Final = _require_soundboard_command(app_state, command_name)
    await app_state.play_clip_on_overlay(
        f"/{RELATIVE_SOUNDBOARD_FILES_DIRECTORY.as_posix()}/{command.filename}", command.volume
    )
    if not app_state.stage.overlay_count(app_state.overlay_event_queues):
        return trigger_toast(
            Response(status_code=200),
            Toast(
                kind=ToastKind.WARNING,
                title="No overlay connected",
                message="Add the overlay URL from the Stage page as a browser source in OBS to play clips on stream.",
            ),
        )
    return trigger_toast(
        Response(status_code=200), Toast(kind=ToastKind.INFO, message=f"Playing !{command.name} on stream.")
    )


@router.post("/soundboard/delete/{command_name}", name="delete_soundboard_clip")
async def delete_soundboard_clip(
    request: Request,
    command_name: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> Response:
    """Delete a soundboard clip. With htmx, the answer is empty (it replaces the clip's row)."""
    command: Final = _find_soundboard_command(app_state, command_name)

    if command is None:
        if not is_htmx_request(request):
            raise HTTPException(status_code=404, detail="Soundboard command not found")
        response = Response(status_code=200)
        close_dialogs(response)
        return trigger_toast(response, Toast(kind=ToastKind.INFO, message=f"!{command_name} was already deleted."))

    file_path: Final = SOUNDBOARD_FILES_DIRECTORY / command.filename
    try:
        file_path.unlink(missing_ok=True)
    except Exception as e:
        logger.exception(f"Warning: Failed to delete file {file_path}: {e}")

    if not app_state.database.remove_command_case_insensitive(name=command.name):
        raise HTTPException(status_code=500, detail="Failed to delete command from database")

    app_state.reload_command_handlers()

    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_soundboard"), status_code=303)
    response = Response(status_code=200)
    trigger_event(response, COMMAND_NAMES_CHANGED_EVENT, {"added": [], "removed": [command.name.lower()]})
    close_dialogs(response)
    return trigger_toast(response, Toast(kind=ToastKind.SUCCESS, message=f"!{command.name} deleted."))


@final
class _SetSoundboardEnabledRequest(BaseModel):
    is_enabled: bool


@moderator_router.post("/soundboard/enabled", name="set_soundboard_enabled")
async def set_soundboard_enabled(
    request_data: _SetSoundboardEnabledRequest,
    app_state: Annotated[AppState, Depends(get_app_state)],
    moderator: Annotated[Viewer, Depends(require(Permission.SOUNDBOARD_TOGGLE_WEB))],
) -> Response:
    """Enable or disable the soundboard, notifying any connected listeners of the change."""
    app_state.is_soundboard_enabled = request_data.is_enabled
    record_moderator_activity(
        app_state.database,
        Moderator.of_viewer(moderator),
        f"turned the soundboard {'on' if request_data.is_enabled else 'off'}",
    )
    return Response(status_code=200)


# endregion

# region Pending Clips


# Matches the limit of the rejection reason field.
MAX_REJECTION_REASON_LENGTH: Final = 500


def _existing_command_names(app_state: AppState) -> list[str]:
    """Names of all commands (lowercase, without "!"). A clip can't be approved under one of these names."""
    return sorted({command.name.lower() for command in app_state.command_handlers})


def _get_pending_clip(app_state: AppState, clip_id: int) -> Optional[PendingSoundboardClip]:
    return next((clip for clip in app_state.database.get_all_pending_soundboard_clips() if clip.id == clip_id), None)


def _pending_clips_page(
    request: Request,
    app_state: AppState,
    templates: Jinja2Templates,
    common_context: CommonContext,
    *,
    for_moderators: bool,
) -> Response:
    # Oldest first: the queue is reviewed in the order the clips were suggested.
    pending_clips: Final = [
        to_pending_clip(clip)
        for clip in sorted(app_state.database.get_all_pending_soundboard_clips(), key=lambda clip: clip.id or 0)
        if clip.id is not None
    ]

    context: Final = AdminPendingClipsContext(
        **common_context.model_dump(),
        active_page=AdminDashboardActivePage.PENDING_CLIPS,
        pending_clips=pending_clips,
        existing_commands=_existing_command_names(app_state),
        layout=MODERATION_LAYOUT if for_moderators else ADMIN_LAYOUT,
        eyebrow="Moderators / Clip review" if for_moderators else "Broadcaster / Live",
    )

    return templates.TemplateResponse(
        request=request,
        name="admin/pending_clips.html",
        context=context.model_dump(),
    )


@router.get("/pending-clips", name="admin_pending_clips")
async def admin_pending_clips(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    """Admin dashboard page for reviewing pending soundboard clips."""
    return _pending_clips_page(request, app_state, templates, common_context, for_moderators=False)


@moderator_router.get(
    "/pending-clips", name="moderation_pending_clips", dependencies=[Depends(require(Permission.CLIPS_REVIEW))]
)
async def moderation_pending_clips(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    """The same page in the moderator area."""
    return _pending_clips_page(request, app_state, templates, common_context, for_moderators=True)


def _pending_clip_reviewed_response(
    request: Request,
    app_state: AppState,
    templates: Jinja2Templates,
    *,
    toast: Toast,
    approved_command: Optional[str] = None,
) -> Response:
    """The htmx answer once a clip has left the queue: removes its card (or shows the empty state if it was the last
    one), shows `toast` and updates the pending clips counts on the page."""
    remaining_count: Final = len(app_state.database.get_all_pending_soundboard_clips())
    response: Response
    if remaining_count == 0:
        response = templates.TemplateResponse(request=request, name="admin/partials/pending_clips_empty.html")
        response.headers[HX_RETARGET_HEADER] = "#pending-clips-queue"
        response.headers[HX_RESWAP_HEADER] = "outerHTML"
    else:
        # The empty answer replaces the clip's card.
        response = Response(status_code=200)
    trigger_event(response, PENDING_CLIPS_CHANGED_EVENT, {"count": remaining_count})
    if approved_command is not None:
        trigger_event(response, COMMAND_NAMES_CHANGED_EVENT, {"added": [approved_command], "removed": []})
    close_dialogs(response)
    return trigger_toast(response, toast)


def _approve_failed_response(
    request: Request,
    app_state: AppState,
    templates: Jinja2Templates,
    *,
    pending_clip: PendingSoundboardClip,
    command_name: str,
    message: str,
) -> Response:
    """The clip's card again, with the reason above it and the name the broadcaster typed (status 422)."""
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/pending_clip_card.html",
        context={
            "clip": to_pending_clip(pending_clip).model_dump(),
            "command_value": command_name,
            "approve_error": message,
            "suggested_name": next_free_command_name(command_name, _existing_command_names(app_state))
            if command_name
            else None,
            "existing_commands": _existing_command_names(app_state),
        },
        status_code=422,
    )


def _clip_already_reviewed(request: Request, app_state: AppState, templates: Jinja2Templates) -> Response:
    if not is_htmx_request(request):
        raise HTTPException(status_code=404, detail="Pending clip not found")
    # E.g. reviewed in another tab: remove it here as well instead of showing an error.
    return _pending_clip_reviewed_response(
        request,
        app_state,
        templates,
        toast=Toast(kind=ToastKind.INFO, message="This clip was already reviewed."),
    )


def _back_to_pending_clips(request: Request) -> Response:
    """Without htmx: back to the page the review came from (the broadcaster's or the moderators')."""
    return redirect_back(request, admin_route="admin_pending_clips", moderation_route="moderation_pending_clips")


@moderator_router.post("/pending-clips/approve/{clip_id}", name="approve_pending_clip")
async def approve_pending_clip(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    moderator: Annotated[Viewer, Depends(require(Permission.CLIPS_REVIEW))],
    clip_id: int,
    command_name: Annotated[str, Form()] = "",
) -> Response:
    """Approve a pending soundboard clip and add it to the soundboard."""
    pending_clip: Final = _get_pending_clip(app_state, clip_id)
    if pending_clip is None:
        return _clip_already_reviewed(request, app_state, templates)

    command_name = normalize_command_name(command_name)
    error: Optional[str] = None
    if not command_name:
        error = "Enter a command name."
    elif (pattern_error := command_name_pattern_error(command_name)) is not None:
        error = pattern_error
    elif command_name.lower() in _existing_command_names(app_state):
        error = f"!{command_name} already exists. Choose another name."
    else:
        try:
            app_state.database.add_soundboard_command(
                name=command_name,
                filename=pending_clip.filename,
                uploader_twitch_id=(
                    pending_clip.uploader_twitch_id if pending_clip.may_persist_uploader_info else None
                ),
                uploader_twitch_login=(
                    pending_clip.uploader_twitch_login if pending_clip.may_persist_uploader_info else None
                ),
                uploader_twitch_display_name=(
                    pending_clip.uploader_twitch_display_name if pending_clip.may_persist_uploader_info else None
                ),
            )
        except ValueError as e:
            error = str(e)

    if error is not None:
        if not is_htmx_request(request):
            raise HTTPException(status_code=400, detail=error)
        return _approve_failed_response(
            request,
            app_state,
            templates,
            pending_clip=pending_clip,
            command_name=command_name,
            message=error,
        )

    try:
        app_state.database.remove_pending_soundboard_clip(id_=clip_id)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e

    app_state.reload_command_handlers()
    record_moderator_activity(
        app_state.database,
        Moderator.of_viewer(moderator),
        f"approved the clip !{command_name}"
        + ("" if command_name == pending_clip.name else f" (suggested as !{pending_clip.name})"),
    )

    await notify_user(
        twitch_user_id=pending_clip.uploader_twitch_id,
        templates=templates,
        notification_template_name="notifications/clip_approved.html",
        notification_template_context=ClipApprovedContext(
            suggested_command=f"!{pending_clip.name}",
            approved_command=f"!{command_name}",
        ),
        email_template_name="emails/clip_approved.txt.j2",
        email_subject="Your soundboard clip has been approved!",
        email_template_context=ClipApprovedEmailContext(
            user_name=pending_clip.uploader_twitch_display_name,
            suggested_command=f"!{pending_clip.name}",
            approved_command=f"!{command_name}",
            bot_name=app_state.database.retrieve_configuration_setting_or_default(
                ConfigurationSettingKind.BOT_NAME, f"Chatbot of {app_state.config.twitch_channel}"
            ),
        ),
        app_state=app_state,
    )

    if not is_htmx_request(request):
        return _back_to_pending_clips(request)
    return _pending_clip_reviewed_response(
        request,
        app_state,
        templates,
        toast=Toast(kind=ToastKind.SUCCESS, title=f"!{command_name} approved", message="It's on the soundboard now."),
        approved_command=command_name.lower(),
    )


@moderator_router.post("/pending-clips/reject/{clip_id}", name="reject_pending_clip")
async def reject_pending_clip(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    moderator: Annotated[Viewer, Depends(require(Permission.CLIPS_REVIEW))],
    clip_id: int,
    reason: Annotated[str, Form(max_length=MAX_REJECTION_REASON_LENGTH)] = "",
) -> Response:
    """Reject and delete a pending soundboard clip."""
    pending_clip: Final = _get_pending_clip(app_state, clip_id)
    if pending_clip is None:
        return _clip_already_reviewed(request, app_state, templates)

    rejection_reason: Final = reason.strip() or None

    await notify_user(
        twitch_user_id=pending_clip.uploader_twitch_id,
        templates=templates,
        notification_template_name="notifications/clip_rejected.html",
        notification_template_context=ClipRejectedContext(
            suggested_command=f"!{pending_clip.name}",
            reason=rejection_reason,
        ),
        email_template_name="emails/clip_rejected.txt.j2",
        email_subject="Your soundboard clip has been rejected",
        email_template_context=ClipRejectedEmailContext(
            user_name=pending_clip.uploader_twitch_display_name,
            suggested_command=f"!{pending_clip.name}",
            reason=rejection_reason,
            bot_name=app_state.database.retrieve_configuration_setting_or_default(
                ConfigurationSettingKind.BOT_NAME, f"Chatbot of {app_state.config.twitch_channel}"
            ),
        ),
        app_state=app_state,
    )

    try:
        app_state.database.remove_pending_soundboard_clip(id_=clip_id)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    record_moderator_activity(
        app_state.database, Moderator.of_viewer(moderator), f"rejected the clip !{pending_clip.name}"
    )

    if not is_htmx_request(request):
        return _back_to_pending_clips(request)
    return _pending_clip_reviewed_response(
        request,
        app_state,
        templates,
        toast=Toast(
            kind=ToastKind.SUCCESS,
            title=f"!{pending_clip.name} rejected",
            message="The uploader was notified." if pending_clip.uploader_twitch_id else "The clip was deleted.",
        ),
    )


# endregion

# region Entrance Sounds


async def _entrance_sounds(app_state: AppState) -> list[EntranceSound]:
    entries: Final = app_state.database.get_all_entry_sounds()
    users: Final = await get_twitch_user_info_by_ids(
        user_ids=[entry.twitch_user_id for entry in entries], app_state=app_state
    )
    sounds: Final[list[EntranceSound]] = []
    for entry in entries:
        user = users.get(entry.twitch_user_id)
        clip_media = get_clip_media(entry.filename)
        sounds.append(
            EntranceSound(
                twitch_user_id=entry.twitch_user_id,
                # If Twitch doesn't know the user (anymore), show the ID instead of failing.
                twitch_display_name=user.display_name if user is not None else entry.twitch_user_id,
                twitch_profile_image_url=user.profile_image_url if user is not None else "",
                twitch_url=f"https://twitch.tv/{user.login}" if user is not None else "",
                clip_url=f"/{RELATIVE_SOUNDBOARD_FILES_DIRECTORY.as_posix()}/{entry.filename}",
                media=clip_media.media,
                format=clip_media.format,
                playable=clip_media.playable,
                placement=placement_of(entry),
            )
        )
    return sorted(sounds, key=lambda sound: sound.twitch_display_name.lower())


async def _find_entrance_sound(app_state: AppState, twitch_user_id: str) -> EntranceSound:
    sound: Final = next(
        (s for s in await _entrance_sounds(app_state) if s.twitch_user_id == twitch_user_id),
        None,
    )
    if sound is None:
        raise HTTPException(status_code=404, detail="This entrance sound doesn't exist anymore.")
    return sound


async def _read_clip_upload(file: Optional[UploadFile]) -> tuple[bytes, str] | str:
    """The uploaded clip's content and file extension, or the error to show next to the file field."""
    if file is None or not file.filename:
        return "Choose an audio or video file."
    try:
        contents: Final = await read_uploaded_clip(file)
    except HTTPException as e:
        return str(e.detail)
    extension: Final = await get_file_extension_by_mime_type(contents)
    if extension is None:
        return f"Unsupported file format. Use {CLIP_UPLOAD_ACCEPTED_FORMATS}."
    return contents, extension


def _save_clip_file(contents: bytes, extension: str) -> str:
    """Stores a clip in the soundboard files directory and returns its (unique) file name."""
    filename: Final = f"{uuid4()}{extension}"
    SOUNDBOARD_FILES_DIRECTORY.mkdir(parents=True, exist_ok=True)
    try:
        (SOUNDBOARD_FILES_DIRECTORY / filename).write_bytes(contents)
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"Failed to save file: {e}") from e
    return filename


def _delete_clip_file(filename: str) -> None:
    file_path: Final = SOUNDBOARD_FILES_DIRECTORY / filename
    try:
        file_path.unlink(missing_ok=True)
    except OSError as e:
        logger.exception(f"Failed to delete file {file_path}: {e}")


def _entrance_sound_editor_response(
    request: Request,
    templates: Jinja2Templates,
    *,
    sound: Optional[EntranceSound],
    username: str = "",
    errors: Optional[dict[str, str]] = None,
) -> Response:
    """The entrance sound sheet: adding (`sound=None`) or replacing/deleting, with inline errors (422)."""
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/entrance_sound_editor.html",
        context={
            "sound": None if sound is None else sound.model_dump(),
            "username": username,
            "errors": errors or {},
        },
        status_code=422 if errors else 200,
    )


async def _entrance_sound_list_response(
    request: Request, app_state: AppState, templates: Jinja2Templates, message: str
) -> Response:
    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_entrance_sounds"), status_code=303)
    sounds: Final = await _entrance_sounds(app_state)
    response: Final = templates.TemplateResponse(
        request=request,
        name="admin/partials/entrance_sound_list.html",
        context={"entrance_sounds": [sound.model_dump() for sound in sounds], "oob": True},
    )
    response.headers[HX_RESWAP_HEADER] = "none"
    close_dialogs(response)
    return trigger_toast(response, Toast(kind=ToastKind.SUCCESS, message=message))


@router.get("/entrance-sounds", name="admin_entrance_sounds")
async def admin_entrance_sounds(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    context: Final = AdminEntranceSoundsContext(
        **common_context.model_dump(),
        active_page=AdminDashboardActivePage.ENTRANCE_SOUNDS,
        entrance_sounds=await _entrance_sounds(app_state),
    )
    return templates.TemplateResponse(
        request=request,
        name="admin/entrance_sounds.html",
        context=context.model_dump(),
    )


@router.get("/entrance-sounds/new", name="new_entrance_sound_editor")
async def new_entrance_sound_editor(
    request: Request,
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """The content of the sheet for adding an entrance sound (loaded with htmx)."""
    return _entrance_sound_editor_response(request, templates, sound=None)


@router.get("/entrance-sounds/{twitch_user_id}/edit", name="entrance_sound_editor")
async def entrance_sound_editor(
    request: Request,
    twitch_user_id: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """The content of the edit sheet of an entrance sound (loaded with htmx)."""
    sound: Final = await _find_entrance_sound(app_state, twitch_user_id)
    return _entrance_sound_editor_response(request, templates, sound=sound)


@final
class _ValidateTwitchUserSuccessResponse(BaseModel):
    valid: Literal[True] = True
    user_id: str
    login: str
    display_name: str
    profile_image_url: str


@final
class _ValidateTwitchUserErrorResponse(BaseModel):
    valid: Literal[False] = False
    error: str


@router.get("/api/validate-twitch-user", name="validate_twitch_user")
async def validate_twitch_user(
    username: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
) -> _ValidateTwitchUserSuccessResponse | _ValidateTwitchUserErrorResponse:
    """Validate a Twitch username and return user ID if found."""
    login: Final = username.strip().removeprefix("@").lower()
    users: Final = await get_twitch_user_info_by_logins([login], app_state) if login else {}
    if len(users) != 1:
        return _ValidateTwitchUserErrorResponse(
            valid=False,
            error="User not found",
        )
    user: Final = next(iter(users.values()))
    return _ValidateTwitchUserSuccessResponse(
        valid=True,
        user_id=user.id,
        login=user.login,
        display_name=user.display_name,
        profile_image_url=user.profile_image_url,
    )


async def _lookup_twitch_user(username: str, app_state: AppState) -> tuple[Optional[TwitchUserInfo], Optional[str]]:
    """The Twitch user with this name, or the error to show next to the username field."""
    login: Final = username.strip().removeprefix("@").lower()
    if not login:
        return None, "Enter a Twitch username."
    user: Final = await get_twitch_user_by_login(login, app_state)
    if user is None:
        return None, "User not found."
    return user, None


@router.post("/entrance-sounds/upload", name="upload_entrance_sound")
async def upload_entrance_sound(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    twitch_username: Annotated[str, Form()] = "",
    file: Annotated[Optional[UploadFile], File()] = None,
) -> Response:
    """Add an entrance sound. Problems come back in the sheet (422) with htmx, as an error page without."""
    errors: Final[dict[str, str]] = {}
    user, user_error = await _lookup_twitch_user(twitch_username, app_state)
    if user_error is not None:
        errors["twitch_username"] = user_error
    elif user is not None and app_state.database.get_entrance_sound_by_twitch_user_id(twitch_user_id=user.id):
        errors["twitch_username"] = f"{user.display_name} already has an entrance sound. Edit it to replace the file."
    clip: Final = await _read_clip_upload(file) if not errors else None
    if isinstance(clip, str):
        errors["file"] = clip
    if errors or user is None or clip is None or isinstance(clip, str):
        if not is_htmx_request(request):
            raise HTTPException(status_code=400, detail=" ".join(errors.values()) or "Invalid upload")
        return _entrance_sound_editor_response(
            request, templates, sound=None, username=twitch_username, errors=errors or {"file": "Upload failed."}
        )

    filename: Final = _save_clip_file(*clip)
    try:
        app_state.database.add_entrance_sound(twitch_user_id=user.id, filename=filename)
    except ValueError as e:
        _delete_clip_file(filename)
        raise HTTPException(status_code=400, detail=str(e)) from e
    return await _entrance_sound_list_response(
        request, app_state, templates, f"Entrance sound for {user.display_name} added."
    )


@router.post("/entrance-sounds/{twitch_user_id}/update", name="update_entrance_sound")
async def update_entrance_sound(
    request: Request,
    twitch_user_id: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    file: Annotated[Optional[UploadFile], File()] = None,
) -> Response:
    """Saves the edit sheet of an entrance sound (#475): the placement of a video, and a new file if one was chosen (it
    keeps the placement, #432). Saved with OK (`close` is sent), the sheet closes; with Apply it stays open (#485).
    With htmx, a new file brings the sheet back for it (and updates the list); otherwise the sheet stays as it is. A
    file that can't be used brings the sheet back with the error and the unsaved placement (422); nothing is saved
    then, and the sheet stays open."""
    sound: Final = await _find_entrance_sound(app_state, twitch_user_id)
    old_entry: Final = _require_entrance_sound_entry(app_state, twitch_user_id)
    form: Final = await request.form()
    placement: Final = (
        _placement_from_form_data(form)
        if get_clip_media(old_entry.filename).media == "video" and form.get("x") is not None
        else None
    )
    clip: Final = await _read_clip_upload(file) if file is not None and file.filename else None
    if isinstance(clip, str):
        if not is_htmx_request(request):
            raise HTTPException(status_code=400, detail=clip)
        unsaved: Final = (
            sound
            if placement is None
            else sound.model_copy(update={"placement": None if placement.is_full_screen else placement})
        )
        return _entrance_sound_editor_response(request, templates, sound=unsaved, errors={"file": clip})

    new_placement: Final = placement if placement is not None else placement_of(old_entry)
    if clip is not None:
        filename: Final = _save_clip_file(*clip)
        try:
            app_state.database.delete_entrance_sound(twitch_user_id=twitch_user_id)
            app_state.database.add_entrance_sound(twitch_user_id=twitch_user_id, filename=filename)
            # The new file keeps the video's placement (#432).
            if new_placement is not None:
                app_state.database.set_entrance_sound_placement(twitch_user_id=twitch_user_id, placement=new_placement)
        except (KeyError, ValueError) as e:
            _delete_clip_file(filename)
            raise HTTPException(status_code=400, detail=str(e)) from e
        _delete_clip_file(old_entry.filename)
    elif placement is not None:
        app_state.database.set_entrance_sound_placement(twitch_user_id=twitch_user_id, placement=placement)

    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_entrance_sounds"), status_code=303)
    if clip is not None:
        saved: Final = await _find_entrance_sound(app_state, twitch_user_id)
        response = templates.TemplateResponse(
            request=request,
            name="admin/partials/entrance_sound_editor.html",
            context={
                "sound": saved.model_dump(),
                "username": "",
                "errors": {},
                # The list shows the new file's format.
                "entrance_sounds": [entry.model_dump() for entry in await _entrance_sounds(app_state)],
            },
        )
    else:
        # The sheet stays (a playing video goes on playing).
        response = Response(status_code=200, headers={HX_RESWAP_HEADER: "none"})
    trigger_event(response, CHANGES_SAVED_EVENT)
    if _closes_sheet(form):
        close_dialogs(response)
    return trigger_toast(
        response, Toast(kind=ToastKind.SUCCESS, message=f"Entrance sound for {sound.twitch_display_name} saved.")
    )


def _require_entrance_sound_entry(app_state: AppState, twitch_user_id: str) -> DbEntranceSound:
    entry: Final = app_state.database.get_entrance_sound_by_twitch_user_id(twitch_user_id=twitch_user_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="This entrance sound doesn't exist anymore.")
    return entry


@router.post("/entrance-sounds/{twitch_user_id}/placement/preview", name="preview_entrance_sound_placement")
async def preview_entrance_sound_placement(
    twitch_user_id: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    placement: Annotated[ClipPlacement, Depends(_placement_from_form)],
) -> Response:
    """Shows the video of an entrance sound on the overlay where the editor's (unsaved) box is."""
    entry: Final = _require_entrance_sound_entry(app_state, twitch_user_id)
    _require_video(entry.filename)
    return await _preview_placement(
        app_state,
        ClipPreview(
            clip_url=f"/{RELATIVE_SOUNDBOARD_FILES_DIRECTORY.as_posix()}/{entry.filename}",
            sound_kind=SoundKind.ENTRANCE_SOUND,
            placement=placement.pick(),
        ),
        "the entrance sound",
    )


@router.post("/entrance-sounds/{twitch_user_id}/delete", name="delete_entrance_sound")
async def delete_entrance_sound(
    request: Request,
    twitch_user_id: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """Delete an entrance sound and its file."""
    sound: Final = await _find_entrance_sound(app_state, twitch_user_id)
    entry: Final = app_state.database.get_entrance_sound_by_twitch_user_id(twitch_user_id=twitch_user_id)
    try:
        app_state.database.delete_entrance_sound(twitch_user_id=twitch_user_id)
    except KeyError as e:
        raise HTTPException(status_code=404, detail="This entrance sound doesn't exist anymore.") from e
    if entry is not None:
        _delete_clip_file(entry.filename)
    return await _entrance_sound_list_response(
        request, app_state, templates, f"Entrance sound for {sound.twitch_display_name} deleted."
    )


@moderator_router.post("/entrance-sounds/reset-session", name="reset_entry_sounds_session")
async def reset_entry_sounds_session(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    moderator: Annotated[Viewer, Depends(require(Permission.SESSIONS_RESET))],
    return_to: Optional[str] = None,
) -> Response:
    app_state.entrance_sound_handler.reset_entrance_sounds_session()
    record_moderator_activity(
        app_state.database, Moderator.of_viewer(moderator), "reset the entrance sounds for this session"
    )
    return _session_reset_response(
        request,
        section_route="admin_entrance_sounds",
        return_to=return_to,
        message="Entrance sounds can play again this session.",
    )


# endregion

# region Automatic Shoutouts


async def _automatic_shoutouts(app_state: AppState) -> list[AutomaticShoutout]:
    entries: Final = app_state.database.get_all_automatic_shoutouts()
    users: Final = await get_twitch_user_info_by_ids(
        user_ids=[entry.twitch_user_id for entry in entries], app_state=app_state
    )
    shoutouts: Final[list[AutomaticShoutout]] = []
    for entry in entries:
        user = users.get(entry.twitch_user_id)
        shoutouts.append(
            AutomaticShoutout(
                twitch_user_id=entry.twitch_user_id,
                # If Twitch doesn't know the user (anymore), show the ID instead of failing.
                twitch_display_name=user.display_name if user is not None else entry.twitch_user_id,
                twitch_profile_image_url=user.profile_image_url if user is not None else "",
                twitch_url=f"https://twitch.tv/{user.login}" if user is not None else "",
            )
        )
    return sorted(shoutouts, key=lambda shoutout: shoutout.twitch_display_name.lower())


async def _find_automatic_shoutout(app_state: AppState, twitch_user_id: str) -> AutomaticShoutout:
    shoutout: Final = next(
        (s for s in await _automatic_shoutouts(app_state) if s.twitch_user_id == twitch_user_id),
        None,
    )
    if shoutout is None:
        raise HTTPException(status_code=404, detail="This automatic shoutout doesn't exist anymore.")
    return shoutout


def _automatic_shoutout_editor_response(
    request: Request,
    templates: Jinja2Templates,
    *,
    username: str = "",
    errors: Optional[dict[str, str]] = None,
) -> Response:
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/automatic_shoutout_editor.html",
        context={"username": username, "errors": errors or {}},
        status_code=422 if errors else 200,
    )


async def _automatic_shoutout_list_response(
    request: Request, app_state: AppState, templates: Jinja2Templates, message: str
) -> Response:
    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_automatic_shoutouts"), status_code=303)
    shoutouts: Final = await _automatic_shoutouts(app_state)
    response: Final = templates.TemplateResponse(
        request=request,
        name="admin/partials/automatic_shoutout_list.html",
        context={"automatic_shoutouts": [shoutout.model_dump() for shoutout in shoutouts], "oob": True},
    )
    response.headers[HX_RESWAP_HEADER] = "none"
    close_dialogs(response)
    return trigger_toast(response, Toast(kind=ToastKind.SUCCESS, message=message))


@router.get("/automatic-shoutouts", name="admin_automatic_shoutouts")
async def admin_automatic_shoutouts(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    """Admin dashboard page for managing users who receive automatic shoutouts."""
    context: Final = AdminAutomaticShoutoutsContext(
        **common_context.model_dump(),
        active_page=AdminDashboardActivePage.AUTOMATIC_SHOUTOUTS,
        automatic_shoutouts=await _automatic_shoutouts(app_state),
    )
    return templates.TemplateResponse(
        request=request,
        name="admin/automatic_shoutouts.html",
        context=context.model_dump(),
    )


@router.get("/automatic-shoutouts/new", name="new_automatic_shoutout_editor")
async def new_automatic_shoutout_editor(
    request: Request,
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """The content of the sheet for adding an automatic shoutout (loaded with htmx)."""
    return _automatic_shoutout_editor_response(request, templates)


@router.get("/automatic-shoutouts/{twitch_user_id}/remove", name="automatic_shoutout_remove_dialog")
async def automatic_shoutout_remove_dialog(
    request: Request,
    twitch_user_id: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """The content of the confirmation for removing an automatic shoutout (loaded with htmx)."""
    shoutout: Final = await _find_automatic_shoutout(app_state, twitch_user_id)
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/automatic_shoutout_remove.html",
        context={"shoutout": shoutout.model_dump()},
    )


@router.post("/automatic-shoutouts/add", name="add_automatic_shoutout")
async def add_automatic_shoutout(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    twitch_username: Annotated[str, Form()] = "",
) -> Response:
    """Add a Twitch user to receive automatic shoutouts."""
    user, error = await _lookup_twitch_user(twitch_username, app_state)
    if user is not None and app_state.database.get_automatic_shoutout_by_twitch_user_id(twitch_user_id=user.id):
        error = f"{user.display_name} already gets automatic shoutouts."
    if error is not None or user is None:
        error = error or "User not found."
        if not is_htmx_request(request):
            raise HTTPException(status_code=400, detail=error)
        return _automatic_shoutout_editor_response(
            request, templates, username=twitch_username, errors={"twitch_username": error}
        )
    try:
        app_state.database.add_automatic_shoutout(twitch_user_id=user.id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return await _automatic_shoutout_list_response(
        request, app_state, templates, f"{user.display_name} gets automatic shoutouts now."
    )


@router.post("/automatic-shoutouts/{twitch_user_id}/delete", name="delete_automatic_shoutout")
async def delete_automatic_shoutout(
    request: Request,
    twitch_user_id: str,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """Remove a Twitch user from receiving automatic shoutouts."""
    shoutout: Final = await _find_automatic_shoutout(app_state, twitch_user_id)
    try:
        app_state.database.delete_automatic_shoutout(twitch_user_id=twitch_user_id)
    except KeyError as e:
        raise HTTPException(status_code=404, detail="This automatic shoutout doesn't exist anymore.") from e
    return await _automatic_shoutout_list_response(
        request, app_state, templates, f"{shoutout.twitch_display_name} won't get automatic shoutouts anymore."
    )


@moderator_router.post("/automatic-shoutouts/reset-session", name="reset_automatic_shoutouts_session")
async def reset_automatic_shoutouts_session(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    moderator: Annotated[Viewer, Depends(require(Permission.SESSIONS_RESET))],
    return_to: Optional[str] = None,
) -> Response:
    app_state.automatic_shoutout_handler.reset_automatic_shoutouts_session()
    record_moderator_activity(
        app_state.database, Moderator.of_viewer(moderator), "reset the automatic shoutouts for this session"
    )
    return _session_reset_response(
        request,
        section_route="admin_automatic_shoutouts",
        return_to=return_to,
        message="Automatic shoutouts can trigger again this session.",
    )


# endregion

# region Event Actions


async def _event_actions(app_state: AppState) -> list[RaidEventAction]:
    """The raid event actions: the general one (for all raiders) first, then by streamer name."""
    entries: Final = app_state.database.get_raid_event_actions()
    users: Final = await get_twitch_user_info_by_ids(
        user_ids=[entry.twitch_user_id for entry in entries if entry.twitch_user_id is not None],
        app_state=app_state,
    )
    actions: Final[list[RaidEventAction]] = []
    for entry in entries:
        if entry.id is None:
            continue
        user_info: Optional[RaidEventUserInfo] = None
        if entry.twitch_user_id is not None:
            user = users.get(entry.twitch_user_id)
            # If Twitch doesn't know the user (anymore), show the ID instead of failing.
            user_info = RaidEventUserInfo(
                twitch_user_id=entry.twitch_user_id,
                twitch_user_login=user.login if user is not None else entry.twitch_user_id,
                twitch_display_name=user.display_name if user is not None else entry.twitch_user_id,
                twitch_profile_image_url=user.profile_image_url if user is not None else "",
                twitch_url=f"https://twitch.tv/{user.login}" if user is not None else "",
            )
        actions.append(
            RaidEventAction(
                id=entry.id,
                twitch_user_info=user_info,
                chat_message_to_send=entry.chat_message_to_send,
                soundboard_clip_to_play=entry.soundboard_clip_to_play,
                should_shoutout=entry.should_shoutout,
            )
        )
    return sorted(
        actions,
        key=lambda action: (
            not action.is_general_entry,
            "" if action.twitch_user_info is None else action.twitch_user_info.twitch_display_name.lower(),
        ),
    )


async def _find_event_action(app_state: AppState, action_id: int) -> RaidEventAction:
    action: Final = next((a for a in await _event_actions(app_state) if a.id == action_id), None)
    if action is None:
        raise HTTPException(status_code=404, detail="This event action doesn't exist anymore.")
    return action


def _event_action_name(action: RaidEventAction) -> str:
    return "all raiders" if action.twitch_user_info is None else action.twitch_user_info.twitch_display_name


def _soundboard_clip_names(app_state: AppState) -> list[str]:
    return sorted((command.name for command in app_state.database.get_soundboard_commands()), key=str.lower)


@final
class _EventActionForm(NamedTuple):
    chat_message: Optional[str]
    soundboard_clip: Optional[str]
    should_shoutout: bool


def _validate_event_action(
    app_state: AppState, chat_message: str, soundboard_clip: str, should_shoutout: str
) -> tuple[_EventActionForm, dict[str, str]]:
    errors: Final[dict[str, str]] = {}
    clip_name: Final = soundboard_clip.strip().removeprefix("!").strip()
    clip_names: Final = _soundboard_clip_names(app_state)
    clip: Optional[str] = None
    if clip_name:
        clip = next((name for name in clip_names if name.lower() == clip_name.lower()), None)
        if clip is None:
            errors["soundboard_clip"] = f"There's no clip called !{clip_name}."
    form: Final = _EventActionForm(
        chat_message=chat_message.strip() or None,
        soundboard_clip=clip,
        should_shoutout=should_shoutout == "on",
    )
    if not clip_name and form.chat_message is None and not form.should_shoutout:
        errors["actions"] = "Choose at least one action: a chat message, a clip or a shoutout."
    return form, errors


def _event_action_editor_response(
    request: Request,
    app_state: AppState,
    templates: Jinja2Templates,
    *,
    action: Optional[RaidEventAction],
    entry_type: Literal["general", "specific"],
    values: Optional[dict[str, Any]] = None,
    errors: Optional[dict[str, str]] = None,
) -> Response:
    """The event action sheet: adding (`action=None`, for all raiders or one streamer) or editing, with inline
    errors (422)."""
    if values is None:
        values = {
            "twitch_username": "",
            "chat_message": (action.chat_message_to_send or "") if action is not None else "",
            "soundboard_clip": (action.soundboard_clip_to_play or "") if action is not None else "",
            "should_shoutout": action.should_shoutout if action is not None else False,
        }
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/event_action_editor.html",
        context={
            "action": None if action is None else action.model_dump(),
            "entry_type": entry_type,
            "values": values,
            "errors": errors or {},
            "soundboard_clips": _soundboard_clip_names(app_state),
        },
        status_code=422 if errors else 200,
    )


async def _event_action_list_response(
    request: Request, app_state: AppState, templates: Jinja2Templates, message: str
) -> Response:
    if not is_htmx_request(request):
        return RedirectResponse(request.url_for("admin_event_actions"), status_code=303)
    actions: Final = await _event_actions(app_state)
    response: Final = templates.TemplateResponse(
        request=request,
        name="admin/partials/event_action_list.html",
        context={"raid_event_actions": [action.model_dump() for action in actions], "oob": True},
    )
    response.headers[HX_RESWAP_HEADER] = "none"
    close_dialogs(response)
    return trigger_toast(response, Toast(kind=ToastKind.SUCCESS, message=message))


@router.get("/event-actions", name="admin_event_actions")
async def admin_event_actions(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    common_context: Annotated[CommonContext, Depends(get_common_context)],
) -> Response:
    """Admin dashboard page for managing event actions (raid events)."""
    actions: Final = await _event_actions(app_state)
    context: Final = AdminEventActionsContext(
        **common_context.model_dump(),
        active_page=AdminDashboardActivePage.EVENT_ACTIONS,
        raid_event_actions=actions,
        soundboard_commands=[f"!{name}" for name in _soundboard_clip_names(app_state)],
        has_general_entry=any(action.is_general_entry for action in actions),
    )
    return templates.TemplateResponse(
        request=request,
        name="admin/event_actions.html",
        context=context.model_dump(),
    )


@router.get("/event-actions/new", name="new_event_action_editor")
async def new_event_action_editor(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    entry_type: Literal["general", "specific"] = "specific",
) -> Response:
    """The content of the sheet for adding an event action (loaded with htmx)."""
    return _event_action_editor_response(request, app_state, templates, action=None, entry_type=entry_type)


@router.get("/event-actions/{action_id}/edit", name="event_action_editor")
async def event_action_editor(
    request: Request,
    action_id: int,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """The content of the edit sheet of an event action (loaded with htmx)."""
    action: Final = await _find_event_action(app_state, action_id)
    return _event_action_editor_response(
        request,
        app_state,
        templates,
        action=action,
        entry_type="general" if action.is_general_entry else "specific",
    )


@router.post("/event-actions/add", name="add_event_action")
async def add_event_action(
    request: Request,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    entry_type: Annotated[Literal["general", "specific"], Form()],
    twitch_username: Annotated[str, Form()] = "",
    chat_message: Annotated[str, Form()] = "",
    soundboard_clip: Annotated[str, Form()] = "",
    should_shoutout: Annotated[str, Form()] = "",
) -> Response:
    """Add a raid event action for all raiders or one streamer. Problems come back in the sheet (422) with htmx,
    as an error page without."""
    form, errors = _validate_event_action(app_state, chat_message, soundboard_clip, should_shoutout)
    target: str | Literal[TwitchUserVariants.ALL_USERS] = TwitchUserVariants.ALL_USERS
    name = "all raiders"
    if entry_type == "general":
        if app_state.database.get_general_raid_event_action() is not None:
            errors["actions"] = "There already is an action for all raiders. Edit it instead."
    else:
        user, user_error = await _lookup_twitch_user(twitch_username, app_state)
        if user is None:
            errors["twitch_username"] = user_error or "User not found."
        elif any(action.twitch_user_id == user.id for action in app_state.database.get_raid_event_actions()):
            errors["twitch_username"] = f"There already is an action for {user.display_name}. Edit it instead."
        else:
            target = user.id
            name = user.display_name
    if errors:
        if not is_htmx_request(request):
            raise HTTPException(status_code=400, detail=" ".join(errors.values()))
        return _event_action_editor_response(
            request,
            app_state,
            templates,
            action=None,
            entry_type=entry_type,
            values={
                "twitch_username": twitch_username,
                "chat_message": chat_message,
                "soundboard_clip": soundboard_clip,
                "should_shoutout": should_shoutout == "on",
            },
            errors=errors,
        )
    app_state.database.add_raid_event_action(
        twitch_user_id=target,
        chat_message_to_send=form.chat_message,
        soundboard_clip_to_play=form.soundboard_clip,
        should_shoutout=form.should_shoutout,
    )
    return await _event_action_list_response(request, app_state, templates, f"Raid action for {name} added.")


@router.post("/event-actions/update/{action_id}", name="update_event_action")
async def update_event_action(
    request: Request,
    action_id: int,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
    chat_message: Annotated[str, Form()] = "",
    soundboard_clip: Annotated[str, Form()] = "",
    should_shoutout: Annotated[str, Form()] = "",
) -> Response:
    """Change what happens when a streamer (or anyone) raids."""
    action: Final = await _find_event_action(app_state, action_id)
    form, errors = _validate_event_action(app_state, chat_message, soundboard_clip, should_shoutout)
    if errors:
        if not is_htmx_request(request):
            raise HTTPException(status_code=400, detail=" ".join(errors.values()))
        return _event_action_editor_response(
            request,
            app_state,
            templates,
            action=action,
            entry_type="general" if action.is_general_entry else "specific",
            values={
                "twitch_username": "",
                "chat_message": chat_message,
                "soundboard_clip": soundboard_clip,
                "should_shoutout": should_shoutout == "on",
            },
            errors=errors,
        )
    app_state.database.update_raid_event_action(
        twitch_user_id=(
            TwitchUserVariants.ALL_USERS if action.twitch_user_info is None else action.twitch_user_info.twitch_user_id
        ),
        chat_message_to_send=form.chat_message,
        soundboard_clip_to_play=form.soundboard_clip,
        should_shoutout=form.should_shoutout,
    )
    return await _event_action_list_response(
        request, app_state, templates, f"Raid action for {_event_action_name(action)} saved."
    )


@router.post("/event-actions/delete/{action_id}", name="delete_event_action")
async def delete_event_action(
    request: Request,
    action_id: int,
    app_state: Annotated[AppState, Depends(get_app_state)],
    templates: Annotated[Jinja2Templates, Depends(get_templates)],
) -> Response:
    """Delete a raid event action."""
    action: Final = await _find_event_action(app_state, action_id)
    try:
        app_state.database.delete_raid_event_action(
            twitch_user_id=(
                TwitchUserVariants.ALL_USERS
                if action.twitch_user_info is None
                else action.twitch_user_info.twitch_user_id
            )
        )
    except KeyError as e:
        raise HTTPException(status_code=404, detail="This event action doesn't exist anymore.") from e
    return await _event_action_list_response(
        request, app_state, templates, f"Raid action for {_event_action_name(action)} deleted."
    )


# endregion

# The component review page of the redesign (only for the broadcaster, like every admin page).
router.include_router(admin_components.router)
router.include_router(admin_mixer.router)
router.include_router(admin_stage.router)
router.include_router(admin_assets.router)
router.include_router(admin_alerts.router)
router.include_router(admin_twitch_channel.router)
router.include_router(admin_reward_scripts.router)
router.include_router(admin_scripts.router)
router.include_router(admin_visual_scripts.router)
router.include_router(admin_text_moderation.router)
router.include_router(admin_event_log.router)
router.include_router(admin_discord_channels.router)
router.include_router(admin_roles.router)
router.include_router(admin_permissions.router)
# The pages shared with the moderator area (#495): the TTS queue, the lanes and the quotes.
router.include_router(moderation_tts.admin_router)
router.include_router(moderation_lanes.admin_router)
router.include_router(moderation_quotes.admin_router)
