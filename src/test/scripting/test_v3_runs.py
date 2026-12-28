"""`run_v3_script()` (PR 14): who may run a script from chat (§5.9), where its chat messages go, and where errors go
(§7.5)."""

from typing import Final

import pytest

from chatbot2k.roles.audiences import BROADCASTER_ONLY
from chatbot2k.roles.audiences import NO_RESTRICTION
from chatbot2k.roles.audiences import Audience
from chatbot2k.roles.audiences import role_audience
from chatbot2k.script_runs.preview_effects import ChatMessageEffect
from chatbot2k.script_runs.preview_effects import PreviewEffects
from chatbot2k.scripting.builtins.host import Origin
from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.builtins.users import user_value
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.checker.role_enum import RoleKey
from chatbot2k.scripting.checker.role_enum import role_enum
from chatbot2k.scripting.libraries import Imports
from chatbot2k.scripting.runtime import runs
from chatbot2k.scripting.runtime.runs import ChatPatternStart
from chatbot2k.scripting.runtime.runs import CommandStart
from chatbot2k.scripting.runtime.runs import V3Script
from chatbot2k.scripting.runtime.runs import prepare_v3_script
from chatbot2k.types.chat_platform import ChatPlatform
from test.roles_fakes import BUILTIN_ROLES
from test.roles_fakes import MODERATORS_ID
from test.roles_fakes import twitch_badges
from test.scripting.v3_runs import NOW_MS
from test.scripting.v3_runs import FakeChat
from test.scripting.v3_runs import chat_message
from test.scripting.v3_runs import command
from test.scripting.v3_runs import prepare
from test.scripting.v3_runs import run
from test.scripting.v3_runs import targets_of

MODERATORS: Final = role_audience(MODERATORS_ID)
SAY: Final = 'function main(words: List<String>) { chat.reply(words.join(" ")); }'


@pytest.mark.parametrize(
    ("permission", "level", "vip", "allowed"),
    [
        (NO_RESTRICTION, "Regular", False, True),
        (MODERATORS, "Regular", False, False),
        (MODERATORS, "Regular", True, False),  # VIPs aren't moderators.
        (MODERATORS, "Moderator", False, True),
        (MODERATORS, "Broadcaster", False, True),  # The broadcaster passes every audience.
        (BROADCASTER_ONLY, "Moderator", False, False),
        (BROADCASTER_ONLY, "Broadcaster", False, True),
    ],
)
def test_the_permission_setting_decides_who_may_run_a_command(
    permission: Audience, level: str, vip: bool, allowed: bool
) -> None:
    chat: Final = FakeChat()
    say: Final = command("!say hello there", chat=chat, level=level, vip=vip)
    effects: Final = PreviewEffects()
    result: Final = run(
        prepare(SAY, permission=permission),
        CommandStart(command=say, time_ms=NOW_MS),
        targets=targets_of(say.source_message),
        effects=effects,
    )
    assert result.ran is allowed
    if allowed:
        assert effects.recorded == [ChatMessageEffect("hello there", is_reply=True)]
    else:
        assert result.refused == (
            "Only the broadcaster may run this script."
            if permission == BROADCASTER_ONLY
            else "Only members of the role Moderators may run this script."
        )
        assert effects.recorded == []
        assert chat.sent == []  # Like every command: nothing is answered.


def test_the_permission_setting_applies_to_chat_patterns_too() -> None:
    script: Final = prepare(
        'function main() { chat.reply("pattern"); }', [TriggerKind.CHAT_PATTERN], permission=MODERATORS
    )
    viewer: Final = run(script, ChatPatternStart(message=chat_message("gg"), time_ms=NOW_MS))
    moderator: Final = run(script, ChatPatternStart(message=chat_message("gg", level="Moderator"), time_ms=NOW_MS))
    assert not viewer.ran
    assert moderator.ran and moderator.error is None


def test_a_discord_administrator_is_a_moderator() -> None:
    script: Final = prepare(SAY, permission=MODERATORS)
    chat: Final = FakeChat(ChatPlatform.DISCORD)
    admin: Final = command("!say hi", chat=chat, level="Moderator")
    viewer: Final = command("!say hi", chat=chat, user_id="2")
    assert run(script, CommandStart(command=admin, time_ms=NOW_MS)).ran
    assert not run(script, CommandStart(command=viewer, time_ms=NOW_MS)).ran


def test_a_role_that_is_unknown_admits_nobody_but_the_broadcaster() -> None:
    script: Final = prepare(SAY, permission=role_audience(999))
    moderator: Final = run(script, CommandStart(command=command("!say hi", level="Moderator"), time_ms=NOW_MS))
    broadcaster: Final = run(script, CommandStart(command=command("!say hi", level="Broadcaster"), time_ms=NOW_MS))
    assert not moderator.ran and broadcaster.ran


def test_commands_from_a_chat_without_senders_dont_run() -> None:
    say: Final = command("!say hi")
    anonymous: Final = say._replace(source_message=say.source_message._replace(sender=None))
    result: Final = run(prepare(SAY), CommandStart(command=anonymous, time_ms=NOW_MS))
    assert not result.ran
    assert result.refused == "The chat doesn't say who sent the command."


# --- Where chat messages go ---


@pytest.mark.parametrize("platform", [ChatPlatform.TWITCH, ChatPlatform.DISCORD])
def test_live_runs_send_to_the_commands_chat_and_really_reply(platform: ChatPlatform) -> None:
    chat: Final = FakeChat(platform)
    hello: Final = command("!hello", chat=chat)
    result: Final = run(
        prepare('function main() { chat.send("to everyone"); chat.reply("to you"); }'),
        CommandStart(command=hello, time_ms=NOW_MS),
        targets=targets_of(hello.source_message),
        live=True,  # The live effects, with the chat targets of the message.
    )
    assert result.error is None, result.error
    assert chat.sent == [("to everyone", False), ("to you", True)]


# --- Where errors go (§7.5) ---

_FAILING: Final = 'function main(n: Int) { log("{100 / n}"); }'


def test_a_failing_live_command_replies_with_the_error() -> None:
    chat: Final = FakeChat()
    divide: Final = command("!divide 0", chat=chat)
    result: Final = run(
        prepare(_FAILING), CommandStart(command=divide, time_ms=NOW_MS), targets=targets_of(divide.source_message)
    )
    assert result.ran
    assert result.error is not None and result.error_line == 1
    assert chat.sent == [(f"An error occurred while executing the script '!divide': {result.error}", True)]


def test_a_failing_test_run_doesnt_reply() -> None:
    chat: Final = FakeChat()
    divide: Final = command("!divide 0", chat=chat)
    result: Final = run(
        prepare(_FAILING),
        CommandStart(command=divide, time_ms=NOW_MS),
        targets=targets_of(divide.source_message),
        origin=Origin.TEST_PREVIEW,
    )
    assert result.error is not None
    assert chat.sent == []


def test_the_run_reports_its_log_and_skipped_waits() -> None:
    result: Final = run(
        prepare('function main() { log("before"); time.wait(5s); log("after"); }'),
        CommandStart(command=command("!wait"), time_ms=NOW_MS),
        origin=Origin.TEST_PREVIEW,
    )
    assert result.log == ("before", "after")
    assert result.warnings == ("`time.wait` for 5s: not waited in this test.",)


# A test run's made-up sender (§7.7, #505 R9): it has the roles it was given, not those its rules would give it.

_ROLES: Final = role_enum([RoleKey(role_id, key) for role_id, key, *_ in BUILTIN_ROLES])
_HAS_ROLES: Final = """\
function main() {
    if let u = run.caller() {
        log("{u.has_role(Role::Moderators)} {u.has_role(Role::VIPs)} {u.is_broadcaster()}");
    }
}
"""


@pytest.mark.parametrize(
    ("roles", "is_broadcaster", "permission", "logged"),
    [
        (frozenset({MODERATORS_ID}), False, MODERATORS, "true false false"),
        (frozenset({3}), False, role_audience(3), "false true false"),
        (frozenset[int](), True, BROADCASTER_ONLY, "false false true"),
        (frozenset({3}), False, MODERATORS, None),
    ],
)
def test_a_test_runs_sender_has_the_roles_it_was_given(
    roles: frozenset[int], is_broadcaster: bool, permission: Audience, logged: str | None
) -> None:
    script: Final = prepare_v3_script(
        "test", _HAS_ROLES, [TriggerKind.COMMAND], permission=permission, imports=lambda _: Imports(role=_ROLES.enum)
    )
    assert isinstance(script, V3Script)
    # Made-up badges that the rules would grant Moderators for: they don't count.
    sender: Final = user_value(Platform.TWITCH, "test-alice", "alice", "Alice")
    start: Final = runs.TestCommandStart(
        name="test",
        words=(),
        arguments="",
        user=sender,
        time_ms=NOW_MS,
        facts=twitch_badges(moderator=True),
        is_broadcaster=is_broadcaster,
        roles=roles,
    )
    result: Final = run(script, start, origin=Origin.TEST_PREVIEW)
    if logged is None:
        assert not result.ran and result.refused == "Only members of the role Moderators may run this script."
    else:
        assert result.error is None and result.log == (logged,)
