"""Tests for calls as statements and the typed call forms of built-in functions (#329): `chat_send('hi');`,
`chat.send('hi');`, `'chat_send'('hi');`, and bare or namespaced calls in expressions (`length(x) + 1`)."""

from typing import Final
from typing import Optional

import pytest

from chatbot2k.scripting_engine.analysis import check_script
from chatbot2k.scripting_engine.analysis import reads_text_out
from chatbot2k.scripting_engine.effects import ChatMessageEffect
from chatbot2k.scripting_engine.effects import PreviewEffects
from chatbot2k.scripting_engine.environment import ExecutionBudget
from chatbot2k.scripting_engine.environment import ExecutionEnvironment
from chatbot2k.scripting_engine.environment import Redemption
from chatbot2k.scripting_engine.lexer import Lexer
from chatbot2k.scripting_engine.parser import BuiltinArgumentTypeError
from chatbot2k.scripting_engine.parser import NotACallStatementError
from chatbot2k.scripting_engine.parser import NotAssignableError
from chatbot2k.scripting_engine.parser import NoValueError
from chatbot2k.scripting_engine.parser import Parser
from chatbot2k.scripting_engine.parser import QuotedCallOnlyError
from chatbot2k.scripting_engine.parser import UnknownFunctionError
from chatbot2k.scripting_engine.parser import UnknownNamespaceError
from chatbot2k.scripting_engine.runner import run_reward_script
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.scripting_engine.types.ast import Script
from chatbot2k.scripting_engine.types.builtin_signatures import BUILTIN_NAMESPACES
from chatbot2k.scripting_engine.types.builtin_signatures import BUILTIN_SIGNATURES
from chatbot2k.scripting_engine.types.builtin_signatures import NAMESPACED_BUILTINS
from chatbot2k.scripting_engine.types.builtins import BUILTIN_FUNCTIONS
from chatbot2k.scripting_engine.types.execution_error import ExecutionError
from chatbot2k.scripting_engine.types.expressions import BuiltinCallExpression
from chatbot2k.scripting_engine.types.expressions import CallOperationExpression
from chatbot2k.scripting_engine.types.statements import CallStatement
from chatbot2k.scripting_engine.types.typed_builtins import TYPED_BUILTINS
from test.mock_store import MockStore
from test.test_execution import _app_state  # type: ignore[reportPrivateUsage]


def _parse(source: str) -> Script:
    return Parser("!test", Lexer(source).tokenize()).parse()


async def _run(source: str, *, called_scripts: Optional[dict[str, str]] = None) -> tuple[Optional[str], list[str]]:
    """Runs a command script: its output and the chat messages it sent."""
    effects: Final = PreviewEffects()

    async def call_script(script_name: str, *args: str, environment: ExecutionEnvironment) -> str:
        if called_scripts is None or script_name not in called_scripts:
            raise ExecutionError(f"Script '{script_name}' not found.")
        return called_scripts[script_name] + "".join(args)

    output: Final = await _parse(source).execute(
        [],
        environment=ExecutionEnvironment(
            persistent_store=MockStore({}), effects=effects, budget=ExecutionBudget(), trigger="command"
        ),
        call_script=call_script,
        app_state=_app_state(),
    )
    return output, [effect.text for effect in effects.recorded if isinstance(effect, ChatMessageEffect)]


# --- Call statements ---


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "statement",
    ["chat_send('hi');", "chat.send('hi');", "'chat_send'('hi');", "('chat_' + 'send')('hi');"],
)
async def test_every_call_form_can_be_a_statement(statement: str) -> None:
    output, chat = await _run(f"{statement} PRINT 'done';")

    assert chat == ["hi"]
    assert output == "done"


@pytest.mark.asyncio
async def test_the_result_of_a_call_statement_is_discarded() -> None:
    output, _ = await _run("upper('discarded'); '!other'('x'); PRINT 'only this';", called_scripts={"!other": "y"})

    assert output == "only this"


def test_call_statements_are_saved_as_calls() -> None:
    script: Final = _parse("chat_send('a'); chat.send('b'); 'chat_send'('c');")

    assert all(isinstance(statement, CallStatement) for statement in script.statements)
    calls: Final = [statement.call for statement in script.statements if isinstance(statement, CallStatement)]
    assert [type(call) for call in calls] == [BuiltinCallExpression, BuiltinCallExpression, CallOperationExpression]
    assert [(call.function_name, call.written_name) for call in calls if isinstance(call, BuiltinCallExpression)] == [
        ("chat_send", "chat_send"),
        ("chat_send", "chat.send"),
    ]
    assert [statement.line for statement in script.statements] == [1, 1, 1]


@pytest.mark.parametrize(
    "source",
    [
        "1 + 2;",
        "LET x = 3; x == 3;",
        "'hello';",
        # The outermost operation must be the call.
        "'a'() + 'b'();",
        "length('abc') + 1;",
        "!'PRINT 1;';",
    ],
)
def test_only_calls_can_be_statements(source: str) -> None:
    with pytest.raises(NotACallStatementError, match=r"Only calls can be statements .* forget 'PRINT' or '='\?"):
        _parse(source)


def test_only_places_can_be_assigned_to() -> None:
    # Elements, fields and entries are places since #332; the result of a call isn't.
    _parse("LET xs = [1, 2]; xs[0] = 3;")
    with pytest.raises(NotAssignableError, match="line 1, column 18"):
        _parse("LET xs = [1, 2]; upper('a') = 'b';")


@pytest.mark.parametrize(
    "source",
    [
        "PRINT chat_send('hi');",
        "LET x = chat.send('hi');",
        "PRINT 'a' + chat_send('hi');",
        "PRINT [chat_send('hi')];",
        "PRINT upper(chat_send('hi'));",
        "'upper'(chat_send('hi'));",
        "STORE s = chat_send('hi'); PRINT s;",
        "chat_send('hi')('x');",
    ],
)
def test_functions_without_a_result_can_only_be_statements(source: str) -> None:
    with pytest.raises(NoValueError, match="'chat_(send|\\.send)' doesn't return a value"):
        _parse(source.replace("chat.send", "chat_send"))


# --- Typed calls ---


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("PRINT length('abc') + 1;", "4"),
        ("PRINT length([1, 2]) * 2;", "4"),
        ("PRINT contains('abc', 'b') ? 'yes' : 'no';", "yes"),
        ("PRINT contains([1, 2], 3) or starts_with('abc', 'a');", "true"),
        ("PRINT not ends_with('abc', 'b');", "true"),
        ("PRINT upper('a') + lower('B') + trim(' c ') + replace('dd', 'd', 'e');", "Abcee"),
        ("PRINT substring('hello', 1, 3) + substring('hello', 3);", "ello"),
        ("PRINT abs(-2) + round(1.4) + floor(1.9) + ceil(1.1) + sqrt(16) + pow(2, 3);", "18"),
        ("PRINT min(3, 1, 2) + max([4, 6, 5]);", "7"),
        ("PRINT type([1]) + ' ' + type(length('x'));", "list<number> number"),
        ("LET r = random(1, 2); PRINT r >= 1 and r <= 2;", "true"),
        ("PRINT timestamp() > 0;", "true"),
        ("PRINT trigger();", "command"),
        ("PRINT text.clean('hi https://example.com') == text_clean('hi https://example.com');", "true"),
        # The quoted v1 form still returns text.
        ("PRINT 'length'('abc') + '1';", "31"),
    ],
)
async def test_typed_calls_return_typed_values(source: str, expected: str) -> None:
    output, _ = await _run(source)

    assert output == expected


@pytest.mark.parametrize(
    ("source", "message"),
    [
        (
            "PRINT length(1);",
            r"'length' takes \(value: string \| list \| map\), but got \(number\) at line 1, column 7\.",
        ),
        ("PRINT upper('a', 'b');", r"'upper' takes \(text: string\), but got \(string, string\)"),
        ("PRINT contains([1], 'a');", r"'contains' takes .*, but got \(list<number>, string\)"),
        ("PRINT min([1], 2);", r"'min' takes"),
        ("PRINT timestamp(1);", r"'timestamp' takes \(\), but got \(number\)"),
        ("chat.send(1);", r"'chat\.send' takes \(text: string\), but got \(number\)"),
        ("PRINT tts_say('a', 'en', 'x');", r"'tts_say' takes"),
    ],
)
def test_arguments_of_typed_calls_are_checked_when_saving(source: str, message: str) -> None:
    with pytest.raises(BuiltinArgumentTypeError, match=message):
        _parse(source)


def test_unknown_functions_and_namespaces_are_errors() -> None:
    with pytest.raises(UnknownFunctionError, match="Unknown function 'nope' at line 1, column 7"):
        _parse("PRINT nope();")
    with pytest.raises(UnknownFunctionError, match="Unknown function 'chat.nope'"):
        _parse("chat.nope('hi');")
    with pytest.raises(UnknownNamespaceError, match="Unknown namespace 'nope'"):
        _parse("nope.send('hi');")
    # Namespaced names are new: the quoted form only knows the v1 names (a quoted unknown name calls a script).
    assert isinstance(_parse("'chat.send'('hi');").statements[0], CallStatement)


def test_built_in_functions_without_a_signature_can_only_be_called_quoted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delitem(BUILTIN_SIGNATURES, "upper")

    with pytest.raises(QuotedCallOnlyError, match=r"'upper' can only be called with its quoted name"):
        _parse("PRINT upper('a');")
    _parse("PRINT 'upper'('a');")


@pytest.mark.asyncio
async def test_a_variable_hides_the_built_in_function_of_its_name() -> None:
    # Calling a string variable calls what it names, as in v1.
    output, _ = await _run("LET length = 'upper'; PRINT length('abc');")

    assert output == "ABC"


@pytest.mark.asyncio
async def test_a_variable_does_not_hide_a_namespace() -> None:
    _, chat = await _run("LET chat = 'x'; LET text = 'y'; chat.send(text.clean(text + chat));")

    assert chat == ["yx"]


def test_every_signature_and_namespaced_name_belongs_to_a_built_in_function() -> None:
    # The typed built-ins without a v1 name (#332, e.g. `has`, `event`) can't be called in the quoted form.
    assert set(BUILTIN_SIGNATURES) <= set(BUILTIN_FUNCTIONS) | set(TYPED_BUILTINS)
    assert not set(TYPED_BUILTINS) & set(BUILTIN_FUNCTIONS)
    assert set(NAMESPACED_BUILTINS.values()) <= set(BUILTIN_SIGNATURES)
    assert all(name.split(".")[0] in BUILTIN_NAMESPACES for name in NAMESPACED_BUILTINS)


def test_every_built_in_function_has_a_signature() -> None:
    # So that every built-in function can be called bare (a new one needs a signature, too).
    assert set(BUILTIN_FUNCTIONS) | set(TYPED_BUILTINS) == set(BUILTIN_SIGNATURES)


# --- Static checks ---


def _check(source: str, kind: TriggerKind) -> list[str]:
    return check_script(_parse(source), kind)


@pytest.mark.parametrize(
    "source",
    [
        "redeem_fulfill();",
        "redeem.fulfill();",
        "redeem.refund('Sorry');",
        "LET cost = redeem.cost(); PRINT cost > 100 ? 'redeem_fulfill'() : 'redeem_refund'('Too cheap.');",
    ],
)
def test_bare_and_namespaced_decisions_count(source: str) -> None:
    assert _check(source, TriggerKind.REWARD) == []


@pytest.mark.parametrize(
    "source",
    ["redeem_fulfill(); redeem.refund('x');", "redeem.fulfill(); PRINT 'redeem_fulfill'();"],
)
def test_deciding_twice_with_typed_calls_is_found(source: str) -> None:
    assert any("more than once" in problem for problem in _check(source, TriggerKind.REWARD))


def test_decisions_in_loops_are_found_with_typed_calls() -> None:
    (problem,) = _check("PRINT for [1] as i yeet upper('redeem_fulfill'()); redeem.fulfill();", TriggerKind.REWARD)
    assert "inside 'for'" in problem


@pytest.mark.parametrize("call", ["redeem.user()", "redeem_input()", "text.review('x')", "tts.say('x')"])
def test_restricted_functions_are_found_in_every_form(call: str) -> None:
    (problem,) = _check(f"LET x = {call}; PRINT x;", TriggerKind.COMMAND)
    assert "can only be used in" in problem


def test_unknown_event_fields_are_found_in_bare_calls() -> None:
    (problem,) = _check("PRINT event_field('nope');", TriggerKind.EVENT)
    assert "nope" in problem


def test_store_initial_values_must_not_call_restricted_functions_in_any_form() -> None:
    (problem,) = _check("STORE s = redeem.input(); redeem.fulfill();", TriggerKind.REWARD)
    assert problem == "The initial value of store 's' must not call 'redeem_input'."


@pytest.mark.parametrize("source", ["tts.say('hi'); redeem.fulfill();", "LET r = tts_say('hi'); redeem.fulfill();"])
def test_tts_rewards_are_found_in_every_form(source: str) -> None:
    assert reads_text_out(_parse(source))


# --- Reward scripts at runtime ---


@pytest.mark.asyncio
async def test_a_reward_script_decides_with_call_statements() -> None:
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

    async def call_script(script_name: str, *args: str, environment: ExecutionEnvironment) -> str:
        raise ExecutionError("no scripts")

    result: Final = await run_reward_script(
        _parse("LET cost = redeem.cost(); chat.send('Cost: ' + #(cost * 2)); redeem.refund('Nope');"),
        redemption=redemption,
        effects=PreviewEffects(),
        persistent_store=MockStore({}),
        call_script=call_script,
        app_state=_app_state(),
        timeout_seconds=5,
    )

    assert result.error is None
    assert result.decision is not None and result.decision.reason == "Nope"
