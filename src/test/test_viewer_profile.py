"""Tests for the viewer's profile page (/viewer/profile): setting, verifying and removing the email address."""

from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Final
from typing import Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_authenticated_user
from chatbot2k.dependencies import get_common_context
from chatbot2k.routes import commands
from chatbot2k.routes import viewer
from chatbot2k.types.template_contexts import CommonContext
from chatbot2k.types.template_contexts import VerifyEmailContext
from chatbot2k.types.user_info import UserInfo
from test.html_helpers import find_by_test_id

_VIEWER: Final = UserInfo(id="7", login="viewer", display_name="Viewer")


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    yield database


class _Outbox:
    def __init__(self) -> None:
        self.sent: list[tuple[str, VerifyEmailContext]] = []
        self.fail = False


@pytest.fixture
def outbox(monkeypatch: pytest.MonkeyPatch) -> _Outbox:
    outbox: Final = _Outbox()

    async def _send_email(
        to_address: str, subject: str, template: object, context: Optional[BaseModel], settings: object
    ) -> None:
        if outbox.fail:
            raise ConnectionRefusedError("SMTP server unreachable")
        assert isinstance(context, VerifyEmailContext)
        outbox.sent.append((to_address, context))

    monkeypatch.setattr(viewer, "send_email", _send_email)
    return outbox


@pytest.fixture
def client(database: Database, outbox: _Outbox) -> TestClient:
    app = FastAPI()
    app.include_router(commands.router)
    app.include_router(viewer.router)
    app.dependency_overrides[get_app_state] = lambda: SimpleNamespace(
        database=database, config=SimpleNamespace(twitch_channel="the_broadcaster", smtp_settings=object())
    )
    app.dependency_overrides[get_authenticated_user] = lambda: _VIEWER
    app.dependency_overrides[get_common_context] = lambda: CommonContext(
        bot_name="TestBot",
        author_name="Tester",
        copyright_year=2026,
        current_user=_VIEWER,
        profile_image_url=None,
        is_broadcaster=False,
        pending_clips_count=0,
        unread_notifications_count=0,
        total_notifications_count=0,
    )
    return TestClient(app, follow_redirects=False)


def _profile(database: Database) -> tuple[Optional[str], bool]:
    profile = database.get_user_profile(twitch_user_id=_VIEWER.id)
    return (None, False) if profile is None else (profile.email, profile.email_is_verified)


def _token(outbox: _Outbox) -> str:
    return outbox.sent[-1][1].verification_link.rsplit("/", 1)[1]


def test_page_without_an_email_address(client: TestClient) -> None:
    html = client.get("/viewer/profile").text

    assert "No email address" in html
    assert "nothing to delete" in html
    assert 'data-dialog-open="delete-profile"' not in html


def test_setting_an_email_sends_a_verification_link(client: TestClient, database: Database, outbox: _Outbox) -> None:
    response = client.post("/viewer/profile", data={"email": "  Me@Example.com "})

    assert response.status_code == 303
    assert response.headers["location"].endswith("/viewer/profile?message=email_verification_sent")
    assert _profile(database) == ("me@example.com", False)
    assert [address for address, _ in outbox.sent] == ["me@example.com"]

    html = client.get(response.headers["location"]).text
    assert "Check your inbox" in html
    assert "Not verified yet" in html
    assert "Send a new link" in html


def test_following_the_link_verifies_the_address(client: TestClient, database: Database, outbox: _Outbox) -> None:
    client.post("/viewer/profile", data={"email": "me@example.com"})

    response = client.get(f"/viewer/verify-email/{_token(outbox)}")

    assert response.headers["location"].endswith("?message=email_verified")
    assert _profile(database) == ("me@example.com", True)
    html = client.get("/viewer/profile").text
    assert find_by_test_id(html, "email-status") is not None
    assert "Verified" in html


def test_saving_the_same_verified_address_sends_nothing(
    client: TestClient, database: Database, outbox: _Outbox
) -> None:
    database.upsert_user_profile(twitch_user_id=_VIEWER.id, email="me@example.com")
    database.mark_email_as_verified(twitch_user_id=_VIEWER.id)

    response = client.post("/viewer/profile", data={"email": "me@example.com"})

    assert response.headers["location"].endswith("?message=profile_updated")
    assert outbox.sent == []
    assert _profile(database) == ("me@example.com", True)


@pytest.mark.parametrize("email", ["not-an-email", "a@b", "me@example .com", "@example.com"])
def test_an_invalid_address_is_shown_inline(
    client: TestClient, database: Database, outbox: _Outbox, email: str
) -> None:
    response = client.post("/viewer/profile", data={"email": email})

    assert response.status_code == 422
    assert "Enter an email address like name@example.com." in response.text
    assert 'aria-invalid="true"' in response.text
    assert outbox.sent == []
    assert _profile(database) == (None, False)


def test_removing_the_address(client: TestClient, database: Database, outbox: _Outbox) -> None:
    database.upsert_user_profile(twitch_user_id=_VIEWER.id, email="me@example.com")

    response = client.post("/viewer/profile", data={"email": ""})

    assert response.headers["location"].endswith("?message=profile_updated")
    assert _profile(database) == (None, False)
    assert outbox.sent == []


def test_an_expired_link_offers_a_new_one(client: TestClient, database: Database, outbox: _Outbox) -> None:
    database.upsert_user_profile(twitch_user_id=_VIEWER.id, email="me@example.com")
    database.add_email_verification_token(
        token="old", twitch_user_id=_VIEWER.id, created_at=datetime.now(UTC) - timedelta(hours=25)
    )

    response = client.get("/viewer/verify-email/old")

    assert response.headers["location"].endswith("?message=email_link_expired")
    assert _profile(database) == ("me@example.com", False)
    html = client.get(response.headers["location"]).text
    assert "This verification link has expired" in html
    assert "Send a new link" in html

    response = client.post("/viewer/profile/resend-verification")
    assert response.headers["location"].endswith("?message=email_verification_sent")
    client.get(f"/viewer/verify-email/{_token(outbox)}")
    assert _profile(database) == ("me@example.com", True)


def test_an_unknown_link_explains_the_problem(client: TestClient) -> None:
    response = client.get("/viewer/verify-email/unknown")

    assert response.headers["location"].endswith("?message=error")
    assert "This verification link doesn" in client.get(response.headers["location"]).text


def test_resend_does_nothing_without_an_unverified_address(client: TestClient, outbox: _Outbox) -> None:
    response = client.post("/viewer/profile/resend-verification")

    assert response.status_code == 303
    assert outbox.sent == []


def test_a_failing_mail_server_is_explained(client: TestClient, database: Database, outbox: _Outbox) -> None:
    outbox.fail = True

    response = client.post("/viewer/profile", data={"email": "me@example.com"})

    assert response.headers["location"].endswith("?message=email_send_failed")
    assert _profile(database) == ("me@example.com", False)
    assert "Couldn" in client.get(response.headers["location"]).text


def test_deleting_the_profile(client: TestClient, database: Database) -> None:
    database.upsert_user_profile(twitch_user_id=_VIEWER.id, email="me@example.com")
    html = client.get("/viewer/profile").text
    assert 'data-dialog-open="delete-profile"' in html

    response = client.post("/viewer/profile/delete")

    assert response.headers["location"].endswith("?message=profile_deleted")
    assert _profile(database) == (None, False)
    assert "Profile deleted" in client.get(response.headers["location"]).text
