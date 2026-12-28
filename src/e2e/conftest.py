"""Fixtures of the end-to-end tests: one app server for the whole run, a fresh database and clip directory per test,
and a browser page per test at a phone and a desktop width (every test runs at both)."""

import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Final
from typing import Optional

# isort: split
# Sets the environment variables the app needs before anything of `chatbot2k` is imported.
import test.conftest  # noqa: F401  # pyright: ignore[reportUnusedImport]

# isort: split

import pytest
from playwright.sync_api import Browser
from playwright.sync_api import Page
from sqlmodel import SQLModel

from chatbot2k import constants
from chatbot2k import main
from chatbot2k import personal_data
from chatbot2k.database.engine import Database
from chatbot2k.discord_messages import DiscordRoleOption
from chatbot2k.discord_messages import DiscordTextChannelOption
from chatbot2k.routes import admin
from chatbot2k.routes import admin_discord_channels
from chatbot2k.routes import admin_roles
from chatbot2k.routes import privacy
from chatbot2k.routes import viewer
from chatbot2k.stage.assets import seed_bundled_assets
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.utils import soundboard as soundboard_utils
from chatbot2k.utils.twitch import TwitchUserInfo
from e2e.helpers import DESKTOP
from e2e.helpers import E2E_DISCORD_CHANNEL_ID_BASE
from e2e.helpers import PHONE
from e2e.helpers import REPOSITORY_ROOT
from e2e.helpers import SENT_EMAILS
from e2e.helpers import TWITCH_USERS
from e2e.helpers import E2EData
from e2e.helpers import Viewport
from e2e.overlay import OverlayPage
from e2e.overlay import redact_overlay_key
from e2e.server import BackgroundServer
from e2e.server import E2EAppState
from e2e.server import common_context
from e2e.server import create_app
from test.roles_fakes import seed_builtin_roles


@pytest.fixture(scope="session")
def e2e_clips_directory(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    directory: Final = tmp_path_factory.mktemp("clips")
    with pytest.MonkeyPatch.context() as patch:
        for module in (admin, viewer, soundboard_utils, personal_data):
            patch.setattr(module, "SOUNDBOARD_FILES_DIRECTORY", directory)
        # The Stage's assets (#348), next to the clips (served from there, like on the real server).
        patch.setattr(constants, "STAGE_ASSETS_DIRECTORY", directory / "stage-assets")
        # There is no Twitch to ask, so the broadcaster is not notified about suggested clips.
        patch.setattr(viewer, "resolve_broadcaster_id", _no_broadcaster_id)
        patch.setattr(privacy, "resolve_broadcaster_id", _no_broadcaster_id)
        # Nor is there a mail server: verification emails are collected in `SENT_EMAILS`.
        patch.setattr(viewer, "send_email", _collect_email)
        yield directory


async def _twitch_users_by_ids(user_ids: list[str], app_state: object) -> dict[str, TwitchUserInfo]:
    return {user.id: user for user in TWITCH_USERS.values() if user.id in user_ids}


async def _twitch_users_by_logins(logins: list[str], app_state: object) -> dict[str, TwitchUserInfo]:
    return {login: TWITCH_USERS[login] for login in logins if login in TWITCH_USERS}


async def _twitch_user_by_login(login: str, app_state: object) -> Optional[TwitchUserInfo]:
    return TWITCH_USERS.get(login)


async def _discord_channels(app_state: E2EAppState) -> Optional[list[str]]:
    return app_state.discord_text_channels


async def _discord_channel_options(app_state: E2EAppState) -> Optional[list[DiscordTextChannelOption]]:
    """The writable text channels, with made-up IDs (`E2E_DISCORD_CHANNEL_ID_BASE` + their index)."""
    if app_state.discord_text_channels is None:
        return None
    return [
        DiscordTextChannelOption(id=E2E_DISCORD_CHANNEL_ID_BASE + index, name=name, guild_name="Community")
        for index, name in enumerate(app_state.discord_text_channels)
    ]


async def _discord_role_options(app_state: E2EAppState) -> Optional[list[DiscordRoleOption]]:
    if app_state.discord_roles is None:
        return None
    return [
        DiscordRoleOption(id=role_id, name=name, guild_name="Community") for role_id, name in app_state.discord_roles
    ]


async def _no_broadcaster_id(app_state: object, user_id: str) -> None:
    return None


async def _collect_email(to_address: str, subject: str, template: object, context: object, settings: object) -> None:
    SENT_EMAILS.append((to_address, context))


@pytest.fixture(scope="session")
def e2e_state(tmp_path_factory: pytest.TempPathFactory) -> E2EAppState:
    return E2EAppState(_create_database(tmp_path_factory.mktemp("db") / "initial.sqlite"))


@pytest.fixture(scope="session")
def e2e_server(e2e_state: E2EAppState, e2e_clips_directory: Path) -> Iterator[BackgroundServer]:
    async def _common_context(current_user: object, app_state: object, access: object) -> CommonContext:
        return common_context(e2e_state)

    def _signed_out(request: object, app_state: object) -> None:
        return None

    server: Final = BackgroundServer(create_app(e2e_state, e2e_clips_directory, REPOSITORY_ROOT / "static"))
    with pytest.MonkeyPatch.context() as patch:
        # The error page handlers look these up themselves instead of using dependencies.
        patch.setattr(main, "get_app_state", lambda: e2e_state)
        patch.setattr(main, "get_current_viewer", _signed_out)
        patch.setattr(main, "get_common_context", _common_context)
        # There is no Twitch or Discord either: the users and channels come from the test data.
        patch.setattr(admin, "get_twitch_user_info_by_ids", _twitch_users_by_ids)
        patch.setattr(admin, "get_twitch_user_info_by_logins", _twitch_users_by_logins)
        patch.setattr(admin, "get_twitch_user_by_login", _twitch_user_by_login)
        patch.setattr(admin, "get_available_discord_text_channels", _discord_channels)
        patch.setattr(admin_discord_channels, "get_discord_text_channel_options", _discord_channel_options)
        patch.setattr(admin_roles, "get_discord_role_options", _discord_role_options)
        patch.setattr(admin_roles, "get_twitch_user_by_login", _twitch_user_by_login)
        server.start()
        yield server
        e2e_state.is_shutting_down.set()
        server.stop()


def _create_database(path: Path) -> Database:
    database: Final = Database(path)
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    seed_builtin_roles(database)
    database.store_configuration_setting(ConfigurationSettingKind.MAX_PENDING_SOUNDBOARD_CLIPS, "10")
    database.store_configuration_setting(ConfigurationSettingKind.MAX_PENDING_SOUNDBOARD_CLIPS_PER_USER, "3")
    return database


@pytest.fixture
def data(e2e_state: E2EAppState, e2e_clips_directory: Path, tmp_path: Path) -> E2EData:
    """A fresh database and an empty clip directory for this test. The database has the assets that the migration
    seeded (#348)."""
    for entry in e2e_clips_directory.iterdir():
        if entry.is_dir():
            shutil.rmtree(entry)
        else:
            entry.unlink()
    SENT_EMAILS.clear()
    e2e_state.reset(_create_database(tmp_path / "test.sqlite"))
    seed_bundled_assets(e2e_state.database, constants.STAGE_ASSETS_DIRECTORY)
    return E2EData(e2e_state.database, e2e_clips_directory)


@pytest.fixture(params=[PHONE, DESKTOP], ids=lambda viewport: viewport.name)
def viewport(request: pytest.FixtureRequest) -> Viewport:
    return request.param


@pytest.fixture
def base_url(e2e_server: BackgroundServer) -> str:
    return e2e_server.base_url


def _is_inline_error(console_message: str) -> bool:
    """Chromium logs every failed request, including 422: the answer with the form and its inline errors."""
    return "status of 422" in console_message


@pytest.fixture
def expected_console_errors() -> list[str]:
    """Parts of console errors the test expects, e.g. "status of 404" when it opens the error page."""
    return []


def _collect_errors(page: Page) -> list[str]:
    """The errors `page` logs or throws, collected from now on."""
    errors: Final[list[str]] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
    return errors


def _unexpected(errors: list[str], expected_console_errors: list[str]) -> list[str]:
    return [
        error
        for error in errors
        if not _is_inline_error(error) and not any(expected in error for expected in expected_console_errors)
    ]


@pytest.fixture
def page(
    browser: Browser, viewport: Viewport, base_url: str, data: E2EData, expected_console_errors: list[str]
) -> Iterator[Page]:
    """A page at the test's viewport. Fails the test if the page logs an error or throws."""
    del data  # Requested so that every test starts with an empty database.
    context: Final = browser.new_context(
        base_url=base_url,
        viewport={"width": viewport.width, "height": viewport.height},
        has_touch=viewport.is_mobile,
        is_mobile=viewport.is_mobile,
    )
    context.set_default_timeout(5_000)
    page: Final = context.new_page()
    errors: Final = _collect_errors(page)
    yield page
    context.close()
    unexpected: Final = _unexpected(errors, expected_console_errors)
    assert unexpected == [], f"The page logged errors: {unexpected}"


@pytest.fixture
def overlay(page: Page, expected_console_errors: list[str]) -> Iterator[OverlayPage]:
    """A second page in `page`'s browser context, for the overlay (not opened yet: `overlay.goto(state)`). Like
    `page`, it fails the test if the page logs an error or throws; the overlay's key is masked in the message."""
    overlay_page: Final = page.context.new_page()
    errors: Final = _collect_errors(overlay_page)
    yield OverlayPage(overlay_page)
    unexpected: Final = [redact_overlay_key(error) for error in _unexpected(errors, expected_console_errors)]
    assert unexpected == [], f"The overlay logged errors: {unexpected}"
