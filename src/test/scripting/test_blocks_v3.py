"""Tests of the block editor's server side (spec §8; implementation plan PR 21).

Code → blocks → code gives the canonical text of every example of the spec and of every construct, comments included;
blocks → code → blocks gives the same blocks. Then the shapes the frontend relies on, the problems of blocks that don't
make code, and the "add missing arms" and "when triggered" logic.
"""

import dataclasses
import json
from typing import Final
from typing import Optional
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from chatbot2k.dependencies import get_app_state
from chatbot2k.routes.admin_visual_scripts import v3_router
from chatbot2k.scripting import ast
from chatbot2k.scripting.blocks.arms import DroppedArm
from chatbot2k.scripting.blocks.arms import missing_arm_blocks
from chatbot2k.scripting.blocks.arms import regenerate_when_triggered
from chatbot2k.scripting.blocks.arms import when_triggered_block
from chatbot2k.scripting.blocks.from_blocks import blocks_to_code
from chatbot2k.scripting.blocks.model import BlockJson
from chatbot2k.scripting.blocks.model import Json
from chatbot2k.scripting.blocks.palette import offered
from chatbot2k.scripting.blocks.palette import palette
from chatbot2k.scripting.blocks.to_blocks import script_to_blocks
from chatbot2k.scripting.catalogue.functions import NAMESPACE_FUNCTIONS
from chatbot2k.scripting.catalogue.functions import Status
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.lexer import tokenize
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.printer import print_script
from test.scripting.spec_examples import ALL_EXAMPLES

# Every construct of §3 (it parses; it isn't meant to check).
ALL_CONSTRUCTS: Final = """\
import event_history;
import alerts as a;

export const MAX: Int = 1_000;
const RATE: Float = 0.5;
store points: per User Int = 0;
export store log_lines: List<String> = [];
signal done;
export signal ready;

record Entry { user: String, amount: Int? }

record Wide {
    a: Map<String, List<Int>>,
    b: event_history.Kind,
}

enum Mood { Happy, Sad(reason: String, since: Timestamp) }

function main(trigger: Trigger, mutable amount: Int(-5..=MAX), share: Float(0.0..<1.0)) {
    match trigger {
        Trigger::Command(call) => chat.reply("hi {call.user} {amount:?} {{x}}"),
        Trigger::Called(_) => {}
    }
}

export function helper(e: Entry, xs: List<Int>, mutable n: Int) ~> Int? {
    let mutable total = 0;
    let _ = tts.say('raw \\ text');
    let Mood::Sad(reason, _) = Mood::Sad("x", time.now());
    let typed: Map<String, Int> = [:];
    let pairs = ["a": 1, "b": 2];
    total += n * 2 - -n % 3;
    points[e.user] -= 1;
    a.counter = 1;
    a.counters["k"][0] *= 2;
    for x in xs {
        if x > 3 and not (x == 5 or x != 6) {
            continue;
        } else if let Option::Some(v) = e.amount {
            total = total + v;
        } else {
            break;
        }
    }
    for key, value in pairs {
        log("{key}={value}");
    }
    while total < 10 {
        total /= 1;
    }
    spawn a.show(e.user);
    let copy = Entry { amount: none, ..e };
    let user = e.user;
    let short = Entry { user, amount: 1 };
    let wide = Entry {
        user: "x",
        amount: 2,
    };
    let durations = [1_500ms, 2s, 3m, 1h];
    let casted = as<Float>(total) + parse<Int>("3") ?? 0;
    let range = 0..<10;
    let closed = 1..=n;
    let mapped = xs.map(|x| x * 2).filter(|x| {
        let y = x;
        y > 1
    });
    let name = e?.user ?? "none";
    let item = xs[0];
    let value = { 1 };
    let chosen = match n {
        0 => "zero",
        1 | 2 => "few",
        -3..=-1 => "negative",
        3..<10 => "some",
        _ => "many",
    };
    let worded = match "a" {
        "a" => true,
        'b' => false,
        other => other.is_empty(),
    };
    let flag = match true {
        true => 1,
        false => 2,
    };
    let unit = Mood::Happy;
    let decision = if n > 0 { Decision::Fulfill } else { Decision::Refund("no") };
    let library_variant = event_history.Kind::Follow;
    let library_record = a.Card { title: "t" };
    let nothing = none;
    let negative = -1.25;
    xs.sort();
    e.user.trim();
    helper(e, xs, n);
    if n > 1 {
        return none;
    }
    if n > 2 {
        return;
    }
    match n {
        _ => {}
    };
    Option::Some(total)
}
"""

COMMENTS: Final = """\
// Settings: trigger: command !test.

/* a block comment
   over two lines */
store count: Int = 0;   // trailing

// before the record
record Entry {
    // before a field
    user: String,   // after a field

    amount: Int,
    // at the end of the record
}

enum Mood {
    Happy,   // after a variant
    // before a variant
    Sad,
    // at the end of the enum
}

function main() {
    // first statement
    let x = 1;   // after a let

    // after an empty line
    if x > 0 {
        go(x);
        // end of the then branch
    }
    let y = match x {
        // before an arm
        1 => 2,   // after an arm
        _ => {
            3
            // end of the arm block
        }
        // end of the match
    };
    let z = {
        go(y);

        // before the value
        y   // after the value
    };
    go(/* inside a call */ z);
    // end of main
}

// end of the script
"""


def _parse(source: str) -> ast.Script:
    parsed: Final = parse(source)
    assert parsed.diagnostics == (), parsed.diagnostics
    return parsed.script


def _blocks(source: str) -> BlockJson:
    """The blocks of `source`, through JSON like the editor gets them."""
    return cast(BlockJson, json.loads(json.dumps(script_to_blocks(_parse(source)))))


def _code(workspace: object) -> str:
    generated: Final = blocks_to_code(workspace)
    assert generated.problems == ()
    return generated.code


def _top(workspace: BlockJson) -> list[BlockJson]:
    return cast(list[BlockJson], cast(BlockJson, workspace["blocks"])["blocks"])


def _input(block: BlockJson, name: str) -> BlockJson:
    return cast(BlockJson, cast(BlockJson, cast(BlockJson, block["inputs"])[name])["block"])


def _stack(block: BlockJson, name: str) -> list[BlockJson]:
    result: Final[list[BlockJson]] = []
    current: Optional[BlockJson] = _input(block, name)
    while current is not None:
        result.append(current)
        following = cast(Optional[BlockJson], current.get("next"))
        current = None if following is None else cast(BlockJson, following["block"])
    return result


def _main(workspace: BlockJson) -> BlockJson:
    return next(block for block in _top(workspace) if block["type"] == "v3_main")


def _first_in_body(function: BlockJson) -> BlockJson:
    """The first statement of a body, or its value if it has no statements."""
    inputs: Final = cast(BlockJson, function["inputs"])
    return _input(function, "BODY" if "BODY" in inputs else "BODY_VALUE")


def _comment_texts(source: str) -> list[str]:
    return sorted(trivia.text for token in tokenize(source).tokens for trivia in token.leading_trivia)


# Round trips.


@pytest.mark.parametrize("source", [*ALL_EXAMPLES, ALL_CONSTRUCTS, COMMENTS])
def test_code_to_blocks_to_code_gives_the_canonical_text(source: str) -> None:
    assert _code(_blocks(source)) == print_script(_parse(source))


@pytest.mark.parametrize("source", [*ALL_EXAMPLES, ALL_CONSTRUCTS, COMMENTS])
def test_blocks_to_code_to_blocks_gives_the_same_blocks(source: str) -> None:
    workspace: Final = _blocks(source)
    assert _blocks(_code(workspace)) == workspace


def test_non_canonical_code_comes_back_canonical() -> None:
    source: Final = "function   main( ){let x=1+2 ;go( x ) ;}"
    assert _code(_blocks(source)) == "function main() {\n    let x = 1 + 2;\n    go(x);\n}\n"


def test_comments_survive() -> None:
    code: Final = _code(_blocks(COMMENTS))
    assert _comment_texts(code) == _comment_texts(COMMENTS)
    assert "store count: Int = 0;  // trailing\n" in code
    assert code.endswith("\n// end of the script\n")


def test_an_empty_script_has_no_blocks() -> None:
    assert _blocks("") == {"blocks": {"languageVersion": 0, "blocks": []}}
    assert _code(_blocks("")) == ""


# Shapes.


def test_comments_are_kept_in_the_layout_of_the_next_block() -> None:
    workspace: Final = _blocks(COMMENTS)
    store: Final = _top(workspace)[0]
    assert store["extraState"] == {
        "layout": {
            "before": [
                {"text": "// Settings: trigger: command !test.", "blank": False},
                {"text": "/* a block comment\n   over two lines */", "blank": True},
            ],
            "after": ["// trailing"],
        }
    }
    assert workspace["endComments"] == [{"text": "// end of the script", "blank": True}]
    record: Final = _top(workspace)[1]
    assert cast(BlockJson, record["extraState"])["endComments"] == [
        {"text": "// at the end of the record", "blank": False}
    ]


def test_a_function_body_is_a_stack_with_an_optional_value() -> None:
    function: Final = _top(_blocks("function f(n: Int) ~> Int {\n    go(n);\n    n\n}\n"))[0]
    assert function["fields"] == {"EXPORTED": False, "NAME": "f"}
    assert [block["type"] for block in _stack(function, "PARAMS")] == ["v3_parameter"]
    assert _input(function, "RESULT") == {"type": "v3_type", "fields": {"LIBRARY": "", "NAME": "Int"}}
    call: Final = _input(function, "BODY")
    assert call["type"] == "v3_call"
    assert call["extraState"] == {"argCount": 1, "statement": True}
    assert _input(function, "BODY_VALUE") == {"type": "v3_get", "fields": {"NAME": "n"}}


def test_calls_of_namespaces_and_libraries_are_call_blocks_and_others_are_methods() -> None:
    main: Final = _main(
        _blocks("import lib as l;\n\nfunction main() {\n    chat.send(x);\n    l.go();\n    x.go();\n}\n")
    )
    blocks: Final = _stack(main, "BODY")
    assert [(block["type"], block["fields"]) for block in blocks] == [
        ("v3_call", {"NAMESPACE": "chat", "NAME": "send"}),
        ("v3_call", {"NAMESPACE": "l", "NAME": "go"}),
        ("v3_method", {"NAME": "go", "OPTIONAL": False}),
    ]


def test_decisions_have_their_own_blocks() -> None:
    main: Final = _main(
        _blocks('function main() ~> Decision {\n    if c { Decision::Fulfill } else { Decision::Refund("x") }\n}\n')
    )
    if_block: Final = _input(main, "BODY_VALUE")
    assert _input(if_block, "DO0_VALUE") == {"type": "v3_fulfill"}
    refund: Final = _input(if_block, "ELSE_VALUE")
    assert refund["type"] == "v3_refund"
    assert _input(refund, "REASON") == {"type": "v3_text", "fields": {"TEXT": "x", "RAW": False}}


def test_a_match_on_mains_trigger_is_a_when_triggered_block() -> None:
    source: Final = (
        "function main(t: Trigger) {\n    match t {\n        Trigger::Follow(e) => go(e),\n"
        + "        Trigger::Raid(_) => {}\n    }\n}\n\nfunction other(t: Trigger) {\n    match t {\n"
        + "        Trigger::Follow(e) => go(e),\n        _ => {}\n    }\n}\n"
    )
    workspace: Final = _blocks(source)
    main_match: Final = _first_in_body(_main(workspace))
    assert main_match["type"] == "v3_when_triggered"
    assert main_match["fields"] == {"NAME": "t"}
    assert len(_stack(main_match, "ARMS")) == 2
    other_match: Final = _first_in_body(_top(workspace)[1])
    assert other_match["type"] == "v3_match"


def test_a_match_with_a_wildcard_on_the_trigger_is_an_ordinary_match() -> None:
    source: Final = (
        "function main(t: Trigger) {\n    match t {\n        Trigger::Follow(e) => go(e),\n        _ => {}\n    }\n}\n"
    )
    assert _first_in_body(_main(_blocks(source)))["type"] == "v3_match"


def test_interpolated_strings_are_text_with_values() -> None:
    main: Final = _main(_blocks('function main() {\n    go("a {b} c {d:?}");\n}\n'))
    text: Final = _input(_input(main, "BODY"), "ARG0")
    assert text["type"] == "v3_text_values"
    assert text["extraState"] == {"parts": ["text", "value", "text", "value"]}
    assert text["fields"] == {"PART0": "a ", "DEBUG1": False, "PART2": " c ", "DEBUG3": True}


# Blocks → code.


def _workspace(*blocks: BlockJson) -> BlockJson:
    return {"blocks": {"languageVersion": 0, "blocks": list(blocks)}}


def _function(*statements: BlockJson, value: Optional[BlockJson] = None) -> BlockJson:
    inputs: Final[dict[str, Json]] = {}
    for current, following in zip(statements, statements[1:], strict=False):
        current["next"] = {"block": following}
    if statements:
        inputs["BODY"] = {"block": statements[0]}
    if value is not None:
        inputs["BODY_VALUE"] = {"block": value}
    return {"type": "v3_function", "id": "f", "fields": {"NAME": "f"}, "inputs": inputs}


def _messages(workspace: BlockJson) -> list[tuple[Optional[str], str]]:
    return [(problem.block_id, problem.message) for problem in blocks_to_code(workspace).problems]


def test_an_empty_slot_is_a_problem_and_written_as_underscore() -> None:
    workspace: Final = _workspace(_function({"type": "v3_let", "id": "let", "fields": {"MUTABLE": False}}))
    generated: Final = blocks_to_code(workspace)
    assert generated.code == "function f() {\n    let _ = _;\n}\n"
    assert _messages(workspace) == [("let", "a pattern is missing"), ("let", "a value is missing")]


def test_names_and_numbers_are_checked() -> None:
    let: Final[BlockJson] = {
        "type": "v3_let",
        "id": "let",
        "fields": {"MUTABLE": False},
        "inputs": {
            "TARGET": {"block": {"type": "v3_pattern_binding", "id": "name", "fields": {"NAME": "two words"}}},
            "VALUE": {"block": {"type": "v3_number", "id": "number", "fields": {"NUM": "01", "KIND": "Int"}}},
        },
    }
    assert _messages(_workspace(_function(let))) == [
        ("name", "`two words` isn't a valid name"),
        ("number", "`01` isn't a number"),
    ]


def test_the_float_toggle_writes_a_float() -> None:
    value: Final[BlockJson] = {"type": "v3_number", "fields": {"NUM": "2", "KIND": "Float"}}
    assert _code(_workspace(_function(value=value))) == "function f() {\n    2.0\n}\n"


def test_loose_blocks_beside_the_declarations_are_problems() -> None:
    loose: Final[BlockJson] = {"type": "v3_get", "id": "loose", "fields": {"NAME": "x"}}
    assert _messages(_workspace(loose)) == [
        ("loose", "only declarations can stand on their own: put this block into a function")
    ]


def test_a_value_block_in_a_stack_is_a_problem() -> None:
    value: Final[BlockJson] = {"type": "v3_get", "id": "value", "fields": {"NAME": "x"}}
    assert _messages(_workspace(_function(value))) == [
        ("value", "this value can't stand on its own: use it in a statement")
    ]


def test_raw_blocks_are_parsed_and_printed_canonically() -> None:
    raw_statement: Final[BlockJson] = {"type": "v3_raw_statement", "fields": {"CODE": "let  x=1;go( x );"}}
    raw_value: Final[BlockJson] = {"type": "v3_raw_expression", "fields": {"CODE": "( 1+2 )*3"}}
    raw_declaration: Final[BlockJson] = {"type": "v3_raw_statement", "fields": {"CODE": "const  A :Int=1;"}}
    code: Final = _code(_workspace(raw_declaration, _function(raw_statement, value=raw_value)))
    assert code == "const A: Int = 1;\nfunction f() {\n    let x = 1;\n    go(x);\n    (1 + 2) * 3\n}\n"


def test_raw_code_that_doesnt_parse_is_a_problem() -> None:
    raw: Final[BlockJson] = {"type": "v3_raw_statement", "id": "raw", "fields": {"CODE": "let = ;"}}
    problems: Final = _messages(_workspace(_function(raw)))
    assert len(problems) == 1
    assert problems[0][0] == "raw"


def test_only_variables_stores_and_their_items_can_be_set() -> None:
    set_: Final[BlockJson] = {
        "type": "v3_set",
        "id": "set",
        "fields": {"OP": "="},
        "inputs": {
            "PLACE": {"block": {"type": "v3_number", "id": "place", "fields": {"NUM": "1", "KIND": "Int"}}},
            "VALUE": {"block": {"type": "v3_none"}},
        },
    }
    assert _messages(_workspace(_function(set_))) == [
        ("place", "only a variable, a store or an item of one can be changed")
    ]


# Add missing arms.

_CONTEXT: Final = CheckContext.for_triggers([TriggerKind.COMMAND, TriggerKind.FOLLOW, TriggerKind.RAID])


def _find_match(block: BlockJson) -> Optional[BlockJson]:
    """The first `match` block in `block`, depth first."""
    if block.get("type") in {"v3_match", "v3_when_triggered"}:
        return block
    children: Final = [
        cast(BlockJson, holder["block"]) for holder in cast(dict[str, BlockJson], block.get("inputs", {})).values()
    ]
    following: Final = cast(Optional[BlockJson], block.get("next"))
    if following is not None:
        children.append(cast(BlockJson, following["block"]))
    return next((found for child in children if (found := _find_match(child)) is not None), None)


def _match_block(workspace: BlockJson) -> BlockJson:
    found: Final = _find_match(_main(workspace))
    assert found is not None
    return found


def _with_match_id(workspace: BlockJson) -> BlockJson:
    """`workspace` with the id `m` on the first `match` block in `main`."""
    _match_block(workspace)["id"] = "m"
    return workspace


def _missing(source: str, context: CheckContext = _CONTEXT) -> Optional[list[str]]:
    workspace: Final = _with_match_id(_blocks(source))
    arms: Final = missing_arm_blocks(workspace, "m", context)
    if arms is None:
        return None
    existing: Final = _stack(_match_block(workspace), "ARMS")
    existing[-1]["next"] = {"block": arms[0]}
    for current, following in zip(arms, arms[1:], strict=False):
        current["next"] = {"block": following}
    code: Final = _code(workspace)
    return [line.strip() for line in code.splitlines() if "=>" in line]


def test_missing_arms_of_an_enum_are_added_in_declaration_order() -> None:
    source: Final = (
        "enum Mood { Happy, Sad(reason: String), Calm }\n\nfunction main() {\n    let m = Mood::Calm;\n"
        + "    match m {\n        Mood::Calm => {}\n    }\n}\n"
    )
    assert _missing(source) == ["Mood::Calm => {}", "Mood::Happy => {}", "Mood::Sad(_) => {}"]


def test_missing_arms_of_options_and_bools() -> None:
    option: Final = (
        "function main() {\n    let o: Int? = none;\n    match o {\n        Option::Some(1) => {}\n    }\n}\n"
    )
    assert _missing(option) == ["Option::Some(1) => {}", "Option::Some(_) => {}", "Option::None => {}"]
    flag: Final = "function main() {\n    let b = true;\n    match b {\n        false => {}\n    }\n}\n"
    assert _missing(flag) == ["false => {}", "true => {}"]


def test_missing_arms_of_the_trigger() -> None:
    source: Final = "function main(t: Trigger) {\n    match t {\n        Trigger::Raid(_) => {}\n    }\n}\n"
    assert _missing(source) == ["Trigger::Raid(_) => {}", "Trigger::Command(_) => {}", "Trigger::Follow(_) => {}"]


def test_no_arms_are_missing_after_a_wildcard_or_for_open_types() -> None:
    wildcard: Final = "enum E { A, B }\n\nfunction main() {\n    match E::A {\n        _ => {}\n    }\n}\n"
    workspace: Final = _with_match_id(_blocks(wildcard))
    assert missing_arm_blocks(workspace, "m", _CONTEXT) == []
    number: Final = _with_match_id(_blocks("function main() {\n    match 1 {\n        1 => {}\n    }\n}\n"))
    assert missing_arm_blocks(number, "m", _CONTEXT) == []


def test_missing_arms_need_blocks_that_make_code() -> None:
    workspace: Final = _with_match_id(_blocks("function main() {\n    match x {\n        _ => {}\n    }\n}\n"))
    del cast(BlockJson, _match_block(workspace)["inputs"])["SCRUTINEE"]
    assert missing_arm_blocks(workspace, "m", _CONTEXT) is None
    assert missing_arm_blocks(_blocks("function main() {}\n"), "m", _CONTEXT) is None


# When triggered.


def test_the_when_triggered_block_has_one_arm_per_trigger_kind_in_trigger_order() -> None:
    created: Final = when_triggered_block([TriggerKind.RAID, TriggerKind.COMMAND, TriggerKind.DAEMON])
    assert created is not None
    main: Final[BlockJson] = {
        "type": "v3_main",
        "fields": {"EXPORTED": False},
        "inputs": {"BODY_VALUE": {"block": created}},
    }
    assert _code(_workspace(main)) == (
        "function main() {\n    match trigger {\n        Trigger::Command(_) => {}\n        Trigger::Daemon => {}\n"
        + "        Trigger::Raid(_) => {}\n    }\n}\n"
    )
    assert when_triggered_block([]) is None


def test_when_triggered_arms_follow_the_triggers() -> None:
    source: Final = (
        "function main(trigger: Trigger) {\n    match trigger {\n        Trigger::Follow(e) => go(e),\n"
        + "        // raids\n        Trigger::Raid(e) => go(e),\n    }\n}\n"
    )
    workspace: Final = _blocks(source)
    regenerated: Final = regenerate_when_triggered(
        workspace, [TriggerKind.RAID, TriggerKind.CHEER, TriggerKind.COMMAND]
    )
    assert regenerated.dropped == (DroppedArm("Follow", empty=False),)
    assert regenerated.needs_confirmation
    assert _code(regenerated.workspace) == (
        "function main(trigger: Trigger) {\n    match trigger {\n        Trigger::Command(_) => {}\n"
        + "        Trigger::Cheer(_) => {}\n        // raids\n        Trigger::Raid(e) => go(e),\n    }\n}\n"
    )
    assert _code(workspace) == print_script(_parse(source))  # The workspace itself is unchanged.
    assert regenerate_when_triggered(workspace, []).workspace == workspace


def test_removing_only_empty_arms_needs_no_confirmation() -> None:
    source: Final = (
        "function main(trigger: Trigger) {\n    match trigger {\n        Trigger::Follow(e) => {}\n"
        + "        Trigger::Raid(_) => go(),\n        // comment only\n        Trigger::Cheer(_) => {}\n    }\n}\n"
    )
    without_follow: Final = regenerate_when_triggered(_blocks(source), [TriggerKind.RAID, TriggerKind.CHEER])
    assert without_follow.dropped == (DroppedArm("Follow", empty=True),)
    assert not without_follow.needs_confirmation
    only_raid: Final = regenerate_when_triggered(_blocks(source), [TriggerKind.RAID])
    assert only_raid.dropped == (DroppedArm("Follow", empty=True), DroppedArm("Cheer", empty=False))
    assert only_raid.needs_confirmation
    unchanged: Final = regenerate_when_triggered(
        _blocks(source), [TriggerKind.FOLLOW, TriggerKind.RAID, TriggerKind.CHEER]
    )
    assert unchanged.dropped == ()


# Calls.


def test_trailing_empty_argument_slots_are_left_out() -> None:
    call: Final[BlockJson] = {
        "type": "v3_call",
        "fields": {"NAMESPACE": "overlay", "NAME": "show"},
        "extraState": {"argCount": 4, "statement": True},
        "inputs": {"ARG0": {"block": {"type": "v3_text", "fields": {"TEXT": "alert", "RAW": False}}}},
    }
    assert _code(_workspace(_function(call))) == 'function f() {\n    overlay.show("alert");\n}\n'
    del cast(BlockJson, call["inputs"])["ARG0"]
    cast(BlockJson, call["inputs"])["ARG1"] = {"block": {"type": "v3_text", "fields": {"TEXT": "x", "RAW": False}}}
    assert _messages(_workspace(_function(call))) == [(None, "a value is missing")]


# Palette and toolbox.


def _palette(kinds: list[TriggerKind], source: str = "", *, may_control_obs: bool = False) -> BlockJson:
    context: Final = CheckContext.for_triggers(kinds, may_control_obs=may_control_obs)
    return cast(BlockJson, json.loads(json.dumps(palette(_parse(source), context))))


def _categories(found: BlockJson) -> dict[str, list[BlockJson]]:
    toolbox_: Final = cast(BlockJson, found["toolbox"])
    return {
        cast(str, category["name"]): cast(list[BlockJson], category["contents"])[1:]
        for category in cast(list[BlockJson], toolbox_["contents"])
    }


def _offered_calls(found: BlockJson) -> set[str]:
    calls: Final[set[str]] = set()
    for contents in _categories(found).values():
        for entry in contents:
            if entry["type"] == "v3_call":
                fields = cast(BlockJson, entry["fields"])
                calls.add(f"{fields['NAMESPACE']}.{fields['NAME']}".lstrip("."))
    return calls


def test_the_toolbox_offers_what_every_trigger_kind_allows() -> None:
    command: Final = _offered_calls(_palette([TriggerKind.COMMAND]))
    assert {"chat.reply", "tts.say", "chat.send", "log", "time.wait"} <= command
    assert "text.review" not in command
    reward: Final = _offered_calls(_palette([TriggerKind.REWARD]))
    assert "text.review" in reward
    assert "chat.reply" not in reward
    mixed: Final = _offered_calls(_palette([TriggerKind.COMMAND, TriggerKind.FOLLOW]))
    assert "chat.reply" not in mixed
    assert "tts.say" in mixed
    daemon: Final = _offered_calls(_palette([TriggerKind.DAEMON]))
    assert "tts.say" not in daemon


def test_a_library_gets_everything_but_review_and_no_triggers() -> None:
    library: Final = _palette([])
    calls: Final = _offered_calls(library)
    assert {"chat.reply", "tts.say"} <= calls
    assert "text.review" not in calls
    categories: Final = _categories(library)
    assert "Triggers" not in categories
    assert all(block["type"] != "v3_main" for block in categories["Declarations"])
    assert library["trigger"] is None


def _types(entries: list[BlockJson]) -> set[str]:
    return {cast(str, entry["type"]) for entry in entries}


def test_the_toolbox_has_the_type_picker_rows_and_patterns() -> None:
    # PR 22: the blocks of the type picker, the declarations' rows and the pattern family (§8.2) are in the toolbox,
    # and each of them reads back as what it stands for.
    command: Final = _categories(_palette([TriggerKind.COMMAND]))
    declarations: Final = _types(command["Declarations"])
    assert {
        "v3_parameter",
        "v3_field_declaration",
        "v3_variant_declaration",
        "v3_type",
        "v3_type_optional",
    } <= declarations
    assert "v3_type_bounded" in declarations
    assert "v3_type_bounded" not in _types(_categories(_palette([]))["Declarations"])
    logic: Final = _types(command["Logic"])
    assert {
        "v3_arm",
        "v3_let_condition",
        "v3_block",
        "v3_pattern_wildcard",
        "v3_pattern_binding",
        "v3_pattern_variant",
        "v3_pattern_int",
        "v3_pattern_range",
        "v3_pattern_text",
        "v3_pattern_bool",
        "v3_pattern_alternative",
    } <= logic
    assert "v3_as" in _types(command["Math"])
    assert "v3_parse" in _types(command["Text"])
    assert "v3_variant" in _types(command["Records & enums"])
    map_type: Final = next(
        entry
        for entry in command["Declarations"]
        if entry["type"] == "v3_type" and cast(BlockJson, entry["fields"])["NAME"] == "Map"
    )
    const: Final = {
        "type": "v3_const",
        "fields": {"NAME": "M", "EXPORTED": False},
        "inputs": {
            "TYPE": {"block": {key: value for key, value in map_type.items() if key != "kind"}},
            "VALUE": {"block": {"type": "v3_map", "extraState": {"itemCount": 0}}},
        },
    }
    assert blocks_to_code({"blocks": {"blocks": [const]}}).code == "const M: Map<String, Int> = [:];\n"


def test_planned_built_ins_are_described_but_not_offered() -> None:
    found: Final = _palette([TriggerKind.COMMAND], may_control_obs=True)
    functions: Final = {
        f"{function['namespace']}.{function['name']}": function
        for function in cast(list[BlockJson], found["functions"])
    }
    assert functions["stream.summary"]["offered"] is False
    assert functions["obs.scene"]["offered"] is False
    assert functions["chat.send"]["offered"] is True
    assert "stream.summary" not in _offered_calls(found)
    assert functions["overlay.show"]["parameters"] == [
        {"name": "template", "type": "Template", "default": None, "mode": "value"},
        {"name": "text", "type": "String", "default": '""', "mode": "value"},
        {"name": "animation", "type": "Animation?", "default": "none", "mode": "value"},
        {"name": "layer", "type": "Layer?", "default": "none", "mode": "value"},
    ]


def test_the_overlay_category_offers_show_texts() -> None:
    overlay: Final = _categories(_palette([TriggerKind.FOLLOW]))["Overlay"]
    calls: Final = [
        (cast(BlockJson, entry["fields"])["NAME"], cast(BlockJson, entry["extraState"])["argCount"])
        for entry in overlay
        if entry["type"] == "v3_call"
    ]
    assert calls[:2] == [("show", 4), ("show_texts", 4)]
    source: Final = 'function f() {\n    overlay.show_texts("card", ["title": "Hi"]);\n}\n'
    assert _code(_blocks(source)) == source


def test_obs_needs_the_script_setting() -> None:
    scene: Final = dataclasses.replace(NAMESPACE_FUNCTIONS["obs"]["scene"], status=Status.AVAILABLE)
    kinds: Final = frozenset({TriggerKind.COMMAND})
    assert not offered(scene, kinds, may_control_obs=False)
    assert offered(scene, kinds, may_control_obs=True)


def test_the_triggers_category_holds_when_triggered_payload_fields_and_decisions() -> None:
    reward: Final = _categories(_palette([TriggerKind.REWARD]))
    triggers: Final = reward["Triggers"]
    assert triggers[0]["type"] == "v3_when_triggered"
    fields: Final = [
        (cast(BlockJson, _input(entry, "TARGET")["fields"])["NAME"], cast(BlockJson, entry["fields"])["FIELD"])
        for entry in triggers
        if entry["type"] == "v3_field"
    ]
    assert ("redemption", "input") in fields
    assert [entry["type"] for entry in triggers[-2:]] == ["v3_fulfill", "v3_refund"]
    main: Final = next(entry for entry in reward["Declarations"] if entry["type"] == "v3_main")
    assert _input(main, "RESULT") == {"type": "v3_type", "fields": {"LIBRARY": "", "NAME": "Decision"}}
    events: Final = _categories(_palette([TriggerKind.FOLLOW, TriggerKind.CHEER]))["Triggers"]
    event_fields: Final = [cast(BlockJson, entry["fields"])["FIELD"] for entry in events if entry["type"] == "v3_field"]
    assert event_fields.count("user") == 1  # Shared fields are offered once.
    assert "bits" in event_fields


def test_the_palette_includes_the_scripts_own_declarations() -> None:
    source: Final = (
        "record Entry { user: String, amount: Int }\nenum Mood { Happy, Sad(reason: String) }\n"
        + "const LIMIT: Int = 3;\nstore points: per User Int = 0;\nsignal done;\n\n"
        + "function main() {}\n\nfunction score(e: Entry, mutable bonus: Int?) ~> Int {\n    e.amount\n}\n"
    )
    found: Final = _palette([TriggerKind.COMMAND], source)
    declarations: Final = cast(BlockJson, found["declarations"])
    assert declarations["functions"] == [
        {
            "name": "score",
            "exported": False,
            "parameters": [
                {"name": "e", "type": "Entry", "mutable": False},
                {"name": "bonus", "type": "Int?", "mutable": True},
            ],
            "result": "Int",
        }
    ]
    assert declarations["stores"] == [{"name": "points", "exported": False, "type": "Int", "perUser": True}]
    types: Final = cast(BlockJson, found["types"])
    assert {"Entry", "Mood", "Trigger", "List", "User", "Decision"} <= set(cast(list[str], types["names"]))
    categories: Final = _categories(found)
    records: Final = categories["Records & enums"]
    assert {
        "type": "v3_variant",
        "kind": "block",
        "fields": {"LIBRARY": "", "ENUM": "Mood", "VARIANT": "Sad"},
        "extraState": {"argCount": 1},
    } in records
    assert any(entry["type"] == "v3_record_value" for entry in records)
    assert {"kind": "block", "type": "v3_get", "fields": {"NAME": "LIMIT"}} in categories["Variables"]
    assert any(entry["type"] == "v3_item_at" for entry in categories["Variables"])
    assert {"kind": "block", "type": "v3_get", "fields": {"NAME": "done"}} in categories["Signals"]
    functions: Final = categories["Functions"]
    assert functions[0] == {
        "kind": "block",
        "type": "v3_call",
        "fields": {"NAMESPACE": "", "NAME": "score"},
        "extraState": {"argCount": 2},
    }
    assert all(entry["type"] != "v3_main" for entry in categories["Declarations"])  # `main` exists already.


def test_the_toolbox_categories_follow_the_spec_order() -> None:
    names: Final = list(_categories(_palette([TriggerKind.COMMAND])))
    assert names[:12] == [
        "Declarations",
        "Logic",
        "Loops",
        "Variables",
        "Math",
        "Text",
        "Lists",
        "Maps",
        "Records & enums",
        "Options",
        "Time",
        "Triggers",
    ]
    assert names[-2:] == ["Functions", "Code"]


# Endpoints (unrouted until PR 16: tested on an app of their own).


@pytest.fixture
def client() -> TestClient:
    app: Final = FastAPI()
    app.include_router(v3_router)
    app.dependency_overrides[get_app_state] = lambda: None  # Only scripts with imports need it.
    return TestClient(app)


def test_endpoint_from_code_and_to_code(client: TestClient) -> None:
    opened: Final = client.post("/scripts/v3/blocks/from-code", json={"source": "function main( ) {go( 1 );}"})
    assert opened.status_code == 200
    workspace: Final = opened.json()["workspace"]
    generated: Final = client.post("/scripts/v3/blocks/to-code", json={"workspace": workspace})
    assert generated.json() == {"code": "function main() {\n    go(1);\n}\n", "problems": []}
    broken: Final = client.post("/scripts/v3/blocks/from-code", json={"source": "function main( {"})
    assert broken.status_code == 422
    assert broken.json()["diagnostics"][0]["line"] == 1
    assert client.post("/scripts/v3/blocks/to-code", content=b"not json").status_code == 400


def test_endpoint_palette(client: TestClient) -> None:
    found: Final = client.post("/scripts/v3/blocks/palette", json={"source": "", "triggers": ["reward"]})
    assert found.status_code == 200
    assert found.json()["triggers"] == ["reward"]
    assert client.post("/scripts/v3/blocks/palette", json={"triggers": ["nope"]}).status_code == 400


def test_endpoint_missing_arms(client: TestClient) -> None:
    source: Final = "function main(t: Trigger) {\n    match t {\n        Trigger::Raid(_) => {}\n    }\n}\n"
    workspace: Final = _with_match_id(_blocks(source))
    found: Final = client.post(
        "/scripts/v3/blocks/missing-arms",
        json={"workspace": workspace, "blockId": "m", "triggers": ["follow", "raid"]},
    )
    assert found.status_code == 200
    assert len(found.json()["arms"]) == 1
    unknown: Final = client.post(
        "/scripts/v3/blocks/missing-arms", json={"workspace": workspace, "blockId": "x", "triggers": ["raid"]}
    )
    assert unknown.status_code == 422


def test_endpoint_when_triggered(client: TestClient) -> None:
    source: Final = (
        "function main(trigger: Trigger) {\n    match trigger {\n        Trigger::Follow(e) => go(e),\n"
        + "        Trigger::Raid(_) => {}\n    }\n}\n"
    )
    found: Final = client.post(
        "/scripts/v3/blocks/when-triggered", json={"workspace": _blocks(source), "triggers": ["raid"]}
    ).json()
    assert found["dropped"] == [{"variant": "Follow", "empty": False}]
    assert found["needsConfirmation"] is True
    assert _code(found["workspace"]) == (
        "function main(trigger: Trigger) {\n    match trigger {\n        Trigger::Raid(_) => {}\n    }\n}\n"
    )
