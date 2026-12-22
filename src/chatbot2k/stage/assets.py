"""Assets the overlay shows and plays: images, GIFs, videos and sounds, referred to by name (#347).

Asset management (#348) isn't built yet. Until then, the assets are the ones bundled with the bot (`static/stage/`),
listed in `BUILTIN_ASSETS`. They were generated for the bot (drawn and synthesized by code), so they carry no
third-party license. Everything that needs an asset asks an `AssetResolver` for it, so #348 can add a resolver
for uploaded assets (e.g. one that looks in the database first and falls back to the bundled ones) without changing
the templates, the overlay messages or the script functions: they only ever see a name and get back a URL.
"""

from abc import ABC
from abc import abstractmethod
from enum import StrEnum
from typing import Final
from typing import Optional
from typing import final
from typing import override

from pydantic import BaseModel
from pydantic import ConfigDict


@final
class AssetKind(StrEnum):
    IMAGE = "image"
    GIF = "gif"
    VIDEO = "video"
    SOUND = "sound"


@final
class Asset(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    kind: AssetKind
    # Where the overlay loads it from (a path on this server).
    url: str
    # For the Stage page.
    description: str = ""


class AssetResolver(ABC):
    """Finds assets by name. #348 adds one for uploaded assets."""

    @abstractmethod
    def find(self, name: str) -> Optional[Asset]: ...

    @abstractmethod
    def all(self) -> list[Asset]: ...

    def sounds(self) -> list[Asset]:
        return [asset for asset in self.all() if asset.kind == AssetKind.SOUND]


_STATIC: Final = "/static/stage"

BUILTIN_ASSETS: Final[tuple[Asset, ...]] = (
    Asset(name="sparkle", kind=AssetKind.GIF, url=f"{_STATIC}/sparkle.gif", description="A small animated sparkle"),
    Asset(name="chime", kind=AssetKind.SOUND, url=f"{_STATIC}/chime.wav", description="A bright two-note chime"),
    Asset(name="pop", kind=AssetKind.SOUND, url=f"{_STATIC}/pop.wav", description="A short pop"),
)


@final
class BuiltinAssets(AssetResolver):
    """The assets bundled with the bot (`static/stage/`)."""

    def __init__(self, assets: tuple[Asset, ...] = BUILTIN_ASSETS) -> None:
        self._assets: Final = {asset.name: asset for asset in assets}

    @override
    def find(self, name: str) -> Optional[Asset]:
        return self._assets.get(name.strip().lower())

    @override
    def all(self) -> list[Asset]:
        return sorted(self._assets.values(), key=lambda asset: asset.name)


def default_asset_resolver() -> AssetResolver:
    """The resolver the bot uses (for now: the bundled assets only)."""
    return BuiltinAssets()
