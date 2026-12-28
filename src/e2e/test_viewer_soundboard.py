"""End-to-end tests for suggesting soundboard clips (/viewer/soundboard)."""

from playwright.sync_api import Page
from playwright.sync_api import expect

from chatbot2k.roles.setup import apply_clip_review_setting
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from chatbot2k.types.user_info import LoginPlatform
from chatbot2k.types.user_info import UserInfo
from chatbot2k.types.user_info import Viewer
from e2e.helpers import E2EData
from e2e.helpers import assert_accessible
from e2e.helpers import silent_wav
from e2e.server import BROADCASTER
from e2e.server import E2EAppState

_MODERATOR = UserInfo(id="7", login="a_mod", display_name="A_Mod")
# The broadcaster's own clips skip the review (#505), so suggesting and the review limits are shown to a viewer.
_VIEWER = UserInfo(id="9", login="a_viewer", display_name="A_Viewer")


def _skip_review_for_moderators(data: E2EData, e2e_state: E2EAppState) -> None:
    """The old setting "Moderators skip review" was on: the startup step grants the Moderators role the permission
    `clips.upload_without_review` (#505)."""
    data.database.store_configuration_setting(ConfigurationSettingKind.MODERATORS_SKIP_CLIP_APPROVAL, "true")
    apply_clip_review_setting(data.database)
    e2e_state.roles.reload()


def _own_pending_names(data: E2EData, user: UserInfo = _VIEWER) -> list[str]:
    return sorted(
        clip.name for clip in data.database.get_pending_soundboard_clips_by_twitch_user_id(twitch_user_id=user.id)
    )


def _sign_in_as_viewer(e2e_state: E2EAppState) -> None:
    e2e_state.viewer = Viewer(logged_in_with=LoginPlatform.TWITCH, twitch=_VIEWER, discord=None)


def _choose_file(page: Page, name: str = "airhorn.wav") -> None:
    page.get_by_test_id("viewer-upload-section").locator("input[type=file]").set_input_files(
        files=[{"name": name, "mimeType": "audio/wav", "buffer": silent_wav()}]
    )


def test_suggest_a_clip(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    _sign_in_as_viewer(e2e_state)
    page.goto("/viewer/soundboard")
    form = page.get_by_test_id("viewer-upload-section")
    expect(page.get_by_text("No clips waiting for review")).to_be_visible()
    expect(page.get_by_test_id("own-pending-clips-counter")).to_contain_text("0 / 3")
    assert_accessible(page)

    form.get_by_label("Command name").fill("!airhorn")
    _choose_file(page)
    form.get_by_label("I accept these terms").check()
    form.get_by_role("button", name="Suggest clip").click()

    expect(page.get_by_role("status").filter(has_text="!airhorn suggested")).to_be_visible()
    cards = page.get_by_test_id("viewer-pending-clip")
    expect(cards).to_have_count(1)
    expect(cards.first.get_by_label("Command name")).to_have_value("airhorn")
    expect(page.get_by_test_id("own-pending-clips-counter")).to_contain_text("1 / 3")
    expect(page.get_by_test_id("all-pending-clips-counter")).to_contain_text("1 / 10")
    # The form is empty again for the next suggestion.
    expect(form.get_by_label("Command name")).to_have_value("")
    expect(form.get_by_label("I accept these terms")).not_to_be_checked()
    assert _own_pending_names(data) == ["airhorn"]


def test_a_name_that_is_already_pending_is_shown_inline(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    _sign_in_as_viewer(e2e_state)
    data.add_pending_clip("bonk", uploader="SomeoneElse")
    page.goto("/viewer/soundboard")
    form = page.get_by_test_id("viewer-upload-section")

    form.get_by_label("Command name").fill("BONK")
    _choose_file(page)
    form.get_by_label("I accept these terms").check()
    form.get_by_role("button", name="Suggest clip").click()

    expect(form.get_by_text("!BONK is already waiting for review. Choose another name.")).to_be_visible()
    expect(form.get_by_label("Command name")).to_have_value("BONK")
    expect(form.get_by_label("Command name")).to_have_attribute("aria-invalid", "true")
    expect(form.get_by_label("Command name")).to_be_focused()
    expect(form.get_by_label("I accept these terms")).to_be_checked()
    assert_accessible(page)
    assert _own_pending_names(data) == []


def test_rename_and_change_visibility(page: Page, data: E2EData) -> None:
    data.add_pending_clip("bonk", own=True)
    data.add_pending_clip("gong", uploader="SomeoneElse")
    page.goto("/viewer/soundboard")
    card = page.get_by_test_id("viewer-pending-clip")

    card.get_by_label("Command name").fill("gong")
    card.get_by_role("button", name="Save").click()
    expect(card.get_by_text("!gong is already waiting for review")).to_be_visible()

    card.get_by_label("Command name").fill("bonk2")
    card.get_by_label("Keep my name visible after approval").uncheck()
    card.get_by_role("button", name="Save").click()

    expect(page.get_by_role("status").filter(has_text="Renamed to !bonk2. Your name will be removed.")).to_be_visible()
    expect(card.get_by_text("already waiting for review")).to_have_count(0)
    [clip] = data.database.get_pending_soundboard_clips_by_twitch_user_id(twitch_user_id=BROADCASTER.id)
    assert clip.name == "bonk2"
    assert not clip.may_persist_uploader_info


def test_deleting_at_the_limit_enables_the_form_again(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    _sign_in_as_viewer(e2e_state)
    for name in ("one", "three", "two"):
        data.add_pending_clip(name, own=True, by=_VIEWER)
    page.goto("/viewer/soundboard")
    form = page.get_by_test_id("viewer-upload-section")

    expect(form.get_by_text("You've reached your limit")).to_be_visible()
    expect(form.get_by_role("button", name="Suggest clip")).to_be_disabled()
    expect(form.get_by_label("Command name")).to_be_disabled()
    assert_accessible(page)

    page.get_by_test_id("viewer-pending-clip").first.get_by_role("button", name="Delete").click()
    dialog = page.get_by_role("dialog", name="Delete clip?")
    expect(dialog).to_contain_text("!one")
    assert_accessible(page)
    dialog.get_by_role("button", name="Delete clip").click()

    expect(page.get_by_role("status").filter(has_text="!one deleted.")).to_be_visible()
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(page.get_by_test_id("viewer-pending-clip")).to_have_count(2)
    expect(page.get_by_test_id("own-pending-clips-counter")).to_contain_text("2 / 3")
    expect(form.get_by_text("You've reached your limit")).to_have_count(0)
    expect(form.get_by_role("button", name="Suggest clip")).to_be_enabled()
    assert _own_pending_names(data) == ["three", "two"]


def _sign_in_as_moderator(e2e_state: E2EAppState) -> None:
    e2e_state.viewer = Viewer(logged_in_with=LoginPlatform.TWITCH, twitch=_MODERATOR, discord=None)
    e2e_state.is_viewer_a_moderator = True


def _upload_as_moderator(page: Page) -> None:
    page.goto("/viewer/soundboard")
    form = page.get_by_test_id("viewer-upload-section")
    form.get_by_label("Command name").fill("modclip")
    _choose_file(page)
    form.get_by_label("I accept these terms").check()


def test_a_moderators_clip_skips_the_review_when_the_broadcaster_allows_it(
    page: Page, data: E2EData, e2e_state: E2EAppState
) -> None:
    _skip_review_for_moderators(data, e2e_state)
    _sign_in_as_moderator(e2e_state)

    _upload_as_moderator(page)
    form = page.get_by_test_id("viewer-upload-section")
    expect(form.get_by_text("Your clips skip the review")).to_be_visible()
    expect(form.get_by_label("Note for the broadcaster")).to_have_count(0)
    assert_accessible(page)
    form.get_by_role("button", name="Add clip").click()

    expect(page.get_by_role("status").filter(has_text="!modclip added")).to_be_visible()
    expect(page.get_by_test_id("viewer-pending-clip")).to_have_count(0)
    assert [command.name for command in data.database.get_soundboard_commands()] == ["modclip"]
    assert data.database.get_all_pending_soundboard_clips() == []


def test_a_moderators_clip_waits_for_review_by_default(page: Page, data: E2EData, e2e_state: E2EAppState) -> None:
    _sign_in_as_moderator(e2e_state)

    _upload_as_moderator(page)
    form = page.get_by_test_id("viewer-upload-section")
    expect(form.get_by_text("Your clips skip the review")).to_have_count(0)
    form.get_by_role("button", name="Suggest clip").click()

    expect(page.get_by_role("status").filter(has_text="!modclip suggested")).to_be_visible()
    expect(page.get_by_test_id("viewer-pending-clip")).to_have_count(1)
    assert data.database.get_soundboard_commands() == []
    assert [clip.name for clip in data.database.get_all_pending_soundboard_clips()] == ["modclip"]


def test_the_broadcasters_own_clip_skips_the_review(page: Page, data: E2EData) -> None:
    """The broadcaster holds every permission (#505), so their clips are added right away, also without a grant."""
    _upload_as_moderator(page)
    form = page.get_by_test_id("viewer-upload-section")
    expect(form.get_by_text("Your clips skip the review")).to_be_visible()
    form.get_by_role("button", name="Add clip").click()

    expect(page.get_by_role("status").filter(has_text="!modclip added")).to_be_visible()
    assert [command.name for command in data.database.get_soundboard_commands()] == ["modclip"]
    assert _own_pending_names(data, BROADCASTER) == []
