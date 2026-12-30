"""The version of the overlay page (#382), so that an overlay running old code can reload itself.

OBS keeps a browser source's page until it is refreshed by hand. After a deploy that changes the overlay, the old page
would reconnect to `/overlay/events` and keep running old code. So the page is rendered with the version it was built
from, and the event stream sends the server's version first when an overlay connects. If they differ, the overlay
reloads itself (see `templates/overlay.html`).

The version is a hash of the files the overlay page consists of. It changes whenever one of them does, and stays the
same across restarts without changes, so a plain restart doesn't reload the overlays.
"""

import hashlib
from functools import lru_cache
from pathlib import Path
from typing import Final
from typing import Literal
from typing import final

from pydantic import BaseModel

_PROJECT_ROOT: Final = Path(__file__).parent.parent.parent

# Everything the overlay page runs. Add files here that the overlay loads (e.g. AudioWorklet modules).
OVERLAY_FILES: Final[tuple[Path, ...]] = (
    _PROJECT_ROOT / "templates" / "overlay.html",
    _PROJECT_ROOT / "static" / "overlay" / "mixer-worklet.js",
    # The renderer (frontend/overlay/, built by `npm run build:overlay`).
    _PROJECT_ROOT / "static" / "js" / "overlay.bundle.js",
    # The audio mixer (frontend/mixer/mixer.js, built by `npm run build:mixer`).
    _PROJECT_ROOT / "static" / "js" / "mixer.bundle.js",
)


@lru_cache(maxsize=8)
def _hash_files(files: tuple[tuple[Path, int], ...]) -> str:
    digest: Final = hashlib.sha256()
    for path, _modified_ns in files:
        digest.update(path.name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()[:16]


def overlay_version() -> str:
    """The version of the overlay page as this server would serve it now."""
    return _hash_files(tuple((path, path.stat().st_mtime_ns) for path in OVERLAY_FILES))


def get_overlay_version() -> str:
    """FastAPI dependency (the e2e server overrides it to simulate a deploy)."""
    return overlay_version()


@final
class OverlayVersionEvent(BaseModel):
    """The first event an overlay gets when it connects: the version of the overlay page the server serves now."""

    overlay_version: str


@final
class OverlayReconnectEvent(BaseModel):
    """Not sent to the overlay: ends its event stream, so it reconnects (and gets the current version and state)."""

    overlay_reconnect: Literal[True] = True
