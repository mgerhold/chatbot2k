"""Checking texts against the terms in the database, and managing the terms."""

from collections.abc import Iterable
from collections.abc import Sequence
from datetime import UTC
from datetime import datetime
from typing import Final
from typing import Optional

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
