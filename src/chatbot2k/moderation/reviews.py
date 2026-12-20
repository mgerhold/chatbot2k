"""Moderators' decisions about texts the checks weren't sure about.

A redemption whose text is uncertain waits (see `RedemptionHandler`) until a moderator allows or refuses it on the
review page, or until the time runs out. The waiting happens in this process, so `ReviewBoard` connects the two.
"""

import asyncio
from enum import StrEnum
from typing import Final
from typing import final

# How long a redemption waits for a moderator.
REVIEW_TIMEOUT_SECONDS: Final = 10 * 60
# The page where moderators decide (see `chatbot2k.routes.moderation`).
REVIEWS_PATH: Final = "/moderation/reviews"


@final
class ReviewDecision(StrEnum):
    """What a moderator decided, as `moderator_review()` returns it to the script."""

    ALLOWED = "allowed"
    REFUSED = "refused"
    # Nobody decided in time.
    TIMEOUT = "timeout"


@final
class ReviewBoard:
    def __init__(self) -> None:
        self._waiting: Final[dict[str, asyncio.Future[bool]]] = {}

    async def wait(self, redemption_id: str, *, timeout_seconds: float) -> ReviewDecision:
        """Waits for a moderator's decision about the redemption."""
        if redemption_id in self._waiting:
            raise AssertionError(f"Redemption {redemption_id} already waits for a moderator.")
        future: Final = asyncio.get_running_loop().create_future()
        self._waiting[redemption_id] = future
        try:
            allowed: Final = await asyncio.wait_for(future, timeout=max(0.0, timeout_seconds))
        except TimeoutError:
            return ReviewDecision.TIMEOUT
        finally:
            del self._waiting[redemption_id]
        return ReviewDecision.ALLOWED if allowed else ReviewDecision.REFUSED

    def decide(self, redemption_id: str, *, allow: bool) -> bool:
        """Passes on a moderator's decision. Returns `False` if the redemption doesn't wait (anymore)."""
        future: Final = self._waiting.get(redemption_id)
        if future is None or future.done():
            return False
        future.set_result(allow)
        return True

    def is_waiting(self, redemption_id: str) -> bool:
        return redemption_id in self._waiting
