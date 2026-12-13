"""Tests for resetting the email verification status when a user changes their email address."""

from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import Optional

import pytest
from sqlmodel import SQLModel

from chatbot2k.database.engine import Database

_USER_ID = "1234"


@pytest.fixture
def database(tmp_path: Path) -> Database:
    database = Database(tmp_path / "test.db")
    SQLModel.metadata.create_all(database._engine)  # type: ignore[reportPrivateUsage]
    return database


def _create_verified_profile(database: Database, email: str) -> None:
    database.upsert_user_profile(twitch_user_id=_USER_ID, email=email)
    database.mark_email_as_verified(twitch_user_id=_USER_ID)


def _is_verified(database: Database) -> bool:
    profile = database.get_user_profile(twitch_user_id=_USER_ID)
    assert profile is not None
    return profile.email_is_verified


@pytest.mark.parametrize("new_email", ["other@example.com", None])
def test_changing_or_removing_email_resets_verification(database: Database, new_email: Optional[str]) -> None:
    _create_verified_profile(database, "user@example.com")

    database.upsert_user_profile(twitch_user_id=_USER_ID, email=new_email)

    profile = database.get_user_profile(twitch_user_id=_USER_ID)
    assert profile is not None
    assert profile.email == new_email
    assert not profile.email_is_verified


@pytest.mark.parametrize("same_email", ["user@example.com", "User@Example.com"])
def test_keeping_the_same_email_keeps_verification(database: Database, same_email: str) -> None:
    _create_verified_profile(database, "user@example.com")

    database.upsert_user_profile(twitch_user_id=_USER_ID, email=same_email)

    assert _is_verified(database)


def test_changing_email_invalidates_pending_verification_tokens(database: Database) -> None:
    database.upsert_user_profile(twitch_user_id=_USER_ID, email="user@example.com")
    database.add_email_verification_token(token="old-token", twitch_user_id=_USER_ID, created_at=datetime.now(UTC))

    database.upsert_user_profile(twitch_user_id=_USER_ID, email="other@example.com")

    assert database.get_email_verification_token(token="old-token") is None


def test_keeping_the_same_email_keeps_pending_verification_tokens(database: Database) -> None:
    database.upsert_user_profile(twitch_user_id=_USER_ID, email="user@example.com")
    database.add_email_verification_token(token="token", twitch_user_id=_USER_ID, created_at=datetime.now(UTC))

    database.upsert_user_profile(twitch_user_id=_USER_ID, email="user@example.com")

    assert database.get_email_verification_token(token="token") is not None
