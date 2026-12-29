"""The migration converter (spec §9.2, §9.3, §9.4), on synthetic scripts: one test per row of §9.2's table, and every
converted fixture compiles with the new checker. No production data."""

from typing import Final

import pytest

from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.migration.converter import convert_script
from chatbot2k.scripting.migration.converter import convert_scripts
from chatbot2k.scripting.migration.converter import script_names
from chatbot2k.scripting.migration.dry_run import check
from chatbot2k.scripting.migration.model import Conversion
from chatbot2k.scripting.migration.model import LegacyScript
from chatbot2k.scripting.migration.model import LegacyStore
from chatbot2k.scripting.migration.model import LegacyTrigger

COMMAND: Final = (LegacyTrigger("command", "test"),)
REWARD: Final = (LegacyTrigger("reward"),)
FOLLOW: Final = (LegacyTrigger("event", "follow"),)
# Until PR 18 (#524) the checker refuses `scripts.<name>(…)`; afterwards these fixtures compile.
SCRIPT_CALLS_UNSUPPORTED: Final = "calls of scripts aren't supported yet"


def _legacy(source: str, triggers: tuple[LegacyTrigger, ...] = COMMAND, **kwargs: object) -> LegacyScript:
    name = kwargs.pop("name", "!test")
    stores = kwargs.pop("stores", ())
    return LegacyScript(name=str(name), source=source, triggers=triggers, stores=stores)  # type: ignore[arg-type]


def convert(source: str, triggers: tuple[LegacyTrigger, ...] = COMMAND, **kwargs: object) -> Conversion:
    return convert_script(_legacy(source, triggers, **kwargs))


def body(conversion: Conversion) -> str:
    """The converted source without indentation, one statement per line."""
    return "\n".join(line.strip() for line in conversion.source.splitlines())


def notes(conversion: Conversion) -> str:
    return "\n".join(note.message for note in conversion.notes)


def assert_compiles(conversion: Conversion) -> None:
    assert conversion.error is None
    assert check(conversion, conversion.source) == (), conversion.source


# --- §9.2, row by row ---


def test_statements_at_the_top_level_become_main() -> None:
    conversion: Final = convert("chat_send('hi');\n")
    assert conversion.source == 'function main() {\n    chat.send("hi");\n}\n'
    assert_compiles(conversion)


def test_the_trigger_parameter_only_when_the_body_needs_it() -> None:
    without: Final = convert("chat_send('hi');\n", REWARD + ())
    assert "function main() ~> Decision {" in without.source
    with_redemption: Final = convert("PRINT redeem_user();\nredeem_fulfill();\n", REWARD)
    assert "function main(trigger: Trigger) ~> Decision {" in with_redemption.source
    assert_compiles(with_redemption)


def test_params_become_string_parameters_with_a_note() -> None:
    conversion: Final = convert("PARAMS who, amount;\nPRINT who + ' gets ' + #$amount;\n")
    assert "function main(who: String, amount: String) {" in conversion.source
    assert "consider a stronger type" in notes(conversion)
    assert_compiles(conversion)


def test_permission_becomes_the_setting() -> None:
    conversion: Final = convert("PERMISSION moderator;\nchat_send('hi');\n")
    assert conversion.settings.permission == "moderator"
    assert "PERMISSION" not in conversion.source
    assert_compiles(conversion)


def test_stores_get_their_type_from_value_and_use() -> None:
    whole: Final = convert("STORE count = 0;\ncount = count + 1;\n")
    assert "store count: Int = 0;" in whole.source
    assert "are all whole: its type is `Int`" in notes(whole)
    assigned: Final = convert("STORE level = 0;\nlevel = level + 0.5;\n")
    assert "store level: Float = 0.0;" in assigned.source
    stored: Final = convert(
        "STORE level = 0;\nlevel = level + 1;\n",
        stores=(LegacyStore(name="level", value_json='{"kind": "number", "value": 2.5}'),),
    )
    assert "store level: Float = 0.0;" in stored.source
    assert "aren't all whole" in notes(stored)
    for conversion in (whole, assigned, stored):
        assert_compiles(conversion)


def test_let_becomes_mutable_only_if_assigned_later() -> None:
    conversion: Final = convert("LET a = 1;\nLET b = 2;\nb = b + a;\nPRINT #b;\n")
    assert "let a = 1;" in body(conversion)
    assert "let mutable b = 2;" in body(conversion)
    assert_compiles(conversion)


def test_an_assigned_parameter_becomes_mutable() -> None:
    conversion: Final = convert("PARAMS name;\nname = upper(name);\nPRINT name;\n")
    assert "function main(mutable name: String) {" in conversion.source
    assert_compiles(conversion)


def test_print_in_a_command_script_is_collected() -> None:
    conversion: Final = convert("LET i = 0;\nWHILE i < 3 {\n  PRINT #i;\n  i = i + 1;\n}\nPRINT '!';\n")
    lines: Final = body(conversion)
    assert 'let mutable reply = "";' in lines
    assert 'reply = reply + "{i}";' in lines
    assert 'reply = reply + "!";' in lines
    assert 'if reply != "" {\nchat.reply(reply);\n}' in lines
    assert "`PRINT` inside a loop or branch" in notes(conversion)
    assert_compiles(conversion)


def test_a_single_print_at_the_end_replies_directly() -> None:
    conversion: Final = convert("LET n = 2;\nPRINT 'n = ' + #n;\n")
    assert 'chat.reply("n = {n}");' in body(conversion)
    assert "reply" not in body(conversion).replace("chat.reply", "")
    assert not any("PRINT" in note.message for note in conversion.notes)
    assert_compiles(conversion)


def test_print_in_reward_and_event_scripts_becomes_log() -> None:
    reward: Final = convert("PRINT 'redeemed';\nredeem_fulfill();\n", REWARD)
    assert 'log("redeemed");' in body(reward)
    event: Final = convert("PRINT 'followed';\n", FOLLOW)
    assert 'log("followed");' in body(event)
    for conversion in (reward, event):
        assert_compiles(conversion)


def test_print_in_a_called_script_always_has_a_note() -> None:
    conversions: Final = convert_scripts(
        [
            _legacy("PRINT 'helping';\n", (), name="helper"),
            _legacy("'helper'();\n", COMMAND, name="!caller"),
        ]
    )
    helper: Final = conversions[0]
    assert helper.settings.kinds == (TriggerKind.CALLED,)
    assert 'log("helping");' in body(helper)
    assert "a calling script used this output" in notes(helper)
    assert_compiles(helper)


def test_numbers_are_int_unless_a_value_is_not_whole() -> None:
    conversion: Final = convert("LET a = 3;\nLET b = a * 2;\nLET c = b + 0.5;\nPRINT #c;\n")
    lines: Final = body(conversion)
    assert "let a = 3;" in lines
    assert "let b = a * 2;" in lines
    assert "let c = as<Float>(b) + 0.5;" in lines
    assert "mixed here" in notes(conversion)
    assert_compiles(conversion)


def test_division_becomes_float_division_with_a_note() -> None:
    conversion: Final = convert("LET a = 7;\nLET b = 2;\nLET q = a / b;\nLET f = floor(a / b);\nPRINT #q + #f;\n")
    lines: Final = body(conversion)
    assert "let q = as<Float>(a) / as<Float>(b);" in lines
    assert "let f = a / b;" in lines  # Floored anyway: the new whole-number division.
    assert "`/` divides decimal numbers" in notes(conversion)
    assert_compiles(conversion)


def test_strings_become_double_quoted_and_chains_interpolate() -> None:
    conversion: Final = convert("LET n = 3;\nPRINT 'a {b} \"c\" ' + #n + ' it\\'s';\n")
    assert 'chat.reply("a {{b}} \\"c\\" {n} it\'s");' in body(conversion)
    plain: Final = convert("PARAMS a, b;\nPRINT a + b;\n")
    assert "chat.reply(a + b);" in body(plain)
    for result in (conversion, plain):
        assert_compiles(result)


def test_to_number_becomes_parse_with_a_note() -> None:
    conversion: Final = convert("PARAMS amount;\nLET n = $amount + 1;\nPRINT #n;\n")
    assert "let n = parse<Int>(amount).unwrap() + 1;" in body(conversion)
    assert "consider a typed command parameter" in notes(conversion)
    assert_compiles(conversion)


def test_to_string_becomes_interpolation() -> None:
    conversion: Final = convert("LET n = 3;\nLET s = #n;\nLET t = #true;\nPRINT s + t;\n")
    assert 'let s = "{n}";' in body(conversion)
    assert 'let t = "{true}";' in body(conversion)
    assert_compiles(conversion)


def test_to_bool_becomes_parse_or_a_comparison() -> None:
    conversion: Final = convert("PARAMS flag;\nLET a = ?flag;\nLET b = ?5;\nIF a and b { PRINT 'yes'; }\n")
    assert "let a = parse<Bool>(flag).unwrap();" in body(conversion)
    assert "let b = 5 != 0;" in body(conversion)
    assert_compiles(conversion)


def test_the_ternary_operator_becomes_an_if_expression() -> None:
    conversion: Final = convert("LET n = 3;\nPRINT n > 2 ? 'big' : 'small';\n")
    assert 'chat.reply(if n > 2 { "big" } else { "small" });' in body(conversion)
    assert_compiles(conversion)


def test_comprehension_fold_sort_split_and_join_become_methods() -> None:
    source: Final = (
        "PARAMS text;\n"
        + "LET words = split(text, ',');\n"
        + "LET long = for words as w if length(w) > 2 yeet upper(w);\n"
        + "LET total = fold words as 0, sum, w with sum + length(w);\n"
        + "LET by_length = sort(long; a, b yeet length(a) < length(b));\n"
        + "LET numbers = sort([3, 1, 2]);\n"
        + "PRINT join(by_length, ' ') + #total + #numbers[0];\n"
    )
    conversion: Final = convert(source)
    lines: Final = body(conversion)
    assert 'let words = text_value.split(",");' in lines
    assert "let long = words.filter(|w| w.length() > 2).map(|w| w.upper());" in lines
    assert "let total = words.fold(0, |sum, w| sum + w.length());" in lines
    assert "let by_length = long.sort_by(|a, b| a.length() < b.length());" in lines
    assert "let numbers = [3, 1, 2].sort();" in lines
    assert 'chat.reply("{by_length.join(" ")}{total}{numbers[0]}");' in lines
    assert_compiles(conversion)


def test_descending_literal_ranges_are_reversed_and_others_get_a_note() -> None:
    conversion: Final = convert("PARAMS n;\nLET down = 5 ..= 1;\nLET up = 1 ..< $n;\nPRINT #down[0] + #up[0];\n")
    lines: Final = body(conversion)
    assert "let down = (1..=5).rev();" in lines
    assert "let up = (1..<parse<Int>(n).unwrap()).to_list();" in lines
    assert "is empty now if its start is greater than its end" in notes(conversion)
    assert_compiles(conversion)


def test_blocks_become_lowercase() -> None:
    source: Final = (
        "LET i = 0;\nWHILE true {\n  i = i + 1;\n"
        + "  IF i > 5 { BREAK; } ELSE IF i == 2 { CONTINUE; } ELSE { chat_send('x'); }\n}\n"
    )
    conversion: Final = convert(source)
    lines: Final = body(conversion)
    assert "while true {" in lines
    assert "if i > 5 {\nbreak;\n} else if i == 2 {\ncontinue;\n} else {" in lines
    assert_compiles(conversion)


def test_precedence_gets_the_parentheses_the_new_levels_need() -> None:
    conversion: Final = convert("LET a = (1 + 2) * 3;\nLET b = 1 + 2 * 3;\nLET c = not (a == b);\nIF c { PRINT #a; }\n")
    lines: Final = body(conversion)
    assert "let a = (1 + 2) * 3;" in lines
    assert "let b = 1 + 2 * 3;" in lines
    assert "let c = not (a == b);" in lines
    assert_compiles(conversion)


def test_every_form_of_a_built_in_call_becomes_the_new_form() -> None:
    source: Final = (
        "PARAMS s;\n"
        + "LET a = length(s);\n"  # Bare.
        + "LET b = 'upper'(s);\n"  # Quoted (v1), returned text before.
        + "chat_send(s);\n"  # Flat.
        + "chat.send(lower(s));\n"  # Namespaced.
        + "LET c = substring(s, 1, 3) + replace(s, 'a', 'b') + trim(s);\n"
        + "LET d = abs(-2) + pow(2, 3) + max(1, a) + round(2.5) + ceil(1.2);\n"
        + "LET e = contains(s, 'x') and starts_with(s, 'a') and ends_with(s, 'z');\n"
        + "LET f = sqrt(2) + random(1, 6);\n"
        + "LET g = timestamp() + floor(random(1, 7));\n"
        + "LET h = date('%H:%M') + text_clean(s);\n"
        + "PRINT b + c + #d + #e + #f + #g + h;\n"
    )
    conversion: Final = convert(source)
    lines: Final = body(conversion)
    assert "let a = s.length();" in lines
    assert "let b = s.upper();" in lines
    assert "chat.send(s);" in lines
    assert "chat.send(s.lower());" in lines
    assert 'let c = s.substring(1, 3) + s.replace("a", "b") + s.trim();' in lines
    assert "let d = (-2).abs() + 2.pow(3) + 1.max(a) + 2.5.round() + 1.2.ceil();" in lines
    assert 'let e = s.contains("x") and s.starts_with("a") and s.ends_with("z");' in lines
    assert "let f = 2.0.sqrt() + random.float(1.0, 6.0);" in lines
    assert "let g = time.now().unix() + random.int(1, 6);" in lines
    assert 'let h = time.now().format("%H:%M") + text.clean(s);' in lines
    assert_compiles(conversion)


def test_outcome_strings_become_enums() -> None:
    source: Final = (
        "LET result = tts_say(redeem_input(), 'de');\n"
        + "IF result == 'played' { redeem_fulfill(); } ELSE { redeem_refund('TTS: ' + result); }\n"
    )
    conversion: Final = convert(source, REWARD)
    lines: Final = body(conversion)
    assert "let result = tts.say(redemption.input, Language::De);" in lines
    assert "if result == TtsResult::Played {" in lines
    assert 'TtsResult::Played => "played",' in lines  # Turned back into text where text is needed.
    assert "A `TtsResult` is turned back into the old text" in notes(conversion)
    computed: Final = convert("PARAMS s;\nLET r = discord_send('general', s);\nIF r == s { PRINT 'same'; }\n")
    assert 'let r = discord.send("general", s);' in body(computed)
    assert 'DiscordResult::UnknownChannel => "unknown_channel",' in body(computed)
    for result in (conversion, computed):
        assert_compiles(result)


def test_event_functions_of_several_kinds_become_a_match() -> None:
    triggers: Final = (LegacyTrigger("event", "cheer"), LegacyTrigger("event", "raid"))
    source: Final = (
        "PRINT event_user() + ' ' + event_type() + ' ' + event_field('bits') + ' ' + event_field('amount');\n"
    )
    conversion: Final = convert(source, triggers)
    lines: Final = body(conversion)
    assert "function main(trigger: Trigger) {" in lines
    assert 'Trigger::Cheer(event) => event.user?.name ?? "",' in lines
    assert "Trigger::Raid(event) => event.user.name," in lines
    assert "Trigger::Raid(_) => 0," in lines  # Raids have no bits.
    assert "Trigger::Raid(event) => event.viewers," in lines
    assert "doesn't exist for raid" in notes(conversion)
    assert_compiles(conversion)


def test_event_functions_of_one_kind_read_the_payload() -> None:
    conversion: Final = convert("PRINT event_user() + ' at ' + event_field('timestamp');\n", FOLLOW)
    lines: Final = body(conversion)
    assert "let Trigger::Follow(event) = trigger;" in lines
    assert 'log("{event.user.name} at {event.time.unix()}");' in lines
    assert_compiles(conversion)


def test_redeem_functions_read_the_redemption() -> None:
    source: Final = (
        "PRINT redeem_user() + redeem_user_login() + redeem_input_raw() + redeem_reward() + #redeem_cost();\n"
        + "redeem_fulfill();\n"
    )
    conversion: Final = convert(source, REWARD)
    lines: Final = body(conversion)
    assert "let Trigger::Reward(redemption) = trigger;" in lines
    assert (
        'log("{redemption.user.name}{redemption.user.login}{redemption.input_raw}{redemption.reward}'
        + '{redemption.cost}");'
    ) in lines
    assert_compiles(conversion)


def test_decisions_that_end_their_path_are_returned() -> None:
    source: Final = "IF redeem_cost() > 100 { redeem_refund('too much'); } ELSE { tts_say('ok'); redeem_fulfill(); }\n"
    conversion: Final = convert(source, REWARD)
    lines: Final = body(conversion)
    assert 'if redemption.cost > 100 { Decision::Refund("too much") } else {' in lines
    assert 'let _ = tts.say("ok");\nDecision::Fulfill\n}' in lines
    assert "decided early" not in notes(conversion)
    assert_compiles(conversion)


def test_a_decision_followed_by_code_is_kept_in_a_variable() -> None:
    early: Final = convert("redeem_fulfill();\nchat_send('thanks');\n", REWARD)
    assert 'let decision = Decision::Fulfill;\nchat.send("thanks");\ndecision\n}' in body(early)
    assert "decided early and kept running" in notes(early)
    nested: Final = convert(
        "IF redeem_cost() > 5 { redeem_refund('no'); chat_send('x'); } ELSE { redeem_fulfill(); }\n", REWARD
    )
    lines: Final = body(nested)
    assert "let mutable decision = Decision::Refund(" in lines
    assert 'decision = Decision::Refund("no");' in lines
    assert "decision = Decision::Fulfill;" in lines
    for result in (early, nested):
        assert_compiles(result)


def test_a_reward_script_without_a_decision_refunds_as_before() -> None:
    conversion: Final = convert("chat_send('hi');\n", REWARD)
    assert 'Decision::Refund("The script didn\'t fulfill or refund the redemption.")\n}' in body(conversion)
    assert "never decides" in notes(conversion)
    assert_compiles(conversion)


def test_trigger_comparisons_become_a_match() -> None:
    triggers: Final = (LegacyTrigger("command", "x"), LegacyTrigger("event", "follow"))
    conversion: Final = convert("IF trigger() == 'command' { chat_send('by command'); }\n", triggers)
    lines: Final = body(conversion)
    assert "let trigger_kind = match trigger {" in lines
    assert 'Trigger::Command(_) => "command",' in lines
    assert 'Trigger::Follow(_) => "event:follow",' in lines
    assert 'if trigger_kind == "command" {' in lines
    assert_compiles(conversion)


def test_invalid_names_are_renamed_and_listed() -> None:
    source: Final = "LET text = 'a';\nLET match = 'b';\nLET camelCase = 'c';\nPRINT text + match + camelCase;\n"
    conversion: Final = convert(source)
    lines: Final = body(conversion)
    assert 'let text_value = "a";' in lines
    assert 'let match_value = "b";' in lines
    assert 'let camel_case = "c";' in lines
    assert "`camelCase` isn't a valid name any more: renamed to `camel_case`." in notes(conversion)
    assert set(conversion.renames) == {("camelCase", "camel_case"), ("match", "match_value"), ("text", "text_value")}
    assert_compiles(conversion)


def test_variables_of_sibling_blocks_stay_separate() -> None:
    source: Final = "IF true { LET x = 1; PRINT #x; } ELSE { LET x = 'a'; PRINT x; }\nLET x = 2.5;\nPRINT #x;\n"
    conversion: Final = convert(source)
    lines: Final = body(conversion)
    assert "let x = 1;" in lines
    assert 'let x = "a";' in lines
    assert "let x = 2.5;" in lines
    assert_compiles(conversion)


def test_script_calls_become_scripts_calls_and_the_callee_gets_the_trigger() -> None:
    conversions: Final = convert_scripts(
        [
            # The old engine saved names without `!` and called `'!Greet-User'()` as `greet-user`.
            _legacy("PARAMS who;\nPRINT 'Hi ' + who;\n", COMMAND, name="greet-user"),
            _legacy("'!greet-user'('you');\nLET r = 'Greet-User'(#5);\nPRINT 'got ' + r;\n", COMMAND, name="caller"),
        ]
    )
    greet, caller = conversions
    assert greet.new_name == "greet_user"
    assert greet.settings.kinds == (TriggerKind.COMMAND, TriggerKind.CALLED)
    lines: Final = body(caller)
    assert 'let _ = scripts.greet_user("you");' in lines
    assert 'let r = scripts.greet_user("5");' in lines
    assert "returns a `RunResult` now" in notes(caller)
    assert "with `chat.send`" in notes(greet)
    assert_compiles(greet)
    assert all(d.message == SCRIPT_CALLS_UNSUPPORTED for d in check(caller, caller.source))


def test_dynamic_calls_become_scripts_call() -> None:
    conversion: Final = convert("LET name = 'helper';\nLET out = name();\n")
    assert "let _out = scripts.call(name);" in body(conversion)
    assert "called by a computed name" in notes(conversion)
    assert all(d.message == SCRIPT_CALLS_UNSUPPORTED for d in check(conversion, conversion.source))


@pytest.mark.parametrize(
    ("source", "what"),
    [
        ("PRINT !'PRINT 1;';\n", "`!code` (run-time code evaluation) was dropped"),
        ("PRINT type(1);\n", "`type` was dropped"),
        ("PRINT read_file('x');\n", "`read_file` was dropped"),
    ],
)
def test_dropped_constructs_are_not_converted(source: str, what: str) -> None:
    conversion: Final = convert(source)
    assert "not_converted(" in conversion.source
    assert f"Not converted: {what}. The script has to be rewritten here." in notes(conversion)
    assert any("not_converted" in d.message for d in check(conversion, conversion.source))


def test_comments_are_kept_at_the_converted_statements() -> None:
    source: Final = "// Counts.\nSTORE count = 0;\n// Up.\ncount = count + 1; // by one\nPRINT #count;\n// The end.\n"
    conversion: Final = convert(source)
    assert conversion.source == (
        "// Counts.\nstore count: Int = 0;\n\nfunction main() {\n    // Up.\n    count = count + 1;  // by one\n"
        + '    chat.reply("{count}");\n    // The end.\n}\n'
    )
    assert_compiles(conversion)


def test_unused_variables_and_parameters_get_an_underscore() -> None:
    conversion: Final = convert("PARAMS a, b;\nLET c = 1;\nPRINT a;\n")
    assert "function main(a: String, _b: String) {" in conversion.source
    assert "let _c = 1;" in body(conversion)
    assert "`b` is never used: renamed to `_b`." in notes(conversion)
    assert "`c` is never used: renamed to `_c`." in notes(conversion)
    assert_compiles(conversion)


def test_overlay_and_sound_calls_get_typed_arguments() -> None:
    source: Final = (
        "LET h = overlay_show('banner', 'Hi', 'slide-in-right');\n"
        + "overlay_wait(h, 2000);\n"
        + "overlay_hide(h, 'fade-out');\n"
        + "LET g = overlay_show('banner', '', '', 'top');\n"
        + "LET kept = overlay_persist(g);\n"
        + "sound_play('chime');\n"
        + "IF lane_busy('tts') and overlay_connected() and kept { chat_send('busy'); }\n"
    )
    conversion: Final = convert(source, FOLLOW)
    lines: Final = body(conversion)
    assert 'let h = overlay.show("banner", "Hi", Animation::SlideIn(Side::Right));' in lines
    assert "let _ = overlay.wait(h, 2000ms);" in lines
    assert "let _ = overlay.hide(h, Animation::Fade);" in lines
    assert 'let g = overlay.show("banner", "", none, "top");' in lines
    assert 'sound.play("chime");' in lines
    assert_compiles(conversion)


def test_text_functions_and_review_become_the_text_namespace() -> None:
    source: Final = (
        "LET input = redeem_input();\n"
        + "IF text_check(input) == 'uncertain' and moderator_review(input) != 'allowed' { redeem_refund('no'); }\n"
        + "ELSE { tts_say(input, text_language(input)); redeem_fulfill(); }\n"
    )
    conversion: Final = convert(source, REWARD)
    lines: Final = body(conversion)
    assert "text.check(input) == CheckResult::Uncertain and text.review(input) != ReviewResult::Allowed" in lines
    assert "let _ = tts.say(input, text.language(input));" in lines
    assert_compiles(conversion)


# --- §9.3 store values ---


@pytest.mark.parametrize(
    ("source", "value_json", "type_text", "new_value", "reset"),
    [
        ("STORE n = 0;\n", '{"kind": "number", "value": 41.0}', "Int", 41, False),
        ("STORE n = 0;\n", '{"kind": "number", "value": 2.5}', "Float", 2.5, False),
        ("STORE s = '';\n", '{"kind": "string", "value": "hi"}', "String", "hi", False),
        ("STORE b = false;\n", '{"kind": "bool", "value": true}', "Bool", True, False),
        (
            "STORE xs = [1];\n",
            '{"kind": "list", "element_type": {"kind": "number"}, "elements": [{"kind": "number", "value": 2.0}]}',
            "List<Int>",
            [2],
            False,
        ),
        ("STORE n = 0;\n", '{"kind": "string", "value": "x"}', "Int", None, True),
        ("STORE n = 0;\n", "not json", "Int", None, True),
    ],
)
def test_store_values_are_converted_with_the_new_type(
    source: str, value_json: str, type_text: str, new_value: object, reset: bool
) -> None:
    name: Final = source.split()[1]
    conversion: Final = convert(source + "chat_send('x');\n", stores=(LegacyStore(name=name, value_json=value_json),))
    (store,) = conversion.stores
    assert (store.type_text, store.new_value, store.reset) == (type_text, new_value, reset)
    if reset:
        assert "starts with its initial value" in notes(conversion)
    assert_compiles(conversion)


# --- §9.4 renames ---


def test_script_names_become_snake_case_and_unique() -> None:
    names: Final = script_names(["!give-points", "follow-alert", "!Hello", "!hello", "match"])
    assert names["!give-points"] == "give_points"
    assert names["follow-alert"] == "follow_alert"
    assert {names["!Hello"], names["!hello"]} == {"hello", "hello_2"}
    assert names["match"] == "match_script"


def test_new_names_avoid_the_scripts_in_the_new_language() -> None:
    names: Final = script_names(["follow-alert", "greet"], taken_names=["follow_alert"])
    assert names == {"follow-alert": "follow_alert_2", "greet": "greet"}


def test_a_script_that_does_not_parse_is_reported() -> None:
    conversion: Final = convert("PRINT ;\n")
    assert conversion.source == ""
    assert conversion.error is not None
    assert conversion.error.startswith("The old script doesn't parse:")


# --- Every fixture compiles ---

FIXTURES: Final = [
    ("hello", "PARAMS name;\nPRINT 'Hello ' + name + '!';\n", COMMAND),
    ("counter", "STORE count = 0;\ncount = count + 1;\nPRINT 'Count: ' + #count;\n", COMMAND),
    (
        "tts",
        "LET r = tts_say(redeem_input());\nIF r == 'played' { redeem_fulfill(); } ELSE { redeem_refund('x'); }\n",
        REWARD,
    ),
    ("alert", "LET h = overlay_show('follow', event_user());\noverlay_wait(h);\n", FOLLOW),
    (
        "events",
        "IF event_type() == 'cheer' { PRINT event_field('message'); }\n"
        + "LET n = $event_field('amount') * 2;\nPRINT #n;\n",
        (LegacyTrigger("event", "cheer"), LegacyTrigger("event", "gift_subs"), LegacyTrigger("event", "resub_message")),
    ),
    (
        "hype",
        "PRINT event_field('train_type') + #event_field('level') + event_field('started_at');\n",
        (LegacyTrigger("event", "hype_train_begin"), LegacyTrigger("event", "hype_train_end")),
    ),
    ("stream", "PRINT event_field('stream_type');\n", (LegacyTrigger("event", "stream_online"),)),
    (
        "lists",
        "LET xs = [1, 2, 3];\nLET ys = xs + [4];\nLET zs = for ys as y yeet y * 1.5;\nPRINT #length(zs) + #zs[0];\n",
        COMMAND,
    ),
    ("strings", "PARAMS s;\nLET c = s[0];\nLET up = for s as ch yeet upper(ch);\nPRINT c + join(up, '-');\n", COMMAND),
    ("min", "LET xs = [3, 1];\nPRINT #min(xs) + #max(1.5, 2);\n", COMMAND),
]


@pytest.mark.parametrize(("name", "source", "triggers"), FIXTURES, ids=[fixture[0] for fixture in FIXTURES])
def test_every_converted_fixture_compiles(name: str, source: str, triggers: tuple[LegacyTrigger, ...]) -> None:
    assert_compiles(convert(source, triggers, name=name))
