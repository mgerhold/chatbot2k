"""Tests for the static checks of scripts, mainly: a reward script decides exactly once on every path."""

from typing import Final

import pytest

from chatbot2k.scripting_engine.analysis import ScriptKind
from chatbot2k.scripting_engine.analysis import check_script
from chatbot2k.scripting_engine.lexer import Lexer
from chatbot2k.scripting_engine.parser import Parser


def _check(source: str, kind: ScriptKind) -> list[str]:
    script: Final = Parser("!test-script", Lexer(source).tokenize()).parse()
    return check_script(script, kind)


@pytest.mark.parametrize(
    "source",
    [
        "PRINT 'redeem_fulfill'();",
        "PRINT 'redeem_refund'('Sorry!');",
        "LET result = 'tts_say'('redeem_input'()); "
        + "PRINT result == 'played' ? 'redeem_fulfill'() : 'redeem_refund'('TTS did not work.');",
        # The decision can be anywhere in the expression, e.g. in an argument.
        "PRINT 'upper'('redeem_fulfill'());",
        # Decisions can be spread over statements.
        "LET answer = 'redeem_input'() == '' ? 'redeem_refund'('Empty.') : 'redeem_fulfill'(); PRINT answer;",
        # The condition of a ternary decides, so neither branch may.
        "PRINT 'redeem_fulfill'() == '' ? 'yes' : 'no';",
        # The left side of 'and' always runs.
        "PRINT 'redeem_fulfill'() == '' and true;",
    ],
)
def test_reward_scripts_that_decide_exactly_once(source: str) -> None:
    assert _check(source, ScriptKind.REWARD) == []


def test_conditions_are_not_correlated() -> None:
    # This script decides exactly once on every path, but the check doesn't know that both
    # ternaries have the same condition. It rejects the script instead of accepting it (safe side).
    problems: Final = _check(
        "LET short = $'length'('redeem_input'()) < 10; "
        + "LET a = short ? 'redeem_fulfill'() : ''; "
        + "LET b = short ? '' : 'redeem_refund'('Too long.');",
        ScriptKind.REWARD,
    )
    assert len(problems) == 2


def test_reward_script_without_a_decision() -> None:
    assert _check("PRINT 'chat_send'('hi');", ScriptKind.REWARD) == [
        "A reward script must call 'redeem_fulfill'() or 'redeem_refund'(reason)."
    ]


@pytest.mark.parametrize(
    "source",
    [
        "PRINT 'redeem_input'() == '' ? 'redeem_refund'('Empty.') : 'ok';",
        # The right side of 'and'/'or' may be skipped.
        "PRINT 'redeem_input'() == '' and 'redeem_fulfill'() == '';",
        "PRINT 'redeem_input'() == '' or 'redeem_fulfill'() == '';",
    ],
)
def test_reward_script_with_a_path_without_a_decision(source: str) -> None:
    problems: Final = _check(source, ScriptKind.REWARD)
    assert len(problems) == 1
    assert problems[0].startswith("Some paths of this reward script don't call")


@pytest.mark.parametrize(
    "source",
    [
        "PRINT 'redeem_fulfill'(); PRINT 'redeem_refund'('again');",
        "PRINT 'redeem_fulfill'() + 'redeem_fulfill'();",
        "PRINT 'redeem_fulfill'() == '' ? 'redeem_fulfill'() : 'no';",
    ],
)
def test_reward_script_deciding_twice(source: str) -> None:
    problems: Final = _check(source, ScriptKind.REWARD)
    assert len(problems) == 1
    assert problems[0].startswith("Some paths of this reward script call")


def test_reward_script_deciding_on_some_paths_zero_and_on_others_two_times() -> None:
    problems: Final = _check(
        "LET x = 'redeem_input'() == ''; " + "PRINT x ? 'redeem_fulfill'() + 'redeem_fulfill'() : '';",
        ScriptKind.REWARD,
    )
    assert len(problems) == 2


@pytest.mark.parametrize(
    "source",
    [
        "PRINT join(for ['a'] as x yeet 'redeem_fulfill'());",
        "PRINT join(for ['a'] as x if 'redeem_fulfill'() == '' yeet x);",
        "PRINT fold ['a'] as '', acc, x with acc + 'redeem_fulfill'();",
        "PRINT join(sort(['b', 'a']; l, r yeet 'redeem_fulfill'() == '' and l < r));",
    ],
)
def test_reward_script_deciding_in_a_loop(source: str) -> None:
    problems: Final = _check(source, ScriptKind.REWARD)
    assert len(problems) == 1
    assert "must not be called inside 'for', 'fold' or 'sort'" in problems[0]


def test_loops_without_decisions_are_fine_in_reward_scripts() -> None:
    assert _check("PRINT join(for ['a'] as x yeet 'upper'(x)); PRINT 'redeem_fulfill'();", ScriptKind.REWARD) == []


def test_decisions_by_a_computed_name_do_not_count() -> None:
    # Calling a decision by a computed name fails at runtime, so this script never decides.
    assert _check("LET name = 'redeem_' + 'fulfill'; PRINT name();", ScriptKind.REWARD) == [
        "A reward script must call 'redeem_fulfill'() or 'redeem_refund'(reason)."
    ]


@pytest.mark.parametrize("function_call", ["'redeem_input'()", "'redeem_fulfill'()", "'redeem_refund'('no')"])
def test_command_scripts_must_not_call_reward_only_functions(function_call: str) -> None:
    name: Final = function_call.split("'")[1]
    assert _check(f"PRINT {function_call};", ScriptKind.COMMAND) == [f"'{name}' can only be used in reward scripts."]


def test_command_scripts_must_not_read_texts_out() -> None:
    assert _check("PRINT 'tts_say'('hi');", ScriptKind.COMMAND) == [
        "'tts_say' can only be used in event scripts and reward scripts."
    ]


def test_command_scripts_may_send_chat_messages() -> None:
    assert _check("PRINT 'chat_send'('hi');", ScriptKind.COMMAND) == []


def test_store_initial_values_must_not_call_reward_only_functions() -> None:
    assert _check("STORE s = 'redeem_fulfill'(); PRINT 'redeem_refund'('x');", ScriptKind.REWARD) == [
        "The initial value of store 's' must not call 'redeem_fulfill'."
    ]
