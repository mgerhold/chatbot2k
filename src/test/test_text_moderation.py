"""Tests for the text moderation (#303): normalization, the blocked-term check, the cleanup of viewers' texts, the
bundled term lists and managing the terms."""

from collections.abc import Iterator
from functools import cache
from pathlib import Path
from typing import Final

import pytest
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.moderation.checks import HitKind
from chatbot2k.moderation.checks import Term
from chatbot2k.moderation.checks import TermAction
from chatbot2k.moderation.checks import TermChecker
from chatbot2k.moderation.checks import TermMatch
from chatbot2k.moderation.checks import Verdict
from chatbot2k.moderation.cleaning import clean_text
from chatbot2k.moderation.normalization import normalize_words
from chatbot2k.moderation.term_lists import LANGUAGES
from chatbot2k.moderation.term_lists import allowed_word_terms
from chatbot2k.moderation.term_lists import bundled_terms
from chatbot2k.moderation.text_moderation import add_term
from chatbot2k.moderation.text_moderation import check_texts
from chatbot2k.moderation.text_moderation import import_bundled_lists


def _block(text: str, match: TermMatch = TermMatch.WORD) -> Term:
    return Term(text=text, match=match, action=TermAction.BLOCK)


_CHECKER: Final = TermChecker(
    [
        _block("fuck"),
        _block("shit"),
        _block("ass"),
        _block("bitch"),
        _block("whore"),
        _block("Fotze"),
        _block("möse"),
        _block("hure", TermMatch.ANYWHERE),
        _block("kill yourself"),
        _block("🖕"),
        Term(text="spoiler", match=TermMatch.WORD, action=TermAction.REVIEW),
        Term(text="assassin", match=TermMatch.WORD, action=TermAction.ALLOW),
    ]
)


@cache
def _all_lists() -> TermChecker:
    """All bundled lists, as the import adds them."""
    return TermChecker([term for language in LANGUAGES for term in bundled_terms(language)] + allowed_word_terms())


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("Hello, World!", ["hello", "world"]),
        ("sh1t a$$ wh0re 4ss", ["shit", "ass", "whore", "ass"]),
        ("@viewer hi!", ["viewer", "hi"]),
        ("it's", ["its"]),
        ("f*ck #yolo", ["f*k", "yolo"]),
        ("phuck quick", ["fuk", "kuik"]),
        ("Möse Moese MÖSE", ["moese", "moese", "moese"]),
        ("сука", ["cyka"]),  # Cyrillic letters that look like Latin ones.
        ("snake_case", ["snake", "case"]),
    ],
)
def test_normalization(text: str, words: list[str]) -> None:
    assert normalize_words(text) == words


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("fuck you", HitKind.EXACT),
        ("FUCK!", HitKind.EXACT),
        ("fuuuuuck", HitKind.EXACT),
        ("fucking hell", HitKind.EXACT),
        ("phuck off", HitKind.EXACT),
        ("you are a b1tch", HitKind.EXACT),
        ("wh0re", HitKind.EXACT),
        ("dumb a$$", HitKind.EXACT),
        ("du Fotzen", HitKind.EXACT),
        ("moese", HitKind.EXACT),
        ("Hurensohn", HitKind.EXACT),
        ("f u c k you", HitKind.SPELLED_OUT),
        ("s.h.i.t", HitKind.SPELLED_OUT),
        ("w-h-o-r-e", HitKind.SPELLED_OUT),
        ("go kill yourself", HitKind.EXACT),
        ("killyourself", HitKind.EXACT),
        ("🖕", HitKind.EXACT),
    ],
)
def test_clear_spellings_are_blocked(text: str, kind: HitKind) -> None:
    result: Final = _CHECKER.check(text)
    assert result.verdict == Verdict.BLOCKED, result.describe()
    assert result.hits[0].kind == kind


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("fu ck", HitKind.SPLIT),
        ("f*ck", HitKind.MASKED),
        ("sh#t", HitKind.MASKED),
        ("you biatch", HitKind.SIMILAR),
        ("go kill all yourself", HitKind.WORDS_BETWEEN),
        ("no spoiler please", HitKind.EXACT),
    ],
)
def test_unclear_spellings_need_a_moderator(text: str, kind: HitKind) -> None:
    result: Final = _CHECKER.check(text)
    assert result.verdict == Verdict.UNCERTAIN, result.describe()
    assert result.hits[0].kind == kind


@pytest.mark.parametrize(
    "text",
    [
        "The assassin passed the class.",  # "ass" only as a whole word; "assassin" is allowed anyway.
        "As you wish.",  # "as" is not "ass".
        "Where is the batch file?",  # Not similar to "bitch": only one vowel more or less counts.
        "Bitte schön!",
        "Shoot, I missed the shot.",
        "a b c d e f",
    ],
)
def test_harmless_texts_are_allowed(text: str) -> None:
    result: Final = _CHECKER.check(text)
    assert result.verdict == Verdict.ALLOWED, result.describe()


def test_approved_texts_are_not_checked() -> None:
    assert _CHECKER.check("Viewer says: no spoiler", approved=["no spoiler"]).verdict == Verdict.ALLOWED
    assert _CHECKER.check("spoiler: no spoiler", approved=["no spoiler"]).verdict == Verdict.UNCERTAIN


def test_review_terms_are_never_blocked_and_allowed_words_never_checked() -> None:
    checker: Final = TermChecker(
        [
            Term("damn", TermMatch.WORD, TermAction.REVIEW),
            _block("ass"),
            Term("assassin", TermMatch.WORD, TermAction.ALLOW),
        ]
    )
    assert checker.check("damn").verdict == Verdict.UNCERTAIN
    assert checker.check("assassin").verdict == Verdict.ALLOWED
    assert TermChecker([_block("ass", TermMatch.ANYWHERE)]).check("assassin").verdict == Verdict.BLOCKED


# Everyday English and German texts, as viewers might write them. None of them may be refunded or need a moderator
# with all bundled lists imported.
_EVERYDAY_TEXTS: Final = [
    "Hello everyone, how are you doing today?",
    "Where is the batch file for the build?",
    "Can you count to ten in German?",
    "Thanks for the raid, that was awesome!",
    "Ich habe heute Abend keine Zeit, aber morgen gerne.",
    "Wo ist der Bahnhof? Ich muss den Zug nehmen.",
    "Das Spiel ist echt spannend, weiter so!",
    "Grüße aus Hamburg an alle im Chat!",
    "My dad is a fan of football and he likes to watch the games.",
    "The assistant asked a class about the passage of time.",
    "I am so happy to be here, I really am.",
    "Can you play some music please? I love that song.",
    "Shoot, I missed the shot again, it's hard to hit.",
    "Der Kontext ist wichtig, bitte lies das nochmal.",
    "Machst du heute noch einen Stream mit Freunden?",
    "Great stream today, see you next time!",
    "Der Pinguin hat Hunger und will Fisch essen.",
    "Kannst du mir helfen, das Programm zu kompilieren?",
    "Twitch chat is wild today, so many emotes! LUL Kappa PogChamp KEKW",
    "Wer hat an der Uhr gedreht, ist es wirklich schon so spät?",
    "I like cats more than dogs, but both are cute.",
    "Heute gibt es Spaghetti mit Tomatensoße und viel Butter.",
    "Please wish my sister a happy birthday, her name is Anna!",
    "Die Kinder spielen draußen im Garten.",
    "Ich finde die Idee super, lass uns das machen.",
    "Can we get a shoutout for my friend please?",
    "Morgen fahre ich mit dem Fahrrad zur Arbeit, mein Rücken tut weh.",
    "That escort mission was hard, but we did it.",
    "Der Akku meiner Batterie ist leer.",
    "The pizza was spicy and the salad was great.",
]


@pytest.mark.parametrize("text", _EVERYDAY_TEXTS)
def test_everyday_texts_are_allowed_with_all_lists(text: str) -> None:
    result: Final = _all_lists().check(text)
    assert result.verdict == Verdict.ALLOWED, result.describe()


def test_known_false_alarm_only_needs_a_moderator() -> None:
    # Two words that make a term together can't be told from a split term. A moderator decides.
    assert _all_lists().check("The pen is mightier than the sword.").verdict == Verdict.UNCERTAIN


@pytest.mark.parametrize("language", list(LANGUAGES))
def test_the_bundled_lists_load(language: str) -> None:
    terms: Final = bundled_terms(language)
    assert terms
    assert all(term.action == TermAction.BLOCK for term in terms)


def test_the_bundled_lists_leave_out_everyday_words() -> None:
    english: Final = {term.text for term in bundled_terms("en")}
    assert "fuck" in english
    assert "escort" not in english and "big black" not in english
    # Short terms of other languages are often English or German words or emotes (Dutch "lul" is the emote LUL).
    assert "lul" not in {term.text for term in bundled_terms("nl")}
    assert "am" not in {term.text for term in bundled_terms("tr")}
    # Terms of languages without spaces match anywhere; Latin terms in those lists as words.
    japanese: Final = bundled_terms("ja")
    assert all(term.match == TermMatch.ANYWHERE for term in japanese if not term.text.isascii())


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


def test_importing_keeps_existing_terms_and_their_settings(database: Database) -> None:
    assert add_term(database, "Fuck", match=TermMatch.ANYWHERE, action=TermAction.REVIEW) is None

    added: Final = import_bundled_lists(database, ["en", "de"])
    again: Final = import_bundled_lists(database, ["en", "de"])

    terms: Final = {term.term.casefold(): term for term in database.get_moderation_terms()}
    assert added == len(terms) - 1
    assert again == 0
    assert (terms["fuck"].match, terms["fuck"].action) == (TermMatch.ANYWHERE, TermAction.REVIEW)
    assert terms["hurensohn"].language == "de"
    assert terms["butter"].action == TermAction.ALLOW


def test_adding_a_term(database: Database) -> None:
    assert add_term(database, "  bad   word ", match=TermMatch.WORD, action=TermAction.BLOCK) is None
    assert add_term(database, "BAD WORD", match=TermMatch.WORD, action=TermAction.BLOCK) == (
        "“BAD WORD” is already on the list."
    )
    assert add_term(database, "  ", match=TermMatch.WORD, action=TermAction.BLOCK) == "Enter a term."
    assert [term.term for term in database.get_moderation_terms()] == ["bad word"]

    result: Final = check_texts(database, ["what a bad word", "fine"])
    assert result.verdict == Verdict.BLOCKED
    assert [hit.term for hit in result.hits] == ["bad word"]


@pytest.mark.parametrize(
    ("text", "cleaned"),
    [
        ("Look at https://example.com/page and example.org!", "Look at and !"),
        ("Wow!!!!!!!! So cool??????", "Wow! So cool?"),
        ("My number 123456789012 and the year 2026", "My number and the year 2026"),
        ("#*~#*~#*~ hi ~*#~*#", "hi"),
        ("Kappa LUL 🎉🎉🎉🎉", "Kappa LUL 🎉🎉🎉🎉"),
        ("  lots   of\n spaces ", "lots of spaces"),
    ],
)
def test_cleaning(text: str, cleaned: str) -> None:
    assert clean_text(text) == cleaned


def test_cleaning_can_keep_noise_or_links() -> None:
    assert clean_text("Wow!!!!!! https://example.com", noise=False) == "Wow!!!!!!"
    assert clean_text("Wow!!!!!! https://example.com", links=False) == "Wow! https://example.com"
