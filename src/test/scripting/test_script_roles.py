"""Roles in scripts (#505, R8): no `Level` any more; `User.has_role`, `User.is_broadcaster` and the `users.*` attribute
functions in scripts; the generated `Role` enum in the scripts' check context; the roles version in the cache keys;
which scripts mention a role."""

import tempfile
from datetime import UTC
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Final
from typing import cast

import pytest
from sqlmodel import SQLModel

from chatbot2k.app_state import AppState
from chatbot2k.chat_activity import ChatActivity
from chatbot2k.database.engine import Database
from chatbot2k.script_versions import scripts_using_role
from chatbot2k.scripting import LANGUAGE_VERSION
from chatbot2k.scripting.blocks.palette import palette
from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.builtins.users import user_value
from chatbot2k.scripting.catalogue.functions import namespace_function
from chatbot2k.scripting.catalogue.methods import method
from chatbot2k.scripting.catalogue.records import BUILTIN_ENUMS
from chatbot2k.scripting.catalogue.records import BUILTIN_RECORDS
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.role_enum import NO_ROLES
from chatbot2k.scripting.checker.role_enum import RoleKey
from chatbot2k.scripting.checker.role_enum import role_enum
from chatbot2k.scripting.checker.script import check_script
from chatbot2k.scripting.checker.types import USER
from chatbot2k.scripting.compiled_scripts import CompiledScripts
from chatbot2k.scripting.compiled_scripts import ScriptSettings
from chatbot2k.scripting.diagnostics import DiagnosticCode
from chatbot2k.scripting.libraries import LibraryCache
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.rules import check_rule
from chatbot2k.scripting.rules import mentioned_roles
from chatbot2k.scripting.runtime.errors import ScriptFailure
from chatbot2k.scripting.runtime.runs import V3Script
from chatbot2k.scripting.stores import type_json
from chatbot2k.user_attributes.attributes import UserAttributes
from test.roles_fakes import seed_builtin_roles
from test.scripting.fake_host import FakeHost
from test.scripting.test_builtins_effects import execute
from test.user_attributes_fakes import FakeDiscordMembers
from test.user_attributes_fakes import FakeHelix

C: Final = DiagnosticCode
ROLES: Final = role_enum([RoleKey(1, "Everyone"), RoleKey(3, "Moderators"), RoleKey(2, "Regulars")])
ANN: Final = user_value(Platform.TWITCH, "1", "ann", "Ann")
STREAMER: Final = user_value(Platform.TWITCH, "9", "streamer", "Streamer")


def _codes(source: str, kinds: tuple[TriggerKind, ...] = (TriggerKind.COMMAND,)) -> list[DiagnosticCode]:
    parsed: Final = parse(source)
    assert not parsed.diagnostics
    context: Final = CheckContext.for_triggers(kinds, role=ROLES.enum)
    return [diagnostic.code for diagnostic in check_script(parsed.script, context).diagnostics]


# The catalogue.


def test_levels_are_gone() -> None:
    assert [field.name for field in USER.fields] == ["key", "platform", "id", "login", "name"]
    assert "Level" not in BUILTIN_ENUMS
    assert BUILTIN_RECORDS["User"] is USER
    for name in ("is_moderator", "is_vip", "has_level"):
        assert method(USER, name) is None
    assert _codes("function main(u: User) { log(u.level); }") == [C.UNKNOWN_FIELD]


def test_scripts_get_has_role_and_the_attribute_functions() -> None:
    has_role: Final = method(USER, "has_role")
    assert has_role is not None and has_role.in_scripts and has_role.waits
    follow_age: Final = namespace_function("users", "follow_age")
    assert follow_age is not None and follow_age.in_scripts and follow_age.in_rules
    hand_picked: Final = namespace_function("users", "hand_picked")
    assert hand_picked is not None and not hand_picked.in_scripts and hand_picked.in_rules


# The checker.


def test_scripts_are_checked_against_the_generated_role_enum() -> None:
    source: Final = """\
function main(u: User) {
    if u.has_role(Role::Regulars) or u.is_broadcaster() or users.chat_messages(u) > 100 {
        log("{users.follow_age(u) ?? 0s}");
    }
}
"""
    assert _codes(source) == []
    assert _codes('function main(u: User) { log("{u.has_role(Role::Subscribers)}"); }') == [C.UNKNOWN_VARIANT]


def test_without_roles_scripts_still_know_the_broadcaster() -> None:
    parsed: Final = parse('function main(u: User) { log("{u.has_role(Role::Broadcaster)}"); }')
    context: Final = CheckContext.for_triggers([TriggerKind.COMMAND])
    assert context.role is NO_ROLES.enum
    assert check_script(parsed.script, context).diagnostics == ()


def test_a_match_on_roles_needs_a_wildcard() -> None:
    source: Final = """\
function name(r: Role) ~> String {
    match r {
        Role::Everyone => "all", Role::Regulars => "regulars", Role::Moderators => "mods", Role::Broadcaster => "me" }
}
function main() { log(name(Role::Everyone)); }
"""
    assert _codes(source) == [C.NON_EXHAUSTIVE_MATCH]
    assert _codes(source.replace('"me" }', '"me", _ => "?" }')) == []


def test_parse_role_and_role_arguments_are_refused_for_now() -> None:
    assert _codes('function main() { log("{parse<Role>("regulars"):?}"); }') == [C.INVALID_PARSE_TARGET]
    assert _codes("function main(_role: Role) {}") == [C.INVALID_ARGUMENT_TYPE]
    assert _codes("function main(_roles: List<Role>) {}") == [C.INVALID_ARGUMENT_TYPE]
    assert [d.code for d in check_rule('parse<Role>("x") == Role::Everyone', ROLES).diagnostics] == [
        C.INVALID_PARSE_TARGET
    ]


def test_hand_picked_is_only_for_role_rules() -> None:
    assert _codes('function main(u: User) { log("{users.hand_picked(u)}"); }') == [C.ONLY_IN_RULES]


def test_libraries_and_the_block_editor_see_the_roles() -> None:
    context: Final = CheckContext.for_triggers([TriggerKind.COMMAND], role=ROLES.enum)
    types: Final = cast(dict[str, list[object]], palette(None, context)["types"])
    assert "Role" in types["names"]
    assert any(cast(dict[str, object], found)["name"] == "Role" for found in types["declared"])


# Running.


def test_has_role_asks_the_host() -> None:
    host: Final = FakeHost(caller=ANN)
    host.roles = ROLES
    host.role_members["Regulars"] = {"twitch:1"}
    source: Final = """\
function main(u: User) {
    log("{u.has_role(Role::Regulars)} {u.has_role(Role::Moderators)} {u.has_role(Role::Broadcaster)}");
}
"""
    execute(source, [ANN], host=host)
    execute(source, [STREAMER], host=host)
    assert host.output == ["true false false", "false false true"]


def test_an_unknown_role_result_fails_the_run() -> None:
    host: Final = FakeHost(caller=ANN)
    host.roles = ROLES
    host.unknown_roles.add("Regulars")
    with pytest.raises(ScriptFailure, match="the role `Regulars` is unknown"):
        execute('function main(u: User) { log("{u.has_role(Role::Regulars)}"); }', [ANN], host=host)


def test_is_broadcaster_asks_the_host() -> None:
    host: Final = FakeHost()
    execute('function main(u: User) { log("{u.is_broadcaster()}"); }', [STREAMER], host=host)
    execute('function main(u: User) { log("{u.is_broadcaster()}"); }', [ANN], host=host)
    assert host.output == ["true", "false"]


@pytest.fixture
def attributes(tmp_path: Path) -> tuple[UserAttributes, FakeHelix]:
    database: Final = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    helix: Final = FakeHelix()
    now: Final = datetime(2026, 12, 28, tzinfo=UTC)
    found: Final = UserAttributes(
        database=database,
        chat_activity=ChatActivity(database=database, now=lambda: now),
        helix=helix,
        discord_members=FakeDiscordMembers(),
        now=lambda: now,
    )
    return found, helix


def test_attribute_functions_in_scripts(attributes: tuple[UserAttributes, FakeHelix]) -> None:
    host: Final = FakeHost()
    host.user_attributes, helix = attributes
    helix.moderators.add("1")
    source: Final = 'function main(u: User) { log("{users.is_twitch_moderator(u)} {users.is_vip(u)}"); }'
    execute(source, [ANN], host=host)
    assert host.output == ["true false"]


def test_an_unavailable_attribute_fails_the_run(attributes: tuple[UserAttributes, FakeHelix]) -> None:
    host: Final = FakeHost()
    host.user_attributes, helix = attributes
    helix.is_down = True
    with pytest.raises(ScriptFailure, match="isn't known right now"):
        execute('function main(u: User) { log("{not users.is_vip(u)}"); }', [ANN], host=host)


# The roles version and the caches.


def test_the_same_roles_give_the_same_enum() -> None:
    again: Final = role_enum([RoleKey(2, "Regulars"), RoleKey(1, "Everyone"), RoleKey(3, "Moderators")])
    assert again is ROLES
    assert [variant.name for variant in ROLES.enum.variants] == ["Everyone", "Regulars", "Moderators", "Broadcaster"]
    renamed: Final = role_enum([RoleKey(1, "Everyone"), RoleKey(3, "Mods"), RoleKey(2, "Regulars")])
    assert len({NO_ROLES.version, ROLES.version, renamed.version}) == 3


def test_scripts_and_libraries_are_compiled_again_when_the_role_keys_change() -> None:
    current = [NO_ROLES]
    scripts: Final = CompiledScripts(roles=lambda: current[0])
    settings: Final = ScriptSettings.of([TriggerKind.COMMAND], may_control_obs=False)
    source: Final = 'import helpers;\nfunction main() { log("{helpers.everyone() == Role::Broadcaster}"); }\n'
    library: Final = "export function everyone() ~> Role { Role::Broadcaster }\n"
    lookup: Final = {"helpers": library}.get
    first: Final = scripts.get("greet", source, settings, lookup)
    assert isinstance(first, V3Script)
    assert scripts.get("greet", source, settings, lookup) is first
    current[0] = ROLES
    second: Final = scripts.get("greet", source, settings, lookup)
    assert isinstance(second, V3Script) and second is not first
    assert scripts.get("greet", source, settings, lookup) is second
    without: Final = LibraryCache(roles=lambda: NO_ROLES).session(lookup).versions(["helpers"])
    with_roles: Final = LibraryCache(roles=lambda: ROLES).session(lookup).versions(["helpers"])
    assert without != with_roles


# Which scripts mention a role.


def test_mentioned_roles() -> None:
    source: Final = """\
function main(u: User) {
    match Role::Regulars { Role::Moderators => {}, lib.Role::Fans => {}, _ => {} }
    log("{u.has_role(Role::Broadcaster)}");
}
"""
    assert mentioned_roles(parse(source).script) == {"Regulars", "Moderators", "Broadcaster"}


def test_scripts_using_a_role() -> None:
    v3: Final = LANGUAGE_VERSION
    scripts: Final = [
        SimpleNamespace(name="vip", language_version=v3, source_code="function f() ~> Role { Role::VIPs }"),
        SimpleNamespace(name="old", language_version=2, source_code="Role::VIPs", permission="role:3"),
        SimpleNamespace(name="any", language_version=v3, source_code="function main() {}"),
        SimpleNamespace(name="mods", language_version=v3, source_code="const R: Role = Role::VIPs;"),
        # Their permission setting holds the role (R9); saved before R9, as the old level.
        SimpleNamespace(name="by_vips", language_version=v3, source_code="function main() {}", permission="role:3"),
        SimpleNamespace(name="by_mods", language_version=v3, source_code="function main() {}", permission="moderator"),
    ]
    for script in scripts:
        script.permission = getattr(script, "permission", "none")
    database: Final = Database(Path(tempfile.mkdtemp()) / "roles.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    seed_builtin_roles(database)
    app_state: Final = cast(
        AppState, SimpleNamespace(database=SimpleNamespace(get_scripts=lambda: scripts, get_roles=database.get_roles))
    )
    assert scripts_using_role(app_state, "VIPs") == ["by_vips", "mods", "vip"]
    assert scripts_using_role(app_state, "Moderators") == ["by_mods"]
    assert scripts_using_role(app_state, "Subscribers") == []


def test_stores_of_roles_keep_their_values_when_roles_are_added() -> None:
    assert type_json(ROLES.enum) == type_json(NO_ROLES.enum) == {"enum": "Role"}
