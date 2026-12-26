"""The health check (#132): `GET /health`, used by Docker's `HEALTHCHECK` and by the operator.

It answers `200` when the app is up and the database answers a trivial query, and `503` otherwise. The Twitch and
Discord connections are deliberately not checked, so a platform outage doesn't mark the container unhealthy. The
response contains no secrets and no personal data, and the probes don't show up in the access log.
"""

import logging
from http import HTTPStatus
from typing import Annotated
from typing import Final
from typing import Literal
from typing import final
from typing import override

from fastapi import APIRouter
from fastapi import Depends
from pydantic import BaseModel
from starlette.responses import JSONResponse

from chatbot2k.app_state import AppState
from chatbot2k.dependencies import get_app_state

HEALTH_PATH: Final = "/health"

logger: Final = logging.getLogger(__name__)

router: Final = APIRouter()


class HealthStatus(BaseModel):
    status: Literal["ok", "unavailable"]


# Whether the last probe found the database unreachable: failures are logged when they start and when they end,
# not on every probe.
_database_was_unreachable = False


@router.get(
    HEALTH_PATH,
    name="health",
    tags=["Health"],
    summary="Health check",
    response_model=HealthStatus,
    responses={HTTPStatus.SERVICE_UNAVAILABLE.value: {"model": HealthStatus, "description": "The database is down"}},
)
def health(app_state: Annotated[AppState, Depends(get_app_state)]) -> JSONResponse:
    """`200` if the app is up and the database answers, `503` otherwise. Twitch and Discord are not checked."""
    # A plain `def`: FastAPI runs it in a worker thread, so a slow database (e.g. a locked SQLite file) doesn't block
    # the event loop.
    global _database_was_unreachable
    try:
        app_state.database.ping()
    except Exception:
        if not _database_was_unreachable:
            logger.exception("Health check: the database doesn't answer")
            _database_was_unreachable = True
        return JSONResponse(
            HealthStatus(status="unavailable").model_dump(),
            status_code=HTTPStatus.SERVICE_UNAVAILABLE,
        )
    if _database_was_unreachable:
        logger.info("Health check: the database answers again")
        _database_was_unreachable = False
    return JSONResponse(HealthStatus(status="ok").model_dump())


@final
class HealthCheckAccessLogFilter(logging.Filter):
    """Drops uvicorn's access log lines for `GET /health`, so that Docker's probe (every 30 s) doesn't fill the log."""

    @override
    def filter(self, record: logging.LogRecord) -> bool:
        # uvicorn's access log arguments: (client address, method, path with query, HTTP version, status code).
        arguments: Final = record.args
        if isinstance(arguments, tuple) and len(arguments) >= 3:
            path = arguments[2]
            if isinstance(path, str) and path.split("?", 1)[0] == HEALTH_PATH:
                return False
        return True


_ACCESS_LOG_FILTER: Final = HealthCheckAccessLogFilter()


def install_health_check_access_log_filter() -> None:
    """Adds the filter to uvicorn's access logger (once; calling it again changes nothing)."""
    access_logger: Final = logging.getLogger("uvicorn.access")
    if _ACCESS_LOG_FILTER not in access_logger.filters:
        access_logger.addFilter(_ACCESS_LOG_FILTER)
