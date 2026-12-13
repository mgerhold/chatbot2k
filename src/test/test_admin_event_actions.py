"""Tests for adding raid event actions via the admin web interface."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_user
from chatbot2k.routes import admin
from chatbot2k.types.user_info import UserInfo


@pytest.fixture
def database(tmp_path: Path) -> Database:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    return database


def _make_client(database: Database) -> TestClient:
    app = FastAPI()
    app.include_router(admin.router)
    app.dependency_overrides[get_app_state] = lambda: SimpleNamespace(database=database)
    app.dependency_overrides[get_broadcaster_user] = lambda: UserInfo(id="1", login="mod", display_name="Mod")
    return TestClient(app, follow_redirects=False)


def _add_specific_action(client: TestClient, twitch_user_id: str) -> int:
    response = client.post(
        "/admin/event-actions/add",
        data={"entry_type": "specific", "twitch_user_id": twitch_user_id, "should_shoutout": "on"},
    )
    return response.status_code


def test_adding_a_specific_event_action_succeeds(database: Database) -> None:
    client = _make_client(database)

    assert _add_specific_action(client, "42") == 303

    assert [action.twitch_user_id for action in database.get_raid_event_actions()] == ["42"]


def test_adding_a_duplicate_event_action_for_the_same_streamer_is_rejected(database: Database) -> None:
    client = _make_client(database)
    assert _add_specific_action(client, "42") == 303

    response = client.post(
        "/admin/event-actions/add",
        data={"entry_type": "specific", "twitch_user_id": " 42 ", "chat_message": "Hi!"},
    )

    assert response.status_code == 400
    assert response.json() == {"detail": "An event action for this streamer already exists"}
    assert len(database.get_raid_event_actions()) == 1
