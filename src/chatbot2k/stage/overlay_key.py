"""The secret key of the overlay URL (#345, #346): `/overlay?key=<secret>`.

The overlay has no login (it runs in an OBS browser source), so the key is what keeps others from reading its event
stream (which carries viewers' names and texts) or sending it levels. The page, its event stream, its status reports
and its level meters check it. The Stage page shows the URL to the broadcaster and can replace the key: the old one
stops working at once, and connected overlays are disconnected.

The key is part of the query string, so it shows up wherever URLs are logged. The app's own logs redact it (see
`chatbot2k.utils.log_redaction`); a reverse proxy in front of the app has to be configured not to log query strings.
"""

import secrets
from typing import TYPE_CHECKING
from typing import Final

from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind

if TYPE_CHECKING:
    from chatbot2k.app_state import AppState
    from chatbot2k.database.engine import Database

# The name of the query parameter.
OVERLAY_KEY_PARAMETER: Final = "key"
# 32 random bytes, URL-safe (43 characters).
_KEY_BYTES: Final = 32


def get_overlay_key(database: "Database") -> str:
    """The current key; created when it's first needed."""
    key: Final = database.retrieve_configuration_setting(ConfigurationSettingKind.OVERLAY_KEY)
    if key:
        return key
    new_key: Final = secrets.token_urlsafe(_KEY_BYTES)
    database.store_configuration_setting(ConfigurationSettingKind.OVERLAY_KEY, new_key)
    return new_key


def is_overlay_key_valid(database: "Database", key: str) -> bool:
    """Whether `key` is the current key (compared in constant time)."""
    if not key:
        return False
    return secrets.compare_digest(key.encode("utf-8"), get_overlay_key(database).encode("utf-8"))


async def rotate_overlay_key(app_state: "AppState") -> str:
    """Replaces the key and disconnects the connected overlays (their reconnect fails with the old key). Returns the
    new key."""
    # Local import: `overlay_version` imports nothing of the Stage, but keep this module free of import cycles.
    from chatbot2k.overlay_version import OverlayReconnectEvent

    new_key: Final = secrets.token_urlsafe(_KEY_BYTES)
    app_state.database.store_configuration_setting(ConfigurationSettingKind.OVERLAY_KEY, new_key)
    app_state.stage.key_generation += 1
    await app_state.publish_overlay_event(OverlayReconnectEvent())
    return new_key
