"""`text.check`, `text.clean` and `text.language` (spec §6.3.3); `text.review` waits and comes with PR 13."""

from typing import Final

from chatbot2k.moderation.checks import Verdict
from chatbot2k.moderation.cleaning import clean_text
from chatbot2k.scripting.builtins.host import host_of
from chatbot2k.scripting.catalogue.records import BUILTIN_ENUMS
from chatbot2k.scripting.runtime.run import Native
from chatbot2k.scripting.runtime.run import Run
from chatbot2k.scripting.runtime.values import EnumValue
from chatbot2k.scripting.runtime.values import variant_value
from chatbot2k.tts.types import TtsLanguage

_CHECK_RESULTS: Final = {
    Verdict.ALLOWED: variant_value(BUILTIN_ENUMS["CheckResult"], "Allowed"),
    Verdict.BLOCKED: variant_value(BUILTIN_ENUMS["CheckResult"], "Blocked"),
    Verdict.UNCERTAIN: variant_value(BUILTIN_ENUMS["CheckResult"], "Uncertain"),
}
LANGUAGES: Final = {
    TtsLanguage.ENGLISH: variant_value(BUILTIN_ENUMS["Language"], "En"),
    TtsLanguage.GERMAN: variant_value(BUILTIN_ENUMS["Language"], "De"),
}


def _check(run: Run, text: str) -> EnumValue:
    return _CHECK_RESULTS[host_of(run).check_text(text)]


def _clean(_run: Run, text: str) -> str:
    return clean_text(text)


def _language(run: Run, text: str) -> EnumValue:
    return LANGUAGES[host_of(run).detect_language(text)]


FUNCTIONS: Final[dict[str, Native]] = {
    "text.check": _check,
    "text.clean": _clean,
    "text.language": _language,
}
