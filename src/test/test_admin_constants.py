"""Tests for the admin's constants page (/admin/constants): adding, editing (including renaming) and deleting
constants in the edit sheet, with inline errors."""

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Final

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_moderator_user
from chatbot2k.routes import admin
from chatbot2k.routes import commands
from chatbot2k.routes import moderation
from chatbot2k.routes import viewer
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.user_info import UserInfo
from test.html_helpers import find_all_by_test_id

_BROADCASTER: Final = UserInfo(id="1", login="streamer", display_name="Streamer")
_HTMX: Final = {"HX-Request": "true"}


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    database.add_constant(name="DISCORD_LINK", text="https://discord.gg/abc")
    database.add_constant(name="SCHEDULE", text="Mon/Wed/Fri")
    yield database


@pytest.fixture
def client(database: Database) -> TestClient:
    app = FastAPI()
    app.include_router(commands.router)
    app.include_router(admin.router)
    app.include_router(moderation.router)
    app.include_router(viewer.router)
    app.dependency_overrides[get_app_state] = lambda: SimpleNamespace(database=database)
    app.dependency_overrides[get_broadcaster_user] = lambda: _BROADCASTER
    app.dependency_overrides[get_moderator_user] = app.dependency_overrides[get_broadcaster_user]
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


def _constants(database: Database) -> dict[str, str]:
    return {constant.name: constant.text for constant in database.get_constants()}


def test_page_lists_the_constants(client: TestClient) -> None:
    html = client.get("/admin/constants").text

    cards = find_all_by_test_id(html, "constant")
    assert [card["data-search"] for card in cards] == ["discord_link https://discord.gg/abc", "schedule mon/wed/fri"]
    assert "Edit {DISCORD_LINK}" in html
    assert 'id="record-editor"' in html


def test_page_shows_an_empty_state(client: TestClient, database: Database) -> None:
    for name in list(_constants(database)):
        database.remove_constant(name=name)

    html = client.get("/admin/constants").text

    assert find_all_by_test_id(html, "constant") == []
    assert "No constants yet" in html


def test_editor_contents(client: TestClient) -> None:
    new = client.get("/admin/constants/new", headers=_HTMX).text
    assert 'id="record-editor-title">Add constant</h2>' in new
    assert 'action="/admin/constants/add"' in new

    edit = client.get("/admin/constants/SCHEDULE/edit", headers=_HTMX).text
    assert "Edit {SCHEDULE}" in edit
    assert 'value="SCHEDULE"' in edit
    assert ">Mon/Wed/Fri</textarea>" in edit
    assert 'id="constant-delete"' in edit

    assert client.get("/admin/constants/GONE/edit", headers=_HTMX).status_code == 404


def test_add_with_htmx_updates_the_list_and_closes_the_sheet(client: TestClient, database: Database) -> None:
    response = client.post(
        "/admin/constants/add", data={"constant_name": " TWITTER ", "constant_text": "@me"}, headers=_HTMX
    )

    assert response.status_code == 200
    assert _constants(database)["TWITTER"] == "@me"
    assert 'id="constant-list"' in response.text
    assert 'hx-swap-oob="innerHTML"' in response.text
    assert len(find_all_by_test_id(response.text, "constant")) == 3
    assert response.headers["HX-Reswap"] == "none"
    assert "closeDialogs" in response.headers["HX-Trigger"]
    assert "{TWITTER} added." in response.headers["HX-Trigger"]


def test_add_without_javascript_redirects(client: TestClient, database: Database) -> None:
    response = client.post("/admin/constants/add", data={"constant_name": "TWITTER", "constant_text": "@me"})

    assert response.status_code == 303
    assert "TWITTER" in _constants(database)


@pytest.mark.parametrize(
    ("name", "text", "message"),
    [
        ("", "x", "Enter a name."),
        ("TWO WORDS", "x", "Use a name without spaces or braces"),
        ("{BRACED}", "x", "Use a name without spaces or braces"),
        ("SCHEDULE", "x", "{SCHEDULE} already exists. Choose another name."),
        ("NEW", "   ", "Enter the text."),
    ],
)
def test_add_shows_inline_errors(client: TestClient, database: Database, name: str, text: str, message: str) -> None:
    response = client.post("/admin/constants/add", data={"constant_name": name, "constant_text": text}, headers=_HTMX)

    assert response.status_code == 422
    assert message in response.text
    assert 'aria-invalid="true"' in response.text
    assert len(_constants(database)) == 2


def test_edit_renames_and_changes_the_text(client: TestClient, database: Database) -> None:
    response = client.post(
        "/admin/constants/SCHEDULE/update",
        data={"constant_name": "STREAM_SCHEDULE", "constant_text": "Daily"},
        headers=_HTMX,
    )

    assert response.status_code == 200
    assert _constants(database) == {"DISCORD_LINK": "https://discord.gg/abc", "STREAM_SCHEDULE": "Daily"}
    assert "Renamed to {STREAM_SCHEDULE}." in response.headers["HX-Trigger"]


def test_edit_keeping_the_name_saves_the_text(client: TestClient, database: Database) -> None:
    response = client.post(
        "/admin/constants/SCHEDULE/update", data={"constant_name": "SCHEDULE", "constant_text": "Daily"}, headers=_HTMX
    )

    assert response.status_code == 200
    assert _constants(database)["SCHEDULE"] == "Daily"
    assert "{SCHEDULE} saved." in response.headers["HX-Trigger"]


def test_renaming_to_a_taken_name_changes_nothing(client: TestClient, database: Database) -> None:
    response = client.post(
        "/admin/constants/SCHEDULE/update",
        data={"constant_name": "DISCORD_LINK", "constant_text": "Daily"},
        headers=_HTMX,
    )

    assert response.status_code == 422
    assert "{DISCORD_LINK} already exists" in response.text
    # The form keeps what was entered.
    assert 'value="DISCORD_LINK"' in response.text
    assert ">Daily</textarea>" in response.text
    # Previously, the old constant was deleted before the new name was checked.
    assert _constants(database) == {"DISCORD_LINK": "https://discord.gg/abc", "SCHEDULE": "Mon/Wed/Fri"}


def test_delete_with_htmx(client: TestClient, database: Database) -> None:
    response = client.post("/admin/constants/SCHEDULE/delete", headers=_HTMX)

    assert response.status_code == 200
    assert list(_constants(database)) == ["DISCORD_LINK"]
    assert len(find_all_by_test_id(response.text, "constant")) == 1
    assert "{SCHEDULE} deleted." in response.headers["HX-Trigger"]


def test_delete_without_javascript_redirects(client: TestClient, database: Database) -> None:
    response = client.post("/admin/constants/SCHEDULE/delete")

    assert response.status_code == 303
    assert list(_constants(database)) == ["DISCORD_LINK"]


def test_missing_constants_are_not_found(client: TestClient) -> None:
    assert client.post("/admin/constants/GONE/delete", headers=_HTMX).status_code == 404
    assert (
        client.post(
            "/admin/constants/GONE/update", data={"constant_name": "X", "constant_text": "y"}, headers=_HTMX
        ).status_code
        == 404
    )
