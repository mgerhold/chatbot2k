"""Tests for clip uploads skipping the review (#134): with the permission `clips.upload_without_review` (#505; it
replaced the setting "Moderators skip review"), a moderator's clip is added to the soundboard right away; without it,
it waits for review. The broadcaster holds every permission, so their uploads always skip the review."""

import asyncio
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Final
from typing import Optional

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_authenticated_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.roles.permissions import Permission
from chatbot2k.routes import admin
from chatbot2k.routes import commands
from chatbot2k.routes import moderation
from chatbot2k.routes import viewer
from chatbot2k.translation_key import TranslationKey
from chatbot2k.types.commands import Command
from chatbot2k.types.configuration_setting_kind import ConfigurationSettingKind
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from test.roles_fakes import MODERATORS_ID
from test.roles_fakes import seed_builtin_roles
from test.web_access_fakes import MODERATOR_PERMISSIONS

_MODERATOR: Final = UserInfo(id="7", login="mod", display_name="<b>Mod</b>")
_BROADCASTER_ID: Final = "1000"
_HTMX: Final = {"HX-Request": "true"}


class _AppState:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.config = SimpleNamespace(twitch_channel="the_broadcaster", smtp_settings=object())
        self.translations_manager = SimpleNamespace(
            get_translation={
                TranslationKey.SOUNDBOARD_CLIP_SUGGESTED: "New clip!",
                TranslationKey.SOUNDBOARD_CLIP_SUGGESTED_BY_USER: "New clip by {uploader}!",
            }.__getitem__
        )
        self.command_queue = asyncio.Queue[Command]()
        self.reloads = 0

    @property
    def command_handlers(self) -> list[SimpleNamespace]:
        return [SimpleNamespace(name="Hello")] + [
            SimpleNamespace(name=command.name) for command in self.database.get_soundboard_commands()
        ]

    def reload_command_handlers(self) -> None:
        self.reloads += 1


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    seed_builtin_roles(database)
    database.store_configuration_setting(ConfigurationSettingKind.MAX_PENDING_SOUNDBOARD_CLIPS, "1")
    database.store_configuration_setting(ConfigurationSettingKind.MAX_PENDING_SOUNDBOARD_CLIPS_PER_USER, "1")
    yield database


@pytest.fixture
def app_state(database: Database) -> _AppState:
    return _AppState(database)


def _client(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    app_state: _AppState,
    *,
    is_moderator: bool = True,
    is_broadcaster: bool = False,
    admin_needs_twitch_login: bool = False,
) -> TestClient:
    async def _resolve_broadcaster_id(app_state: object, user_id: str) -> Optional[str]:
        return _BROADCASTER_ID

    async def _get_file_extension_by_mime_type(contents: bytes) -> Optional[str]:
        return ".mp3"

    monkeypatch.setattr(viewer, "resolve_broadcaster_id", _resolve_broadcaster_id)
    monkeypatch.setattr(viewer, "get_file_extension_by_mime_type", _get_file_extension_by_mime_type)
    monkeypatch.setattr(viewer, "SOUNDBOARD_FILES_DIRECTORY", tmp_path / "clips")

    app = FastAPI()
    app.include_router(commands.router)
    app.include_router(admin.router)
    app.include_router(moderation.router)
    app.include_router(viewer.router)
    app.dependency_overrides[get_app_state] = lambda: app_state
    app.dependency_overrides[get_authenticated_user] = lambda: _MODERATOR

    def _permissions() -> frozenset[Permission]:
        """The broadcaster holds every permission; a moderator what the Moderators role holds (see `_turn_on`)."""
        if is_broadcaster or admin_needs_twitch_login:
            return frozenset(Permission)
        if not is_moderator:
            return frozenset()
        grants: Final = {grant.permission_key for grant in app_state.database.get_permission_grants()}
        return frozenset(permission for permission in Permission if permission.value in grants)

    app.dependency_overrides[get_common_context] = lambda: CommonContext(
        bot_name="TestBot",
        author_name="Tester",
        copyright_year=2026,
        current_user=_MODERATOR,
        profile_image_url=None,
        is_broadcaster=is_broadcaster,
        permissions=_permissions(),
        admin_needs_twitch_login=admin_needs_twitch_login,
        pending_clips_count=0,
        unread_notifications_count=0,
        total_notifications_count=0,
    )
    return TestClient(app, follow_redirects=False)


def _turn_on(database: Database) -> None:
    """The setting was on: the startup step granted the permission to the Moderators role."""
    assert database.grant_permission_once(
        permission_key=Permission.CLIPS_UPLOAD_WITHOUT_REVIEW.value,
        role_id=MODERATORS_ID,
        setting=ConfigurationSettingKind.MODERATORS_SKIP_CLIP_APPROVAL,
    )
    assert Permission.CLIPS_UPLOAD_WITHOUT_REVIEW not in MODERATOR_PERMISSIONS  # Not by default.


def _upload(client: TestClient, name: str = "boom", *, visible: bool = False, htmx: bool = True) -> httpx2.Response:
    data = {"command_name": name, "agree_terms": "on", "note": "For the reviewer"}
    if visible:
        data["may_persist_uploader_info"] = "on"
    return client.post(
        "/viewer/soundboard/upload",
        data=data,
        files={"file": ("boom.mp3", b"fake audio", "audio/mpeg")},
        headers=_HTMX if htmx else {},
    )


def _commands(database: Database) -> list[str]:
    return sorted(command.name for command in database.get_soundboard_commands())


def _pending(database: Database) -> list[str]:
    return sorted(clip.name for clip in database.get_all_pending_soundboard_clips())


def test_a_moderators_clip_is_added_right_away(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, app_state: _AppState, database: Database
) -> None:
    _turn_on(database)
    client = _client(monkeypatch, tmp_path, app_state)

    page = client.get("/viewer/soundboard").text
    assert "Your clips skip the review" in page
    assert "Add clip" in page
    # The note is for the reviewer, so there's none.
    assert 'name="note"' not in page

    response = _upload(client, "!Boom", visible=True)

    assert response.status_code == 200
    assert _commands(database) == ["Boom"]
    assert _pending(database) == []
    [command] = database.get_soundboard_commands()
    assert (command.uploader_twitch_id, command.uploader_twitch_display_name) == ("7", "<b>Mod</b>")
    assert (tmp_path / "clips" / command.filename).exists()
    assert app_state.reloads == 1
    assert "!Boom added" in response.headers["HX-Trigger"]
    # No chat message, but the broadcaster is notified (with the moderator's name escaped).
    assert app_state.command_queue.empty()
    [notification] = database.get_notifications(twitch_user_id=_BROADCASTER_ID)
    assert notification.message.strip() == (
        "The moderator &lt;b&gt;Mod&lt;/b&gt; has added the soundboard clip “!Boom” without review. "
        + '<a href="/admin/soundboard">Open the soundboard</a> to listen to it, rename it or remove it.'
    )
    [activity] = database.get_recent_moderator_activities(limit=10)
    assert activity.description == "added the clip !Boom (without review)"
    assert activity.moderator_twitch_user_id == "7"


def test_the_uploader_is_left_out_unless_the_name_stays_visible(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, app_state: _AppState, database: Database
) -> None:
    _turn_on(database)

    _upload(_client(monkeypatch, tmp_path, app_state), htmx=False)

    [command] = database.get_soundboard_commands()
    assert command.uploader_twitch_id is None
    assert command.uploader_twitch_display_name is None


def test_without_javascript_it_redirects(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, app_state: _AppState, database: Database
) -> None:
    _turn_on(database)

    response = _upload(_client(monkeypatch, tmp_path, app_state), htmx=False)

    assert response.status_code == 303
    assert _commands(database) == ["boom"]


def test_the_queue_limits_dont_apply(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, app_state: _AppState, database: Database
) -> None:
    _turn_on(database)
    database.add_pending_soundboard_clip(
        name="waiting",
        filename="waiting.mp3",
        uploader_twitch_id="99",
        uploader_twitch_login="someone",
        uploader_twitch_display_name="Someone",
        may_persist_uploader_info=False,
    )
    client = _client(monkeypatch, tmp_path, app_state)

    assert "The review queue is full" not in client.get("/viewer/soundboard").text
    assert _upload(client).status_code == 200
    assert _commands(database) == ["boom"]


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("hello", "!hello already exists. Choose another name."),
        ("(oops", "!(oops isn&#39;t a valid regular expression"),
    ],
)
def test_names_are_checked_like_on_approval(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, app_state: _AppState, database: Database, name: str, message: str
) -> None:
    _turn_on(database)

    response = _upload(_client(monkeypatch, tmp_path, app_state), name)

    assert response.status_code == 422
    assert message in response.text
    assert _commands(database) == []
    assert not (tmp_path / "clips").exists() or list((tmp_path / "clips").iterdir()) == []


def test_with_the_setting_off_a_moderators_clip_waits_for_review(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, app_state: _AppState, database: Database
) -> None:
    client = _client(monkeypatch, tmp_path, app_state)

    assert "Your clips skip the review" not in client.get("/viewer/soundboard").text
    assert _upload(client).status_code == 200

    assert _commands(database) == []
    assert _pending(database) == ["boom"]
    # The usual notification about a suggested clip.
    [notification] = database.get_notifications(twitch_user_id=_BROADCASTER_ID)
    assert "suggested command" in notification.message
    [clip] = database.get_all_pending_soundboard_clips()
    assert clip.note == "For the reviewer"


def test_with_the_grant_viewers_still_wait_for_review(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, app_state: _AppState, database: Database
) -> None:
    _turn_on(database)
    client = _client(monkeypatch, tmp_path, app_state, is_moderator=False)

    assert _upload(client).status_code == 200

    assert _commands(database) == []
    assert _pending(database) == ["boom"]


@pytest.mark.parametrize(
    ("is_broadcaster", "admin_needs_twitch_login"),
    [
        (True, False),  # Logged in with Twitch.
        (False, True),  # Logged in with Discord.
    ],
)
@pytest.mark.parametrize("granted", [True, False])
def test_the_broadcasters_own_clips_skip_the_review(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    app_state: _AppState,
    database: Database,
    is_broadcaster: bool,
    admin_needs_twitch_login: bool,
    granted: bool,
) -> None:
    """The broadcaster holds every permission, also without a grant to the Moderators (decided on #505)."""
    if granted:
        _turn_on(database)
    client = _client(
        monkeypatch,
        tmp_path,
        app_state,
        is_moderator=False,
        is_broadcaster=is_broadcaster,
        admin_needs_twitch_login=admin_needs_twitch_login,
    )

    assert "Your clips skip the review" in client.get("/viewer/soundboard").text
    assert _upload(client).status_code == 200

    assert _commands(database) == ["boom"]
    assert _pending(database) == []
