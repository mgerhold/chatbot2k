"""Tests for the rule language of roles (#505, R3, `chatbot2k.scripting.rules`): the rule check context, the `users.*`
attribute functions as catalogued, `User.has_role` with the generated `Role` enum, the trusted analysis and the cycle
check."""

import inspect
from typing import Final

import pytest

from chatbot2k.scripting.blocks.palette import offered
from chatbot2k.scripting.builtins import pure_natives
from chatbot2k.scripting.catalogue.functions import NAMESPACE_FUNCTIONS
from chatbot2k.scripting.catalogue.methods import METHODS
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.checker.script import check_script
from chatbot2k.scripting.diagnostics import DiagnosticCode
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.rules import BROADCASTER
from chatbot2k.scripting.rules import RoleKey
from chatbot2k.scripting.rules import Roles
from chatbot2k.scripting.rules import RuleCheck
from chatbot2k.scripting.rules import check_rule
from chatbot2k.scripting.rules import compile_rule
from chatbot2k.scripting.rules import cycle_diagnostic
from chatbot2k.scripting.rules import default_rule_natives
from chatbot2k.scripting.rules import find_cycle
from chatbot2k.scripting.rules import role_enum
from chatbot2k.scripting.rules import trusted_roles
from test.scripting.checker_helpers import SCRIPT

C: Final = DiagnosticCode
_ROLES: Final = role_enum([RoleKey(2, "Subscribers"), RoleKey(1, "Everyone"), RoleKey(3, "Regulars")])

_ATTRIBUTES: Final = {
    "is_twitch_moderator": True,
    "is_vip": True,
    "is_subscriber": False,
    "sub_tier": False,
    "sub_months": False,
    "is_founder": False,
    "follow_age": False,
    "account_age": False,
    "chat_messages": False,
    "streams_chatted": False,
    "has_discord_role": True,
    "is_discord_admin": True,
    "discord_member_since": False,
    "is_booster": False,
    "is_linked": True,
    "hand_picked": True,
}


def _ok(source: str, roles: Roles = _ROLES) -> RuleCheck:
    checked: Final = check_rule(source, roles)
    assert checked.diagnostics == (), checked.diagnostics
    return checked


def _codes(source: str) -> list[DiagnosticCode]:
    return [diagnostic.code for diagnostic in check_rule(source, _ROLES).diagnostics]


def _messages(source: str) -> str:
    return " | ".join(diagnostic.message for diagnostic in check_rule(source, _ROLES).diagnostics)


# The generated `Role` enum.


def test_the_role_enum_has_a_variant_per_role_by_id_and_the_broadcaster() -> None:
    assert [variant.name for variant in _ROLES.enum.variants] == ["Everyone", "Subscribers", "Regulars", BROADCASTER]
    assert all(variant.fields is None for variant in _ROLES.enum.variants)
    assert _ROLES.ids == {"Everyone": 1, "Subscribers": 2, "Regulars": 3}
    assert _ROLES.keys == {1: "Everyone", 2: "Subscribers", 3: "Regulars"}
    assert not _ROLES.enum.exhaustive


@pytest.mark.parametrize("key", ["Broadcaster", "regulars", "Two Words", ""])
def test_a_role_key_must_be_an_upper_camel_case_name_other_than_broadcaster(key: str) -> None:
    with pytest.raises(ValueError, match="can't be the key"):
        role_enum([RoleKey(1, key)])


def test_role_keys_are_distinct() -> None:
    with pytest.raises(ValueError, match="can't be the key"):
        role_enum([RoleKey(1, "Regulars"), RoleKey(2, "Regulars")])


# The rule check context.


@pytest.mark.parametrize(
    "source",
    [
        "true",
        "users.is_subscriber(user)",
        "users.is_subscriber(user) and (users.sub_months(user) ?? 0) >= 6"
        + " or (users.follow_age(user) ?? 0s) >= 2160h and users.chat_messages(user) >= 200",
        'users.has_discord_role(user, "123456789012345678") and not users.is_booster(user)',
        "user.has_role(Role::Subscribers) or user.is_broadcaster()",
        "user.has_role(Role::Broadcaster)",
        "(users.account_age(user) ?? 0s) > 720h and users.streams_chatted(user) > 3",
        "users.discord_member_since(user).is_some() or users.is_linked(user) or users.hand_picked(user)",
        "users.sub_tier(user) == 3 or users.is_founder(user) or users.is_twitch_moderator(user)",
        "users.is_vip(user) or users.is_discord_admin(user) or user.platform == Platform::Discord",
        "match users.sub_tier(user) { Option::Some(tier) => tier >= 2, Option::None => false }",
        "[1, 2, 3].any(|n| n == users.chat_messages(user))",
        "// Regulars\nusers.chat_messages(user) >= 200 /* all time */",
    ],
)
def test_a_rule_is_one_bool_expression_over_user(source: str) -> None:
    checked: Final = _ok(source)
    assert checked.is_valid


def test_a_rule_must_be_a_bool() -> None:
    assert _codes("users.chat_messages(user)") == [C.TYPE_MISMATCH]


@pytest.mark.parametrize("source", ["", "let x = 1; x > 0", "true false", "function f() {}", "true;"])
def test_a_rule_is_exactly_one_expression(source: str) -> None:
    checked: Final = check_rule(source, _ROLES)
    assert checked.diagnostics
    assert not checked.is_valid
    assert all(diagnostic.code.value.startswith(("parse.", "lex.")) for diagnostic in checked.diagnostics)


def test_only_user_is_in_scope() -> None:
    assert _codes("viewer.is_broadcaster()") == [C.UNKNOWN_NAME]


def test_an_unknown_role_is_an_error() -> None:
    assert _codes("user.has_role(Role::Regular)") == [C.UNKNOWN_VARIANT]


@pytest.mark.parametrize(
    ("source", "name"),
    [
        ('{ chat.send("hi"); true }', "chat.send"),
        ("chat.messages_since(time.now()) > 3", "chat.messages_since"),
        ("time.since(time.now()) > 1s", "time.since"),
        ("random.chance(0.5)", "random.chance"),
        ("stream.live()", "stream.live"),
        ('lane.busy("tts")', "lane.busy"),
        ('users.known("someone") == user', "users.known"),
        ("run.caller() == user", "run.caller"),
        ('text.check("hi") == text.check("hi")', "text.check"),
    ],
)
def test_a_rule_can_only_call_the_attribute_functions(source: str, name: str) -> None:
    checked: Final = check_rule(source, _ROLES)
    refused: Final = [diagnostic for diagnostic in checked.diagnostics if diagnostic.code is C.NOT_IN_RULES]
    assert refused, checked.diagnostics
    assert f"`{name}` can't be used in a role rule" in refused[0].message


def test_a_rule_can_t_log() -> None:
    assert C.NOT_IN_RULES in _codes('{ log("hi"); true }')


def test_a_rule_can_t_call_its_own_function() -> None:
    assert C.NOT_IN_RULES in _codes("rule(user)")


@pytest.mark.parametrize(
    ("source", "replacement"),
    [
        ("user.is_moderator()", "users.is_twitch_moderator(user)"),
        ("user.is_vip()", "users.is_vip(user)"),
        ("user.has_level(Level::Moderator)", "user.has_role(Role::…)"),
    ],
)
def test_the_level_methods_are_replaced_by_roles(source: str, replacement: str) -> None:
    assert _codes(source) == [C.NOT_IN_RULES]
    assert f"`{replacement}`" in _messages(source)


def test_the_level_field_is_replaced_by_roles() -> None:
    assert _codes("user.level == Level::Moderator") == [C.NOT_IN_RULES]


def test_parse_role_is_refused_so_the_dependencies_are_known() -> None:
    assert _codes('(parse<Role>("Regulars") ?? Role::Everyone) == Role::Everyone') == [C.NOT_IN_RULES]


def test_a_match_on_role_needs_a_wildcard_arm() -> None:
    every_variant: Final = (
        "match Role::Everyone { Role::Everyone => true, Role::Subscribers => false, Role::Regulars => false, "
        + "Role::Broadcaster => true }"
    )
    assert _codes(every_variant) == [C.NON_EXHAUSTIVE_MATCH]
    assert "add a final `_` arm" in _messages(every_variant)
    _ok("match Role::Everyone { Role::Everyone => true, _ => false }")


def test_has_role_waits_so_it_isn_t_allowed_in_lambdas() -> None:
    assert _codes("[Role::Everyone].any(|role| user.has_role(role))") == [C.IMPURE_LAMBDA]


def test_waiting_attributes_aren_t_allowed_in_lambdas() -> None:
    assert _codes("[1].any(|n| n > 0 and users.is_vip(user))") == [C.IMPURE_LAMBDA]


def test_has_role_takes_a_role() -> None:
    assert _codes('user.has_role("Regulars")') == [C.TYPE_MISMATCH]


# Scripts don't get the attribute functions and `has_role` yet (R8).


def test_the_attribute_functions_are_catalogued_for_rules_only() -> None:
    users: Final = NAMESPACE_FUNCTIONS["users"]
    for name, trusted in _ATTRIBUTES.items():
        function = users[name]
        assert function.in_rules
        assert not function.in_scripts
        assert function.trusted is trusted, name
        assert not offered(function, frozenset({TriggerKind.COMMAND}), may_control_obs=False)
    assert not users["twitch"].in_rules
    assert users["twitch"].in_scripts
    waiting: Final = {name for name in _ATTRIBUTES if users[name].waits}
    assert waiting == {
        "is_twitch_moderator",
        "is_vip",
        "is_subscriber",
        "sub_tier",
        "follow_age",
        "account_age",
        "has_discord_role",
        "is_discord_admin",
        "discord_member_since",
        "is_booster",
    }


def test_has_role_is_catalogued_for_rules_only() -> None:
    has_role: Final = METHODS["User"]["has_role"]
    assert has_role.waits
    assert not has_role.in_scripts
    assert METHODS["User"]["is_broadcaster"].in_rules
    assert not METHODS["User"]["is_moderator"].in_rules


def test_scripts_can_t_use_the_attribute_functions_yet() -> None:
    source: Final = 'function main() { if let caller = run.caller() { if users.is_vip(caller) { chat.send("hi"); } } }'
    parsed: Final = parse(source)
    assert parsed.diagnostics == ()
    diagnostics: Final = check_script(parsed.script, SCRIPT).diagnostics
    assert [diagnostic.code for diagnostic in diagnostics] == [C.ONLY_IN_RULES]
    assert "`users.is_vip` is only available in role rules for now" in diagnostics[0].message


# What a rule uses, and whether it's trusted.


def test_a_rule_tells_the_roles_it_mentions_and_the_attributes_it_calls() -> None:
    checked: Final = _ok(
        "user.has_role(Role::Subscribers) and (users.follow_age(user) ?? 0s) >= 720h "
        + "or match Role::Everyone { Role::Regulars => true, _ => user.has_role(Role::Broadcaster) }"
    )
    assert set(checked.mentions) == {"Subscribers", "Everyone", "Regulars", BROADCASTER}
    assert checked.mentions["Subscribers"].start.column == 21
    assert checked.depends_on(_ROLES) == frozenset({1, 2, 3})
    assert checked.functions == frozenset({"users.follow_age"})


@pytest.mark.parametrize(
    "source",
    [
        "users.is_twitch_moderator(user) or users.is_vip(user)",
        'users.has_discord_role(user, "1") or users.is_discord_admin(user)',
        "users.hand_picked(user) and users.is_linked(user)",
        'user.is_broadcaster() or user.has_role(Role::Regulars) or user.id == "123"',
        "user.platform == Platform::Twitch and users.is_vip(user)",
    ],
)
def test_a_rule_with_only_trusted_functions_is_trusted_on_its_own(source: str) -> None:
    assert _ok(source).untrusted == ()


@pytest.mark.parametrize(
    ("source", "reason"),
    [
        ("(users.follow_age(user) ?? 0s) >= 2160h", "`users.follow_age` isn't trusted"),
        ("users.chat_messages(user) >= 200 or users.is_vip(user)", "`users.chat_messages` isn't trusted"),
        ("users.is_subscriber(user)", "`users.is_subscriber` isn't trusted"),
        ('user.login == "friend"', "`user.login` isn't trusted"),
        ('user.name == "Friend"', "`user.name` isn't trusted"),
    ],
)
def test_engagement_counters_and_names_aren_t_trusted(source: str, reason: str) -> None:
    untrusted: Final = _ok(source).untrusted
    assert len(untrusted) == 1
    assert untrusted[0].startswith(reason)


def test_trust_is_transitive_through_the_roles_a_rule_uses() -> None:
    untrusted: Final = {1: (), 2: ("`users.is_subscriber` isn't trusted",), 3: (), 4: (), 5: (), 6: ()}
    dependencies: Final = {3: [1], 4: [2], 5: [3, 1], 6: [7]}
    assert trusted_roles(untrusted, dependencies) == frozenset({1, 3, 5})


def test_roles_in_a_cycle_aren_t_trusted() -> None:
    assert trusted_roles({1: (), 2: ()}, {1: [2], 2: [1]}) == frozenset()


# Cycles (N3).


def test_a_rule_can_t_close_a_cycle() -> None:
    dependencies: Final = {1: [], 2: [3], 3: [1]}
    assert find_cycle(1, [2], dependencies) == (1, 2, 3, 1)
    assert find_cycle(1, [1], dependencies) == (1, 1)
    assert find_cycle(1, [], dependencies) is None
    assert find_cycle(4, [2, 3], dependencies) is None
    assert find_cycle(3, [2], {2: [3]}) == (3, 2, 3)


def test_a_cycle_is_reported_at_the_first_mention_of_the_next_role() -> None:
    checked: Final = _ok("users.is_vip(user) or user.has_role(Role::Regulars)")
    cycle: Final = find_cycle(2, checked.depends_on(_ROLES), {3: [2]})
    assert cycle == (2, 3, 2)
    assert cycle is not None
    diagnostic: Final = cycle_diagnostic(cycle, checked, _ROLES)
    assert diagnostic.code is C.ROLE_CYCLE
    assert (
        diagnostic.message
        == "roles can't depend on each other in a circle: `Subscribers` uses `Regulars` uses `Subscribers`"
    )
    assert diagnostic.column == checked.mentions["Regulars"].start.column


# Compiling.


def test_a_rule_with_waiting_attributes_compiles_to_the_async_path() -> None:
    waiting: Final = compile_rule(_ok("users.is_vip(user)"), _ROLES)
    assert waiting.script.functions["rule"].suspends
    has_role: Final = compile_rule(_ok("user.has_role(Role::Everyone)"), _ROLES)
    assert has_role.script.functions["rule"].suspends
    assert has_role.depends_on == frozenset({1})
    plain: Final = compile_rule(_ok("users.chat_messages(user) > 3 and users.hand_picked(user)"), _ROLES)
    assert not plain.script.functions["rule"].suspends
    assert plain.role_ids == _ROLES.ids


def test_only_a_valid_rule_compiles() -> None:
    with pytest.raises(ValueError, match="without errors"):
        compile_rule(check_rule("1", _ROLES), _ROLES)


def test_every_attribute_function_and_rule_method_is_implemented() -> None:
    natives: Final = default_rule_natives()
    for name in _ATTRIBUTES:
        assert f"users.{name}" in natives.functions
    assert ("User", "has_role") in natives.methods
    assert inspect.iscoroutinefunction(natives.methods[("User", "has_role")])
    assert natives.methods[("User", "is_broadcaster")] is not pure_natives().methods[("User", "is_broadcaster")]
