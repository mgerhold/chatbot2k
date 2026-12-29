"""Tests for the audience and grant settings (#505, R7): the Chat Commands and Permissions pages, the audiences of the
commands made in chat or on the soundboard page, and the move of the old quote submitters setting. Twitch and Discord
are fakes."""

from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Final
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel
from twitchAPI.type import AuthScope

from chatbot2k.app_state import AppState
from chatbot2k.command_handlers.clip_handler import ClipHandler
from chatbot2k.command_handlers.parameterized_response_command import ParameterizedResponseCommand
from chatbot2k.command_handlers.static_response_command import StaticResponseCommand
from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.roles.audiences import BROADCASTER_ONLY
from chatbot2k.roles.audiences import NO_RESTRICTION
from chatbot2k.roles.audiences import BuiltinCommand
from chatbot2k.roles.audiences import role_audience
from chatbot2k.roles.audiences import user_command_key
from chatbot2k.roles.editing import load_roles
from chatbot2k.roles.permissions import PERMISSIONS
from chatbot2k.roles.permissions import Permission
from chatbot2k.roles.settings import constant_roles
from chatbot2k.roles.settings import grant_rows
from chatbot2k.roles.settings import trusted_role_choices
from chatbot2k.roles.setup import apply_quote_submitters_setting
from chatbot2k.routes import admin
from chatbot2k.routes import commands
from chatbot2k.routes import moderation
from chatbot2k.routes import viewer
from chatbot2k.script_versions import permission_choices
from chatbot2k.script_versions import permission_choices_for
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from test.roles_fakes import MODERATORS_ID
from test.roles_fakes import SUBSCRIBERS_ID
from test.roles_fakes import FakeRoles
from test.roles_fakes import drop_command_audience
from test.roles_fakes import fake_roles
from test.roles_fakes import seed_builtin_roles
from test.web_access_fakes import grant_all_to_broadcaster

_BROADCASTER: Final = UserInfo(id="1", login="streamer", display_name="Streamer")
_HTMX: Final = {"HX-Request": "true"}
_VIPS_ID: Final = 3
_EVERYONE_ID: Final = 1


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    seed_builtin_roles(database)
    yield database


@pytest.fixture
def fake(database: Database) -> FakeRoles:
    return fake_roles(database)


@pytest.fixture
def client(database: Database, fake: FakeRoles) -> TestClient:
    app = FastAPI()
    app.include_router(commands.router)
    app.include_router(admin.router)
    app.include_router(moderation.router)
    app.include_router(viewer.router)
    app.dependency_overrides[get_app_state] = lambda: SimpleNamespace(
        database=database, roles=fake.roles, user_attributes=fake.attributes
    )
    app.dependency_overrides[get_broadcaster_user] = lambda: _BROADCASTER
    grant_all_to_broadcaster(app)
    app.dependency_overrides[get_common_context] = lambda: CommonContext(
        bot_name="TestBot",
        author_name="Tester",
        copyright_year=2026,
        current_user=_BROADCASTER,
        profile_image_url=None,
        is_broadcaster=True,
        pending_clips_count=0,
        unread_notifications_count=0,
        total_notifications_count=0,
    )
    return TestClient(app, follow_redirects=False)


def _audiences(database: Database) -> dict[str, tuple[str, object]]:
    return {row.command_key: (row.kind, row.role_id) for row in database.get_command_audiences()}


def _grants(database: Database) -> dict[str, int]:
    return {grant.permission_key: grant.role_id for grant in database.get_permission_grants()}


def _add_role(database: Database, key: str, rule: str) -> int:
    role = database.add_role(key=key, name=key, description="", rule_source=rule, now=datetime.now(UTC))
    assert role.id is not None
    return role.id


# The quote submitters setting moves to the audience of `!quote add`.


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        (None, ("none", None)),
        ("everyone", ("none", None)),
        ("subscribers", ("role", SUBSCRIBERS_ID)),
        ("moderators", ("role", MODERATORS_ID)),
        ("nonsense", ("broadcaster", None)),
    ],
)
def test_the_quote_submitters_setting_becomes_an_audience_once(
    database: Database, stored: str | None, expected: tuple[str, object]
) -> None:
    drop_command_audience(database, BuiltinCommand.QUOTE_ADD.value)
    if stored is not None:
        database.store_configuration_setting(ConfigurationSettingKind.QUOTE_SUBMITTERS, stored)

    apply_quote_submitters_setting(database)

    assert _audiences(database)[BuiltinCommand.QUOTE_ADD.value] == expected
    assert database.retrieve_configuration_setting(ConfigurationSettingKind.QUOTE_SUBMITTERS) is None
    # Later starts change nothing, even if the setting came back.
    database.store_configuration_setting(ConfigurationSettingKind.QUOTE_SUBMITTERS, "moderators")
    apply_quote_submitters_setting(database)
    assert _audiences(database)[BuiltinCommand.QUOTE_ADD.value] == expected
    assert database.retrieve_configuration_setting(ConfigurationSettingKind.QUOTE_SUBMITTERS) is None


def test_a_deleted_role_makes_the_quote_submitters_broadcaster_only(database: Database) -> None:
    drop_command_audience(database, BuiltinCommand.QUOTE_ADD.value)
    database.set_command_audiences({BuiltinCommand.QUOTE.value: ("none", None)})
    assert database.delete_role(SUBSCRIBERS_ID)
    database.store_configuration_setting(ConfigurationSettingKind.QUOTE_SUBMITTERS, "subscribers")

    apply_quote_submitters_setting(database)

    assert _audiences(database)[BuiltinCommand.QUOTE_ADD.value] == ("broadcaster", None)


# The audiences of commands made in chat or on the soundboard page.


def _app_state(fake: FakeRoles) -> AppState:
    return cast(AppState, SimpleNamespace(roles=fake.roles))


def test_commands_made_in_chat_are_unrestricted_until_set(database: Database, fake: FakeRoles) -> None:
    app_state: Final = _app_state(fake)
    static: Final = StaticResponseCommand(app_state, name="Discord", response="Join us")
    parameterized: Final = ParameterizedResponseCommand(
        app_state=app_state, name="hug", parameters=["who"], format_string="x"
    )
    clip: Final = ClipHandler(app_state, name="bonk", filename="bonk.mp3", volume=1.0)
    assert static.audience == parameterized.audience == clip.audience == NO_RESTRICTION

    database.set_command_audiences(
        {
            user_command_key("discord"): ("role", _VIPS_ID),
            user_command_key("HUG"): ("broadcaster", None),
            user_command_key("bonk"): ("role", MODERATORS_ID),
        }
    )
    fake.roles.reload_settings()

    assert static.audience == role_audience(_VIPS_ID)
    assert parameterized.audience == BROADCASTER_ONLY
    assert clip.audience == role_audience(MODERATORS_ID)
    # "Everyone" keeps no row.
    database.set_command_audiences({user_command_key("bonk"): ("none", None)})
    assert user_command_key("bonk") not in _audiences(database)


def test_an_audience_goes_with_its_command(database: Database) -> None:
    database.add_static_command(name="discord", response="Join us")
    database.add_parameterized_command(name="hug", response="hugs {who}", parameters=["who"])
    database.add_soundboard_command(
        name="bonk", filename="bonk.mp3", uploader_twitch_id=None, uploader_twitch_login=None,
        uploader_twitch_display_name=None,
    )  # fmt: skip
    keys: Final = [user_command_key(name) for name in ("discord", "hug", "bonk")]
    database.set_command_audiences(dict.fromkeys(keys, ("role", _VIPS_ID)))

    # `!command update` replaces the command and keeps its audience.
    assert database.remove_command_case_insensitive(name="DISCORD", keep_audience=True)
    database.add_static_command(name="discord", response="Join us now")
    assert _audiences(database)[keys[0]] == ("role", _VIPS_ID)
    # Renaming a clip moves its audience.
    database.update_soundboard_command_name(old_name="bonk", new_name="bonks")
    assert user_command_key("bonk") not in _audiences(database)
    assert _audiences(database)[user_command_key("bonks")] == ("role", _VIPS_ID)
    # Removing a command forgets its audience.
    assert database.remove_command_case_insensitive(name="discord")
    database.remove_parameterized_command(name="hug")
    database.remove_soundboard_command(name="bonks")
    assert not {key for key in _audiences(database) if key.startswith("command.")}


# The Chat Commands page.


def test_the_chat_commands_page_shows_every_command_with_its_audience(
    client: TestClient, database: Database, fake: FakeRoles
) -> None:
    database.add_static_command(name="discord", response="Join us")
    database.set_command_audiences({user_command_key("discord"): ("role", _VIPS_ID)})
    fake.roles.reload_settings()
    html: Final = client.get("/admin/chat-commands").text

    builtin: Final = _section(html, "builtin-commands")
    for command in ("!quote add", "!tts", "!command", "!enter"):
        assert f">{command}</label>" in builtin, command
    custom: Final = _section(html, "custom-commands")
    assert ">!discord</label>" in custom and "Join us" in custom
    assert '<option value="role:3" selected>VIPs (and the broadcaster)</option>' in custom
    assert '<option value="broadcaster">Only the broadcaster</option>' in html
    assert 'name="quote_submitters"' not in client.get("/admin/general-settings").text


def _section(html: str, test_id: str) -> str:
    return html[html.index(f'data-testid="{test_id}"') :].split("</section>", 1)[0]


def _field_of(html: str, key: str) -> str:
    """The form field name of the command with the audience key `key`."""
    marker: Final = f'data-command-key="{key}"'
    before: Final = html[: html.index(marker)]
    return before[before.rindex('name="') + len('name="') :].split('"', 1)[0]


def test_saving_who_may_use_the_commands(client: TestClient, database: Database, fake: FakeRoles) -> None:
    database.add_static_command(name="discord", response="Join us")
    html: Final = client.get("/admin/chat-commands").text
    form: Final = {
        _field_of(html, BuiltinCommand.QUOTE_ADD.value): f"role:{SUBSCRIBERS_ID}",
        _field_of(html, BuiltinCommand.TTS.value): "broadcaster",
        _field_of(html, BuiltinCommand.GIVEAWAY.value): "none",
        _field_of(html, user_command_key("discord")): f"role:{_VIPS_ID}",
    }

    response: Final = client.post("/admin/chat-commands", data=form, headers=_HTMX)

    assert response.status_code == 200
    assert "Saved who may use the commands." in response.headers["HX-Trigger"]
    stored: Final = _audiences(database)
    assert stored[BuiltinCommand.QUOTE_ADD.value] == ("role", SUBSCRIBERS_ID)
    assert stored[BuiltinCommand.TTS.value] == ("broadcaster", None)
    assert stored[BuiltinCommand.GIVEAWAY.value] == ("none", None)
    assert stored[user_command_key("discord")] == ("role", _VIPS_ID)
    # Not sent: kept.
    assert stored[BuiltinCommand.DICTIONARY.value] == ("role", MODERATORS_ID)
    # The bot uses them right away.
    assert fake.roles.command_audience(BuiltinCommand.TTS.value) == BROADCASTER_ONLY
    assert fake.roles.user_command_audience("Discord") == role_audience(_VIPS_ID)


@pytest.mark.parametrize("value", ["role:99", "moderator", "role:", ""])
def test_a_choice_that_cant_be_used_saves_nothing(client: TestClient, database: Database, value: str) -> None:
    html: Final = client.get("/admin/chat-commands").text
    before: Final = _audiences(database)
    form: Final = {
        _field_of(html, BuiltinCommand.TTS.value): "broadcaster",
        _field_of(html, BuiltinCommand.DICTIONARY.value): value,
    }

    response: Final = client.post("/admin/chat-commands", data=form, headers=_HTMX)

    assert response.status_code == 422
    assert "Nothing was saved" in response.text and "!dict" in response.text
    assert _audiences(database) == before


# The Permissions page.


def test_only_trusted_roles_can_be_chosen(client: TestClient, database: Database) -> None:
    fans: Final = _add_role(database, "Fans", "users.chat_messages(user) >= 100")
    html: Final = client.get("/admin/permissions").text

    for permission in Permission:
        assert f'name="{permission.value}"' in html, permission
    field: Final = html[html.index('name="clips.upload_without_review"') :].split("</select>", 1)[0]
    assert '<option value="broadcaster" selected>Only the broadcaster</option>' in field
    assert f'<option value="{MODERATORS_ID}">Moderators</option>' in field
    assert f'<option value="{_VIPS_ID}">VIPs</option>' in field
    # Subscribers and Fans use engagement counters or subscriptions: not trusted. Everyone (`true`) is no group.
    assert f'value="{SUBSCRIBERS_ID}"' not in field and f'value="{fans}"' not in field
    assert f'value="{_EVERYONE_ID}"' not in field
    review: Final = html[html.index('name="quotes.review"') :].split("</select>", 1)[0]
    assert f'<option value="{MODERATORS_ID}" selected>Moderators</option>' in review


def test_saving_the_grants(client: TestClient, database: Database, fake: FakeRoles) -> None:
    form: Final = {
        Permission.CLIPS_UPLOAD_WITHOUT_REVIEW.value: str(MODERATORS_ID),
        Permission.QUOTES_REVIEW.value: str(_VIPS_ID),
        Permission.TTS_CONTROL.value: "broadcaster",
    }

    response: Final = client.post("/admin/permissions", data=form, headers=_HTMX)

    assert response.status_code == 200
    assert "Permissions saved." in response.headers["HX-Trigger"]
    grants: Final = _grants(database)
    assert grants[Permission.CLIPS_UPLOAD_WITHOUT_REVIEW.value] == MODERATORS_ID
    assert grants[Permission.QUOTES_REVIEW.value] == _VIPS_ID
    assert Permission.TTS_CONTROL.value not in grants
    # Not sent: kept.
    assert grants[Permission.LANES_CONTROL.value] == MODERATORS_ID
    # Without htmx: back to the page.
    assert client.post("/admin/permissions", data=form).status_code == 303


@pytest.mark.parametrize("value", [str(SUBSCRIBERS_ID), str(_EVERYONE_ID), "99", "role:4", "none", ""])
def test_a_role_that_isnt_trusted_saves_nothing(client: TestClient, database: Database, value: str) -> None:
    before: Final = _grants(database)
    form: Final = {Permission.TTS_CONTROL.value: "broadcaster", Permission.QUOTES_REVIEW.value: value}

    response: Final = client.post("/admin/permissions", data=form, headers=_HTMX)

    assert response.status_code == 422
    assert "Nothing was saved" in response.text and "quotes.review" in response.text
    assert _grants(database) == before


def test_a_granted_role_that_isnt_trusted_anymore_is_shown(database: Database) -> None:
    fans: Final = _add_role(database, "Fans", "users.chat_messages(user) >= 100")
    database.set_permission_grants({Permission.STORES_EDIT.value: fans})  # As after a manual database edit.

    rows: Final = {row.key: row for row in grant_rows(database, load_roles(database))}

    stores: Final = rows[Permission.STORES_EDIT.value]
    assert stores.value == str(fans)
    assert (str(fans), "Fans (can't hold permissions)") in stores.choices
    assert stores.problem is not None and "isn't trusted" in stores.problem
    assert rows[Permission.ASSISTANT_USE.value].value == "broadcaster"
    assert len(rows) == len(PERMISSIONS)


def test_grants_and_audiences_are_uses_of_their_roles(client: TestClient, database: Database) -> None:
    database.add_static_command(name="discord", response="Join us")
    database.set_command_audiences({user_command_key("discord"): ("role", _VIPS_ID)})
    database.set_permission_grants({Permission.CLIPS_UPLOAD_WITHOUT_REVIEW.value: _VIPS_ID})

    html: Final = client.get("/admin/roles").text

    vips: Final = html[html.index("Role::VIPs") :].split("</article>", 1)[0]
    assert "who may use !discord" in vips and "the permission clips.upload_without_review" in vips


def test_a_missing_twitch_scope_links_to_the_twitch_channel_page(client: TestClient, fake: FakeRoles) -> None:
    marker: Final = 'data-testid="role-scope-warning"'
    assert marker not in client.get("/admin/roles").text
    fake.helix.granted_scopes.discard(AuthScope.CHANNEL_READ_VIPS)

    html: Final = client.get("/admin/roles").text

    assert html.count(marker) == 1
    warning: Final = html[html.index(marker) :].split("</section>", 1)[0]
    assert "lacks the scope channel:read:vips, so users.is_vip" in warning
    # Reconnecting there grants it (#632).
    assert '<a class="link" href="/admin/twitch-channel">Twitch Channel</a>' in warning


@pytest.mark.parametrize(
    ("rule", "constant"),
    [
        ("true", True),
        ("false", True),
        ("not false", True),
        ("users.hand_picked(user) or true", True),
        ("true or users.hand_picked(user)", True),
        ("users.hand_picked(user) and false", True),
        ("user.has_role(Role::Everyone)", True),  # Everyone's rule is `true`.
        ("not user.has_role(Role::Everyone) or true", True),
        ('"a" == "a"', True),  # Never mentions `user`.
        ("users.hand_picked(user)", False),
        ("users.hand_picked(user) or false", False),
        ("users.hand_picked(user) and true", False),
        ("user.has_role(Role::Moderators)", False),
        ("users.hand_picked(user) or not true", False),
    ],
)
def test_roles_whose_rule_is_the_same_for_everyone_cant_hold_permissions(
    database: Database, rule: str, constant: bool
) -> None:
    """The maintainer's decision (#505, R7): a grant must name a real group, so roles like Everyone (`true`) can't hold
    permissions. They aren't offered as audiences either (#630)."""
    role: Final = _add_role(database, "Helpers", rule)

    table: Final = load_roles(database)

    assert (role in constant_roles(table)) == constant
    assert _EVERYONE_ID in constant_roles(table) and MODERATORS_ID not in constant_roles(table)
    assert (str(role) in {value for value, _ in trusted_role_choices(table)}) == (not constant)


# Audience choices (#630): roles whose rule is the same for everyone mean "no restriction" or "only the broadcaster",
# which are choices already.


def test_roles_whose_rule_is_the_same_for_everyone_arent_offered_as_audiences(
    database: Database, fake: FakeRoles
) -> None:
    nobody: Final = _add_role(database, "Nobody", "false")
    fake.roles.reload()
    app_state: Final = cast(AppState, SimpleNamespace(database=database, roles=fake.roles))

    choices: Final = permission_choices_for(app_state)

    assert choices(None) == [
        ("none", "Everyone (no restriction)"),
        (f"role:{SUBSCRIBERS_ID}", "Subscribers (and the broadcaster)"),
        (f"role:{_VIPS_ID}", "VIPs (and the broadcaster)"),
        (f"role:{MODERATORS_ID}", "Moderators (and the broadcaster)"),
        ("broadcaster", "Only the broadcaster"),
    ]
    assert choices("none") == choices(f"role:{_VIPS_ID}") == choices("broadcaster") == choices(None)
    # A setting that holds one keeps it as its own choice, in its place.
    assert choices(f"role:{_EVERYONE_ID}")[:2] == [
        ("none", "Everyone (no restriction)"),
        (f"role:{_EVERYONE_ID}", "Everyone (and the broadcaster)"),
    ]
    assert (f"role:{nobody}", "Nobody (and the broadcaster)") in choices(f"role:{nobody}")
    assert len(choices(f"role:{nobody}")) == len(choices(None)) + 1
    assert permission_choices(app_state, f"role:{nobody}") == choices(f"role:{nobody}")


def test_the_chat_commands_page_shows_a_constant_role_only_where_it_is_set(
    client: TestClient, database: Database, fake: FakeRoles
) -> None:
    database.add_static_command(name="discord", response="Join us")
    database.add_static_command(name="lurk", response="Enjoy")
    database.set_command_audiences({user_command_key("discord"): ("role", _EVERYONE_ID)})
    fake.roles.reload_settings()
    html: Final = client.get("/admin/chat-commands").text

    discord: Final = _select_of(html, user_command_key("discord"))
    assert f'<option value="role:{_EVERYONE_ID}" selected>Everyone (and the broadcaster)</option>' in discord
    assert discord.count("Everyone") == 2  # And "Everyone (no restriction)".
    for key in (user_command_key("lurk"), BuiltinCommand.TTS.value):
        field = _select_of(html, key)
        assert f'value="role:{_EVERYONE_ID}"' not in field and field.count("Everyone") == 1, key
    # Saved unchanged, it stays.
    response: Final = client.post(
        "/admin/chat-commands",
        data={_field_of(html, user_command_key("discord")): f"role:{_EVERYONE_ID}"},
        headers=_HTMX,
    )
    assert response.status_code == 200
    assert _audiences(database)[user_command_key("discord")] == ("role", _EVERYONE_ID)


def _select_of(html: str, key: str) -> str:
    """The audience field of the command with the audience key `key`."""
    marker: Final = f'data-command-key="{key}"'
    return html[html.index(marker) :].split("</select>", 1)[0]
