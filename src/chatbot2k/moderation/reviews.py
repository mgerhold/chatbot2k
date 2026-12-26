"""Moderators' decisions about texts the checks weren't sure about.

A redemption whose text is uncertain waits (see `RedemptionHandler`) until a moderator allows or refuses it on the
review page, or until the time runs out. The waiting happens in this process, so `ReviewBoard` connects the two.
"""

import asyncio
from enum import StrEnum
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.utils.changes import ChangeSignal

# How long a redemption waits for a moderator.
REVIEW_TIMEOUT_SECONDS: Final = 10 * 60
# The page where moderators decide: the TTS queue page (see `chatbot2k.routes.moderation`).
REVIEWS_PATH: Final = "/moderation/tts"
# The same page in the broadcaster's admin workspace (#495), linked from the admin pages.
ADMIN_REVIEWS_PATH: Final = "/admin/tts"


@final
class ReviewDecision(StrEnum):
    """What a moderator decided, as `moderator_review()` returns it to the script."""

    ALLOWED = "allowed"
    REFUSED = "refused"
    # Nobody decided in time.
    TIMEOUT = "timeout"
    # Nobody needs to decide anymore: TTS was turned off ('!tts off') while the text waited.
    WITHDRAWN = "withdrawn"


@final
class ReviewBoard:
    def __init__(self) -> None:
        self._waiting: Final[dict[str, asyncio.Future[ReviewDecision]]] = {}
        # Who decided, until the waiting redemption takes it (see `take_decided_by`).
        self._decided_by: Final[dict[str, str]] = {}
        # Redemptions start or stop waiting (for the moderators' live view).
        self.changes: Final = ChangeSignal()

    async def wait(self, redemption_id: str, *, timeout_seconds: float) -> ReviewDecision:
        """Waits for a moderator's decision about the redemption."""
        if redemption_id in self._waiting:
            raise AssertionError(f"Redemption {redemption_id} already waits for a moderator.")
        future: Final[asyncio.Future[ReviewDecision]] = asyncio.get_running_loop().create_future()
        self._waiting[redemption_id] = future
        self.changes.notify()
        try:
            return await asyncio.wait_for(future, timeout=max(0.0, timeout_seconds))
        except TimeoutError:
            return ReviewDecision.TIMEOUT
        finally:
            del self._waiting[redemption_id]
            self.changes.notify()

    def decide(self, redemption_id: str, *, allow: bool, by: Optional[str] = None) -> bool:
        """Passes on a moderator's decision (`by`: the moderator's name). Returns `False` if the redemption doesn't
        wait (anymore)."""
        decided: Final = self._resolve(redemption_id, ReviewDecision.ALLOWED if allow else ReviewDecision.REFUSED)
        if decided and by is not None:
            self._decided_by[redemption_id] = by
        return decided

    def take_decided_by(self, redemption_id: str) -> Optional[str]:
        """The name of the moderator who decided about the redemption, once (`None` if nobody did)."""
        return self._decided_by.pop(redemption_id, None)

    def withdraw(self, redemption_id: str) -> bool:
        """Ends the waiting without a moderator's decision (`ReviewDecision.WITHDRAWN`). Returns `False` if the
        redemption doesn't wait (anymore)."""
        return self._resolve(redemption_id, ReviewDecision.WITHDRAWN)

    def _resolve(self, redemption_id: str, decision: ReviewDecision) -> bool:
        future: Final = self._waiting.get(redemption_id)
        if future is None or future.done():
            return False
        future.set_result(decision)
        return True

    def is_waiting(self, redemption_id: str) -> bool:
        return redemption_id in self._waiting
