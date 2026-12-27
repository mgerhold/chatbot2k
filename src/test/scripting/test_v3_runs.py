"""`run_v3_script()` (PR 14): who may run a script from chat (§5.9), where its chat messages go, and where errors go
(§7.5)."""

from typing import Final

import pytest

from chatbot2k.script_runs.preview_effects import ChatMessageEffect
from chatbot2k.script_runs.preview_effects import PreviewEffects
from chatbot2k.scripting.builtins.host import Origin
from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.builtins.users import user_value
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.runtime.runs import ChatPatternStart
from chatbot2k.scripting.runtime.runs import CommandStart
from chatbot2k.scripting.runtime.runs import Permission
from chatbot2k.scripting.runtime.runs import permits
from chatbot2k.types.chat_platform import ChatPlatform
from chatbot2k.types.permission_level import PermissionLevel
from test.scripting.v3_runs import NOW_MS
from test.scripting.v3_runs import FakeChat
from test.scripting.v3_runs import chat_message
from test.scripting.v3_runs import command
from test.scripting.v3_runs import prepare
from test.scripting.v3_runs import run
from test.scripting.v3_runs import targets_of

SAY: Final = 'function main(words: List<String>) { chat.reply(words.join(" ")); }'


@pytest.mark.parametrize(
    ("permission", "level", "vip", "allowed"),
    [
        (Permission.VIEWER, PermissionLevel.VIEWER, False, True),
        (Permission.MODERATOR, PermissionLevel.VIEWER, False, False),
        (Permission.MODERATOR, PermissionLevel.VIEWER, True, False),  # VIPs aren't moderators.
        (Permission.MODERATOR, PermissionLevel.MODERATOR, False, True),
        (Permission.MODERATOR, PermissionLevel.ADMIN, False, True),
        (Permission.BROADCASTER, PermissionLevel.MODERATOR, False, False),
        (Permission.BROADCASTER, PermissionLevel.ADMIN, False, True),
    ],
)
def test_the_permission_setting_decides_who_may_run_a_command(
    permission: Permission, level: PermissionLevel, vip: bool, allowed: bool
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
        assert result.refused == f"Only {permission.value}s and above may run this script."
        assert effects.recorded == []
        assert chat.sent == []  # Like every command: nothing is answered.


def test_the_permission_setting_applies_to_chat_patterns_too() -> None:
    script: Final = prepare(
        'function main() { chat.reply("pattern"); }', [TriggerKind.CHAT_PATTERN], permission=Permission.MODERATOR
    )
    viewer: Final = run(script, ChatPatternStart(message=chat_message("gg"), time_ms=NOW_MS))
    moderator: Final = run(
        script, ChatPatternStart(message=chat_message("gg", level=PermissionLevel.MODERATOR), time_ms=NOW_MS)
    )
    assert not viewer.ran
    assert moderator.ran and moderator.error is None


def test_permits_by_the_users_level() -> None:
    regular: Final = user_value(Platform.TWITCH, "1", "a", "A")
    moderator: Final = user_value(Platform.DISCORD, "2", "b", "B", "Moderator")
    assert permits(Permission.VIEWER, None)
    assert not permits(Permission.MODERATOR, None)
    assert not permits(Permission.MODERATOR, regular)
    assert permits(Permission.MODERATOR, moderator)
    assert not permits(Permission.BROADCASTER, moderator)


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
