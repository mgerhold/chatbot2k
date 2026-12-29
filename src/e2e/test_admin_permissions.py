"""End-to-end tests for the audience and grant settings (#505, R7): the Permissions page, the Chat Commands page, the
soundboard clip editor's "Who may play it in chat", and the uses they add on the Roles page. Twitch and Discord are
fakes (never the real channel)."""

from playwright.sync_api import Page
from playwright.sync_api import expect

from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from test.roles_fakes import MODERATORS_ID
from test.roles_fakes import SUBSCRIBERS_ID

_VIPS_ID = 3


def _audiences(data: E2EData) -> dict[str, tuple[str, int | None]]:
    return {row.command_key: (row.kind, row.role_id) for row in data.database.get_command_audiences()}


def _role_usage(page: Page, key: str) -> str:
    page.goto("/admin/roles")
    return page.get_by_test_id("role").filter(has_text=f"Role::{key}").get_by_test_id("role-usage").inner_text()


def test_grant_a_permission_to_a_trusted_role(page: Page, data: E2EData) -> None:
    page.goto("/admin/permissions")
    expect(page.get_by_role("heading", name="Permissions", level=1)).to_be_visible()
    field = page.get_by_label("clips.upload_without_review")
    expect(field).to_have_value("broadcaster")
    # Only trusted roles that are a real group: the Subscribers' rule uses subscriptions, which isn't trusted, and
    # Everyone's rule is `true`.
    expect(field.locator("option")).to_have_text(["Only the broadcaster", "VIPs", "Moderators"])
    expect(page.get_by_label("quotes.review")).to_have_value(str(MODERATORS_ID))
    assert_accessible(page)

    field.select_option(label="Moderators")
    expect(page.get_by_text("Unsaved changes")).to_be_visible()
    page.get_by_role("button", name="Save").click()
    expect(page.get_by_role("status").filter(has_text="Permissions saved.")).to_be_visible()
    expect(page.get_by_text("No unsaved changes")).to_be_visible()
    grants = {grant.permission_key: grant.role_id for grant in data.database.get_permission_grants()}
    assert grants["clips.upload_without_review"] == MODERATORS_ID

    assert "the permission clips.upload_without_review" in _role_usage(page, "Moderators")


def test_choose_who_may_use_the_chat_commands(page: Page, data: E2EData) -> None:
    data.database.add_static_command(name="discord", response="Join our Discord server!")
    page.goto("/admin/chat-commands")
    expect(page.get_by_role("heading", name="Chat Commands", level=1)).to_be_visible()
    quote_add = page.get_by_label("!quote add", exact=True)
    expect(quote_add).to_have_value("none")
    expect(page.get_by_label("!tts", exact=True)).to_have_value(f"role:{MODERATORS_ID}")
    discord = page.get_by_test_id("custom-commands").get_by_label("!discord", exact=True)
    expect(discord).to_have_value("none")
    expect(page.get_by_text("Join our Discord server!")).to_be_visible()
    assert_accessible(page)

    quote_add.select_option(label="Subscribers (and the broadcaster)")
    discord.select_option(label="VIPs (and the broadcaster)")
    page.get_by_role("button", name="Save").click()
    expect(page.get_by_role("status").filter(has_text="Saved who may use the commands.")).to_be_visible()
    audiences = _audiences(data)
    assert audiences["builtin.quote_add"] == ("role", SUBSCRIBERS_ID)
    assert audiences["command.discord"] == ("role", _VIPS_ID)
    assert audiences["builtin.tts"] == ("role", MODERATORS_ID)

    assert "who may use !discord" in _role_usage(page, "VIPs")
    assert "who may use !quote add (who may add quotes)" in _role_usage(page, "Subscribers")
    # The quote submitters aren't on General Settings anymore.
    page.goto("/admin/general-settings")
    expect(page.get_by_label("Who can add quotes")).to_have_count(0)


def test_choose_who_may_play_a_clip(page: Page, data: E2EData) -> None:
    data.add_clip("bonk")
    page.goto("/admin/soundboard")
    page.get_by_role("button", name="Edit !bonk").click()
    editor = page.get_by_test_id("clip-editor")
    audience = editor.get_by_label("Who may play it in chat")
    expect(audience).to_have_value("none")

    audience.select_option(label="Moderators (and the broadcaster)")
    editor.get_by_role("button", name="OK", exact=True).click()
    expect(page.get_by_role("status").filter(has_text="!bonk saved.")).to_be_visible()
    assert _audiences(data)["command.bonk"] == ("role", MODERATORS_ID)

    page.get_by_role("button", name="Edit !bonk").click()
    expect(page.get_by_test_id("clip-editor").get_by_label("Who may play it in chat")).to_have_value(
        f"role:{MODERATORS_ID}"
    )
