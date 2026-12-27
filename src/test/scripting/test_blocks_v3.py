"""Tests of the block editor's server side (spec §8; implementation plan PR 21).

Code → blocks → code gives the canonical text of every example of the spec and of every construct, comments included;
blocks → code → blocks gives the same blocks. Then the shapes the frontend relies on, the problems of blocks that don't
make code, and the "add missing arms" and "when triggered" logic.
"""

import json
from typing import Final
from typing import Optional
from typing import cast

import pytest

from chatbot2k.scripting import ast
from chatbot2k.scripting.blocks.arms import missing_arm_blocks
from chatbot2k.scripting.blocks.arms import regenerate_when_triggered
from chatbot2k.scripting.blocks.arms import when_triggered_block
from chatbot2k.scripting.blocks.from_blocks import blocks_to_code
from chatbot2k.scripting.blocks.model import BlockJson
from chatbot2k.scripting.blocks.model import Json
from chatbot2k.scripting.blocks.to_blocks import script_to_blocks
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
    assert _code(regenerated) == (
        "function main(trigger: Trigger) {\n    match trigger {\n        Trigger::Command(_) => {}\n"
        + "        Trigger::Cheer(_) => {}\n        // raids\n        Trigger::Raid(e) => go(e),\n    }\n}\n"
    )
    assert _code(workspace) == print_script(_parse(source))  # The workspace itself is unchanged.
    assert regenerate_when_triggered(workspace, []) == workspace
