"""Tests for `IF`/`ELSE IF`/`ELSE` and `WHILE` blocks with `BREAK` and `CONTINUE` (#330): syntax, block scope, the
budgets of endless loops, the static checks of reward scripts, and event and reward scripts using blocks."""

from pathlib import Path
from typing import Final
from typing import Optional

import pytest
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.scripting_engine.analysis import check_script
from chatbot2k.scripting_engine.analysis import reads_text_out
from chatbot2k.scripting_engine.effects import PreviewEffects
from chatbot2k.scripting_engine.environment import ExecutionBudget
from chatbot2k.scripting_engine.environment import ExecutionEnvironment
from chatbot2k.scripting_engine.environment import Redemption
from chatbot2k.scripting_engine.lexer import Lexer
from chatbot2k.scripting_engine.parser import ConditionTypeError
from chatbot2k.scripting_engine.parser import ExpectedTokenError
from chatbot2k.scripting_engine.parser import OutsideOfLoopError
from chatbot2k.scripting_engine.parser import Parser
from chatbot2k.scripting_engine.parser import UnknownVariableError
from chatbot2k.scripting_engine.parser import VariableRedefinitionError
from chatbot2k.scripting_engine.parser import VariableShadowsParameterError
from chatbot2k.scripting_engine.parser import VariableShadowsStoreError
from chatbot2k.scripting_engine.runner import ScriptTimeoutError
from chatbot2k.scripting_engine.runner import run_reward_script
from chatbot2k.scripting_engine.runner import run_script
from chatbot2k.scripting_engine.stores import StoreKey
from chatbot2k.scripting_engine.token_types import TokenType
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.scripting_engine.types.ast import Script
from chatbot2k.scripting_engine.types.execution_error import ExecutionError
from chatbot2k.scripting_engine.types.statements import IfStatement
from chatbot2k.scripting_engine.types.statements import WhileStatement
from chatbot2k.scripting_engine.types.value import NumberValue
from chatbot2k.twitch_events.models import TwitchEventKind
from test.mock_store import MockStore
from test.test_call_statements import _run  # type: ignore[reportPrivateUsage]
from test.test_event_scripts import _cheer  # type: ignore[reportPrivateUsage]
from test.test_event_scripts import _follow  # type: ignore[reportPrivateUsage]
from test.test_event_scripts import _Setup as _EventSetup  # type: ignore[reportPrivateUsage]
from test.test_execution import _app_state  # type: ignore[reportPrivateUsage]


def _parse(source: str) -> Script:
    return Parser("!test", Lexer(source).tokenize()).parse()


async def _output(source: str) -> Optional[str]:
    output, _ = await _run(source)
    return output


# --- Syntax ---


def test_the_new_keywords_are_uppercase() -> None:
    tokens: Final = Lexer("IF ELSE WHILE BREAK CONTINUE { } if else while").tokenize()
    assert [token.type for token in tokens] == [
        TokenType.IF_BLOCK,
        TokenType.ELSE,
        TokenType.WHILE,
        TokenType.BREAK,
        TokenType.CONTINUE,
        TokenType.LEFT_CURLY_BRACKET,
        TokenType.RIGHT_CURLY_BRACKET,
        TokenType.IF,  # The lowercase `if` of list comprehensions.
        TokenType.IDENTIFIER,
        TokenType.IDENTIFIER,
        TokenType.END_OF_INPUT,
    ]


@pytest.mark.asyncio
async def test_lowercase_names_stay_usable() -> None:
    assert await _output("LET else = 1; LET while = 2; PRINT for [else, while] as x if x > 1 yeet x;") == "[2]"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("value", "expected"),
    [(3, "tier 3"), (20, "a year"), (1, "thanks")],
)
async def test_if_else_if_else_takes_the_first_true_branch(value: int, expected: str) -> None:
    source: Final = f"""
        LET n = {value};
        IF n == 3 {{
            PRINT 'tier 3';
        }} ELSE IF n > 12 {{
            PRINT 'a year';
        }} ELSE {{
            PRINT 'thanks';
        }}
    """
    assert await _output(source) == expected


@pytest.mark.asyncio
async def test_if_without_else_and_empty_blocks() -> None:
    assert await _output("IF false { PRINT 'no'; } IF true { } IF true { PRINT 'yes'; }") == "yes"
    assert await _output("IF false { PRINT 'no'; }") is None


def test_else_if_is_an_if_inside_the_else() -> None:
    (statement,) = _parse("IF false {\n} ELSE IF true {\n PRINT 1;\n} ELSE {\n}").statements
    assert isinstance(statement, IfStatement) and statement.line == 1
    assert statement.else_body is not None
    (else_if,) = statement.else_body
    assert isinstance(else_if, IfStatement) and else_if.line == 2 and else_if.else_body == []


@pytest.mark.asyncio
async def test_while_runs_while_the_condition_is_true() -> None:
    source: Final = """
        LET i = 0;
        WHILE i < 3 {
            chat_send('Ding ' + #(i + 1));
            i = i + 1;
        }
        PRINT i;
    """
    output, chat = await _run(source)
    assert output == "3"
    assert chat == ["Ding 1", "Ding 2", "Ding 3"]


@pytest.mark.asyncio
async def test_the_countdown_of_the_readme() -> None:
    source: Final = """
        LET countdown = 5;
        WHILE true {
            countdown = countdown - 1;
            IF countdown == 2 {
                CONTINUE;
            }
            IF countdown == 0 {
                BREAK;
            }
            PRINT #countdown + ' ';
        }
        PRINT 'Go!';
    """
    assert await _output(source) == "4 3 1 Go!"


@pytest.mark.asyncio
async def test_break_and_continue() -> None:
    source: Final = """
        LET i = 0;
        WHILE true {
            i = i + 1;
            IF i % 2 == 0 {
                CONTINUE;
            }
            IF i > 7 {
                BREAK;
            }
            PRINT 'Odd: ' + #i + ' ';
        }
        PRINT 'end';
    """
    assert await _output(source) == "Odd: 1 Odd: 3 Odd: 5 Odd: 7 end"


@pytest.mark.asyncio
async def test_break_and_continue_affect_the_innermost_loop() -> None:
    source: Final = """
        LET i = 0;
        WHILE i < 3 {
            i = i + 1;
            LET j = 0;
            WHILE true {
                j = j + 1;
                IF j == 2 { CONTINUE; }
                IF j > 3 { BREAK; }
                PRINT #i + #j + ' ';
            }
        }
    """
    assert await _output(source) == "11 13 21 23 31 33 "


@pytest.mark.asyncio
async def test_output_before_break_and_continue_is_kept() -> None:
    assert await _output("LET i = 0; WHILE i < 2 { i = i + 1; PRINT #i; CONTINUE; } PRINT '|';") == "12|"
    assert await _output("WHILE true { PRINT 'a'; IF true { PRINT 'b'; BREAK; } } PRINT 'c';") == "abc"


@pytest.mark.parametrize("source", ["BREAK;", "CONTINUE;", "IF true { BREAK; }", "WHILE true { } CONTINUE;"])
def test_break_and_continue_outside_of_while_are_errors(source: str) -> None:
    with pytest.raises(OutsideOfLoopError, match=r"'(BREAK|CONTINUE)' can only be used inside 'WHILE' \(at line 1"):
        _parse(source)


@pytest.mark.parametrize(
    ("source", "message"),
    [
        ("IF 1 { }", r"The condition of 'IF' must be a bool, got 'number' \(at line 1, column 4\)\."),
        ("WHILE 'yes' { }", r"The condition of 'WHILE' must be a bool, got 'string'"),
        ("IF false { } ELSE IF 'x' { }", r"The condition of 'IF' must be a bool, got 'string'"),
    ],
)
def test_conditions_must_be_bools(source: str, message: str) -> None:
    with pytest.raises(ConditionTypeError, match=message):
        _parse(source)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("IF true PRINT 1;", "'{' after the condition of 'IF'"),
        ("IF true { PRINT 1; } ELSE PRINT 2;", "'{' after 'ELSE'"),
        ("WHILE false PRINT 1;", "'{' after the condition of 'WHILE'"),
        ("IF true { PRINT 1;", "'}' at the end of the block of 'IF'"),
    ],
)
def test_braces_are_required(source: str, expected: str) -> None:
    with pytest.raises(ExpectedTokenError, match=expected):
        _parse(source)


def test_a_semicolon_after_a_block_is_an_error() -> None:
    with pytest.raises(ExpectedTokenError, match="Expected statement"):
        _parse("IF true { };")


# --- Block scope ---


@pytest.mark.asyncio
async def test_variables_of_a_block_end_with_it() -> None:
    source: Final = """
        LET won = true;
        IF won {
            LET text = 'You won!';
            PRINT text;
        } ELSE {
            LET text = 'Maybe next time.';
            PRINT text;
        }
        LET text = ' done';
        PRINT text;
    """
    assert await _output(source) == "You won! done"
    with pytest.raises(UnknownVariableError, match="Variable 'inner' is not defined"):
        _parse("IF true { LET inner = 1; } PRINT inner;")


@pytest.mark.asyncio
async def test_assignments_to_outer_variables_parameters_and_stores_persist() -> None:
    store: Final = MockStore({StoreKey("!test", "count"): NumberValue(value=0)})
    script: Final = _parse(
        "STORE count = 0; PARAMS who; LET n = 0; IF true { n = 5; who = 'B'; count = 7; } PRINT #n + who;"
    )

    async def call_script(script_name: str, *args: str, environment: ExecutionEnvironment) -> str:
        raise ExecutionError("no scripts")

    output: Final = await script.execute(
        ["A"],
        environment=ExecutionEnvironment(persistent_store=store, effects=PreviewEffects(), budget=ExecutionBudget()),
        call_script=call_script,
        app_state=_app_state(),
    )
    assert output == "5B"
    assert store.read_values({StoreKey("!test", "count")}) == {StoreKey("!test", "count"): NumberValue(value=7)}


@pytest.mark.asyncio
async def test_every_iteration_starts_with_a_fresh_block() -> None:
    assert await _output("LET i = 0; WHILE i < 3 { LET square = i * i; PRINT square; i = i + 1; }") == "014"


@pytest.mark.parametrize(
    ("source", "error"),
    [
        ("LET x = 1; IF true { LET x = 2; }", VariableRedefinitionError),
        ("LET x = 1; WHILE false { IF true { LET x = 2; } }", VariableRedefinitionError),
        ("STORE s = 1; IF true { LET s = 2; }", VariableShadowsStoreError),
        ("PARAMS p; IF true { LET p = 'x'; }", VariableShadowsParameterError),
        ("IF true { LET y = 1; IF true { LET y = 2; } }", VariableRedefinitionError),
    ],
)
def test_a_block_must_not_define_a_name_of_the_outside(source: str, error: type[Exception]) -> None:
    with pytest.raises(error):
        _parse(source)


# --- Budgets ---


async def _no_scripts(script_name: str, *args: str, environment: ExecutionEnvironment) -> str:
    raise ExecutionError("no scripts")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "source", ["WHILE true { }", "LET i = 0; WHILE true { i = i + 1; }", "WHILE true { CONTINUE; }"]
)
async def test_an_endless_loop_ends_with_the_step_budget(source: str) -> None:
    with pytest.raises(ExecutionError, match="steps"):
        await run_script(
            _parse(source),
            arguments=[],
            environment=ExecutionEnvironment(
                persistent_store=MockStore({}), effects=PreviewEffects(), budget=ExecutionBudget(max_steps=10_000)
            ),
            call_script=_no_scripts,
            app_state=_app_state(),
            timeout_seconds=30,
        )


@pytest.mark.asyncio
async def test_an_endless_loop_ends_with_the_time_limit() -> None:
    with pytest.raises(ScriptTimeoutError):
        await run_script(
            _parse("WHILE true { }"),
            arguments=[],
            environment=ExecutionEnvironment(
                persistent_store=MockStore({}),
                effects=PreviewEffects(),
                budget=ExecutionBudget(max_steps=10**12),
            ),
            call_script=_no_scripts,
            app_state=_app_state(),
            timeout_seconds=0.2,
        )


# --- The decision check of reward scripts (#300) ---


def _check(source: str, kind: TriggerKind = TriggerKind.REWARD) -> list[str]:
    return check_script(_parse(source), kind)


@pytest.mark.parametrize(
    "source",
    [
        "IF redeem.cost() > 10 { redeem.fulfill(); } ELSE { redeem.refund('Too cheap.'); }",
        "IF true { redeem.fulfill(); } ELSE IF false { redeem.refund('a'); } ELSE { 'redeem_refund'('b'); }",
        "IF true { PRINT 'x'; } redeem.fulfill();",
        # The condition always runs.
        "IF 'redeem_fulfill'() == '' { PRINT 'x'; }",
        "IF true { IF false { redeem.fulfill(); } ELSE { redeem.fulfill(); } } ELSE { redeem.refund('r'); }",
        "LET i = 0; WHILE i < 3 { i = i + 1; } redeem.fulfill();",
    ],
)
def test_reward_scripts_with_blocks_that_decide_exactly_once(source: str) -> None:
    assert _check(source) == []


@pytest.mark.parametrize(
    "source",
    [
        "IF true { redeem.fulfill(); }",
        "IF true { redeem.fulfill(); } ELSE IF false { redeem.refund('a'); }",
        "IF true { redeem.fulfill(); } ELSE { PRINT 'nothing'; }",
    ],
)
def test_an_if_without_a_decision_on_every_path_is_found(source: str) -> None:
    assert any("Some paths of this reward script don't call" in problem for problem in _check(source))


def test_deciding_after_an_if_that_decided_is_found() -> None:
    assert any("more than once" in problem for problem in _check("IF true { redeem.fulfill(); } redeem.fulfill();"))


@pytest.mark.parametrize(
    "source",
    [
        "WHILE true { redeem.fulfill(); BREAK; }",
        "WHILE 'redeem_fulfill'() == '' { }",
        "LET i = 0; WHILE i < 1 { IF true { redeem.refund('r'); } i = i + 1; }",
    ],
)
def test_decisions_inside_while_are_errors(source: str) -> None:
    (problem,) = _check(source)
    assert problem.endswith("must not be called inside 'WHILE', since a reward script must decide exactly once.")


def test_decisions_in_list_comprehensions_inside_blocks_are_found() -> None:
    (problem,) = _check("IF true { PRINT for [1] as i yeet 'redeem_fulfill'(); } ELSE { redeem.fulfill(); }")
    assert "inside 'for', 'fold' or 'sort'" in problem


def test_restricted_functions_and_event_fields_inside_blocks_are_found() -> None:
    problems: Final = _check("IF true { WHILE redeem.input() == '' { } }", TriggerKind.COMMAND)
    assert problems == ["'redeem_input' can only be used in reward scripts."]
    (problem,) = _check("IF true { PRINT event_field('nope'); }", TriggerKind.EVENT)
    assert "nope" in problem


def test_tts_inside_blocks_makes_a_tts_reward() -> None:
    assert reads_text_out(_parse("IF true { tts.say('hi'); } redeem.fulfill();"))
    assert reads_text_out(_parse("WHILE false { LET r = 'tts_say'('hi'); } redeem.fulfill();"))


def test_while_statements_are_saved_with_their_lines() -> None:
    script: Final = _parse("LET i = 0;\nWHILE i < 1 {\n  i = i + 1;\n}")
    loop: Final = script.statements[1]
    assert isinstance(loop, WhileStatement) and loop.line == 2 and loop.body[0].line == 3


# --- Reward scripts at runtime ---


@pytest.mark.asyncio
@pytest.mark.parametrize(("cost", "decision"), [(500, "fulfill"), (50, "refund")])
async def test_a_reward_script_decides_in_an_if(cost: int, decision: str) -> None:
    redemption: Final = Redemption(
        redemption_id="r",
        reward_id="w",
        reward_title="Hydrate",
        cost=cost,
        user_id="1",
        user_login="viewer",
        user_display_name="Viewer",
        user_input="",
    )
    result: Final = await run_reward_script(
        _parse("IF redeem.cost() >= 100 {\n  redeem.fulfill();\n} ELSE {\n  redeem.refund('Too cheap.');\n}"),
        redemption=redemption,
        effects=PreviewEffects(),
        persistent_store=MockStore({}),
        call_script=_no_scripts,
        app_state=_app_state(),
        timeout_seconds=5,
    )
    assert result.error is None
    assert result.decision is not None and result.decision.kind.value == decision


@pytest.mark.asyncio
async def test_a_failing_reward_script_reports_the_line_inside_a_block() -> None:
    redemption: Final = Redemption(
        redemption_id="r",
        reward_id="w",
        reward_title="Hydrate",
        cost=100,
        user_id="1",
        user_login="viewer",
        user_display_name="Viewer",
        user_input="",
    )
    result: Final = await run_reward_script(
        _parse("IF true {\n  PRINT '!missing'();\n}\nredeem.fulfill();"),
        redemption=redemption,
        effects=PreviewEffects(),
        persistent_store=MockStore({}),
        call_script=_no_scripts,
        app_state=_app_state(),
        timeout_seconds=5,
    )
    assert result.decision is None
    assert result.error_line == 2


# --- Event scripts ---


@pytest.mark.asyncio
async def test_an_event_script_branches_and_loops(tmp_path: Path) -> None:
    database: Final = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    setup: Final = _EventSetup(database)
    source: Final = """
        IF event_type() == 'cheer' {
            LET bits = $event_field('bits');
            LET hearts = '';
            WHILE length(hearts) < min(bits / 100, 3) {
                hearts = hearts + '<3';
                IF length(hearts) >= 4 { BREAK; }
            }
            chat.send('Thanks, ' + event_user() + ' ' + hearts);
        } ELSE {
            chat.send('Welcome, ' + event_user() + '!');
        }
    """
    await setup.add("alert", source, TwitchEventKind.FOLLOW, TwitchEventKind.CHEER)

    await setup.handler.handle(_follow())
    await setup.handler.handle(_cheer())
    await setup.handler.wait_until_idle()

    assert setup.chat("follow-1", "alert") == ["Welcome, Cool_Viewer!"]
    (cheer_message,) = setup.chat("cheer-1", "alert")
    assert cheer_message.startswith("Thanks, ") and cheer_message.endswith("<3")
    assert [run.error for run in setup.runs("cheer-1")] == [None]
