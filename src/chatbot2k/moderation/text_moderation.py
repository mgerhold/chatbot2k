"""Checking texts against the terms in the database, and managing the terms."""

from collections.abc import Iterable
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.database.engine import Database
from chatbot2k.database.tables import ModerationTerm
from chatbot2k.moderation.checks import CheckResult
from chatbot2k.moderation.checks import Term
from chatbot2k.moderation.checks import TermAction
from chatbot2k.moderation.checks import TermMatch
from chatbot2k.moderation.checks import term_checker
from chatbot2k.moderation.checks import worst
from chatbot2k.moderation.term_lists import allowed_word_terms
from chatbot2k.moderation.term_lists import bundled_terms

MAX_TERM_LENGTH: Final = 100


def terms_of(database: Database) -> tuple[Term, ...]:
    return tuple(
        Term(text=term.term, match=TermMatch(term.match), action=TermAction(term.action))
        for term in database.get_moderation_terms()
    )


def check_texts(database: Database, texts: Iterable[str], *, approved: Sequence[str] = ()) -> CheckResult:
    """Checks the texts (e.g. the viewer's text as entered and as cleaned up) against the terms in the database. The
    result is the worst of them, with all hits."""
    checker: Final = term_checker(terms_of(database))
    results: Final = [checker.check(text, approved=approved) for text in texts]
    hits: Final = tuple(dict.fromkeys(hit for result in results for hit in result.hits))
    return CheckResult(verdict=worst(result.verdict for result in results), hits=hits)


def add_term(database: Database, text: str, *, match: TermMatch, action: TermAction) -> Optional[str]:
    """Adds a term. Returns an error message if it can't be added."""
    term: Final = " ".join(text.split())
    if not term:
        return "Enter a term."
    if len(term) > MAX_TERM_LENGTH:
        return f"Use at most {MAX_TERM_LENGTH} characters."
    added: Final = database.add_moderation_terms(
        [ModerationTerm(term=term, match=match, action=action, language=None, created_at=datetime.now(UTC))]
    )
    return None if added else f"“{term}” is already on the list."


def import_bundled_lists(database: Database, languages: Iterable[str]) -> int:
    """Adds the terms of the bundled lists of the languages, and the common words that are never checked. Terms that
    are on the list already keep their settings. Returns how many terms were added."""
    now: Final = datetime.now(UTC)
    rows: Final[list[ModerationTerm]] = []
    for language in languages:
        rows.extend(
            ModerationTerm(term=term.text, match=term.match, action=term.action, language=language, created_at=now)
            for term in bundled_terms(language)
        )
    if rows:
        rows.extend(
            ModerationTerm(term=term.text, match=term.match, action=term.action, language=None, created_at=now)
            for term in allowed_word_terms()
        )
    return database.add_moderation_terms(rows)


@final
@dataclass(frozen=True)
class TwitchTermsImport:
    added: int
    removed: int
    # Terms that can't be used (e.g. with a `*` inside a word, or too long).
    skipped: list[str]


def _from_twitch(text: str) -> Optional[tuple[str, TermMatch]]:
    """A blocked term as Twitch has it, as the bot's term: `*` at the start or end (a wildcard) matches anywhere in a
    word, otherwise the whole word. `None` if it can't be used."""
    term: Final = " ".join(text.strip().strip("*").split())
    if not term or "*" in term or len(term) > MAX_TERM_LENGTH:
        return None
    return term, TermMatch.ANYWHERE if "*" in text else TermMatch.WORD


def import_twitch_terms(database: Database, twitch_terms: Iterable[str]) -> TwitchTermsImport:
    """Brings the terms imported from Twitch up to date: adds the new ones (blocking), and removes the ones that are
    gone on Twitch. Terms that are on the list already (added in the bot or from a bundled list) keep their settings,
    and so do imported ones that are still on Twitch."""
    wanted: dict[str, tuple[str, TermMatch]] = {}
    skipped: Final[list[str]] = []
    for text in twitch_terms:
        converted = _from_twitch(text)
        if converted is None:
            skipped.append(text)
        else:
            wanted.setdefault(converted[0].casefold(), converted)
    existing: Final = database.get_moderation_terms()
    removed = 0
    for term in existing:
        if term.is_from_twitch and term.term.casefold() not in wanted and term.id is not None:
            removed += int(database.delete_moderation_term(term.id))
    now: Final = datetime.now(UTC)
    added: Final = database.add_moderation_terms(
        ModerationTerm(
            term=term, match=match, action=TermAction.BLOCK, language=None, created_at=now, is_from_twitch=True
        )
        for term, match in wanted.values()
    )
    return TwitchTermsImport(added=added, removed=removed, skipped=skipped)
