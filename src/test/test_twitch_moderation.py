"""Tests for the channel's own moderation on Twitch (#314): asking AutoMod about viewers' texts and importing the
channel's blocked terms."""

import asyncio
from collections.abc import AsyncIterator
from collections.abc import Iterator
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path
from typing import Final
from typing import Optional
from typing import cast

import pytest
from sqlmodel import SQLModel
from twitchAPI.type import AuthScope
from twitchAPI.type import AutoModCheckEntry

from chatbot2k.channel_connection import ChannelConnectionManager
from chatbot2k.database.engine import Database
from chatbot2k.moderation import twitch_moderation
from chatbot2k.moderation.checks import TermAction
from chatbot2k.moderation.checks import TermMatch
from chatbot2k.moderation.input_check import AUTOMOD_HOLD_REASON
from chatbot2k.moderation.input_check import InputCheck
from chatbot2k.moderation.input_check import InputVerdict
from chatbot2k.moderation.input_check import TextChecks
from chatbot2k.moderation.input_check import ask_automod
from chatbot2k.moderation.text_moderation import add_term
from chatbot2k.moderation.text_moderation import import_twitch_terms
from chatbot2k.moderation.twitch_moderation import LiveTwitchModerationApi
from chatbot2k.moderation.twitch_moderation import TwitchModerationError
from test.fake_twitch_moderation import FakeTwitchModerationApi

_CHECKS: Final = TextChecks(max_input_length=None, check_terms=True, remove_links=True, remove_noise=False)


def _allowed(raw: str, cleaned: Optional[str] = None) -> InputCheck:
    return InputCheck(InputVerdict.ALLOWED, raw, raw if cleaned is None else cleaned)


@pytest.mark.asyncio
async def test_a_text_automod_would_hold_waits_for_a_moderator() -> None:
    api: Final = FakeTwitchModerationApi(permits=False)

    checked: Final = await ask_automod(api, _CHECKS, _allowed("some text https://x.example", "some text"))

    assert checked.verdict == InputVerdict.UNCERTAIN
    assert checked.hits == AUTOMOD_HOLD_REASON
    assert checked.cleaned == "some text"
    # Both the text as entered and as the script gets it.
    assert api.asked == [["some text https://x.example", "some text"]]


@pytest.mark.asyncio
async def test_a_text_automod_permits_stays_allowed() -> None:
    api: Final = FakeTwitchModerationApi(permits=True)

    checked: Final = await ask_automod(api, _CHECKS, _allowed("hello"))

    assert checked == _allowed("hello")
    # The same text isn't sent twice.
    assert api.asked == [["hello"]]


@pytest.mark.asyncio
async def test_without_automod_only_the_bots_checks_apply() -> None:
    # E.g. the rate limit is reached, or the permission is missing.
    assert await ask_automod(FakeTwitchModerationApi(permits=None), _CHECKS, _allowed("hello")) == _allowed("hello")
    assert await ask_automod(None, _CHECKS, _allowed("hello")) == _allowed("hello")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("checks", "checked"),
    [
        # The bot's verdict already isn't "allowed".
        (_CHECKS, InputCheck(InputVerdict.BLOCKED, "bad", "bad", hits="bad")),
        (_CHECKS, InputCheck(InputVerdict.UNCERTAIN, "maybe", "maybe", hits="maybe")),
        (_CHECKS, InputCheck(InputVerdict.TOO_LONG, "long", "long")),
        # The reward doesn't check texts.
        (TextChecks(max_input_length=None, check_terms=False, remove_links=False, remove_noise=False), _allowed("hi")),
        # Nothing to check.
        (_CHECKS, _allowed("   ")),
    ],
)
async def test_automod_is_only_asked_about_texts_the_bot_allowed(checks: TextChecks, checked: InputCheck) -> None:
    api: Final = FakeTwitchModerationApi(permits=False)

    assert await ask_automod(api, checks, checked) == checked
    assert api.asked == []


# The live API, with a fake channel connection.


@dataclass
class _Status:
    user_id: Optional[str]


@dataclass
class _BlockedTerm:
    text: str


@dataclass
class _AutoModStatus:
    msg_id: str
    is_permitted: bool


@dataclass
class _FakeTwitch:
    held: set[str] = field(default_factory=lambda: set())
    blocked: list[str] = field(default_factory=lambda: [])
    delay: float = 0.0
    fail: bool = False

    async def check_automod_status(
        self, broadcaster_id: str, automod_check_entries: list[AutoModCheckEntry]
    ) -> AsyncIterator[_AutoModStatus]:
        assert broadcaster_id == "42"
        if self.fail:
            raise RuntimeError("Twitch is down")
        await asyncio.sleep(self.delay)
        for entry in automod_check_entries:
            yield _AutoModStatus(msg_id=entry["msg_id"], is_permitted=entry["msg_text"] not in self.held)

    async def get_blocked_terms(
        self, broadcaster_id: str, moderator_id: str, first: int
    ) -> AsyncIterator[_BlockedTerm]:
        assert (broadcaster_id, moderator_id) == ("42", "42")
        if self.fail:
            raise RuntimeError("Twitch is down")
        for text in self.blocked:
            yield _BlockedTerm(text)


@dataclass
class _FakeConnection:
    twitch: _FakeTwitch
    user_id: Optional[str] = "42"
    scopes: frozenset[AuthScope] = frozenset({AuthScope.MODERATION_READ, AuthScope.MODERATOR_READ_BLOCKED_TERMS})

    def status(self) -> _Status:
        return _Status(self.user_id)

    def has_scope(self, scope: AuthScope) -> bool:
        return self.user_id is not None and scope in self.scopes

    async def get_twitch(self) -> _FakeTwitch:
        return self.twitch


def _live_api(connection: _FakeConnection) -> LiveTwitchModerationApi:
    return LiveTwitchModerationApi(cast(ChannelConnectionManager, connection))


@pytest.mark.asyncio
async def test_the_live_api_asks_automod() -> None:
    api: Final = _live_api(_FakeConnection(_FakeTwitch(held={"bad text"})))

    assert await api.automod_permits(["fine", "also fine"]) is True
    assert await api.automod_permits(["fine", "bad text"]) is False


@pytest.mark.asyncio
async def test_the_live_api_does_not_ask_automod_without_the_permission() -> None:
    twitch: Final = _FakeTwitch(held={"bad text"})

    assert await _live_api(_FakeConnection(twitch, scopes=frozenset())).automod_permits(["bad text"]) is None
    assert await _live_api(_FakeConnection(twitch, user_id=None)).automod_permits(["bad text"]) is None


@pytest.mark.asyncio
async def test_the_live_api_gives_up_on_automod_on_errors_and_the_rate_limit(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(twitch_moderation, "AUTOMOD_TIMEOUT_SECONDS", 0.05)

    assert await _live_api(_FakeConnection(_FakeTwitch(held={"x"}, fail=True))).automod_permits(["x"]) is None
    # twitchAPI waits for the rate limit to reset; the redemption doesn't.
    assert await _live_api(_FakeConnection(_FakeTwitch(held={"x"}, delay=5))).automod_permits(["x"]) is None
    assert "only the bot's own checks apply" in caplog.text


@pytest.mark.asyncio
async def test_the_live_api_gets_the_blocked_terms() -> None:
    api: Final = _live_api(_FakeConnection(_FakeTwitch(blocked=["darn", "*heck*"])))

    assert await api.blocked_terms() == ["darn", "*heck*"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("connection", "message"),
    [
        (_FakeConnection(_FakeTwitch(), user_id=None), "isn't connected"),
        (_FakeConnection(_FakeTwitch(), scopes=frozenset({AuthScope.MODERATION_READ})), "Reconnect the channel"),
        (_FakeConnection(_FakeTwitch(fail=True)), "Try again later"),
    ],
)
async def test_the_live_api_explains_why_it_cant_get_the_blocked_terms(
    connection: _FakeConnection, message: str
) -> None:
    with pytest.raises(TwitchModerationError, match=message):
        await _live_api(connection).blocked_terms()


# Importing the blocked terms.


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


def _terms(database: Database) -> dict[str, tuple[str, str, bool]]:
    return {term.term: (term.match, term.action, term.is_from_twitch) for term in database.get_moderation_terms()}


def test_importing_the_blocked_terms(database: Database) -> None:
    result: Final = import_twitch_terms(database, ["darn", "*heck", "gosh*", "*dang*", "  two   words "])

    assert (result.added, result.removed, result.skipped) == (5, 0, [])
    assert _terms(database) == {
        "darn": (TermMatch.WORD, TermAction.BLOCK, True),
        "heck": (TermMatch.ANYWHERE, TermAction.BLOCK, True),
        "gosh": (TermMatch.ANYWHERE, TermAction.BLOCK, True),
        "dang": (TermMatch.ANYWHERE, TermAction.BLOCK, True),
        "two words": (TermMatch.WORD, TermAction.BLOCK, True),
    }


def test_importing_again_brings_the_imported_terms_up_to_date(database: Database) -> None:
    assert add_term(database, "mine", match=TermMatch.WORD, action=TermAction.REVIEW) is None
    import_twitch_terms(database, ["darn", "heck"])
    darn: Final = next(term for term in database.get_moderation_terms() if term.term == "darn")
    assert darn.id is not None
    database.update_moderation_term(darn.id, match=TermMatch.ANYWHERE, action=TermAction.REVIEW)

    # "heck" is gone on Twitch, "mine" was added in the bot (and is on Twitch now as well).
    result: Final = import_twitch_terms(database, ["DARN", "gosh", "mine"])

    assert (result.added, result.removed) == (1, 1)
    assert _terms(database) == {
        # Changed in the bot: keeps its settings.
        "darn": (TermMatch.ANYWHERE, TermAction.REVIEW, True),
        "gosh": (TermMatch.WORD, TermAction.BLOCK, True),
        # Not imported: untouched, and not removed when it's gone on Twitch.
        "mine": (TermMatch.WORD, TermAction.REVIEW, False),
    }
    assert import_twitch_terms(database, []).removed == 2
    assert set(_terms(database)) == {"mine"}


def test_terms_the_bot_cannot_use_are_skipped(database: Database) -> None:
    too_long: Final = "x" * 1000

    result: Final = import_twitch_terms(database, ["in*side", "***", too_long, "fine"])

    assert result.skipped == ["in*side", "***", too_long]
    assert set(_terms(database)) == {"fine"}
