"""Tests for the health check `GET /health` (#132)."""

import logging
from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace
from typing import Final

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from chatbot2k import main
from chatbot2k.database.engine import Database
from chatbot2k.dependencies import get_app_state
from chatbot2k.routes import health


class _UnreachableDatabase:
    def ping(self) -> None:
        raise OperationalError("SELECT 1", {}, Exception("unable to open database file"))


@pytest.fixture(autouse=True)
def _reset_health_state() -> Generator[None]:  # type: ignore[reportUnusedFunction]
    health._database_was_unreachable = False  # type: ignore[reportPrivateUsage]
    yield
    health._database_was_unreachable = False  # type: ignore[reportPrivateUsage]


def _make_client(database: object) -> TestClient:
    app = FastAPI()
    app.include_router(health.router)
    app.dependency_overrides[get_app_state] = lambda: SimpleNamespace(database=database)
    return TestClient(app)


def test_health_is_ok_when_the_database_answers(tmp_path: Path) -> None:
    client: Final = _make_client(Database(tmp_path / "test.db"))

    response: Final = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_is_unavailable_when_the_database_does_not_answer(caplog: pytest.LogCaptureFixture) -> None:
    client: Final = _make_client(_UnreachableDatabase())

    with caplog.at_level(logging.WARNING, logger=health.__name__):
        first: Final = client.get("/health")
        second: Final = client.get("/health")

    assert first.status_code == 503
    assert first.json() == {"status": "unavailable"}
    assert second.status_code == 503
    # The failure is logged once, not on every probe, and the response doesn't leak the error.
    assert len([record for record in caplog.records if record.name == health.__name__]) == 1
    assert "unable to open" not in first.text


def test_health_is_registered_in_the_app_and_its_api_docs() -> None:
    operation: Final = main.app.openapi()["paths"][health.HEALTH_PATH]["get"]

    assert operation["tags"] == ["Health"]
    assert set(operation["responses"]) >= {"200", "503"}


@pytest.mark.parametrize(
    ("path", "kept"),
    [
        ("/health", False),
        ("/health?probe=1", False),
        ("/", True),
        ("/healthy", True),
    ],
)
def test_access_log_filter_drops_only_health_probes(path: str, kept: bool) -> None:
    record: Final = logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=0,
        msg='%s - "%s %s HTTP/%s" %d',
        args=("127.0.0.1:12345", "GET", path, "1.1", 200),
        exc_info=None,
    )

    assert health.HealthCheckAccessLogFilter().filter(record) is kept


def test_access_log_filter_is_installed_once() -> None:
    health.install_health_check_access_log_filter()
    health.install_health_check_access_log_filter()

    access_filters: Final = logging.getLogger("uvicorn.access").filters
    assert sum(isinstance(f, health.HealthCheckAccessLogFilter) for f in access_filters) == 1
