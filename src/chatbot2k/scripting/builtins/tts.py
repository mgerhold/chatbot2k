"""`tts.say` and `text.review` (spec §6.3.3): through the run's shared effects. Every text is checked against the
Text Moderation terms first; texts a moderator allowed with `text.review` pass."""

from typing import Final

from chatbot2k.moderation.checks import Verdict
from chatbot2k.moderation.reviews import ReviewDecision
from chatbot2k.script_runs.effects import TtsSayOutcome
from chatbot2k.scripting.builtins.host import host_of
from chatbot2k.scripting.builtins.host import waiting
from chatbot2k.scripting.catalogue.records import BUILTIN_ENUMS
from chatbot2k.scripting.runtime.run import Native
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.values import EnumValue
from chatbot2k.scripting.runtime.values import variant_value
from chatbot2k.tts.types import TtsLanguage

_TTS_RESULTS: Final = {
    outcome: variant_value(BUILTIN_ENUMS["TtsResult"], outcome.value.capitalize()) for outcome in TtsSayOutcome
}
_REVIEW_RESULTS: Final = {
    decision: variant_value(BUILTIN_ENUMS["ReviewResult"], decision.value.capitalize()) for decision in ReviewDecision
}
_LANGUAGES: Final = {"En": TtsLanguage.ENGLISH, "De": TtsLanguage.GERMAN}


async def _say(run: Run, text: str, language: object) -> EnumValue:
    """Reads the text out and waits until it was played. A text with (maybe) a blocked term isn't read out."""
    host: Final = host_of(run)
    language_: Final = _LANGUAGES[language.variant.name] if isinstance(language, EnumValue) else None
    checked: Final = host.moderate(text)
    skipped: Final = {Verdict.BLOCKED: TtsSayOutcome.BLOCKED, Verdict.UNCERTAIN: TtsSayOutcome.UNCERTAIN}.get(
        checked.verdict
    )
    if skipped is not None:
        await host.effects.skip_say(text, language_, skipped, checked.describe())
        return _TTS_RESULTS[skipped]
    async with waiting(run):
        outcome: Final = await host.effects.say(text, language_)
    return _TTS_RESULTS[outcome]


async def _review(run: Run, text: str) -> EnumValue:
    """Asks a moderator and waits for the decision; an allowed text then passes the moderation of this run."""
    host: Final = host_of(run)
    async with waiting(run):
        decision: Final = await host.effects.request_review(text)
    if decision is ReviewDecision.ALLOWED:
        host.approve_text(text)
    return _REVIEW_RESULTS[decision]


FUNCTIONS: Final[dict[str, Native]] = {"tts.say": _say, "text.review": _review}
