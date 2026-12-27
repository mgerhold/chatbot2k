from dataclasses import dataclass
from datetime import datetime
from typing import final


@final
@dataclass(frozen=True, kw_only=True)
class StreamContext:
    """The broadcaster's live stream at some moment (e.g. when a quote was created, #282)."""

    started_at: datetime
    title: str
    game: str
    tags: tuple[str, ...] = ()
