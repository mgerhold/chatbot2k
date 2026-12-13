"""URLs of the built frontend assets (static/css/app.css, static/js/app.bundle.js) with a version parameter, so
browsers load the new file after an update instead of a cached old one."""

import hashlib
from functools import lru_cache
from pathlib import Path
from typing import Final

from chatbot2k.constants import STATIC_FILES_DIRECTORY


@lru_cache(maxsize=64)
def _content_hash(path: Path, modified_ns: int) -> str:  # noqa: ARG001 (part of the cache key)
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def asset_url(relative_path: str) -> str:
    """Returns e.g. "/static/css/app.css?v=3f2a9c0d1b7e". The version changes whenever the file's content does."""
    path: Final = STATIC_FILES_DIRECTORY / relative_path
    try:
        version = _content_hash(path, path.stat().st_mtime_ns)
    except OSError:
        version = "missing"
    return f"/static/{relative_path}?v={version}"
