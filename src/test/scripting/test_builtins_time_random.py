"""`time.*`, `random.*`, `text.check/clean/language`, `log` and `parse<T>`/`as<T>` (spec §6.3.3, §6.3.8, §6.3.13, §4.13;
PR 12), with the fake host."""

import asyncio
from collections import Counter
from typing import Any
from typing import Final
from typing import Optional

import pytest

from chatbot2k.moderation.checks import Verdict
from chatbot2k.script_runs.budget import ExecutionBudget
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.script import check_script
from chatbot2k.scripting.diagnostics import DiagnosticCode
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.runtime.values import NONE
from chatbot2k.scripting.runtime.values import Duration
from chatbot2k.scripting.runtime.values import EnumValue
from chatbot2k.scripting.runtime.values import Timestamp
from chatbot2k.tts.types import TtsLanguage
from test.scripting.fake_host import NOW
from test.scripting.fake_host import FakeHost
from test.scripting.fake_host import compiled_script
from test.scripting.fake_host import failure
from test.scripting.fake_host import output
from test.scripting.fake_host import run


def value_of(expression: str, type_: str = "Int", host: Optional[FakeHost] = None, prelude: str = "") -> Any:  # noqa: ANN401
    source: Final = f"{prelude}function main() {{}}\nexport function f() ~> {type_} {{ {expression} }}\n"
    return run(source, function="f", host=host)


def variant_name(value: object) -> str:
    if not isinstance(value, EnumValue):
        raise AssertionError(value)
    return value.variant.name


def diagnostic_codes(source: str) -> list[DiagnosticCode]:
    parsed: Final = parse(source)
    if parsed.diagnostics:
        raise AssertionError(parsed.diagnostics)
    return [d.code for d in check_script(parsed.script, CheckContext.for_triggers([])).diagnostics]


# `time` (§6.3.8).


def test_time_now() -> None:
    assert value_of("time.now()", "Timestamp") == NOW


def test_time_since() -> None:
    host: Final = FakeHost()
    host.now = NOW.ms + 90_000
    assert value_of("time.since(time.from_unix(1_766_671_387))", "Duration", host) == Duration(90_000)


def test_time_from_unix() -> None:
    assert value_of("time.from_unix(1_766_671_387)", "Timestamp") == Timestamp(1_766_671_387_000)
    assert value_of('"{time.from_unix(0)}"', "String") == "1970-01-01 00:00:00 UTC"


def test_time_wait_pauses_the_run_and_treats_negative_as_zero() -> None:
    host: Final = FakeHost()
    run("function main() { time.wait(2s); time.wait(-5s); }", host=host)
    assert host.waited == [2000, 0]


def test_time_wait_counts_as_waiting() -> None:
    host: Final = FakeHost()
    budget: Final = ExecutionBudget()
    script: Final = compiled_script("function main() { time.wait(1s); }", host)
    asyncio.run(script.run(host.run(budget=budget)))
    assert host.waited == [1000]
    assert not budget.is_waiting


def test_time_wait_is_refused_in_lambdas() -> None:
    codes: Final = diagnostic_codes("export function f() ~> List<Int> { [1].map(|x| { time.wait(1s); x }) }\n")
    assert DiagnosticCode.IMPURE_LAMBDA in codes


def test_time_now_is_allowed_in_lambdas_but_not_in_constants() -> None:
    assert value_of("[1].map(|_x| time.now()).length()") == 1
    codes: Final = diagnostic_codes(
        "const START: Timestamp = time.now();\nexport function f() ~> Timestamp { START }\n"
    )
    assert codes == [DiagnosticCode.CONSTANT_INITIALIZER]


# `random` (§6.3.8).


def test_random_int_is_inclusive() -> None:
    host: Final = FakeHost()
    values: Final = {value_of("random.int(1, 3)", host=host) for _ in range(100)}
    assert values == {1, 2, 3}
    assert value_of("random.int(5, 5)") == 5


def test_random_int_with_min_above_max_fails_the_run() -> None:
    message: Final = failure("function main() {}\nexport function f() ~> Int { random.int(3, 1) }\n", function="f")
    assert message.message == "`random.int` needs `min` ≤ `max`, got 3 and 1"


def test_random_float() -> None:
    host: Final = FakeHost()
    for _ in range(50):
        assert 1.5 <= value_of("random.float(1.5, 2.5)", "Float", host) <= 2.5


def test_random_choice() -> None:
    host: Final = FakeHost()
    assert {value_of('random.choice(["a", "b"])', "String?", host) for _ in range(50)} == {"a", "b"}
    assert value_of("let xs: List<Int> = []; random.choice(xs)", "Int?") is NONE


def test_random_shuffle() -> None:
    host: Final = FakeHost()
    results: Final = [value_of("random.shuffle([1, 2, 3, 4])", "List<Int>", host) for _ in range(20)]
    assert all(sorted(result) == [1, 2, 3, 4] for result in results)
    assert len(set(results)) > 1


def test_random_chance() -> None:
    host: Final = FakeHost()
    assert value_of("random.chance(0.0)", "Bool", host) is False
    assert value_of("random.chance(1.0)", "Bool", host) is True
    counts: Final = Counter(value_of("random.chance(0.5)", "Bool", host) for _ in range(200))
    assert counts[True] > 50 and counts[False] > 50


def test_random_uses_the_hosts_random_numbers() -> None:
    first: Final = [value_of("random.int(1, 1000)", host=FakeHost(seed=7))]
    second: Final = [value_of("random.int(1, 1000)", host=FakeHost(seed=7))]
    assert first == second


# `text` (§6.3.3).


def test_text_check() -> None:
    host: Final = FakeHost()
    host.verdicts["bad words"] = Verdict.BLOCKED
    host.verdicts["maybe"] = Verdict.UNCERTAIN
    assert variant_name(value_of('text.check("hello")', "CheckResult", host)) == "Allowed"
    assert variant_name(value_of('text.check("bad words")', "CheckResult", host)) == "Blocked"
    assert variant_name(value_of('text.check("maybe")', "CheckResult", host)) == "Uncertain"


def test_text_clean_removes_links_and_noise() -> None:
    assert value_of('text.clean("look  https://example.com  here")', "String") == "look here"


def test_text_language() -> None:
    host: Final = FakeHost()
    host.languages["Guten Morgen"] = TtsLanguage.GERMAN
    assert variant_name(value_of('text.language("Good morning")', "Language", host)) == "En"
    assert variant_name(value_of('text.language("Guten Morgen")', "Language", host)) == "De"


# `log` (§6.3.13).


def test_log_writes_to_the_runs_log() -> None:
    assert output('function main() { let xs = [1, 2]; log("values: {xs:?}"); }') == ["values: [1, 2]"]


def test_log_counts_as_pure() -> None:
    assert value_of('[1, 2].map(|x| { log("{x}"); x }).sum()') == 3


def test_log_can_be_shadowed() -> None:
    assert value_of("let log = 3; log + 1") == 4


# `parse<T>` (§4.13).


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("42", 42),
        ("-7", -7),
        ("+7", 7),
        ("  1_000  ", 1000),
        ("1__0", NONE),
        ("_1", NONE),
        ("1.5", NONE),
        ("abc", NONE),
        ("", NONE),
        ("٣", NONE),  # Only ASCII digits.
        ("9" * 2000, NONE),  # Beyond the `Int` limit.
    ],
)
def test_parse_int(text: str, expected: object) -> None:
    assert value_of(f'parse<Int>("{text}")', "Int?") == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("3.25", 3.25),
        ("3", 3.0),
        ("-0.5", -0.5),
        (" 1e3 ", 1000.0),
        (".5", 0.5),
        ("nan", NONE),
        ("inf", NONE),
        ("-Infinity", NONE),
        ("1e999", NONE),  # Overflows to infinity.
        ("x", NONE),
    ],
)
def test_parse_float(text: str, expected: object) -> None:
    result: Final = value_of(f'parse<Float>("{text}")', "Float?")
    assert result == expected
    if expected is not NONE:
        assert isinstance(result, float)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("true", True),
        ("FALSE", False),
        ("yes", True),
        ("No", False),
        ("on", True),
        ("off", False),
        ("1", NONE),
        ("maybe", NONE),
    ],
)
def test_parse_bool(text: str, expected: object) -> None:
    assert value_of(f'parse<Bool>("{text}")', "Bool?") == expected


@pytest.mark.parametrize(
    ("text", "expected_ms"),
    [
        ("90s", 90_000),
        ("1m30s", 90_000),
        ("1h 5m", 3_900_000),
        ("500ms", 500),
        ("2H", 7_200_000),
        ("45", 45_000),  # A bare number means seconds.
        ("0s", 0),
        ("1m 2s 3ms", 62_003),
        ("30s 1m", None),  # Largest unit first.
        ("1m1m", None),
        ("1.5s", None),
        ("-5s", None),
        ("5 minutes", None),
        ("", None),
    ],
)
def test_parse_duration(text: str, expected_ms: Optional[int]) -> None:
    result: Final = value_of(f'parse<Duration>("{text}")', "Duration?")
    assert result == (NONE if expected_ms is None else Duration(expected_ms))


_KIND: Final = "enum Kind { Follow, GiftSubs }\n"


@pytest.mark.parametrize(
    ("text", "expected"),
    [("Follow", "Follow"), ("follow", "Follow"), ("gift_subs", "GiftSubs"), ("GIFTSUBS", "GiftSubs"), ("x", None)],
)
def test_parse_an_own_enum(text: str, expected: Optional[str]) -> None:
    result: Final = value_of(f'parse<Kind>("{text}")', "Kind?", prelude=_KIND)
    assert (None if result is NONE else variant_name(result)) == expected


@pytest.mark.parametrize(
    ("type_", "text", "expected"),
    [
        ("Platform", "discord", "Discord"),
        ("Level", "VIP", "Vip"),
        ("Language", "de", "De"),
        ("HypeTrainType", "golden_kappa", "GoldenKappa"),
        ("RunOrigin", "test_on_stream", "TestOnStream"),
    ],
)
def test_parse_a_built_in_enum(type_: str, text: str, expected: str) -> None:
    assert variant_name(value_of(f'parse<{type_}>("{text}")', f"{type_}?")) == expected


def test_parse_a_name_type_looks_the_name_up_when_called() -> None:
    host: Final = FakeHost()
    host.names["Asset"] = {"chime"}
    host.names["Clip"] = {"airhorn"}
    assert value_of('parse<Asset>("Chime")', "Asset?", host) == "chime"
    assert value_of('parse<Asset>("gone")', "Asset?", host) is NONE
    assert value_of('parse<Clip>("airhorn")', "Clip?", host) == "airhorn"
    assert value_of('parse<Template>("chime")', "Template?", host) is NONE
    assert value_of('parse<Layer>("")', "Layer?", host) is NONE


@pytest.mark.parametrize("target", ["Trigger", "User", "String", "List<Int>", "Mood"])
def test_parse_of_other_types_is_an_error(target: str) -> None:
    source: Final = (
        "enum Mood { Happy, Sad(reason: String) }\n"
        + f'function main(trigger: Trigger) {{ let Trigger::Command(_c) = trigger; let _x = parse<{target}>("x"); }}\n'
    )
    parsed: Final = parse(source)
    from chatbot2k.scripting.catalogue.triggers import TriggerKind  # noqa: PLC0415

    codes: Final = [
        d.code for d in check_script(parsed.script, CheckContext.for_triggers([TriggerKind.COMMAND])).diagnostics
    ]
    assert DiagnosticCode.INVALID_PARSE_TARGET in codes


# `as<T>` (§4.13).


@pytest.mark.parametrize(
    ("expression", "type_", "expected"),
    [
        ("as<Float>(3)", "Float", 3.0),
        ("as<Int>(2.7)", "Int", 2),
        ("as<Int>(-2.7)", "Int", -2),
        ("as<Int>(true)", "Int", 1),
        ("as<Int>(false)", "Int", 0),
        ("as<String>(42)", "String", "42"),
        ("as<String>(0.1)", "String", "0.1"),
        ("as<String>(true)", "String", "true"),
        ("as<String>(1h + 2m + 3s)", "String", "1h 2m 3s"),
        ("as<String>(time.now())", "String", "2025-12-25 14:03:07 UTC"),
        ("as<String>(Platform::Twitch)", "String", "Twitch"),
    ],
)
def test_as(expression: str, type_: str, expected: object) -> None:
    assert value_of(expression, type_) == expected


def test_as_beyond_the_float_range_fails_the_run() -> None:
    found: Final = failure(
        "function main() {}\nexport function f() ~> Float { as<Float>(2.pow(2000)) }\n", function="f"
    )
    assert found.message == "the result isn't a finite number (it's NaN or infinite)"


@pytest.mark.parametrize(
    ("expression", "code"),
    [
        ("as<Int>(5)", DiagnosticCode.NEEDLESS_CAST),
        ("as<Int>(5s)", DiagnosticCode.INVALID_CAST),
        ("as<Float>(5s)", DiagnosticCode.INVALID_CAST),
        ('as<Int>("5")', DiagnosticCode.INVALID_CAST),
        ("as<Bool>(1)", DiagnosticCode.INVALID_CAST),
    ],
)
def test_other_casts_are_errors(expression: str, code: DiagnosticCode) -> None:
    assert diagnostic_codes(f"export function f() {{ let _x = {expression}; }}\n") == [code]
