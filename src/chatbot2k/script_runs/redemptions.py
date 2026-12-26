"""The channel point redemption a reward script runs for, and the decision about it."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Optional
from typing import final


@final
@dataclass(frozen=True)
class Redemption:
    """A channel point redemption, as the reward script sees it."""

    redemption_id: str
    reward_id: str
    reward_title: str
    cost: int
    user_id: str
    user_login: str
    user_display_name: str
    # Empty if the reward doesn't take any input. Cleaned up (e.g. without links) as the reward's settings say.
    user_input: str
    # The text as the viewer entered it.
    user_input_raw: str = ""


@final
class RedemptionDecisionKind(StrEnum):
    FULFILL = "fulfill"
    REFUND = "refund"


@final
@dataclass(frozen=True)
class RedemptionDecision:
    kind: RedemptionDecisionKind
    # Only for refunds.
    reason: Optional[str] = None
