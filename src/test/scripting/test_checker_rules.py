"""Purity, constant initializers, store atomicity and trigger rules (spec §4.7, §5.1, §5.6, §6.3.3, §6.5), and the
spec's examples through the whole checker."""

from typing import Final

import pytest

from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.diagnostics import DiagnosticCode
from test.scripting import spec_examples
from test.scripting.checker_helpers import script_error
from test.scripting.checker_helpers import script_errors

C: Final = DiagnosticCode
K: Final = TriggerKind

_PRELUDE: Final = """\
store count: Int = 0;
store names: List<String> = [];
store points: per User Int = 0;
signal ping;
function slow() ~> Int {
    time.wait(1s);
    1
}
function plain(n: Int) ~> Int { n + 1 }
function reads_count() ~> Int { count }
function main() {}
"""


def _snippet(body: str) -> str:
    return f"{_PRELUDE}\nfunction f(u: User, xs: List<Int>) {{\n{body}\n}}\n"


def errors(body: str) -> list[tuple[DiagnosticCode, str]]:
    return script_errors(_snippet(body))


def error(body: str) -> tuple[DiagnosticCode, str]:
    return script_error(_snippet(body))


def ok(body: str) -> None:
    assert errors(body) == []


# The spec's examples check without errors through the whole checker (§11.1).


@pytest.mark.parametrize(
    ("example", "kinds"),
    [
        (spec_examples.GIVE_POINTS, [K.COMMAND]),
        (spec_examples.TTS_REWARD, [K.REWARD]),
        (spec_examples.EVENT_ALERTS, [K.FOLLOW, K.CHEER, K.RESUB_MESSAGE]),
        (spec_examples.EVENT_HISTORY_LIBRARY, []),
        (spec_examples.LAST_EVENT, [K.COMMAND]),
        (spec_examples.RAID_ALERT, [K.RAID]),
        (spec_examples.SHOUTOUT, [K.COMMAND, K.CALLED]),
        (spec_examples.TRIVIA, [K.COMMAND]),
        (spec_examples.RECORDS, [K.COMMAND]),
        (spec_examples.ENUMS, [K.COMMAND]),
        (spec_examples.OPTIONS, [K.COMMAND]),
        (spec_examples.SHADOWING, [K.COMMAND]),
        (spec_examples.SCRIPT_CALLS, [K.COMMAND]),
        (spec_examples.REWARD_WITH_SPAWN, [K.REWARD]),
    ],
)
def test_spec_examples_check_cleanly(example: str, kinds: list[TriggerKind]) -> None:
    assert script_errors(example, kinds, unused=True) == []


@pytest.mark.parametrize(
    ("example", "kinds"),
    [
        (spec_examples.COMMAND_ARGUMENTS, [K.COMMAND]),
        (spec_examples.MUTABLE_COMMAND_ARGUMENTS, [K.COMMAND]),
        (spec_examples.ALERTS_LIBRARY, []),
        (spec_examples.IMPORTS, []),
        (spec_examples.SIGNALS, [K.COMMAND]),
    ],
)
def test_spec_fragments_only_have_unused_names(example: str, kinds: list[TriggerKind]) -> None:
    # Signature and declaration sketches: they declare names to show the syntax, not to use them.
    found: Final = script_errors(example, kinds, unused=True)
    assert found
    assert {code for code, _ in found} == {C.UNUSED_NAME}
    assert script_errors(example, kinds) == []


# Lambdas must be pure (§4.7 rule 8).


def test_pure_lambdas() -> None:
    ok('let ys = xs.map(|x| plain(x) + count + random.int(0, x));\nlog("{ys:?}");')


@pytest.mark.parametrize(
    ("lambda_body", "reason"),
    [
        ('{ chat.send("x"); x }', "`chat.send` has an effect"),
        ("{ time.wait(1s); x }", "`time.wait` waits"),
        ("store.add(count, x)", "`store.add` writes state"),
        ("{ signal.send(ping); x }", "`signal.send` writes state"),
        ('{ let _ = scripts.call("x"); x }', "`scripts.…` waits for another script"),
        ("slow()", "`slow` isn't pure (`time.wait` waits)"),
        ("{ count += 1; x }", "it assigns the store `count`"),
        ("{ spawn plain(x); x }", "`spawn` starts a run"),
    ],
)
def test_impure_lambdas_are_errors(lambda_body: str, reason: str) -> None:
    assert error(f'let ys = xs.map(|x| {lambda_body});\nlog("{{ys:?}}");') == (
        C.IMPURE_LAMBDA,
        f"lambdas must be pure, but {reason}",
    )


def test_the_change_lambda_of_store_update_must_be_pure() -> None:
    assert error("store.update(count, |c| c + store.add(count, 1));") == (
        C.IMPURE_LAMBDA,
        "lambdas must be pure, but `store.add` writes state",
    )
    ok("store.update(count, |c| c + 1);")


def test_impurity_spreads_through_functions() -> None:
    source: Final = (
        'function main() {\n    let ys = [1].map(|x| outer(x));\n    log("{ys:?}");\n}\n'
        + 'function outer(n: Int) ~> Int { inner(n) }\nfunction inner(n: Int) ~> Int {\n    chat.send("x");\n    n\n}\n'
    )
    assert script_error(source) == (
        C.IMPURE_LAMBDA,
        "lambdas must be pure, but `outer` isn't pure (`inner` isn't pure (`chat.send` has an effect))",
    )


def test_recursive_functions_are_pure_unless_they_do_something_impure() -> None:
    source: Final = (
        'function main() {\n    let ys = [1].map(|x| down(x));\n    log("{ys:?}");\n}\n'
        + "function down(n: Int) ~> Int {\n    if n <= 0 { 0 } else { down(n - 1) }\n}\n"
    )
    assert script_errors(source) == []


# Constant initializers (§5.1) and store initial values (§5.6).


def test_constant_initializers_may_use_literals_constants_operators_casts_and_methods() -> None:
    source: Final = (
        "const A: Int = 2;\nconst B: Float = as<Float>(A * 3) / 2.0;\n"
        + 'const C: List<String> = "a b".split().map(|w| w.upper());\nconst D: Int = parse<Int>("4") ?? A;\n'
        + "store s: Int = A + 1;\nfunction main() {}\n"
    )
    assert script_errors(source) == []


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ("count + 1", "it reads the store `count`"),
        ("plain(1)", "it calls `plain`"),
        ("random.int(1, 6)", "it calls `random.int`"),
        ("as<Int>(random.float(0.0, 1.0))", "it calls `random.float`"),
        ("1.plain()", "it calls `plain`"),
    ],
)
def test_constant_initializers_are_computed_when_saving(value: str, reason: str) -> None:
    found: Final = script_errors(f"{_PRELUDE}const X: Int = {value};\n")
    assert found == [
        (
            C.CONSTANT_INITIALIZER,
            f"a constant can't do this: {reason}; it's computed when saving, so it can only use literals, "
            + "constants, operators, `as`/`parse` and methods of built-in types",
        )
    ]


def test_store_initial_values_follow_the_same_rules() -> None:
    found: Final = script_errors(f"{_PRELUDE}store other: Int = count;\n")
    assert found == [
        (
            C.CONSTANT_INITIALIZER,
            "a store's initial value can't do this: it reads the store `count`; it's computed when saving, so it "
            + "can only use literals, constants, operators, `as`/`parse` and methods of built-in types",
        )
    ]


# Store atomicity (§5.6).


def test_pure_store_assignments_are_fine() -> None:
    ok("count = count + plain(1);\ncount += reads_count();\npoints[u] += 1;\nnames = names.take(3);")


def test_impure_right_hand_sides_that_dont_read_the_store_are_fine() -> None:
    ok("count = slow();\nnames = [];\npoints[u] = slow();")


_ATOMIC: Final = (
    "can't be atomic: it reads `{name}`, and {reason}, so another run may change the store meanwhile; compute the "
    + "value first (`let v = …;`), or use a `store.*` helper (`store.add({name}, …)`, `store.update({name}, |v| …)`)"
)


@pytest.mark.parametrize(
    ("statement", "name", "reason"),
    [
        ("count = count + slow();", "count", "`slow` isn't pure (`time.wait` waits)"),
        ("count += slow();", "count", "`slow` isn't pure (`time.wait` waits)"),
        ("count = reads_count() + slow();", "count", "`slow` isn't pure (`time.wait` waits)"),
        ("points[u] += slow();", "points", "`slow` isn't pure (`time.wait` waits)"),
        ('count = count + (chat.wait("!x", 5s)?.text.length() ?? 0);', "count", "`chat.wait` waits"),
        ("count = store.add(count, 1) + 1;", "count", "`store.add` writes state"),
    ],
)
def test_impure_right_hand_sides_that_read_the_store_are_errors(statement: str, name: str, reason: str) -> None:
    assert error(statement) == (
        C.NON_ATOMIC_STORE_ASSIGNMENT,
        f"this assignment to the store `{name}` " + _ATOMIC.format(name=name, reason=reason),
    )


def test_local_variables_have_no_atomicity_rule() -> None:
    ok('let mutable n = 0;\nn = n + slow();\nlog("{n}");')


# Trigger rules (§6.5) and `text.review` (§6.3.3).


def _calls(statement: str) -> str:
    return f"function main() {{\n    {statement}\n}}\n"


def test_chat_reply_only_with_command_and_chat_pattern_triggers() -> None:
    assert script_errors(_calls('chat.reply("hi");'), [K.COMMAND, K.CHAT_PATTERN]) == []
    assert script_error(_calls('chat.reply("hi");'), [K.COMMAND, K.FOLLOW]) == (
        C.TRIGGER_NOT_ALLOWED,
        "`chat.reply` can't be used in this script: its event trigger doesn't allow it (only command and chat "
        + "pattern triggers do)",
    )


def test_tts_from_commands_and_patterns_is_allowed_but_not_from_daemons() -> None:
    statement: Final = 'let _ = tts.say("hi");'
    assert script_errors(_calls(statement), [K.COMMAND, K.CHAT_PATTERN, K.CALLED, K.FOLLOW]) == []
    assert script_error(_calls(statement), [K.DAEMON]) == (
        C.TRIGGER_NOT_ALLOWED,
        "`tts.say` can't be used in this script: its daemon trigger doesn't allow it (only command, called, reward, "
        + "event and chat pattern triggers do)",
    )


def test_discord_from_every_trigger_kind() -> None:
    assert script_errors(_calls('let _ = discord.send("x", "hi");'), [K.COMMAND, K.DAEMON]) == []


def test_several_refused_trigger_kinds_are_named() -> None:
    assert script_error(_calls('chat.reply("hi");'), [K.CALLED, K.FOLLOW])[1].startswith(
        "`chat.reply` can't be used in this script: its called and event triggers don't allow it"
    )


def test_the_rules_cover_functions_and_lambdas() -> None:
    source: Final = 'function main() { helper(); }\nfunction helper() {\n    chat.reply("hi");\n}\n'
    assert script_error(source, [K.FOLLOW])[0] is C.TRIGGER_NOT_ALLOWED


def test_text_review_only_in_reward_scripts() -> None:
    reward: Final = (
        "function main(trigger: Trigger) ~> Decision {\n    let Trigger::Reward(r) = trigger;\n"
        + "    match text.review(r.input) {\n        ReviewResult::Allowed => Decision::Fulfill,\n"
        + '        _ => Decision::Refund("refused"),\n    }\n}\n'
    )
    assert script_errors(reward, [K.REWARD]) == []
    assert script_error(_calls('let _ = text.review("x");'), [K.COMMAND]) == (
        C.TRIGGER_NOT_ALLOWED,
        "`text.review` can't be used in this script: its command trigger doesn't allow it (only reward triggers do)",
    )


def test_text_review_not_in_libraries() -> None:
    assert script_error('export function f() {\n    let _ = text.review("x");\n}\n', []) == (
        C.TRIGGER_NOT_ALLOWED,
        "`text.review` only works in the own functions of a reward script, not in a library",
    )


def test_libraries_are_not_restricted_otherwise() -> None:
    assert script_errors('export function f() {\n    chat.reply("x");\n    let _ = obs.scene("x");\n}\n', []) == []


def test_obs_needs_the_script_setting() -> None:
    statement: Final = 'let _ = obs.scene("Main");'
    assert script_error(_calls(statement), [K.COMMAND]) == (
        C.OBS_NOT_ALLOWED,
        '`obs.scene` controls OBS: turn on the script setting "may control OBS" to use it',
    )
    context: Final = CheckContext.for_triggers([K.COMMAND], may_control_obs=True)
    assert script_errors(_calls(statement), context=context) == []
