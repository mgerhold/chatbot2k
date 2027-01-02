"""The effect built-ins (spec §6.3.1–§6.3.3, §6.3.5, §6.3.9–§6.3.12; PR 13) with the fake host: their effects are
recorded by the shared preview effects (`PreviewEffects`), chat messages come from the fake host."""

import asyncio
from collections.abc import Sequence
from typing import Final
from typing import Optional

import pytest

from chatbot2k.moderation.checks import Verdict
from chatbot2k.moderation.reviews import ReviewDecision
from chatbot2k.script_runs.budget import ExecutionBudget
from chatbot2k.script_runs.effects import DiscordSendOutcome
from chatbot2k.script_runs.effects import TtsSayOutcome
from chatbot2k.script_runs.preview_effects import ChatMessageEffect
from chatbot2k.script_runs.preview_effects import DiscordMessageEffect
from chatbot2k.script_runs.preview_effects import ReviewEffect
from chatbot2k.script_runs.preview_effects import TtsEffect
from chatbot2k.scripting.builtins.chat import CHAT_LIMIT_MESSAGE
from chatbot2k.scripting.builtins.host import Origin
from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.builtins.overlay import wrong_slide_message
from chatbot2k.scripting.builtins.placeholders import obs_refused_message
from chatbot2k.scripting.builtins.users import user_value
from chatbot2k.scripting.catalogue.functions import NAMESPACE_FUNCTIONS
from chatbot2k.scripting.catalogue.functions import Status
from chatbot2k.scripting.catalogue.records import BUILTIN_RECORDS
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.script import check_script
from chatbot2k.scripting.compiler.program import compile_script
from chatbot2k.scripting.diagnostics import DiagnosticCode
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.runtime import regexes
from chatbot2k.scripting.runtime.chat_waits import ChatWaits
from chatbot2k.scripting.runtime.chat_waits import pattern_too_long_message
from chatbot2k.scripting.runtime.chat_waits import plain_matcher
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.runtime.values import NONE
from chatbot2k.scripting.runtime.values import Duration
from chatbot2k.scripting.runtime.values import EnumValue
from chatbot2k.scripting.runtime.values import RecordValue
from chatbot2k.scripting.runtime.values import Timestamp
from chatbot2k.scripting.runtime.values import UserValue
from chatbot2k.scripting.runtime.values import record_class
from chatbot2k.scripting.runtime.values import variant_value
from chatbot2k.stage.animations import Animation
from chatbot2k.stage.animations import AnimationPreset
from chatbot2k.stage.assets import Asset
from chatbot2k.stage.assets import AssetKind
from chatbot2k.stage.script_effects import OverlayHideEffect
from chatbot2k.stage.script_effects import OverlayPersistEffect
from chatbot2k.stage.script_effects import OverlayShowEffect
from chatbot2k.stage.script_effects import OverlayWaitEffect
from chatbot2k.stage.script_effects import SoundEffect
from chatbot2k.stage.script_effects import StageWarningEffect
from chatbot2k.stage.templates import GroupNode
from chatbot2k.stage.templates import StageTemplate
from chatbot2k.stage.templates import TextNode
from chatbot2k.tts.types import TtsLanguage
from test.scripting import spec_examples
from test.scripting.fake_host import NOW
from test.scripting.fake_host import FakeHost
from test.scripting.fake_host import FakeStores

ANN: Final = user_value(Platform.TWITCH, "1", "ann", "Ann")
BOB: Final = user_value(Platform.TWITCH, "2", "bob", "Bob")
BROADCASTER: Final = user_value(Platform.TWITCH, "9", "streamer", "Streamer")
DISCORD_DORA: Final = user_value(Platform.DISCORD, "77", "dora", "Dora")


def message(user: UserValue, text: str) -> RecordValue:
    return record_class(BUILTIN_RECORDS["ChatMessage"])((user, text, NOW))


def execute(  # noqa: PLR0913
    source: str,
    arguments: Sequence[object] = (),
    *,
    host: Optional[FakeHost] = None,
    kinds: Sequence[TriggerKind] = (TriggerKind.COMMAND,),
    trigger: Optional[tuple[str, tuple[object, ...]]] = None,  # A variant of the script's `Trigger` and its data.
    may_control_obs: bool = False,
    budget: Optional[ExecutionBudget] = None,
) -> object:
    """Parses, checks, compiles and runs `main` of `source` with the fake host."""
    host_: Final = host or FakeHost()
    parsed: Final = parse(source)
    assert not parsed.diagnostics, parsed.diagnostics
    context: Final = CheckContext.for_triggers(kinds, may_control_obs=may_control_obs, role=host_.roles.enum)
    check: Final = check_script(parsed.script, context)
    assert not check.diagnostics, check.diagnostics
    compiled: Final = compile_script("test", parsed.script, check, host_.natives())
    assert compiled.script is not None, compiled.diagnostics
    if trigger is not None:
        assert context.trigger is not None
        arguments = [variant_value(context.trigger, trigger[0], trigger[1]), *arguments]
    run: Final = host_.run(stores=FakeStores(dict(compiled.script.store_initial_values)), budget=budget)
    return asyncio.run(compiled.script.run(run, arguments))


def execute_failure(source: str, arguments: Sequence[object] = (), **kwargs: object) -> ScriptFailure:
    with pytest.raises(ScriptFailure) as error:
        execute(source, arguments, **kwargs)  # type: ignore[arg-type]
    return error.value


def diagnostic_codes(source: str, kinds: Sequence[TriggerKind] = (TriggerKind.COMMAND,)) -> list[DiagnosticCode]:
    parsed: Final = parse(source)
    assert not parsed.diagnostics, parsed.diagnostics
    return [d.code for d in check_script(parsed.script, CheckContext.for_triggers(kinds)).diagnostics]


def variant_name(value: object) -> str:
    assert isinstance(value, EnumValue), value
    return value.variant.name


# §6.3.1 `chat`: sending.


def test_chat_send_and_reply_are_recorded() -> None:
    host: Final = FakeHost()
    execute('function main() { chat.send("hello"); chat.reply("answer"); }', host=host)
    assert host.preview.recorded == [ChatMessageEffect("hello"), ChatMessageEffect("answer", is_reply=True)]
    assert host.output == ["hello", "answer"]


def test_chat_reply_from_a_chat_pattern_script() -> None:
    host: Final = FakeHost()
    execute('function main() { chat.reply("hi"); }', host=host, kinds=[TriggerKind.CHAT_PATTERN])
    assert host.preview.recorded == [ChatMessageEffect("hi", is_reply=True)]


def test_chat_reply_is_refused_in_event_scripts() -> None:
    assert DiagnosticCode.TRIGGER_NOT_ALLOWED in diagnostic_codes(
        'function main(trigger: Trigger) { chat.reply("x"); }', [TriggerKind.FOLLOW]
    )


def test_the_chat_message_limit_fails_the_sixth_message() -> None:
    host: Final = FakeHost()
    found: Final = execute_failure(
        'function main() { let mutable i = 0; while i < 6 { chat.send("{i}"); i += 1; } }', host=host
    )
    assert found.message == CHAT_LIMIT_MESSAGE
    assert found.span is not None
    assert host.output == ["0", "1", "2", "3", "4"]


def test_chat_replies_and_discord_posts_share_the_limit() -> None:
    host: Final = FakeHost()
    host.discord_channels["news"] = (123, False)
    source: Final = """\
function main() {
    chat.send("1");
    chat.reply("2");
    let _ = discord.send("news", "3");
    let _ = discord.send("news", "4");
    chat.send("5");
    let _ = discord.send("news", "6");
}
"""
    assert execute_failure(source, host=host).message == CHAT_LIMIT_MESSAGE
    assert len(host.preview.recorded) == 5


# §6.3.1 `chat`: waiting, #335 rules.


@pytest.mark.parametrize(
    ("pattern", "text", "matches"),
    [
        ("abelson", "I think it's Abelson!", True),
        ("abelson", "abelsons", False),
        ("rust", "I trust you", False),
        ("borrow checker", "the Borrow   checker, of course", True),
        ("borrow checker", "borrow the checker", False),
        ("!join", "!JOIN please", True),
        ("!join", "please !join", False),
        ("!join", "!joined", False),
        ("", "anything", True),
        ("   ", "anything", True),
        ("a+b", "is a+b = c?", True),
        ("a+b", "aab", False),
    ],
)
def test_plain_patterns(pattern: str, text: str, matches: bool) -> None:  # noqa: FBT001
    assert plain_matcher(pattern)(text) is matches


TRIVIA_LIKE: Final = """\
function main() {
    if let message = chat.wait("abelson", 30s) {
        chat.send("{message.user.name} got it: {message.text}");
    } else {
        chat.send("Nobody knew it.");
    }
}
"""


def test_chat_wait_returns_the_first_matching_message() -> None:
    host: Final = FakeHost()
    host.chat_messages.extend(
        [message(ANN, "no idea"), message(BOB, "Abelson?"), message(ANN, "abelson"), message(BOB, "abelson!")]
    )
    execute(TRIVIA_LIKE, host=host)
    assert host.output == ["Bob got it: Abelson?"]
    assert host.chat_waits == [(30_000, False, "`chat.wait` for “abelson” (30s)")]


def test_chat_wait_gives_none_on_timeout() -> None:
    host: Final = FakeHost()
    host.chat_messages.append(message(ANN, "something else"))
    execute(TRIVIA_LIKE, host=host)
    assert host.output == ["Nobody knew it."]


def test_chat_wait_only_accepts_messages_of_from() -> None:
    host: Final = FakeHost()
    host.chat_messages.extend([message(ANN, "accept"), message(BOB, "Accept")])
    source: Final = """\
function main(opponent: User) {
    let answer = chat.wait("accept", 1m, opponent);
    chat.send(answer?.user.name ?? "-");
}
"""
    execute(source, [BOB], host=host)
    assert host.output == ["Bob"]


def test_chat_collect_takes_the_first_message_of_each_user_in_arrival_order() -> None:
    host: Final = FakeHost()
    host.chat_messages.extend(
        [message(BOB, "!join"), message(ANN, "hi"), message(ANN, "!join now"), message(BOB, "!join again")]
    )
    source: Final = """\
function main() {
    let joined = chat.collect("!join", 2m);
    chat.send(joined.map(|m| "{m.user.name}: {m.text}").join(", "));
}
"""
    execute(source, host=host)
    assert host.output == ["Bob: !join, Ann: !join now"]


def test_chat_wait_regex_matches_case_insensitively_anywhere() -> None:
    host: Final = FakeHost()
    host.chat_messages.extend([message(ANN, "maybe"), message(BOB, "JA!")])
    source: Final = """\
function main() {
    let votes = chat.collect_regex("^(yes|y|ja)\\\\b", 1m);
    let first = chat.wait_regex("ja", 1m);
    chat.send("{votes.length()} {first?.user.name ?? "-"}");
}
"""
    execute(source, host=host)
    assert host.output == ["1 Bob"]


def test_an_invalid_computed_regex_fails_the_run() -> None:
    found: Final = execute_failure("function main(p: String) { let _m = chat.wait_regex(p, 1s); }", ["(unclosed"])
    assert found.message.startswith("`(unclosed` isn't a valid regular expression")


def test_an_invalid_literal_regex_is_an_error_when_saving() -> None:
    assert DiagnosticCode.INVALID_REGEX in diagnostic_codes('function main() { let _m = chat.wait_regex("(", 1s); }')


def test_a_regex_that_takes_too_long_fails_the_waiting_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(regexes, "MATCH_TIMEOUT_SECONDS", 0.001)
    host: Final = FakeHost()
    host.chat_messages.append(message(ANN, "a" * 40 + "!"))
    found: Final = execute_failure(
        "function main(p: String) { let _m = chat.wait_regex(p, 1m); }", ["(a|aa)+$"], host=host
    )
    assert found.message == regexes.timeout_message(0.001)


def test_a_too_long_computed_pattern_fails_the_run() -> None:
    found: Final = execute_failure("function main(p: String) { let _m = chat.wait(p, 1s); }", ["x" * 201])
    assert found.message == pattern_too_long_message(201)


@pytest.mark.parametrize("function", ["chat.wait", "chat.collect", "chat.wait_regex", "chat.collect_regex"])
def test_a_too_long_literal_pattern_is_an_error_when_saving(function: str) -> None:
    long: Final = "x" * 201
    assert diagnostic_codes(f'function main() {{ let _m = {function}("{long}", 1s); }}') == [
        DiagnosticCode.CHAT_PATTERN_TOO_LONG
    ]
    assert diagnostic_codes(f'function main() {{ let _m = {function}("{long[:200]}", 1s); }}') == []


def test_chat_wait_waits_at_most_ten_minutes() -> None:
    found: Final = execute_failure('function main() { let _m = chat.wait("x", 11m); }')
    assert found.message == "`chat.wait` can wait at most 10m, not 11m."
    execute('function main() { let _m = chat.wait("x", 10m); }')


def test_chat_wait_counts_as_waiting() -> None:
    budget: Final = ExecutionBudget()
    host: Final = FakeHost()
    host.chat_messages.append(message(ANN, "abelson"))
    execute(TRIVIA_LIKE, host=host, budget=budget)
    assert not budget.is_waiting
    assert host.output == ["Ann got it: abelson"]


def test_preview_runs_dont_wait_for_chat() -> None:
    host: Final = FakeHost(origin=Origin.TEST_PREVIEW)
    host.chat_messages.append(message(ANN, "abelson"))
    source: Final = """\
function main() {
    let found = chat.wait("abelson", 30s);
    let all = chat.collect("", 30s);
    chat.send("{found?.text ?? "none"} {all.length()}");
}
"""
    execute(source, host=host)
    assert host.output == ["none 0"]


@pytest.mark.asyncio
async def test_chat_waits_see_only_later_messages_and_each_waiter_sees_every_message() -> None:
    waits: Final = ChatWaits()
    waits.deliver(message(ANN, "early"))
    first: Final = asyncio.create_task(waits.wait(lambda _m: True, 1000, collect=False))
    second: Final = asyncio.create_task(waits.wait(lambda _m: True, 1000, collect=False))
    await asyncio.sleep(0)
    waits.deliver(message(BOB, "late"))
    assert [m[1] for m in await first] == ["late"]
    assert [m[1] for m in await second] == ["late"]
    assert waits.waiting_count == 0


@pytest.mark.asyncio
async def test_a_failing_match_fails_only_its_own_waiter() -> None:
    waits: Final = ChatWaits()

    def broken(_message: RecordValue) -> bool:
        raise ScriptFailure("broken")

    failing: Final = asyncio.create_task(waits.wait(broken, 1000, collect=False))
    working: Final = asyncio.create_task(waits.wait(lambda _m: True, 1000, collect=False))
    await asyncio.sleep(0)
    waits.deliver(message(ANN, "hello"))
    with pytest.raises(ScriptFailure, match="broken"):
        await failing
    assert len(await working) == 1


@pytest.mark.asyncio
async def test_at_most_so_many_runs_wait_for_chat() -> None:
    waits: Final = ChatWaits(max_waiters=1)
    waiting: Final = asyncio.create_task(waits.wait(lambda _m: True, 1000, collect=False))
    await asyncio.sleep(0)
    with pytest.raises(ScriptFailure, match="At most 1 runs can wait"):
        await waits.wait(lambda _m: True, 1000, collect=False)
    waiting.cancel()


@pytest.mark.asyncio
async def test_a_cancelled_wait_is_forgotten() -> None:
    waits: Final = ChatWaits()
    waiting: Final = asyncio.create_task(waits.wait(lambda _m: True, 60_000, collect=True))
    await asyncio.sleep(0)
    assert waits.waiting_count == 1
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert waits.waiting_count == 0


@pytest.mark.asyncio
async def test_a_wait_with_a_timeout_of_zero_returns_at_once() -> None:
    assert await ChatWaits().wait(lambda _m: True, -5, collect=True) == []


# §6.3.2 `discord`.


def test_discord_send_outcomes() -> None:
    host: Final = FakeHost()
    host.discord_channels["news"] = (123, True)
    source: Final = """\
function main() {
    chat.send("{discord.send(" News ", "hello")} {discord.send("nope", "x")} {discord.send("news", " ")}");
}
"""
    execute(source, host=host)
    assert host.output == ["Sent UnknownChannel Failed"]
    posted: Final = host.preview.recorded[0]
    assert isinstance(posted, DiscordMessageEffect)
    assert (posted.message.channel, posted.message.channel_id, posted.message.allow_pings) == ("news", 123, True)
    assert posted.outcome is DiscordSendOutcome.SENT


def test_discord_send_cuts_long_texts() -> None:
    host: Final = FakeHost()
    host.discord_channels["news"] = (1, False)
    execute('function main() { let _ = discord.send("news", "{"x".repeat(2500)}"); }', host=host)
    posted: Final = host.preview.recorded[0]
    assert isinstance(posted, DiscordMessageEffect)
    assert posted.message.is_truncated
    assert len(posted.message.text) == 2000


# §6.3.3 `tts` and `text.review`.


def test_tts_say_reads_out_and_returns_the_outcome() -> None:
    host: Final = FakeHost()
    execute('function main() { chat.send("{tts.say("Hallo", Language::De)} {tts.say("Hi")}"); }', host=host)
    assert host.output[-1] == "Played Played"
    assert host.preview.recorded[:2] == [
        TtsEffect(text="Hallo", language=TtsLanguage.GERMAN, outcome=TtsSayOutcome.PLAYED),
        TtsEffect(text="Hi", language=None, outcome=TtsSayOutcome.PLAYED),
    ]


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [(TtsSayOutcome.SKIPPED, "Skipped"), (TtsSayOutcome.FAILED, "Failed"), (TtsSayOutcome.REJECTED, "Rejected")],
)
def test_tts_say_outcomes(outcome: TtsSayOutcome, expected: str) -> None:
    host: Final = FakeHost(tts_outcome=outcome)
    execute('function main() { chat.send("{tts.say("x")}"); }', host=host)
    assert host.output == [expected]


@pytest.mark.parametrize(("verdict", "expected"), [(Verdict.BLOCKED, "Blocked"), (Verdict.UNCERTAIN, "Uncertain")])
def test_tts_say_doesnt_read_out_texts_with_blocked_terms(verdict: Verdict, expected: str) -> None:
    host: Final = FakeHost()
    host.verdicts["bad"] = verdict
    execute('function main() { chat.send("{tts.say("bad")}"); }', host=host)
    assert host.output == [expected]
    said: Final = host.preview.recorded[0]
    assert isinstance(said, TtsEffect)
    assert said.outcome is TtsSayOutcome(expected.lower())


def test_tts_say_counts_as_waiting() -> None:
    budget: Final = ExecutionBudget()
    execute('function main() { let _ = tts.say("x"); }', budget=budget)
    assert not budget.is_waiting


REVIEW: Final = """\
function main(trigger: Trigger) ~> Decision {
    let Trigger::Reward(redemption) = trigger;
    match text.review(redemption.input) {
        ReviewResult::Allowed => {}
        other => {
            return Decision::Refund("{other}");
        }
    }
    match tts.say(redemption.input) {
        TtsResult::Played => Decision::Fulfill,
        other => Decision::Refund("{other}"),
    }
}
"""


def redemption(text: str, user: UserValue = ANN) -> RecordValue:
    return record_class(BUILTIN_RECORDS["Redemption"])((user, "TTS", 100, text, text, NOW))


def test_text_review_allows_a_text_for_the_run() -> None:
    host: Final = FakeHost()
    host.verdicts["maybe bad"] = Verdict.UNCERTAIN
    decision: Final = execute(
        REVIEW, host=host, kinds=[TriggerKind.REWARD], trigger=("Reward", (redemption("maybe bad"),))
    )
    assert variant_name(decision) == "Fulfill"
    assert host.preview.recorded == [
        ReviewEffect(text="maybe bad", decision=ReviewDecision.ALLOWED),
        TtsEffect(text="maybe bad", language=None, outcome=TtsSayOutcome.PLAYED),
    ]


@pytest.mark.parametrize(
    ("decision", "expected"),
    [(ReviewDecision.REFUSED, "Refused"), (ReviewDecision.TIMEOUT, "Timeout"), (ReviewDecision.WITHDRAWN, "Withdrawn")],
)
def test_text_review_results(decision: ReviewDecision, expected: str) -> None:
    host: Final = FakeHost(review_decision=decision)
    result: Final = execute(REVIEW, host=host, kinds=[TriggerKind.REWARD], trigger=("Reward", (redemption("x"),)))
    assert isinstance(result, EnumValue)
    assert result == variant_value(result.enum_type, "Refund", (expected,))


def test_text_review_is_only_for_reward_scripts() -> None:
    assert DiagnosticCode.TRIGGER_NOT_ALLOWED in diagnostic_codes(
        'function main() { let _ = text.review("x"); }', [TriggerKind.COMMAND]
    )


# §6.3.5 `overlay` and `sound`.


def test_overlay_functions_are_recorded() -> None:
    host: Final = FakeHost()
    source: Final = """\
function main() {
    let card = overlay.show("toast", "Hi", Animation::Pop);
    let banner = overlay.show("banner");
    chat.send("{overlay.wait(card)} {overlay.wait(card, 2s)} {overlay.persist(banner)}");
    chat.send("{overlay.hide(card, Animation::SlideOut(Side::Right))} {overlay.hide(card)} {overlay.connected()}");
}
"""
    execute(source, host=host)
    assert host.output == ["true true true", "true false true"]
    recorded: Final = [effect for effect in host.preview.recorded if not isinstance(effect, ChatMessageEffect)]
    assert recorded[0] == OverlayShowEffect(
        handle="preview-1", template="toast", text="Hi", enter=Animation.of(AnimationPreset.POP), layer_name=None
    )
    assert isinstance(recorded[1], OverlayShowEffect)
    assert recorded[1].template == "banner"
    assert recorded[1].text == ""
    assert isinstance(recorded[2], OverlayWaitEffect)
    assert recorded[3] == OverlayWaitEffect(handle="preview-1", seconds=2.45)
    assert recorded[4] == OverlayPersistEffect(handle="preview-2", found=True)
    assert recorded[5] == OverlayHideEffect(
        handle="preview-1", exit=Animation.of(AnimationPreset.SLIDE_RIGHT), found=True
    )
    assert recorded[6] == OverlayHideEffect(handle="preview-1", exit=None, found=False)


def test_overlay_show_on_a_layer() -> None:
    host: Final = FakeHost()
    host.layers["Top"] = 4
    execute('function main() { let _e = overlay.show("toast", "x", none, "Top"); }', host=host)
    shown: Final = host.preview.recorded[0]
    assert isinstance(shown, OverlayShowEffect)
    assert shown.layer_name == "top"  # Name literals are normalized.


def _slotted_template() -> StageTemplate:
    return StageTemplate(
        name="card",
        root=GroupNode(children=[TextNode(text="title", slot="title"), TextNode(text="message", slot="message")]),
    )


def test_overlay_show_texts_is_recorded_with_its_texts() -> None:
    host: Final = FakeHost()
    host.layers["Top"] = 4
    host.templates["card"] = _slotted_template()
    source: Final = """\
function main(template: Template) {
    let card = overlay.show_texts(template, ["title": "Someone cheered", "typo": "y"]);
    let _other = overlay.show_texts(template, ["message": "{{text}}"], Animation::Pop, "Top");
    chat.send("{overlay.hide(card)}");
}
"""
    execute(source, ["card"], host=host)
    assert host.output == ["true"]
    recorded: Final = [effect for effect in host.preview.recorded if not isinstance(effect, ChatMessageEffect)]
    assert recorded[0] == StageWarningEffect(
        "`overlay.show_texts` with the template 'card': The template has no text slot 'typo': its text doesn't show."
    )
    shown: Final = recorded[1]
    assert isinstance(shown, OverlayShowEffect)
    assert shown.text == ""
    assert shown.texts == (("title", "Someone cheered"), ("typo", "y"))
    assert shown.shown_text == "title: Someone cheered · typo: y"
    assert recorded[2] == OverlayShowEffect(
        handle="preview-2",
        template="card",
        text="",
        enter=Animation.of(AnimationPreset.POP),
        layer_name="top",
        texts=(("message", "{text}"),),
    )


def test_overlay_show_texts_warns_about_missing_templates_layers_and_long_texts() -> None:
    host: Final = FakeHost()
    host.templates["card"] = _slotted_template()
    source: Final = """\
function main(template: Template, layer: Layer, long: String) {
    let missing = overlay.show_texts(template, ["title": "x"]);
    let shown = overlay.show_texts("toast", ["title": "x"], none, layer);
    let too_long = overlay.show_texts("toast", ["title": long]);
    chat.send("{overlay.hide(missing)} {overlay.hide(shown)} {overlay.hide(too_long)}");
}
"""
    execute(source, ["gone", "Nowhere", "x" * 501], host=host)
    assert host.output == ["false true false"]
    warnings: Final = [effect.message for effect in host.preview.recorded if isinstance(effect, StageWarningEffect)]
    assert len(warnings) == 4
    assert warnings[0].startswith("`overlay.show_texts`: There is no template 'gone'.")
    assert warnings[1] == "`overlay.show_texts`: There is no layer 'Nowhere'. The element shows on the default layer."
    assert warnings[2] == (
        "`overlay.show_texts` with the template 'toast': The template has no text slot 'title': its text doesn't show."
    )
    assert warnings[3] == (
        "`overlay.show_texts`: The text for a template can have at most 500 characters. Nothing shows."
    )


def test_overlay_slide_animations_have_a_direction() -> None:
    found: Final = execute_failure(
        'function main() { let _e = overlay.show("toast", "x", Animation::SlideOut(Side::Left)); }'
    )
    assert found.message == wrong_slide_message(enter=True)
    hide: Final = execute_failure(
        'function main() { let e = overlay.show("toast"); let _ = overlay.hide(e, Animation::SlideIn(Side::Top)); }'
    )
    assert hide.message == wrong_slide_message(enter=False)


def test_unknown_templates_and_layers_at_runtime_are_warnings() -> None:
    host: Final = FakeHost()
    source: Final = """\
function main(template: Template, layer: Layer) {
    let missing = overlay.show(template);
    chat.send("{overlay.hide(missing)} {overlay.wait(missing)} {overlay.persist(missing)}");
    let shown = overlay.show("toast", "x", none, layer);
    chat.send("{overlay.hide(shown)}");
}
"""
    execute(source, ["gone", "Nowhere"], host=host)
    assert host.output == ["false false false", "true"]
    warnings: Final = [effect.message for effect in host.preview.recorded if isinstance(effect, StageWarningEffect)]
    assert len(warnings) == 2
    assert warnings[0].startswith("`overlay.show`: There is no template 'gone'.")
    assert warnings[1] == "`overlay.show`: There is no layer 'Nowhere'. The element shows on the default layer."


def test_overlay_wait_durations() -> None:
    found: Final = execute_failure('function main() { let e = overlay.show("toast"); let _ = overlay.wait(e, 2h); }')
    assert found.message.startswith("`overlay.wait` can wait at most")
    host: Final = FakeHost()
    execute('function main() { let e = overlay.show("toast"); let _ = overlay.wait(e, -5s); }', host=host)
    shown: Final = host.preview.recorded[0]
    assert isinstance(shown, OverlayShowEffect)
    assert host.preview.recorded[1] == OverlayWaitEffect(handle="preview-1", seconds=shown.enter.duration_ms / 1000)


def test_overlay_connected() -> None:
    host: Final = FakeHost(is_overlay_connected=False)
    execute('function main() { chat.send("{overlay.connected()}"); }', host=host)
    assert host.output == ["false"]


def test_sound_play_and_clip() -> None:
    host: Final = FakeHost()
    host.assets["chime"] = Asset(id="as_chime", name="chime", kind=AssetKind.SOUND, url="/a/chime.mp3")
    host.assets["logo"] = Asset(id="as_logo", name="logo", kind=AssetKind.IMAGE, url="/a/logo.png")
    host.clips["airhorn"] = ("/static/soundboard/airhorn.mp3", 0.5)
    source: Final = """\
function main(a: Asset, b: Asset, c: Clip) {
    sound.play("as_chime");
    sound.play(a);
    sound.play(b);
    sound.clip("airhorn");
    sound.clip(c);
}
"""
    execute(source, ["as_logo", "missing", "nope"], host=host)
    assert host.preview.recorded == [
        SoundEffect(asset="chime", url="/a/chime.mp3"),
        StageWarningEffect("`sound.play`: the asset 'logo' is a image, not a sound, so no sound plays."),
        StageWarningEffect("`sound.play`: the asset 'missing' doesn't exist, so no sound plays."),
        SoundEffect(asset="airhorn", url="/static/soundboard/airhorn.mp3", volume=0.5),
        StageWarningEffect("`sound.clip`: there is no soundboard clip 'nope', so nothing plays."),
    ]


# §6.3.9 `lane` and `stream`, §6.3.11 `run`, §6.3.12 `users`.


def test_lane_busy_and_stream_live() -> None:
    host: Final = FakeHost()
    host.busy_lanes.add("alerts")
    host.live = True
    execute('function main() { chat.send("{lane.busy("alerts")} {lane.busy("other")} {stream.live()}"); }', host=host)
    assert host.output == ["true false true"]


@pytest.mark.parametrize("origin", list(Origin))
def test_run_origin(origin: Origin) -> None:
    host: Final = FakeHost(origin=origin)
    execute('function main() { chat.send("{run.origin()}"); }', host=host)
    assert host.output == [origin.value]


def test_run_caller() -> None:
    source: Final = 'function main() { chat.send(run.caller()?.name ?? "nobody"); }'
    host: Final = FakeHost(caller=ANN)
    execute(source, host=host)
    assert host.output == ["Ann"]
    anonymous: Final = FakeHost()
    execute(source, host=anonymous)
    assert anonymous.output == ["nobody"]


def test_run_caller_in_daemons_is_whoever_the_host_says() -> None:
    host: Final = FakeHost(caller=BROADCASTER)
    execute(
        'function main(_trigger: Trigger) { log("{run.caller()?.is_broadcaster() ?? false}"); }',
        host=host,
        kinds=[TriggerKind.DAEMON],
        trigger=("Daemon", ()),
    )
    assert host.output == ["true"]


def test_users_twitch() -> None:
    host: Final = FakeHost()
    host.twitch_users["bob"] = BOB
    source: Final = 'function main(login: String) { chat.send(users.twitch(login)?.key ?? "none"); }'
    for login, expected in (("@Bob", "twitch:2"), (" bob ", "twitch:2"), ("nobody", "none"), ("@", "none")):
        host.output.clear()
        execute(source, [login], host=host)
        assert host.output == [expected]


def test_users_known_defaults_to_the_platform_of_the_trigger() -> None:
    host: Final = FakeHost(platform=Platform.DISCORD)
    host.known_users[("dora", Platform.DISCORD)] = DISCORD_DORA
    host.known_users[("ann", Platform.TWITCH)] = ANN
    source: Final = """\
function main() {
    chat.send(users.known("@dora")?.key ?? "none");
    chat.send(users.known("ann")?.key ?? "none");
    chat.send(users.known("ann", Platform::Twitch)?.key ?? "none");
}
"""
    execute(source, host=host)
    assert host.output == ["discord:77", "none", "twitch:1"]


# §6.3.10 `obs` and `raid` (placeholders).


def test_obs_needs_the_setting_when_saving_and_when_running() -> None:
    assert DiagnosticCode.OBS_NOT_ALLOWED in diagnostic_codes('function main() { let _ = obs.scene("x"); }')
    found: Final = execute_failure('function main() { let _ = obs.scene("x"); }', may_control_obs=True)
    assert found.message == obs_refused_message("obs.scene")
    host: Final = FakeHost()
    host.may_control_obs = True
    source: Final = """\
function main() {
    let scene = obs.current_scene() ?? "none";
    chat.send("{obs.scene("x")} {scene} {obs.source_visible("a", "b", true)} {obs.stop_stream()}");
}
"""
    execute(source, host=host, may_control_obs=True)
    assert host.output == ["NoOverlay none NoOverlay NoOverlay"]


def test_raid_placeholders() -> None:
    source: Final = 'function main(target: User) { chat.send("{raid.start(target)} {raid.cancel()}"); }'
    viewer: Final = FakeHost(caller=ANN)
    execute(source, [BOB], host=viewer)
    assert viewer.output == ["NotAllowed NotAllowed"]
    broadcaster: Final = FakeHost(caller=BROADCASTER)
    execute(source, [BOB], host=broadcaster)
    assert broadcaster.output == ["Failed Failed"]


# The spec's examples that use these built-ins.


@pytest.mark.parametrize(
    ("verdict", "outcome", "expected"),
    [
        (Verdict.ALLOWED, TtsSayOutcome.PLAYED, ("Fulfill", ())),
        (Verdict.BLOCKED, TtsSayOutcome.PLAYED, ("Refund", ("That text isn't allowed.",))),
        (Verdict.ALLOWED, TtsSayOutcome.FAILED, ("Refund", ("Sorry, that did not work (Failed).",))),
    ],
)
def test_spec_tts_reward(verdict: Verdict, outcome: TtsSayOutcome, expected: tuple[str, tuple[str, ...]]) -> None:
    host: Final = FakeHost(tts_outcome=outcome)
    host.languages["Hallo Welt"] = TtsLanguage.GERMAN
    host.verdicts["Ann sagt: Hallo Welt"] = verdict
    decision: Final = execute(
        spec_examples.TTS_REWARD, host=host, kinds=[TriggerKind.REWARD], trigger=("Reward", (redemption("Hallo Welt"),))
    )
    assert isinstance(decision, EnumValue)
    assert decision == variant_value(decision.enum_type, *expected)
    said: Final = host.preview.recorded[0]
    assert isinstance(said, TtsEffect)
    assert (said.text, said.language) == ("Ann sagt: Hallo Welt", TtsLanguage.GERMAN)


def test_spec_event_alerts_for_a_follow() -> None:
    host: Final = FakeHost()
    host.assets["chime"] = Asset(id="as_chime", name="chime", kind=AssetKind.SOUND, url="/a/chime.mp3")
    follow: Final = record_class(BUILTIN_RECORDS["FollowEvent"])((ANN, Timestamp(NOW.ms)))
    execute(
        spec_examples.EVENT_ALERTS,
        host=host,
        kinds=[TriggerKind.FOLLOW, TriggerKind.CHEER, TriggerKind.RESUB_MESSAGE],
        trigger=("Follow", (follow,)),
    )
    recorded: Final = [effect for effect in host.preview.recorded if not isinstance(effect, StageWarningEffect)]
    assert recorded[0] == OverlayShowEffect(
        handle="preview-1",
        template="alert",
        text="Thanks for the follow, Ann!",
        enter=Animation.of(AnimationPreset.POP),
        layer_name=None,
    )
    assert recorded[1] == SoundEffect(asset="chime", url="/a/chime.mp3")
    assert isinstance(recorded[2], OverlayWaitEffect)


def test_spec_event_alerts_read_big_cheers_out() -> None:
    host: Final = FakeHost()
    cheer: Final = record_class(BUILTIN_RECORDS["CheerEvent"])((NONE, 500, "wow", "wow", NOW))
    execute(
        spec_examples.EVENT_ALERTS,
        host=host,
        kinds=[TriggerKind.FOLLOW, TriggerKind.CHEER, TriggerKind.RESUB_MESSAGE],
        trigger=("Cheer", (cheer,)),
    )
    said: Final = [effect for effect in host.preview.recorded if isinstance(effect, TtsEffect)]
    assert [effect.text for effect in said] == ["An anonymous cheerer says: wow"]


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        (BOB, "Go check out Bob at https://twitch.tv/bob!"),
        (DISCORD_DORA, "Shoutouts only work for Twitch users."),
    ],
)
def test_spec_shoutout(target: UserValue, expected: str) -> None:
    host: Final = FakeHost()
    execute(spec_examples.SHOUTOUT, [target], host=host, kinds=[TriggerKind.COMMAND, TriggerKind.CALLED])
    assert host.output == [expected]


def test_every_available_built_in_except_stores_signals_and_script_calls_is_implemented() -> None:
    implemented: Final = FakeHost().natives().functions
    missing: Final = [
        function.qualified_name
        for functions in NAMESPACE_FUNCTIONS.values()
        for function in functions.values()
        if function.status is not Status.PLANNED
        and function.in_scripts  # The attribute functions of role rules: `test_role_rules.py`.
        and function.namespace not in ("store", "signal", "scripts")
        and function.qualified_name not in implemented
    ]
    assert missing == []


def test_spec_command_arguments_reply() -> None:
    host: Final = FakeHost()
    execute(spec_examples.COMMAND_ARGUMENTS, [ANN, Duration(90_000), NONE], host=host)
    execute(spec_examples.COMMAND_ARGUMENTS, [BOB, Duration(5_000), "spam"], host=host)
    assert host.preview.recorded == [
        ChatMessageEffect("Ann: 1m 30s, -", is_reply=True),
        ChatMessageEffect("Bob: 5s, spam", is_reply=True),
    ]
