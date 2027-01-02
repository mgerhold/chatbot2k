"""The hash of each asset's file (#700): a SHA-256, computed on upload and stored with the asset (`StageAsset.sha256`).
Every upload (on the Assets page and in the alert editor) is compared with it, so that the same file isn't stored twice:
the upload offers the existing asset instead (`chatbot2k.routes.admin_assets.store_asset_upload`).

Assets uploaded before #700 are hashed once at startup (`hash_unhashed_assets`), like their lengths were measured
(`chatbot2k.stage.asset_lengths`).
"""

import hashlib
import logging
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Final

if TYPE_CHECKING:
    from chatbot2k.database.engine import Database

logger: Final = logging.getLogger(__name__)

_CHUNK_BYTES: Final = 1024 * 1024


def sha256_of(contents: bytes) -> str:
    """The SHA-256 of a file's contents, as 64 lowercase hex digits."""
    return hashlib.sha256(contents).hexdigest()


def file_sha256(path: Path) -> str:
    """The SHA-256 of the file at `path` (read in chunks). Raises `OSError` if it can't be read."""
    digest: Final = hashlib.sha256()
    with path.open("rb") as file:
        while chunk := file.read(_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def hash_unhashed_assets(database: "Database", directory: Path) -> int:
    """Hashes the files of the assets that were uploaded before hashes were stored (once; at startup). An asset whose
    file is missing stays without a hash. Returns how many were hashed."""
    count = 0
    for row in database.get_unhashed_stage_assets():
        try:
            sha256 = file_sha256(directory / row.filename)
        except OSError:
            logger.warning(f"The file of the asset '{row.name}' couldn't be read, so it has no hash.")
            continue
        database.set_stage_asset_sha256(asset_id=row.id, filename=row.filename, sha256=sha256)
        count += 1
    if count:
        logger.info(f"Hashed the files of {count} asset(s).")
    return count
