"""Who did what in the moderator area (and with the moderator chat commands), so the broadcaster and the moderators
see it (#320)."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from enum import StrEnum
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.database.engine import Database
from chatbot2k.database.tables import ModeratorActivity
from chatbot2k.types.user_info import UserInfo
from chatbot2k.types.user_info import Viewer

logger: Final = logging.getLogger(__name__)

MODERATOR_ACTIVITY_RETENTION_DAYS: Final = 30


@final
class ModeratorActivitySource(StrEnum):
    WEB = "web"
    CHAT = "chat"


@final
@dataclass(frozen=True)
class Moderator:
    """Whoever did something: a moderator or the broadcaster."""

    name: str
    source: ModeratorActivitySource
    # `None` in a chat (see `ModeratorActivity.moderator_twitch_user_id`).
    twitch_user_id: Optional[str] = None

    @staticmethod
    def on_the_web(user: UserInfo) -> "Moderator":
        return Moderator(name=user.display_name, source=ModeratorActivitySource.WEB, twitch_user_id=user.id)

    @staticmethod
    def of_viewer(viewer: Viewer) -> "Moderator":
        """Whoever is logged in: by their Twitch account if they have one (also linked to a Discord login), otherwise
        by their Discord name, without an ID (as in a chat; a Discord-only login holding permissions, #505)."""
        if viewer.twitch is not None:
            return Moderator.on_the_web(viewer.twitch)
        return Moderator(name=viewer.display_name, source=ModeratorActivitySource.WEB)

    @staticmethod
    def in_chat(sender_name: str) -> "Moderator":
        return Moderator(name=sender_name, source=ModeratorActivitySource.CHAT)

    def __str__(self) -> str:
        return f"{self.name} ({self.source.value})"


def record_moderator_activity(
    database: Database,
    moderator: Moderator,
    description: str,
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> None:
    """Records that `moderator` did `description` (e.g. "approved the clip !hello"). Never fails the action itself."""
    logger.info(f"{moderator} {description}.")
    happened_at: Final = now()
    try:
        database.add_moderator_activity(
            ModeratorActivity(
                happened_at=happened_at,
                moderator_twitch_user_id=moderator.twitch_user_id,
                moderator_name=moderator.name,
                source=moderator.source.value,
                description=description,
            ),
            purge_before=happened_at - timedelta(days=MODERATOR_ACTIVITY_RETENTION_DAYS),
        )
    except Exception:
        logger.exception("Recording a moderator's activity failed.")
