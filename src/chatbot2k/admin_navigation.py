"""The broadcaster workspace menu: Overview, then the sections in groups (sidebar, "More" sheet and overview tiles).

The groups are ordered by how often a streamer needs them (live use during a stream first, setup last), and so are
the entries inside each group. The sidebar and the phone's "More" sheet show the groups as an accordion with exactly
one group open; the overview page lists its section tiles under the same headings.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final
from typing import Optional

from chatbot2k.config import is_alerts_enabled


def _always() -> bool:
    return True


@dataclass(frozen=True)
class AdminNavEntry:
    # The page key, compared with `active_page` (the values of `AdminDashboardActivePage`).
    page: str
    label: str
    route_name: str
    icon: str
    # Whether the menu shows it (asked on every page, e.g. for a developer flag).
    is_shown: Callable[[], bool] = _always


@dataclass(frozen=True)
class AdminNavGroup:
    key: str
    label: str
    entries: tuple[AdminNavEntry, ...]


ADMIN_NAV_OVERVIEW: Final = AdminNavEntry("overview", "Overview", "admin_overview", "wave")

ADMIN_NAV_GROUPS: Final = (
    AdminNavGroup(
        "live",
        "Live",
        (
            AdminNavEntry("pending_clips", "Pending Clips", "admin_pending_clips", "queue"),
            # Shared with the moderator area, which has its own pages for them (#495).
            AdminNavEntry("tts_queue", "TTS Queue", "admin_tts_queue", "speaking-head"),
            AdminNavEntry("lanes", "Lanes", "admin_lanes", "activity"),
            AdminNavEntry("mixer", "Audio Mixer", "admin_mixer", "sliders"),
            AdminNavEntry("soundboard", "Soundboard", "admin_soundboard", "volume"),
            AdminNavEntry("event_log", "Event Log", "admin_event_log", "inbox"),
            AdminNavEntry("stage", "Stage", "admin_stage", "layers"),
            AdminNavEntry("assets", "Assets", "admin_assets", "image"),
            # Behind the developer flag `CHATBOT2K_ALERTS` until the alerts are switched on (#349, A10).
            AdminNavEntry("alerts", "Alerts", "admin_alerts", "bell", is_shown=is_alerts_enabled),
        ),
    ),
    AdminNavGroup(
        "automation",
        "Automation",
        (
            AdminNavEntry("scripts", "Scripts", "admin_scripts", "code"),
            AdminNavEntry("event_actions", "Event Actions", "admin_event_actions", "alert"),
            AdminNavEntry("text_moderation", "Text Moderation", "admin_text_moderation", "shield"),
        ),
    ),
    AdminNavGroup(
        "chat",
        "Chat & Viewers",
        (
            # Shared with the moderator area (#282).
            AdminNavEntry("quotes", "Quotes", "admin_quotes", "chat"),
            AdminNavEntry("entrance_sounds", "Entrance Sounds", "admin_entrance_sounds", "play"),
            AdminNavEntry("automatic_shoutouts", "Automatic Shoutouts", "admin_automatic_shoutouts", "user"),
            AdminNavEntry("broadcasts", "Broadcasts", "admin_broadcasts", "clock"),
            AdminNavEntry("constants", "Constants", "admin_constants", "code"),
            AdminNavEntry("chat_commands", "Chat Commands", "admin_chat_commands", "zap"),
        ),
    ),
    AdminNavGroup(
        "discord",
        "Discord",
        (
            AdminNavEntry("live_notifications", "Live Notifications", "admin_live_notifications", "bell"),
            AdminNavEntry("discord_channels", "Discord Channels", "admin_discord_channels", "link"),
        ),
    ),
    AdminNavGroup(
        "setup",
        "Setup",
        (
            AdminNavEntry("general_settings", "General Settings", "admin_general_settings", "settings"),
            AdminNavEntry("twitch_channel", "Twitch Channel", "admin_twitch_channel", "shield"),
            AdminNavEntry("roles", "Roles", "admin_roles", "users"),
            AdminNavEntry("permissions", "Permissions", "admin_permissions", "award"),
        ),
    ),
)


def admin_nav_group_of(page: Optional[str]) -> Optional[AdminNavGroup]:
    """The group that contains `page`, or `None` (Overview and pages outside the menu)."""
    for group in ADMIN_NAV_GROUPS:
        if any(entry.page == page for entry in group.entries):
            return group
    return None
