"""The blocked-term check: whether a text is allowed, blocked, or needs a moderator's decision ("uncertain").

Texts and terms are compared as normalized words (see `normalization`). A text is **blocked** if it contains a term
whose action is "block", as it is or in a form that is clearly the term:

- the term itself, with repeated letters ("fuuuck") and common endings ("fucking", "Fotzen");
- with its letters separated by spaces or symbols ("f u c k", "f.u.c.k").

A text is **uncertain** if it contains a term whose action is "review", or something that may be a blocked term but
also a harmless text:

- split into two words ("fu ck"), which also matches e.g. "the pen is";
- with letters hidden by `*` or `#` ("f*ck");
- with one vowel or "h" more or less ("biatch"), or fewer repeated letters than the term has ("scheise");
- the words of a term with up to two other words between them ("kill you all yourself").

Words that are on the list with the action "allow" are never checked: that's how a moderator ends false alarms.
"""

import re
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache
from itertools import groupby
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.moderation.normalization import MASK_CHARACTERS
from chatbot2k.moderation.normalization import apply_sound_alikes
from chatbot2k.moderation.normalization import is_masked
from chatbot2k.moderation.normalization import normalize_symbols
from chatbot2k.moderation.normalization import normalize_words
from chatbot2k.moderation.normalization import squeeze


@final
class TermAction(StrEnum):
    BLOCK = "block"
    # Texts with the term wait for a moderator's decision.
    REVIEW = "review"
    # A harmless word that is never checked, e.g. one that is similar to a blocked term.
    ALLOW = "allow"


@final
class TermMatch(StrEnum):
    # As a whole word, also with common endings ("fuck" matches "fucking", but not "Scunthorpe"-like words).
    WORD = "word"
    # Also inside other words, e.g. for German compounds ("Hure" in "Hurensohn") or languages without spaces.
    ANYWHERE = "anywhere"


@final
@dataclass(frozen=True)
class Term:
    text: str
    match: TermMatch
    action: TermAction


@final
class Verdict(StrEnum):
    ALLOWED = "allowed"
    # A moderator has to decide.
    UNCERTAIN = "uncertain"
    BLOCKED = "blocked"

    @property
    def severity(self) -> int:
        return (Verdict.ALLOWED, Verdict.UNCERTAIN, Verdict.BLOCKED).index(self)


def worst(verdicts: Iterable[Verdict]) -> Verdict:
    return max(verdicts, key=lambda verdict: verdict.severity, default=Verdict.ALLOWED)


@final
class HitKind(StrEnum):
    EXACT = "exact"
    SPELLED_OUT = "spelled_out"
    SPLIT = "split"
    MASKED = "masked"
    SIMILAR = "similar"
    WORDS_BETWEEN = "words_between"

    @property
    def is_certain(self) -> bool:
        """Whether a hit of this kind is clearly the term (and blocks the text if the term's action is "block")."""
        return self in (HitKind.EXACT, HitKind.SPELLED_OUT)

    @property
    def label(self) -> str:
        match self:
            case HitKind.EXACT:
                return "contains"
            case HitKind.SPELLED_OUT:
                return "spelled out"
            case HitKind.SPLIT:
                return "split into two words"
            case HitKind.MASKED:
                return "with hidden letters"
            case HitKind.SIMILAR:
                return "similar spelling"
            case HitKind.WORDS_BETWEEN:
                return "with words between"


@final
@dataclass(frozen=True)
class Hit:
    term: str
    kind: HitKind
    # The normalized words that matched.
    found: str
    verdict: Verdict

    def describe(self) -> str:
        """For moderators, e.g. `“bitch” (similar spelling: “biatch”)`."""
        return f"“{self.term}” ({self.kind.label}: “{self.found}”)"


@final
@dataclass(frozen=True)
class CheckResult:
    verdict: Verdict
    hits: tuple[Hit, ...]

    def describe(self) -> str:
        return "; ".join(hit.describe() for hit in self.hits)


# Records a hit: the term, the kind of hit and the words found.
type _Add = Callable[[Term, HitKind, str], None]

# Endings that a whole-word term may have (English and German), so that the lists don't need every form.
_ENDINGS: Final = ("s", "es", "e", "en", "n", "er", "ers", "ern", "ed", "ing", "in", "innen", "y", "ie", "ies")
_ENDINGS_PATTERN: Final = "(?:" + "|".join(sorted((re.escape(ending) for ending in _ENDINGS), key=len)) + ")?"
_VOWELS: Final = frozenset("aeiouyh")
# Similar spellings are only looked for with terms that are at least this long (after collapsing repeated letters):
# shorter ones are similar to too many harmless words.
_MIN_SIMILAR_LENGTH: Final = 5
# How many other words may be between the words of a term.
_MAX_WORDS_BETWEEN: Final = 2
# Single letters separated by spaces or symbols are joined when there are at least this many in a row.
_MIN_SPELLED_OUT_LETTERS: Final = 3


def _runs_pattern(word: str) -> str:
    """
    A pattern for the word with its letters stretched ("fuuuck"): each letter may be repeated, but at least as often
    as in the word ("ass" doesn't match "as"). A single letter doesn't match a double one, since double letters are
    normal spelling ("bite" must not match "bitte"); three or more are stretched.
    """
    parts: Final[list[str]] = []
    for character, run in groupby(word):
        count = len(list(run))
        escaped = re.escape(character)
        parts.append(f"{escaped}(?:{escaped}{{2,}})?" if count == 1 else f"{escaped}{{{count},}}")
    return "".join(parts)


@final
@dataclass(frozen=True)
class _WordTerm:
    term: Term
    words: tuple[str, ...]
    # Each word of the term, as a whole word with an optional ending.
    patterns: tuple[re.Pattern[str], ...]
    # All words of the term written together ("killyourself").
    joined: re.Pattern[str]
    # The single word with repeated letters collapsed, for similar spellings (`None` if it's too short or has several
    # words).
    squeezed: Optional[str]


@final
@dataclass(frozen=True)
class _AnywhereTerm:
    term: Term
    joined: str
    pattern: re.Pattern[str]


def _verdict(term: Term, kind: HitKind) -> Verdict:
    if term.action == TermAction.BLOCK and kind.is_certain:
        return Verdict.BLOCKED
    return Verdict.UNCERTAIN


def _differs_by_one_vowel(shorter: str, longer: str) -> bool:
    """Whether `longer` is `shorter` with one vowel (or "h") inserted."""
    if len(longer) != len(shorter) + 1:
        return False
    for i, character in enumerate(longer):
        if character in _VOWELS and longer[:i] + longer[i + 1 :] == shorter:
            return True
    return False


def _without_ending(word: str) -> list[str]:
    return [word] + [
        word.removesuffix(ending)
        for ending in _ENDINGS
        if word.endswith(ending) and len(word) - len(ending) >= _MIN_SIMILAR_LENGTH
    ]


@final
class TermChecker:
    """Checks texts against a list of terms. Building it compiles the terms, so keep it while the list is the same
    (see `term_checker`)."""

    def __init__(self, terms: Iterable[Term]) -> None:
        self._allowed: Final[set[str]] = set()
        self._word_terms: Final[dict[str, list[_WordTerm]]] = {}
        self._multi_word_terms: Final[list[_WordTerm]] = []
        self._anywhere_terms: Final[list[_AnywhereTerm]] = []
        self._symbol_terms: Final[list[tuple[Term, str]]] = []
        for term in terms:
            words = tuple(normalize_words(term.text))
            if term.action == TermAction.ALLOW:
                self._allowed.add("".join(words))
                continue
            if not words:
                symbols = normalize_symbols(term.text).strip()
                if symbols:
                    self._symbol_terms.append((term, symbols))
                continue
            joined = "".join(words)
            if term.match == TermMatch.ANYWHERE:
                self._anywhere_terms.append(_AnywhereTerm(term, joined, re.compile(_runs_pattern(joined))))
                continue
            word_term = _WordTerm(
                term=term,
                words=words,
                patterns=tuple(re.compile(_runs_pattern(word) + _ENDINGS_PATTERN) for word in words),
                joined=re.compile(_runs_pattern(joined) + _ENDINGS_PATTERN),
                squeezed=squeeze(joined) if len(words) == 1 and len(squeeze(joined)) >= _MIN_SIMILAR_LENGTH else None,
            )
            # Indexed by the first letter, which every match starts with (also written together).
            self._word_terms.setdefault(joined[0], []).append(word_term)
            if len(words) > 1:
                self._multi_word_terms.append(word_term)

    def check(self, text: str, *, approved: Sequence[str] = ()) -> CheckResult:
        """Checks the text. Parts of it that are in `approved` (texts a moderator allowed) aren't checked."""
        for approved_text in sorted(approved, key=len, reverse=True):
            if approved_text:
                text = text.replace(approved_text, " ")
        words: Final = [word for word in normalize_words(text) if word not in self._allowed]
        hits: Final[dict[tuple[str, str], Hit]] = {}

        def add(term: Term, kind: HitKind, found: str) -> None:
            hit = Hit(term=term.text, kind=kind, found=found, verdict=_verdict(term, kind))
            key = (term.text, found)
            if key not in hits or hit.verdict.severity > hits[key].verdict.severity:
                hits[key] = hit

        matched: Final[set[int]] = set()
        for i, word in enumerate(words):
            if is_masked(word):
                self._check_masked(word, add)
            elif self._check_word(word, HitKind.EXACT, add):
                matched.add(i)
            else:
                self._check_similar(word, add)
        for spelled_out in _spelled_out_words(words):
            self._check_word(apply_sound_alikes(spelled_out), HitKind.SPELLED_OUT, add)
        for i in range(len(words) - 1):
            first, second = words[i], words[i + 1]
            # Two single letters are part of a spelled-out word (see above).
            if i in matched or i + 1 in matched or max(len(first), len(second)) < 2:
                continue
            if is_masked(first) or is_masked(second):
                continue
            self._check_word(apply_sound_alikes(first + second), HitKind.SPLIT, add, single_words_only=True)
        self._check_multi_word_terms(words, add)
        normalized_symbols: Final = normalize_symbols(text)
        for term, symbols in self._symbol_terms:
            if symbols in normalized_symbols:
                add(term, HitKind.EXACT, symbols)
        sorted_hits: Final = tuple(sorted(hits.values(), key=lambda hit: -hit.verdict.severity))
        return CheckResult(verdict=worst(hit.verdict for hit in sorted_hits), hits=sorted_hits)

    def _check_word(self, word: str, kind: HitKind, add: _Add, *, single_words_only: bool = False) -> bool:
        found = False
        for word_term in self._word_terms.get(word[0], ()):
            if single_words_only and len(word_term.words) > 1:
                continue
            if word_term.joined.fullmatch(word):
                add(word_term.term, kind, word)
                found = True
        for anywhere_term in self._anywhere_terms:
            if anywhere_term.pattern.search(word):
                add(anywhere_term.term, kind, word)
                found = True
        return found

    def _check_similar(self, word: str, add: _Add) -> None:
        candidates: Final = [
            squeezed
            for squeezed in (squeeze(candidate) for candidate in _without_ending(word))
            if len(squeezed) >= _MIN_SIMILAR_LENGTH
        ]
        for word_term in self._word_terms.get(word[0], ()):
            squeezed_term = word_term.squeezed
            if squeezed_term is None:
                continue
            for candidate in candidates:
                if (
                    candidate == squeezed_term
                    or _differs_by_one_vowel(candidate, squeezed_term)
                    or _differs_by_one_vowel(squeezed_term, candidate)
                ):
                    add(word_term.term, HitKind.SIMILAR, word)
                    break

    def _check_masked(self, word: str, add: _Add) -> None:
        # Each run of mask characters stands for one to three letters.
        parts: Final = re.split(f"[{re.escape(MASK_CHARACTERS)}]+", word)
        pattern: Final = re.compile(r"\w{1,3}".join(_runs_pattern(part) for part in parts) + _ENDINGS_PATTERN)
        for word_terms in self._word_terms.values():
            for word_term in word_terms:
                if len(word_term.words) == 1 and pattern.fullmatch(word_term.words[0]):
                    add(word_term.term, HitKind.MASKED, word)
        for anywhere_term in self._anywhere_terms:
            if pattern.fullmatch(anywhere_term.joined):
                add(anywhere_term.term, HitKind.MASKED, word)

    def _check_multi_word_terms(self, words: Sequence[str], add: _Add) -> None:
        for word_term in self._multi_word_terms:
            for start, word in enumerate(words):
                if not word_term.patterns[0].fullmatch(word):
                    continue
                position = start
                words_between = 0
                for pattern in word_term.patterns[1:]:
                    following = next(
                        (
                            j
                            for j in range(position + 1, min(len(words), position + 2 + _MAX_WORDS_BETWEEN))
                            if pattern.fullmatch(words[j])
                        ),
                        None,
                    )
                    if following is None:
                        break
                    words_between += following - position - 1
                    position = following
                else:
                    if words_between > _MAX_WORDS_BETWEEN:
                        continue
                    kind = HitKind.EXACT if words_between == 0 else HitKind.WORDS_BETWEEN
                    add(word_term.term, kind, " ".join(words[start : position + 1]))


def _spelled_out_words(words: Sequence[str]) -> list[str]:
    """Runs of single letters joined ("f u c k" → "fuck")."""
    result: Final[list[str]] = []
    run: list[str] = []
    for word in [*words, ""]:
        if len(word) == 1:
            run.append(word)
            continue
        if len(run) >= _MIN_SPELLED_OUT_LETTERS:
            result.append("".join(run))
        run = []
    return result


@lru_cache(maxsize=4)
def term_checker(terms: tuple[Term, ...]) -> TermChecker:
    """The checker for the terms, cached as long as the terms stay the same."""
    return TermChecker(terms)
