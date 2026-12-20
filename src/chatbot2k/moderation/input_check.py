"""The checks of a viewer's text before a reward script runs (#303): cleaning it up, its length and the blocked terms.
The same for real redemptions and for test redemptions in the admin interface (#302)."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Final
from typing import Optional
from typing import Self
from typing import final

from chatbot2k.database.engine import Database
from chatbot2k.database.tables import RewardScript
from chatbot2k.moderation.checks import Verdict
from chatbot2k.moderation.cleaning import clean_text
from chatbot2k.moderation.text_moderation import check_texts


@final
@dataclass(frozen=True)
class TextChecks:
    """What happens to the viewer's text before the script runs. These are the bot's settings, not Twitch's."""

    max_input_length: Optional[int]
    check_terms: bool
    remove_links: bool
    remove_noise: bool

    @classmethod
    def of(cls, reward_script: RewardScript) -> Self:
        return cls(
            max_input_length=reward_script.max_input_length,
            check_terms=reward_script.check_terms,
            remove_links=reward_script.remove_links,
            remove_noise=reward_script.remove_noise,
        )


@final
class InputVerdict(StrEnum):
    ALLOWED = "allowed"
    TOO_LONG = "too_long"
    BLOCKED = "blocked"
    # A moderator has to decide.
    UNCERTAIN = "uncertain"


@final
@dataclass(frozen=True)
class InputCheck:
    verdict: InputVerdict
    # The text as entered, and as the script gets it (cleaned up).
    raw: str
    cleaned: str
    # The blocked terms found, for `BLOCKED` and `UNCERTAIN`.
    hits: Optional[str] = None


def check_input(database: Database, checks: TextChecks, raw: str) -> InputCheck:
    cleaned: Final = clean_text(raw, links=checks.remove_links, noise=checks.remove_noise)
    if checks.max_input_length is not None and len(cleaned) > checks.max_input_length:
        return InputCheck(InputVerdict.TOO_LONG, raw, cleaned)
    if not checks.check_terms or not raw.strip():
        return InputCheck(InputVerdict.ALLOWED, raw, cleaned)
    result: Final = check_texts(database, [raw, cleaned])
    match result.verdict:
        case Verdict.ALLOWED:
            return InputCheck(InputVerdict.ALLOWED, raw, cleaned)
        case Verdict.BLOCKED:
            return InputCheck(InputVerdict.BLOCKED, raw, cleaned, hits=result.describe())
        case Verdict.UNCERTAIN:
            return InputCheck(InputVerdict.UNCERTAIN, raw, cleaned, hits=result.describe())
