"""Chat command arguments (spec §5.4): every argument type and its errors, optional and list parameters, usage lines,
and `User` arguments from Twitch (known users, then Twitch) and from Discord (mentions and known members)."""

import asyncio
import re
from collections.abc import Sequence
from datetime import UTC
from datetime import datetime
from typing import Final
from typing import Optional
from typing import cast

import pytest

from chatbot2k.chat_activity import Chatter
from chatbot2k.database.tables import TwitchChatterCount
from chatbot2k.database.tables import TwitchEventRecord
from chatbot2k.database.tables import TwitchStream
from chatbot2k.script_runs.preview_effects import ChatMessageEffect
from chatbot2k.script_runs.preview_effects import PreviewEffects
from chatbot2k.scripting.arguments import ArgumentError
from chatbot2k.scripting.arguments import parse_arguments
from chatbot2k.scripting.arguments import usage_line
from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.builtins.users import user_value
from chatbot2k.scripting.runtime.runs import CommandStart
from chatbot2k.scripting.runtime.runs import known_users
from chatbot2k.scripting.runtime.values import NONE
from chatbot2k.scripting.runtime.values import Duration
from chatbot2k.scripting.runtime.values import EnumValue
from chatbot2k.scripting.runtime.values import UserValue
from chatbot2k.types.chat_platform import ChatPlatform
from test.scripting import spec_examples
from test.scripting.v3_runs import NOW
from test.scripting.v3_runs import NOW_MS
from test.scripting.v3_runs import FakeChat
from test.scripting.v3_runs import RunAppState
from test.scripting.v3_runs import command
from test.scripting.v3_runs import discord_metadata
from test.scripting.v3_runs import prepare
from test.scripting.v3_runs import run
from test.scripting.v3_runs import targets_of

BOB: Final = user_value(Platform.TWITCH, "2", "bob", "Bob")
# The signature of the spec's example 1 (`spec_examples.GIVE_POINTS`) without its per-user store (PR 15).
GIVE: Final = """\
function main(target: User, amount: Int(1..=100)) {
    chat.reply("{target} gets {amount} points.");
}
"""


def using_parameters(source: str) -> str:
    """`main`'s empty body `{}` replaced by one that uses every parameter (unused parameters are errors)."""
    header: Final = re.search(r"function main\((.*?)\) \{\}", source)
    if header is None:
        return source
    names: Final = [part.split(":")[0].strip() for part in header.group(1).split(",") if part.strip()]
    body: Final = " ".join(f"{{{name}:?}}" for name in names)
    used: Final = f'{{ log("{body}"); }}' if names else "{}"
    return source.replace(header.group(0), f"function main({header.group(1)}) {used}")


def parsed(source: str, words: Sequence[str], *, users: Optional[dict[str, UserValue]] = None) -> object:
    """The values of `main`'s command arguments for these words (or the error)."""
    script: Final = prepare(using_parameters(source))

    async def find_user(word: str) -> Optional[UserValue]:
        return (users or {}).get(word.removeprefix("@").lower())

    def resolve_name(kind: str, name: str) -> Optional[str]:
        if (kind, name) in {("Asset", "logo"), ("Asset", "as_logo")}:
            return "as_logo"  # Viewers type the name, scripts get the ID (#704).
        return name if (kind, name) in {("Clip", "airhorn"), ("Template", "alert"), ("Layer", "top")} else None

    result: Final = asyncio.run(
        parse_arguments(words, script.signature, find_user=find_user, resolve_name=resolve_name)
    )
    return result.message if isinstance(result, ArgumentError) else result


def usage(source: str, name: str = "cmd") -> str:
    return usage_line(name, prepare(using_parameters(source)).signature)


# --- Every argument type ---


def test_strings_are_one_word_each() -> None:
    assert parsed("function main(a: String, b: String) {}", ["hello", "two words"]) == ["hello", "two words"]


def test_whole_numbers_with_an_optional_sign() -> None:
    assert parsed("function main(a: Int, b: Int) {}", ["+5", "-12"]) == [5, -12]
    assert parsed("function main(amount: Int) {}", ["abc"]) == "'abc' is not a whole number (amount)."
    assert parsed("function main(amount: Int) {}", ["1.5"]) == "'1.5' is not a whole number (amount)."


def test_floats_are_finite_decimals() -> None:
    assert parsed("function main(x: Float) {}", ["2.5"]) == [2.5]
    assert parsed("function main(x: Float) {}", ["3"]) == [3.0]
    for word in ("nan", "inf", "x"):
        assert parsed("function main(x: Float) {}", [word]) == f"'{word}' is not a number (x)."


@pytest.mark.parametrize(
    ("word", "value"),
    [("true", True), ("YES", True), ("on", True), ("false", False), ("No", False), ("OFF", False)],
)
def test_bools_accept_true_yes_on_and_their_opposites(word: str, value: bool) -> None:
    assert parsed("function main(flag: Bool) {}", [word]) == [value]


def test_a_word_that_isnt_a_bool() -> None:
    assert parsed("function main(flag: Bool) {}", ["maybe"]) == (
        "'maybe' is not yes or no (true/false, yes/no, on/off) (flag)."
    )


def test_bounded_whole_numbers_must_be_in_their_range() -> None:
    source: Final = "function main(amount: Int(1..=100)) {}"
    assert parsed(source, ["1"]) == [1]
    assert parsed(source, ["100"]) == [100]
    assert parsed(source, ["101"]) == "'101' is not from 1 to 100 (amount)."
    assert parsed(source, ["0"]) == "'0' is not from 1 to 100 (amount)."
    assert parsed("function main(n: Int(0..<10)) {}", ["10"]) == "'10' is not from 0 to below 10 (n)."


def test_bounded_floats_and_constant_bounds() -> None:
    assert parsed("function main(x: Float(0.5..=2.0)) {}", ["2.0"]) == [2.0]
    assert parsed("function main(x: Float(0.5..=2.0)) {}", ["2.5"]) == "'2.5' is not from 0.5 to 2.0 (x)."
    source: Final = "const MAX: Int = 3;\nfunction main(n: Int(1..=MAX)) {}"
    assert parsed(source, ["3"]) == [3]
    assert parsed(source, ["4"]) == "'4' is not from 1 to 3 (n)."
    assert usage(source) == "Usage: !cmd <n: 1..=3>"


def test_durations() -> None:
    source: Final = "function main(length: Duration) {}"
    assert parsed(source, ["500ms"]) == [Duration(500)]
    assert parsed(source, ["1m30s"]) == [Duration(90_000)]
    assert parsed(source, ["1h 5m"]) == [Duration(3_900_000)]
    assert parsed(source, ["45"]) == [Duration(45_000)]  # A bare number means seconds.
    assert parsed(source, ["soon"]) == "'soon' is not a duration like 30s, 5m or 1m30s (length)."
    assert parsed(source, ["0s"]) == "'0s' is not longer than 0s (length)."


def test_users_are_looked_up() -> None:
    source: Final = "function main(target: User) {}"
    assert parsed(source, ["@Bob"], users={"bob": BOB}) == [BOB]
    assert parsed(source, ["nobody"]) == "'nobody' is not a user the bot can find (target)."


def test_name_types_must_exist() -> None:
    assert parsed("function main(c: Clip) {}", ["AirHorn"]) == ["airhorn"]  # Names are kept lowercase.
    assert parsed("function main(c: Clip) {}", ["moo"]) == "'moo' is not a soundboard clip (c)."
    assert parsed("function main(a: Asset, t: Template, l: Layer) {}", ["Logo", "alert", "top"]) == [
        "as_logo",  # Viewers type an asset's name; the script gets its ID (#704).
        "alert",
        "top",
    ]
    assert parsed("function main(a: Asset) {}", ["x"]) == "'x' is not a Stage asset (a)."
    assert parsed("function main(t: Template) {}", ["x"]) == "'x' is not a template (t)."
    assert parsed("function main(l: Layer) {}", ["x"]) == "'x' is not a layer (l)."


def test_enums_without_data_by_variant_name() -> None:
    source: Final = "enum Mode { Quiet, VeryLoud }\nfunction main(mode: Mode) {}"
    for word in ("quiet", "QUIET", "very_loud", "VeryLoud", "veryloud"):
        value = parsed(source, [word])
        assert isinstance(value, list) and isinstance(value[0], EnumValue)
    assert parsed(source, ["loud"]) == "'loud' is not one of: quiet, very_loud (mode)."
    assert usage(source) == "Usage: !cmd <mode: quiet|very_loud>"


def test_built_in_enums_as_arguments() -> None:
    value: Final = parsed("function main(p: Platform, s: Side, lang: Language) {}", ["discord", "top", "de"])
    assert isinstance(value, list)
    names: Final[list[str]] = [v.variant.name for v in cast(list[object], value) if isinstance(v, EnumValue)]
    assert names == ["Discord", "Top", "De"]


# --- Optional and list parameters, the number of words ---


def test_trailing_optional_parameters_may_be_missing() -> None:
    source: Final = "function main(a: Int, b: Int?, c: String?) {}"
    assert parsed(source, ["1"]) == [1, NONE, NONE]
    assert parsed(source, ["1", "2"]) == [1, 2, NONE]
    assert parsed(source, ["1", "2", "x"]) == [1, 2, "x"]
    assert parsed(source, ["1", "zwei"]) == "'zwei' is not a whole number (b)."


def test_a_final_list_takes_all_remaining_words() -> None:
    source: Final = "function main(n: Int, words: List<String>) {}"
    assert parsed(source, ["1"]) == [1, ()]
    assert parsed(source, ["1", "a", "b c"]) == [1, ("a", "b c")]
    assert parsed("function main(numbers: List<Int>) {}", ["1", "2", "x"]) == "'x' is not a whole number (numbers)."


def test_missing_and_extra_words() -> None:
    assert parsed("function main(a: Int, b: Int) {}", ["1"]) == "The argument b is missing."
    assert parsed("function main(a: Int) {}", ["1", "2"]) == "There is one word too many."
    assert parsed("function main() {}", ["1", "2"]) == "There are 2 words too many."


def test_usage_lines_are_generated_from_the_signature() -> None:
    assert usage(GIVE, "give") == "Usage: !give <target: user> <amount: 1..=100>"
    assert usage(spec_examples.COMMAND_ARGUMENTS, "ban") == (
        "Usage: !ban <target: user> <length: duration> [reason: word]"
    )
    assert usage(spec_examples.MUTABLE_COMMAND_ARGUMENTS) == "Usage: !cmd <amount: 1..=100> <words: word…>"
    assert usage("function main(t: Trigger, x: Float, f: Bool, c: Clip) {}") == (
        "Usage: !cmd <x: number> <f: yes/no> <c: soundboard clip>"
    )


# --- Whole runs: the script doesn't run when the arguments don't fit ---


def test_wrong_arguments_reply_with_the_error_and_the_usage_line() -> None:
    script: Final = prepare(GIVE)
    chat: Final = FakeChat()
    give: Final = command("!give @bob abc", chat=chat)
    effects: Final = PreviewEffects()
    result: Final = run(
        script,
        CommandStart(command=give, time_ms=NOW_MS),
        targets=targets_of(give.source_message),
        effects=effects,
        twitch_lookup=lambda _login: _found(BOB),
    )
    message: Final = "'abc' is not a whole number (amount). Usage: !give <target: user> <amount: 1..=100>"
    assert not result.ran
    assert result.refused == message
    assert chat.sent == [(message, True)]
    assert effects.recorded == []


def test_the_spec_example_with_typed_arguments_runs() -> None:
    script: Final = prepare(spec_examples.COMMAND_ARGUMENTS)
    effects: Final = PreviewEffects()
    result: Final = run(
        script,
        CommandStart(command=command("!ban bob 1m30s"), time_ms=NOW_MS),
        effects=effects,
        twitch_lookup=lambda _login: _found(BOB),
    )
    assert result.error is None
    assert effects.recorded == [ChatMessageEffect("Bob: 1m 30s, -", is_reply=True)]


def test_mutable_command_arguments() -> None:
    effects: Final = PreviewEffects()
    run(
        prepare(spec_examples.MUTABLE_COMMAND_ARGUMENTS),
        CommandStart(command=command('!add 5 a "b c" d'), time_ms=NOW_MS),
        effects=effects,
    )
    assert effects.recorded == [ChatMessageEffect("8", is_reply=True)]


def test_test_runs_parse_arguments_the_same_way_but_dont_reply() -> None:
    from chatbot2k.scripting.builtins.host import Origin  # noqa: PLC0415

    chat: Final = FakeChat()
    give: Final = command("!give", chat=chat)
    result: Final = run(
        prepare(GIVE),
        CommandStart(command=give, time_ms=NOW_MS),
        targets=targets_of(give.source_message),
        origin=Origin.TEST_PREVIEW,
    )
    assert result.refused == "The argument target is missing. Usage: !give <target: user> <amount: 1..=100>"
    assert chat.sent == []


async def _found(user: UserValue) -> Optional[UserValue]:
    return user


# --- `User` from Twitch: known users first, then Twitch ---


def _user_reply(source_command: str, app_state: RunAppState) -> list[ChatMessageEffect]:
    effects: Final = PreviewEffects()
    result: Final = run(
        prepare('function main(target: User) { chat.reply("{target.key} {target.login} {target.name}"); }'),
        CommandStart(command=command(source_command), time_ms=NOW_MS),
        app_state=app_state,
        effects=effects,
    )
    assert result.error is None, result
    return [effect for effect in effects.recorded if isinstance(effect, ChatMessageEffect)]


def test_twitch_users_seen_in_the_chat_are_known() -> None:
    app_state: Final = RunAppState()
    with app_state.database._session() as session:  # pyright: ignore[reportPrivateUsage]
        session.add(TwitchStream(id=1, twitch_stream_id="s0", started_at=NOW))
        session.commit()
        session.add(
            TwitchChatterCount(
                stream_id=1, user_id="42", user_login="cozy__wolf", user_display_name="CozyWolf", last_message_at=NOW
            )
        )
        session.commit()
    assert _user_reply("!so @cozywolf", app_state) == [ChatMessageEffect("twitch:42 cozy__wolf CozyWolf", True)]
    assert _user_reply("!so COZY__WOLF", app_state) == [ChatMessageEffect("twitch:42 cozy__wolf CozyWolf", True)]


def test_twitch_users_of_the_event_log_are_known() -> None:
    app_state: Final = RunAppState()
    app_state.database.add_twitch_event(
        TwitchEventRecord(
            message_id="m1",
            kind="follow",
            occurred_at=NOW,
            user_id="7",
            user_login="newfollower",
            user_display_name="NewFollower",
            raw_payload="{}",
        )
    )
    assert _user_reply("!so newfollower", app_state) == [ChatMessageEffect("twitch:7 newfollower NewFollower", True)]


def test_twitch_users_chatting_in_the_current_stream_are_known() -> None:
    app_state: Final = RunAppState()
    found: Final = known_users(app_state)
    assert found("ann", Platform.TWITCH) is None
    asyncio.run(_start_stream(app_state))
    app_state.chat_activity.count_message(Chatter(user_id="5", login="ann", display_name="Ann"))
    user: Final = found("@Ann", Platform.TWITCH)
    assert user is not None and tuple(user)[:5][2:] == ("5", "ann", "Ann")


async def _start_stream(app_state: RunAppState) -> None:
    from chatbot2k.twitch_events.models import StreamOnlineEvent  # noqa: PLC0415
    from chatbot2k.twitch_events.models import TwitchUser  # noqa: PLC0415

    broadcaster: Final = TwitchUser(user_id="9", login="streamer", display_name="Streamer")
    await app_state.chat_activity.stream_started(
        StreamOnlineEvent(
            message_id="on", timestamp=NOW, broadcaster=broadcaster, stream_id="s1", stream_type="live", started_at=NOW
        )
    )


def test_unknown_twitch_users_are_asked_from_twitch() -> None:
    asked: Final[list[str]] = []

    async def twitch(login: str) -> Optional[UserValue]:
        asked.append(login)
        return user_value(Platform.TWITCH, "99", "raider", "Raider") if login == "raider" else None

    effects: Final = PreviewEffects()
    script: Final = prepare('function main(target: User) { chat.reply("{target.key}"); }')
    run(script, CommandStart(command=command("!so @raider"), time_ms=NOW_MS), effects=effects, twitch_lookup=twitch)
    assert effects.recorded == [ChatMessageEffect("twitch:99", is_reply=True)]
    result: Final = run(script, CommandStart(command=command("!so ghost"), time_ms=NOW_MS), twitch_lookup=twitch)
    assert result.refused == "'ghost' is not a user the bot can find (target). Usage: !so <target: user>"
    assert asked == ["raider", "ghost"]


def test_the_broadcaster_is_known() -> None:
    app_state: Final = RunAppState()
    app_state.database.add_twitch_event(
        TwitchEventRecord(
            message_id="m2",
            kind="raid",
            occurred_at=datetime(2025, 1, 1, tzinfo=UTC),
            user_id="9",
            user_login="streamer",
            user_display_name="Streamer",
            raw_payload="{}",
        )
    )
    user: Final = known_users(app_state)("streamer", Platform.TWITCH)
    assert user is not None
    assert tuple(user)[2:] == ("9", "streamer", "Streamer")


# --- `User` from Discord: mentions and known members, never Twitch ---


def test_discord_commands_find_mentioned_users_and_known_members() -> None:
    asked: Final[list[str]] = []

    async def twitch(login: str) -> Optional[UserValue]:
        asked.append(login)
        return BOB

    metadata: Final = discord_metadata(mentions=[(123, "dora", "Dora")], members=[(456, "eve", "Eve")])
    script: Final = prepare('function main(target: User) { chat.reply("{target.key} {target.platform}"); }')
    for word, expected in (("<@123>", "discord:123 Discord"), ("@eve", "discord:456 Discord")):
        effects = PreviewEffects()
        result = run(
            script,
            CommandStart(
                command=command(f"!hug {word}", chat=FakeChat(ChatPlatform.DISCORD), meta_data=metadata), time_ms=NOW_MS
            ),
            effects=effects,
            twitch_lookup=twitch,
        )
        assert result.error is None, result
        assert effects.recorded == [ChatMessageEffect(expected, is_reply=True)]
    missing: Final = run(
        script,
        CommandStart(command=command("!hug bob", chat=FakeChat(ChatPlatform.DISCORD), meta_data=metadata), time_ms=0),
        twitch_lookup=twitch,
    )
    assert missing.refused == "'bob' is not a user the bot can find (target). Usage: !hug <target: user>"
    assert asked == []  # No Twitch fallback on Discord.
