"""Assets the overlay shows and plays (#347, #348): images, GIFs, videos, sounds and fonts, referred to by their IDs.

The broadcaster uploads them on the Assets page (`chatbot2k.routes.admin_assets`). They're stored in the database
(`StageAsset`: ID, name, kind, file name, the file's hash) and their files in `STAGE_ASSETS_DIRECTORY`, next to the
soundboard files. Soundboard clips stay separate (viewers' uploads with approval).

Each asset has a fixed ID (#704, `as_…`, like the alerts' IDs): alert documents, templates, scripts and everything
else that stores a reference to an asset store its ID, so renaming an asset breaks nothing. The name is the unique,
editable label people see (and what viewers type for a command's `Asset` argument).

Everything that needs an asset asks an `AssetResolver` for it, so the templates, the overlay messages and the script
functions only ever see an ID and get back a URL. An asset that doesn't exist (deleted, never uploaded) isn't an
error: the overlay skips the element that shows it (or plays no sound), and the script run gets a warning.

There are no built-in assets any more: the three that came with the bot (sparkle, chime and pop, from `static/stage/`;
drawn and synthesized by code, so they carry no third-party license) were copied into the asset storage once by a
migration, as if someone had uploaded them. After that, they're ordinary assets.
"""

import re
import secrets
import shutil
from abc import ABC
from abc import abstractmethod
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Final
from typing import NamedTuple
from typing import Optional
from typing import final
from typing import override

import filetype  # type: ignore[reportMissingTypeStubs]
from pydantic import BaseModel
from pydantic import ConfigDict

from chatbot2k.constants import BUNDLED_STAGE_ASSETS_DIRECTORY
from chatbot2k.constants import RELATIVE_STAGE_ASSETS_DIRECTORY
from chatbot2k.stage.webp import is_animated_webp

if TYPE_CHECKING:
    from chatbot2k.database.engine import Database
    from chatbot2k.database.tables import StageAsset


@final
class AssetKind(StrEnum):
    IMAGE = "image"
    # Animated images: GIFs and animated WebPs (#702; the value stays "gif").
    GIF = "gif"
    VIDEO = "video"
    SOUND = "sound"
    FONT = "font"


_MEGABYTE: Final = 1024 * 1024

# The largest file of each kind (decided in #348).
MAX_ASSET_SIZE_BYTES: Final[dict[AssetKind, int]] = {
    AssetKind.IMAGE: 10 * _MEGABYTE,
    AssetKind.GIF: 10 * _MEGABYTE,
    # Like soundboard clips.
    AssetKind.SOUND: 25 * _MEGABYTE,
    AssetKind.VIDEO: 100 * _MEGABYTE,
    AssetKind.FONT: 5 * _MEGABYTE,
}
# The largest upload of any kind (its kind is only known once it's read).
MAX_ASSET_UPLOAD_BYTES: Final = max(MAX_ASSET_SIZE_BYTES.values())

# The file formats of each kind, by the extension `filetype` detects (the contents count, not the file's name).
_FORMATS: Final[dict[str, AssetKind]] = {
    "png": AssetKind.IMAGE,
    "jpg": AssetKind.IMAGE,
    "webp": AssetKind.IMAGE,
    "gif": AssetKind.GIF,
    # With an alpha channel for transparent animations.
    "webm": AssetKind.VIDEO,
    "mp3": AssetKind.SOUND,
    "wav": AssetKind.SOUND,
    "ogg": AssetKind.SOUND,
    "flac": AssetKind.SOUND,
    "aac": AssetKind.SOUND,
    "m4a": AssetKind.SOUND,
    "ttf": AssetKind.FONT,
    "otf": AssetKind.FONT,
    "woff2": AssetKind.FONT,
}

# Formats a kind also has, detected from more than the extension: animated WebPs are animated images (#702).
_EXTRA_FORMATS: Final[dict[AssetKind, str]] = {AssetKind.GIF: "animated WEBP"}

KIND_LABELS: Final[dict[AssetKind, str]] = {
    AssetKind.IMAGE: "Image",
    # GIFs and animated WebPs (#702).
    AssetKind.GIF: "Animated image",
    AssetKind.VIDEO: "Video",
    AssetKind.SOUND: "Sound",
    AssetKind.FONT: "Font",
}

# The value of the `accept` attribute of the upload's file input.
ASSET_UPLOAD_ACCEPT_ATTRIBUTE: Final = ",".join(f".{extension}" for extension in _FORMATS)


def accepted_formats(kind: AssetKind) -> str:
    """E.g. "PNG, JPG, WEBP"."""
    formats: Final = [extension.upper() for extension, format_kind in _FORMATS.items() if format_kind == kind]
    if kind in _EXTRA_FORMATS:
        formats.append(_EXTRA_FORMATS[kind])
    return ", ".join(formats)


def max_size_megabytes(kind: AssetKind) -> int:
    return MAX_ASSET_SIZE_BYTES[kind] // _MEGABYTE


@final
class DetectedFile(NamedTuple):
    kind: AssetKind
    # Without the dot, e.g. "png".
    extension: str


def detect_asset_file(contents: bytes) -> Optional[DetectedFile]:
    """The kind and format of an uploaded file, from its contents. `None` if it's no format assets can have. An
    animated WebP is an animated image, like a GIF (#702)."""
    guessed: Final = filetype.guess(contents)  # type: ignore[reportUnknownMemberType]
    if guessed is None:
        return None
    extension: Final = guessed.extension  # type: ignore[reportUnknownMemberType]
    if not isinstance(extension, str) or extension not in _FORMATS:
        return None
    if extension == "webp" and is_animated_webp(contents):
        return DetectedFile(kind=AssetKind.GIF, extension=extension)
    return DetectedFile(kind=_FORMATS[extension], extension=extension)


MAX_ASSET_NAME_LENGTH: Final = 40
_NAME_PATTERN: Final = re.compile(rf"^[a-z0-9][a-z0-9_-]{{0,{MAX_ASSET_NAME_LENGTH - 1}}}$")
# The fonts templates have without an asset (`TextNode.font`).
RESERVED_ASSET_NAMES: Final = frozenset({"sans", "mono"})


def normalize_asset_name(name: str) -> str:
    """Names don't depend on case or surrounding spaces."""
    return name.strip().lower()


def asset_name_error(name: str) -> Optional[str]:
    """Why `name` (normalized) can't be an asset's name, or `None`."""
    if not name:
        return "Enter a name."
    if not _NAME_PATTERN.match(name):
        return (
            f"Use up to {MAX_ASSET_NAME_LENGTH} lowercase letters, digits, '-' and '_', starting with a letter or a "
            + "digit."
        )
    if name in RESERVED_ASSET_NAMES:
        return f"'{name}' is the name of a built-in font. Choose another name."
    return None


# An asset's ID (#704): `as_` and lowercase letters and digits, like the alerts' IDs.
ASSET_ID_PATTERN: Final = re.compile(r"^as_[a-z0-9]{1,16}$")


def is_asset_id(text: str) -> bool:
    return ASSET_ID_PATTERN.match(text) is not None


def new_asset_id(taken: Callable[[str], bool]) -> str:
    """A new random ID (`as_` and six hex digits) that isn't `taken`."""
    while True:
        candidate = f"as_{secrets.token_hex(3)}"
        if not taken(candidate):
            return candidate


def asset_url(filename: str) -> str:
    """Where the overlay (and the Assets page) loads an asset's file from."""
    return f"/{RELATIVE_STAGE_ASSETS_DIRECTORY.as_posix()}/{filename}"


@final
class Asset(BaseModel):
    model_config = ConfigDict(frozen=True)

    # The fixed ID (`as_…`) that everything refers to it by.
    id: str
    name: str
    kind: AssetKind
    # Where the overlay loads it from (a path on this server).
    url: str
    description: str = ""
    # How long it plays (#683): a sound's or video's length, one loop of a GIF. `None`: no length or unmeasured.
    length_ms: Optional[int] = None


def asset_fits(asset: Asset, kind: AssetKind) -> bool:
    """Whether an element that shows an asset of `kind` can show `asset`. An image element can still show an animated
    WebP (its first frame, as before #702, when every WebP was an image)."""
    if asset.kind == kind:
        return True
    return kind == AssetKind.IMAGE and asset.kind == AssetKind.GIF and asset.url.lower().endswith(".webp")


def asset_of(row: "StageAsset") -> Optional[Asset]:
    """The asset of a database row (`None` if its kind is unknown, e.g. from a newer version)."""
    try:
        kind: Final = AssetKind(row.kind)
    except ValueError:
        return None
    return Asset(
        id=row.id,
        name=row.name,
        kind=kind,
        url=asset_url(row.filename),
        description=row.description,
        length_ms=row.length_ms,
    )


class AssetResolver(ABC):
    """Finds assets by ID (and by name, for what people type)."""

    @abstractmethod
    def find(self, asset_id: str) -> Optional[Asset]: ...

    @abstractmethod
    def find_by_name(self, name: str) -> Optional[Asset]: ...

    @abstractmethod
    def all(self) -> list[Asset]: ...

    def sounds(self) -> list[Asset]:
        return [asset for asset in self.all() if asset.kind == AssetKind.SOUND]


@final
class DatabaseAssets(AssetResolver):
    """The uploaded assets (`StageAsset`). Asks the database every time, so a change applies at once."""

    def __init__(self, database: "Database") -> None:
        self._database: Final = database

    @override
    def find(self, asset_id: str) -> Optional[Asset]:
        row: Final = self._database.get_stage_asset(asset_id)
        return None if row is None else asset_of(row)

    @override
    def find_by_name(self, name: str) -> Optional[Asset]:
        row: Final = self._database.get_stage_asset_by_name(normalize_asset_name(name))
        return None if row is None else asset_of(row)

    @override
    def all(self) -> list[Asset]:
        return [asset for row in self._database.get_stage_assets() if (asset := asset_of(row)) is not None]


@final
class StaticAssets(AssetResolver):
    """A fixed set of assets (for tests)."""

    def __init__(self, assets: tuple[Asset, ...]) -> None:
        self._assets: Final = {asset.name: asset for asset in assets}
        self._by_id: Final = {asset.id: asset for asset in assets}

    @override
    def find(self, asset_id: str) -> Optional[Asset]:
        return self._by_id.get(asset_id)

    @override
    def find_by_name(self, name: str) -> Optional[Asset]:
        return self._assets.get(normalize_asset_name(name))

    @override
    def all(self) -> list[Asset]:
        return sorted(self._assets.values(), key=lambda asset: asset.name)


def asset_resolver(database: "Database") -> AssetResolver:
    """The resolver the bot uses: the uploaded assets."""
    return DatabaseAssets(database)


@final
class BundledAsset(NamedTuple):
    # A fixed, known ID (#704), so that code (the built-in templates) can refer to it.
    id: str
    name: str
    kind: AssetKind
    # In `BUNDLED_STAGE_ASSETS_DIRECTORY`.
    filename: str
    description: str


# The assets that came with the bot before #348 (the migration that seeded them has its own copy of this list).
BUNDLED_ASSETS: Final[tuple[BundledAsset, ...]] = (
    BundledAsset("as_sparkle", "sparkle", AssetKind.GIF, "sparkle.gif", "A small animated sparkle"),
    BundledAsset("as_chime", "chime", AssetKind.SOUND, "chime.wav", "A bright two-note chime"),
    BundledAsset("as_pop", "pop", AssetKind.SOUND, "pop.wav", "A short pop"),
)
# The IDs of the bundled assets (#704; the migration that added the IDs gave them to the assets with these names).
SPARKLE_ASSET_ID: Final = BUNDLED_ASSETS[0].id
CHIME_ASSET_ID: Final = BUNDLED_ASSETS[1].id
POP_ASSET_ID: Final = BUNDLED_ASSETS[2].id


def seed_bundled_assets(database: "Database", directory: Path) -> None:
    """Adds the bundled assets as if they had been uploaded (their files into `directory`), like the migration did.
    For databases created without the migrations (tests)."""
    directory.mkdir(parents=True, exist_ok=True)
    for bundled in BUNDLED_ASSETS:
        source = BUNDLED_STAGE_ASSETS_DIRECTORY / bundled.filename
        shutil.copyfile(source, directory / bundled.filename)
        from chatbot2k.stage.asset_hashes import file_sha256  # noqa: PLC0415 (keeps the imports like the one below)
        from chatbot2k.stage.asset_lengths import measure_asset_length_ms  # noqa: PLC0415 (imports this module)

        database.put_stage_asset(
            asset_id=bundled.id,
            name=bundled.name,
            kind=bundled.kind.value,
            filename=bundled.filename,
            size_bytes=source.stat().st_size,
            uploaded_at=datetime.now(UTC),
            description=bundled.description,
            length_ms=measure_asset_length_ms(directory / bundled.filename, bundled.kind),
            sha256=file_sha256(source),
        )
