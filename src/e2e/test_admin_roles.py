"""End-to-end tests for the admin's Roles page (/admin/roles, #505, R6): the list, the editor with its live check and
Discord role picker, hand-picked members, "Check a user", the refusals while a role is in use, and the privacy page's
list of memberships. Twitch and Discord are fakes (never the real channel)."""

import re
from datetime import UTC
from datetime import datetime

from playwright.sync_api import Page
from playwright.sync_api import expect
from twitchAPI.type import AuthScope

from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.server import BROADCASTER
from e2e.server import E2EAppState
from test.roles_fakes import MODERATORS_ID

_REGULARS_DISCORD_ID = "200000000000000001"


def _role(data: E2EData, key: str) -> tuple[str, str, str]:
    role = next(role for role in data.database.get_roles() if role.key == key)
    return role.name, role.description, role.rule_source


def test_add_a_role_with_members_and_check_a_user(page: Page, data: E2EData) -> None:
    page.goto("/admin/roles")
    expect(page.get_by_role("heading", name="Roles", level=1)).to_be_visible()
    roles = page.get_by_test_id("role")
    expect(roles).to_have_count(5)
    expect(roles.filter(has_text="Broadcaster")).to_contain_text("Built in")
    moderators = roles.filter(has_text="Role::Moderators")
    expect(moderators).to_contain_text("Trusted")
    expect(moderators.get_by_test_id("role-usage")).to_contain_text("who may use !tts")
    expect(moderators.get_by_test_id("role-usage")).to_contain_text("the permission quotes.review")
    expect(roles.filter(has_text="Role::Everyone").get_by_test_id("role-usage")).to_have_text("Not used.")
    assert_accessible(page)

    page.get_by_role("link", name="Add role").click()
    expect(page.get_by_role("heading", name="New role", level=1)).to_be_visible()
    check = page.get_by_test_id("role-rule-check")
    # The new role starts with its hand-picked members, which is trusted.
    expect(check).to_contain_text("Trusted: the role can hold permissions.")
    rule = page.get_by_label("Rule", exact=True)
    rule.fill("users.follow_age(user) ?? 0s >= 2160h and")
    expect(check).to_contain_text("problem")
    rule.fill("users.follow_age(user) ?? 0s >= 2160h")
    expect(check).to_contain_text("Not trusted")
    expect(check).to_contain_text("`users.follow_age` isn't trusted")

    # The Discord role picker inserts the role by its ID; the check shows its name.
    page.get_by_label("Discord role", exact=True).select_option(label="Regulars")
    page.get_by_role("button", name="Insert into the rule").click()
    expect(rule).to_have_value(
        f'users.follow_age(user) ?? 0s >= 2160h or users.has_discord_role(user, "{_REGULARS_DISCORD_ID}")'
    )
    expect(check).to_contain_text(f"Discord role {_REGULARS_DISCORD_ID} is Regulars.")
    rule.fill('users.hand_picked(user) or users.has_discord_role(user, "300000000000000009")')
    expect(check).to_contain_text("have no role 300000000000000009")
    assert_accessible(page)

    page.get_by_label("Name", exact=True).fill("Helpers")
    page.get_by_label("Key", exact=True).fill("Helpers")
    page.get_by_label("Description").fill("Friends who help with the stream.")
    page.get_by_role("button", name="Add role").click()
    expect(page.get_by_role("status").filter(has_text="Role added.")).to_be_visible()
    expect(page.get_by_role("heading", name="Helpers", level=1)).to_be_visible()
    assert _role(data, "Helpers") == (
        "Helpers",
        "Friends who help with the stream.",
        'users.hand_picked(user) or users.has_discord_role(user, "300000000000000009")',
    )

    # Hand-picked members, by Twitch name.
    members = page.get_by_test_id("role-members")
    members.get_by_label("Twitch name or Discord user ID").fill("nobody_here")
    members.get_by_role("button", name="Add member").click()
    expect(page.get_by_text("There is no Twitch user named nobody_here.")).to_be_visible()
    members = page.get_by_test_id("role-members")
    members.get_by_label("Twitch name or Discord user ID").fill("CoolViewer42")
    members.get_by_role("button", name="Add member").click()
    expect(page.get_by_role("status").filter(has_text="Member added.")).to_be_visible()
    expect(page.get_by_test_id("role-member")).to_contain_text("CoolViewer42")
    assert [(member.platform, member.user_id) for member in data.database.get_role_members()] == [("TWITCH", "100")]

    # Checking a user shows the result and the values used.
    checker = page.get_by_test_id("role-check-user")
    checker.get_by_label("Twitch name or Discord user ID").fill("coolviewer42")
    checker.get_by_role("button", name="Check").click()
    outcome = page.get_by_test_id("role-check-outcome")
    expect(outcome).to_contain_text("CoolViewer42 on Twitch has the role.")
    expect(outcome.get_by_test_id("role-check-value")).to_have_text(["users.hand_picked(user) in Helpers: true"])
    checker.get_by_label("Twitch name or Discord user ID").fill("nightowl")
    checker.get_by_role("button", name="Check").click()
    expect(outcome).to_contain_text("NightOwl on Twitch doesn't have the role.")
    assert_accessible(page)

    page.get_by_role("button", name="Remove CoolViewer42").click()
    expect(page.get_by_role("status").filter(has_text="Member removed.")).to_be_visible()
    expect(page.get_by_test_id("role-member")).to_have_count(0)

    # Unused, so it can be deleted.
    page.get_by_role("button", name="Delete role").click()
    page.get_by_role("dialog", name="Delete Helpers?").get_by_role("button", name="Delete").click()
    expect(page.get_by_role("status").filter(has_text="Role deleted.")).to_be_visible()
    expect(page.get_by_test_id("role")).to_have_count(5)


def test_a_role_in_use_keeps_its_key_and_its_trust(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    page.goto(f"/admin/roles/{MODERATORS_ID}")
    usage = page.get_by_test_id("role-usage")
    expect(usage).to_contain_text("the permission tts.control")
    expect(usage.get_by_role("button", name="Delete role")).to_have_count(0)

    page.get_by_label("Key", exact=True).fill("Mods")
    page.get_by_role("button", name="Save role").click()
    expect(page.get_by_text("The key can't change while the role is in use")).to_be_visible()

    # Permissions need a trusted role (draft 3.2).
    page.get_by_label("Key", exact=True).fill("Moderators")
    page.get_by_label("Rule", exact=True).fill("users.chat_messages(user) >= 100")
    expect(page.get_by_test_id("role-rule-check")).to_contain_text("would lose theirs: moderation.dashboard")
    page.get_by_role("button", name="Save role").click()
    expect(page.get_by_text("Only trusted roles can hold permissions").first).to_be_visible()
    assert _role(data, "Moderators")[2] == "users.is_twitch_moderator(user) or users.is_discord_admin(user)"

    # The name can always change; the broadcaster can reorder the rule (#606).
    page.get_by_label("Name", exact=True).fill("Mod team")
    page.get_by_label("Rule", exact=True).fill("users.is_discord_admin(user) or users.is_twitch_moderator(user)")
    expect(page.get_by_test_id("role-rule-check")).to_contain_text("Trusted")
    page.get_by_role("button", name="Save role").click()
    expect(page.get_by_role("status").filter(has_text="Role saved.")).to_be_visible()
    assert _role(data, "Moderators")[0] == "Mod team"
    assert _role(data, "Moderators")[2] == "users.is_discord_admin(user) or users.is_twitch_moderator(user)"

    # While Twitch is down, the unknown value ends the check.
    e2e_state.helix.is_down = True
    checker = page.get_by_test_id("role-check-user")
    checker.get_by_label("Twitch name or Discord user ID").fill("nightowl")
    checker.get_by_role("button", name="Check").click()
    outcome = page.get_by_test_id("role-check-outcome")
    expect(outcome).to_contain_text("doesn't have the role, because something was unknown")
    expect(outcome.get_by_test_id("role-check-value")).to_have_text(
        [
            "users.is_discord_admin(user) in Moderators: false",
            "users.is_twitch_moderator(user) in Moderators: unknown "
            + "(Twitch moderator: asking failed (ConnectionError))",
        ]
    )


def test_the_privacy_page_lists_and_removes_memberships(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    data.database.add_role_member(
        role_id=MODERATORS_ID, platform="TWITCH", user_id=BROADCASTER.id, user_name="Broadcaster", now=datetime.now(UTC)
    )
    e2e_state.roles.reload()
    page.goto("/viewer/privacy")
    memberships = page.get_by_test_id("privacy-role-membership")
    expect(memberships).to_have_count(1)
    expect(memberships).to_contain_text("Moderators")
    assert_accessible(page)

    memberships.get_by_role("button", name="Remove").click()
    page.get_by_role("dialog", name="Remove yourself from Moderators?").get_by_role("button", name="Remove").click()
    expect(page.get_by_text("Removed from the role")).to_be_visible()
    expect(page.get_by_test_id("privacy-role-membership")).to_have_count(0)
    assert data.database.get_role_members() == []


def test_the_discord_role_picker_lines_up_with_its_button(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    """#632: "Insert into the rule" sits on the picker's line with its height, the help below both; on a phone it goes
    below the picker. The same with the ID field while Discord can't be reached."""
    for reachable in (True, False):
        if not reachable:
            e2e_state.discord_roles = None
        for width, side_by_side in ((1280, True), (390, False)):
            page.set_viewport_size({"width": width, "height": 900})
            page.goto("/admin/roles/new")
            picker = page.get_by_label("Discord role" if reachable else "Discord role ID", exact=True).bounding_box()
            insert = page.get_by_role("button", name="Insert into the rule").bounding_box()
            help_text = page.locator("#role-discord-pick-help").bounding_box()
            assert picker is not None and insert is not None and help_text is not None
            if side_by_side:
                assert abs(insert["height"] - picker["height"]) < 1, (reachable, width)
                assert abs(insert["y"] - picker["y"]) < 1, (reachable, width)
                assert insert["x"] >= picker["x"] + picker["width"], (reachable, width)
            else:
                assert insert["y"] >= picker["y"] + picker["height"], (reachable, width)
            assert help_text["y"] >= max(picker["y"] + picker["height"], insert["y"] + insert["height"])
    # The buttons of "Hand-picked members" and "Check a user" start where their fields do.
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto("/admin/roles/1")
    for field, name in (("#member-user", "Add member"), ("#check-user", "Check")):
        box = page.locator(field).bounding_box()
        button = page.get_by_role("button", name=name, exact=True).bounding_box()
        assert box is not None and button is not None
        assert abs(button["y"] - box["y"]) < 1, name


def test_a_missing_twitch_scope_links_to_the_twitch_channel_page(
    page: Page, data: E2EData, e2e_state: E2EAppState
) -> None:
    e2e_state.helix.granted_scopes.discard(AuthScope.CHANNEL_READ_VIPS)
    page.goto("/admin/roles")
    warning = page.get_by_test_id("role-scope-warning")
    expect(warning).to_contain_text("lacks the scope channel:read:vips")
    assert_accessible(page)
    warning.get_by_role("link", name="Twitch Channel").click()
    expect(page).to_have_url(re.compile(r"/admin/twitch-channel$"))
