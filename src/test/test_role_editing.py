"""Tests for the roles page's logic (#505, R6): the roles with their trust, where roles are used, the checks before
saving (key, rename while in use, cycles, permissions that need a trusted role, conflicts), "check a user" with the
values used, and the hand-picked members on the privacy page. Fake Twitch and Discord sources only."""

from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Final
from typing import cast

import pytest
from sqlmodel import Session
from sqlmodel import SQLModel

from chatbot2k.app_state import AppState
from chatbot2k.database.engine import Database
from chatbot2k.database.tables import Script
from chatbot2k.personal_data import collect_personal_data
from chatbot2k.personal_data import delete_personal_data
from chatbot2k.personal_data import delete_role_membership_of_user
from chatbot2k.roles.audiences import BuiltinCommand
from chatbot2k.roles.audiences import user_command_key
from chatbot2k.roles.editing import RoleForm
from chatbot2k.roles.editing import check_role_form
from chatbot2k.roles.editing import check_role_rule
from chatbot2k.roles.editing import load_roles
from chatbot2k.roles.editing import role_usages
from chatbot2k.roles.evaluator import RuleOutcome
from chatbot2k.roles.user_check import check_user
from chatbot2k.script_versions import scripts_using_role
from chatbot2k.scripting import LANGUAGE_VERSION
from chatbot2k.scripting.builtins.host import Platform
from chatbot2k.scripting.builtins.users import user_value
from chatbot2k.types.chat_platform import ChatPlatform
from chatbot2k.types.user_info import DiscordUserInfo
from chatbot2k.types.user_info import LoginPlatform
from chatbot2k.types.user_info import UserInfo
from chatbot2k.types.user_info import Viewer
from chatbot2k.user_attributes.attributes import Account
from test.roles_fakes import MODERATORS_ID
from test.roles_fakes import SUBSCRIBERS_ID
from test.roles_fakes import fake_roles
from test.roles_fakes import seed_builtin_roles

_NOW: Final = datetime(2026, 12, 28, 18, tzinfo=UTC)
_EVERYONE_ID: Final = 1
_VIPS_ID: Final = 3


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    seed_builtin_roles(database)
    yield database


def _add(database: Database, key: str, rule: str) -> int:
    role = database.add_role(key=key, name=key, description="", rule_source=rule, now=_NOW)
    assert role.id is not None
    return role.id


def _form(key: str, rule: str, *, name: str = "Name", revision: int | None = None) -> RoleForm:
    return RoleForm(key=key, name=name, description="", rule_source=rule, revision=revision)


def _errors(database: Database, form: RoleForm, role_id: int | None = None) -> dict[str, str]:
    table = load_roles(database)
    return dict(check_role_form(database, table, role_usages(database, table), form, role_id=role_id).errors)


def test_roles_are_trusted_transitively(database: Database) -> None:
    helpers = _add(database, "Helpers", "users.hand_picked(user) or user.has_role(Role::Moderators)")
    regulars = _add(database, "Regulars", "users.chat_messages(user) >= 200")
    fans = _add(database, "Fans", "user.has_role(Role::Regulars)")
    broken = _add(database, "Broken", "users.nope(user)")
    table = load_roles(database)

    def trusted(role_id: int) -> bool:
        entry = table.entry(role_id)
        assert entry is not None
        return entry.is_trusted

    assert [trusted(role_id) for role_id in (MODERATORS_ID, _VIPS_ID, helpers)] == [True, True, True]
    assert [trusted(role_id) for role_id in (SUBSCRIBERS_ID, regulars, fans, broken)] == [False] * 4
    entry = table.entry(broken)
    assert entry is not None and entry.has_errors
    helpers_entry = table.entry(helpers)
    assert helpers_entry is not None and helpers_entry.depends_on == frozenset({MODERATORS_ID})


def test_where_roles_are_used(database: Database) -> None:
    _add(database, "Helpers", "user.has_role(Role::VIPs)")
    with Session(database._engine) as session:  # type: ignore[reportPrivateUsage]
        session.add(Script(name="shout", source_code="", script_json="", language_version=3, permission="moderator"))
        session.add(Script(name="hello", source_code="", script_json="", language_version=3, permission="viewer"))
        session.commit()
    database.set_command_audiences(
        {
            BuiltinCommand.QUOTE_ADD.value: ("role", SUBSCRIBERS_ID),
            user_command_key("Discord"): ("role", _VIPS_ID),
            user_command_key("hug"): ("none", None),
        }
    )
    usages = role_usages(database, load_roles(database))

    assert usages[MODERATORS_ID][:3] == ["who may use !command", "who may use !dict", "who may use !tts"]
    assert "the permission quotes.review" in usages[MODERATORS_ID]
    assert usages[MODERATORS_ID][-1] == "the permission of the script shout (moderators)"
    assert usages[_VIPS_ID] == ["who may use !discord", "the rule of the role Helpers"]
    assert usages[SUBSCRIBERS_ID] == ["who may use !quote add (who may add quotes)"]
    assert _EVERYONE_ID not in usages


def test_a_role_a_script_mentions_is_in_use(database: Database) -> None:
    with Session(database._engine) as session:  # type: ignore[reportPrivateUsage]
        session.add(
            Script(
                name="vip_greeting",
                source_code="const R: Role = Role::VIPs;",
                script_json="",
                language_version=LANGUAGE_VERSION,
            )
        )
        session.commit()
    app_state: Final = cast(AppState, SimpleNamespace(database=database))
    table: Final = load_roles(database)
    usages: Final = role_usages(database, table, scripts_using_role=lambda key: scripts_using_role(app_state, key))

    assert usages[_VIPS_ID] == ["the script vip_greeting (Role::VIPs)"]
    form: Final = _form("Vips", "users.is_vip(user)")
    errors: Final = check_role_form(database, table, usages, form, role_id=_VIPS_ID).errors
    assert dict(errors)["key"].endswith("the script vip_greeting (Role::VIPs).")


def test_keys_names_and_descriptions_are_checked(database: Database) -> None:
    assert _errors(database, _form("", "true", name="")) == {
        "name": "Enter a name.",
        "key": "Enter a key, e.g. Regulars.",
    }
    assert "built-in role" in _errors(database, _form("Broadcaster", "true"))["key"]
    assert "uppercase letter" in _errors(database, _form("regulars", "true"))["key"]
    assert _errors(database, _form("VIPs", "true"))["key"] == "There is already a role with the key VIPs."
    assert _errors(database, _form("VIPs", "true"), role_id=_VIPS_ID) == {}
    assert _errors(database, _form("Fans", " "))["rule_source"].startswith("Enter a rule")
    assert (
        _errors(database, _form("Fans", "users.is_vip(user) +"))["rule_source"] == "1 problem in the rule (see below)."
    )


def test_the_key_of_a_role_in_use_can_t_change_but_its_name_can(database: Database) -> None:
    errors = _errors(database, _form("Mods", "users.is_twitch_moderator(user)"), role_id=MODERATORS_ID)
    assert errors["key"].startswith("The key can't change while the role is in use: who may use !command;")
    assert _errors(database, _form("Moderators", "users.is_twitch_moderator(user)", name="Mods"), MODERATORS_ID) == {}
    # Everyone isn't used.
    assert _errors(database, _form("All", "true"), role_id=_EVERYONE_ID) == {}


def test_a_rule_can_t_close_a_cycle(database: Database) -> None:
    fans = _add(database, "Fans", "user.has_role(Role::Everyone)")
    table = load_roles(database)
    report = check_role_rule(database, table, role_id=_EVERYONE_ID, key="Everyone", source="user.has_role(Role::Fans)")
    assert [diagnostic.message for diagnostic in report.diagnostics] == [
        "roles can't depend on each other in a circle: `Everyone` uses `Fans` uses `Everyone`"
    ]
    own = check_role_rule(database, table, role_id=fans, key="Fans", source="user.has_role(Role::Fans)")
    assert len(own.diagnostics) == 1


def test_a_role_that_holds_permissions_stays_trusted(database: Database) -> None:
    helpers = _add(database, "Helpers", "user.has_role(Role::VIPs)")
    table = load_roles(database)
    report = check_role_rule(
        database, table, role_id=MODERATORS_ID, key="Moderators", source="user.has_role(Role::Helpers)"
    )
    assert report.is_trusted and report.refused_grants == ()
    # Making VIPs untrusted would make Helpers untrusted, but neither holds a permission.
    vips = check_role_rule(database, table, role_id=_VIPS_ID, key="VIPs", source="users.follow_age(user) != none")
    assert not vips.is_trusted and vips.refused_grants == ()
    assert vips.untrusted == ("`users.follow_age` isn't trusted",)
    refused = check_role_rule(database, table, role_id=MODERATORS_ID, key="Moderators", source='user.name == "x"')
    assert refused.refused_grants[0] == "moderation.dashboard (held by Moderators)"
    errors = _errors(database, _form("Moderators", "users.chat_messages(user) > 1"), role_id=MODERATORS_ID)
    assert errors["rule_source"].startswith("Only trusted roles can hold permissions")
    # A rule that uses an untrusted role says so.
    uses = check_role_rule(database, table, role_id=helpers, key="Helpers", source="user.has_role(Role::Subscribers)")
    assert uses.untrusted == ("it uses the role Subscribers, which isn't trusted",)


def test_a_role_changed_meanwhile_isn_t_overwritten(database: Database) -> None:
    errors = _errors(database, _form("VIPs", "users.is_vip(user)", revision=0), role_id=_VIPS_ID)
    assert errors == {"form": errors["form"]} and "changed this role meanwhile" in errors["form"]


def test_the_discord_roles_of_a_rule_are_found(database: Database) -> None:
    source = 'users.has_discord_role(user, "123456789012345678") or users.has_discord_role(user,"876543210987654321")'
    report = check_role_rule(database, load_roles(database), role_id=None, key="Fans", source=source)
    assert report.discord_role_ids == ("123456789012345678", "876543210987654321")


def test_deleting_a_role_deletes_its_members(database: Database) -> None:
    helpers = _add(database, "Helpers", "users.hand_picked(user)")
    assert database.add_role_member(role_id=helpers, platform="TWITCH", user_id="7", user_name="Seven", now=_NOW)
    assert not database.add_role_member(role_id=helpers, platform="TWITCH", user_id="7", user_name="Seven", now=_NOW)
    assert database.delete_role(helpers)
    assert database.get_role_members() == []
    assert not database.delete_role(helpers)


@pytest.mark.asyncio
async def test_checking_a_user_shows_the_values_used(database: Database) -> None:
    helpers = _add(database, "Helpers", "users.hand_picked(user) or user.has_role(Role::Moderators)")
    fake = fake_roles(database, now=_NOW)
    fake.helix.moderators.add("10")
    subject = fake.attributes.subject_of_account(Account(ChatPlatform.TWITCH, "10"))
    user = user_value(Platform.TWITCH, "10", "mod", "Mod")

    result = await check_user(database, fake.roles, fake.attributes, role_id=helpers, subject=subject, user=user)
    assert result.outcome is RuleOutcome.GRANTED and not result.is_broadcaster
    assert [(value.role, value.call, value.value) for value in result.values] == [
        ("Helpers", "users.hand_picked(user)", "false"),
        ("Moderators", "users.is_twitch_moderator(user)", "true"),
        ("Helpers", "user.has_role(Role::Moderators)", "true"),
    ]

    fake.helix.is_down = True
    other = fake.attributes.subject_of_account(Account(ChatPlatform.TWITCH, "11"))
    unknown = await check_user(database, fake.roles, fake.attributes, role_id=helpers, subject=other, user=user)
    assert unknown.outcome is RuleOutcome.UNKNOWN
    assert unknown.values[1].is_unknown and unknown.values[1].call == "users.is_twitch_moderator(user)"


def _viewer() -> Viewer:
    return Viewer(
        logged_in_with=LoginPlatform.TWITCH,
        twitch=UserInfo(id="7", login="seven", display_name="Seven"),
        discord=DiscordUserInfo(id="123456789012345678", username="seven", display_name="Seven"),
    )


def test_the_privacy_page_lists_and_deletes_memberships(database: Database) -> None:
    helpers = _add(database, "Helpers", "users.hand_picked(user)")
    database.add_role_member(role_id=helpers, platform="TWITCH", user_id="7", user_name="Seven", now=_NOW)
    database.add_role_member(role_id=_VIPS_ID, platform="DISCORD", user_id="123456789012345678", user_name="", now=_NOW)
    database.add_role_member(role_id=helpers, platform="TWITCH", user_id="8", user_name="Eight", now=_NOW)

    memberships = collect_personal_data(database, _viewer()).role_memberships
    assert [(item.role, item.platform, item.name) for item in memberships] == [
        ("Helpers", "twitch", "Seven"),
        ("VIPs", "discord", ""),
    ]
    assert delete_role_membership_of_user(database, _viewer(), role_id=helpers, platform="twitch")
    assert not delete_role_membership_of_user(database, _viewer(), role_id=helpers, platform="twitch")
    delete_personal_data(database, _viewer())
    assert [(member.user_id) for member in database.get_role_members()] == ["8"]
