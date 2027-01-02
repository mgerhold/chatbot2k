import asyncio
import logging
import signal
from collections.abc import AsyncGenerator
from collections.abc import Callable
from collections.abc import Mapping
from contextlib import asynccontextmanager
from contextlib import suppress
from http import HTTPStatus
from types import FrameType
from typing import Final
from typing import Optional
from typing import cast
from urllib.parse import urlencode
from urllib.parse import urlsplit

import uvicorn
from fastapi import FastAPI
from fastapi import HTTPException
from fastapi.exception_handlers import http_exception_handler as default_http_exception_handler
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request
from starlette.responses import RedirectResponse
from starlette.responses import Response
from starlette.staticfiles import StaticFiles

from chatbot2k import constants
from chatbot2k.constants import STATIC_FILES_DIRECTORY
from chatbot2k.core import run_main_loop
from chatbot2k.database.engine import Database
from chatbot2k.dependencies import NotAuthenticatedException
from chatbot2k.dependencies import get_app_state
from chatbot2k.dependencies import get_broadcaster_lookup
from chatbot2k.dependencies import get_common_context
from chatbot2k.dependencies import get_current_viewer
from chatbot2k.dependencies import get_templates
from chatbot2k.dependencies import get_web_access
from chatbot2k.routes import admin
from chatbot2k.routes import admin_visual_scripts
from chatbot2k.routes import auth
from chatbot2k.routes import auth_discord
from chatbot2k.routes import commands
from chatbot2k.routes import health
from chatbot2k.routes import legal_notice
from chatbot2k.routes import live_badge
from chatbot2k.routes import login
from chatbot2k.routes import moderation
from chatbot2k.routes import overlay
from chatbot2k.routes import viewer
from chatbot2k.stage.asset_hashes import hash_unhashed_assets
from chatbot2k.stage.asset_lengths import measure_unmeasured_assets
from chatbot2k.stage.asset_lengths import reclassify_animated_webps
from chatbot2k.types.template_contexts import ErrorContext
from chatbot2k.utils.htmx import HX_REDIRECT_HEADER
from chatbot2k.utils.htmx import htmx_error_response
from chatbot2k.utils.htmx import is_htmx_request
from chatbot2k.utils.log_redaction import install_log_redaction

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
# The overlay's URLs contain its secret key: keep it out of the request logs.
install_log_redaction()
# Docker probes `/health` every 30 seconds: keep those requests out of the access log.
health.install_health_check_access_log_filter()


logger: Final = logging.getLogger(__name__)

type _SignalHandler = Callable[[int, Optional[FrameType]], None]


def _measure_and_hash_assets(database: Database) -> None:
    """Makes animated WebPs uploaded as images into animated images (#702), and measures the lengths (#683) and hashes
    the files (#700) of the assets uploaded before either was stored."""
    reclassify_animated_webps(database, constants.STAGE_ASSETS_DIRECTORY)
    measure_unmeasured_assets(database, constants.STAGE_ASSETS_DIRECTORY)
    hash_unhashed_assets(database, constants.STAGE_ASSETS_DIRECTORY)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
    app_state: Final = get_app_state()
    main_task: Final = asyncio.create_task(run_main_loop(app_state))
    # Assets uploaded before their lengths were measured (#683), their files hashed (#700) or animated WebPs were
    # animated images (#702) are checked once, in the background.
    measuring_task: Final = asyncio.create_task(asyncio.to_thread(_measure_and_hash_assets, app_state.database))

    original_handlers: Final[dict[int, _SignalHandler]] = {
        signal.SIGINT: cast(_SignalHandler, signal.signal(signal.SIGINT, signal.SIG_DFL)),
        signal.SIGTERM: cast(_SignalHandler, signal.signal(signal.SIGTERM, signal.SIG_DFL)),
    }

    def _handle_shutdown_signal(sig: int, frame: Optional[FrameType]) -> None:
        logger.info(f"Received shutdown signal {sig}, setting shutdown event")
        app_state.shut_down()
        # Call the original handler to allow Uvicorn to proceed with shutdown.
        original_handler: Final = original_handlers.get(sig)
        if original_handler is None:
            raise AssertionError
        if callable(original_handler):
            original_handler(sig, frame)
        else:
            logger.error(f"Original handler for signal {sig} is not callable")

    # Set up signal handlers for graceful shutdown.
    for sig in original_handlers:
        signal.signal(sig, _handle_shutdown_signal)

    try:
        yield
    finally:
        # Ensure shutdown event is set (in case shutdown wasn't triggered by signal)
        app_state.shut_down()
        main_task.cancel()
        measuring_task.cancel()
        with suppress(asyncio.CancelledError):
            await main_task
        with suppress(Exception, asyncio.CancelledError):
            await measuring_task
        app_state.live_stores.flush()  # Store values written right before the end.


if not STATIC_FILES_DIRECTORY.exists():
    raise FileNotFoundError(f"Static files directory {STATIC_FILES_DIRECTORY} does not exist.")

app: Final = FastAPI(lifespan=lifespan)


async def _render_error_page(
    request: Request,
    *,
    error_detail: str,
    status_code: int,
    headers: Optional[Mapping[str, str]] = None,
) -> Response:
    app_state: Final = get_app_state()
    viewer: Final = get_current_viewer(request, app_state)
    access: Final = await get_web_access(viewer, app_state, get_broadcaster_lookup(app_state))
    common_context: Final = await get_common_context(viewer, app_state, access)

    context: Final = ErrorContext(
        **common_context.model_dump(),
        error_detail=error_detail,
        status_code=status_code,
    )

    return get_templates().TemplateResponse(
        request=request,
        name="error.html",
        context=context.model_dump(),
        status_code=status_code,
        headers=headers,
    )


def _accepts_html(request: Request) -> bool:
    """Whether the request was made by a browser (e.g. opening a page or submitting a form) instead of, e.g.,
    a `fetch()` call expecting JSON."""
    return "text/html" in request.headers.get("accept", "")


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException) -> Response:
    """Handle HTTP exceptions by rendering an error page instead of JSON."""
    if is_htmx_request(request):
        return htmx_error_response(str(exc.detail), status_code=exc.status_code)
    return await _render_error_page(request, error_detail=exc.detail, status_code=exc.status_code)


@app.exception_handler(StarletteHTTPException)
async def starlette_http_exception_handler(request: Request, exc: StarletteHTTPException) -> Response:
    """Handle HTTP exceptions raised by Starlette itself (e.g. 404 for unknown routes) by rendering an error page
    for browsers. Other clients get the default JSON response."""
    if is_htmx_request(request):
        return htmx_error_response(str(exc.detail), status_code=exc.status_code)
    if not _accepts_html(request):
        return await default_http_exception_handler(request, exc)
    error_detail: Final = "Page not found" if exc.status_code == HTTPStatus.NOT_FOUND else exc.detail
    return await _render_error_page(
        request,
        error_detail=error_detail,
        status_code=exc.status_code,
        headers=exc.headers,
    )


def _summarize_validation_errors(exc: RequestValidationError, *, max_errors: int = 3) -> str:
    """Returns a short, human-readable summary of the validation errors, e.g. "file: Field required"."""
    summaries: Final[list[str]] = []
    for error in exc.errors()[:max_errors]:
        location = [
            str(part) for part in error.get("loc", ()) if part not in ("body", "query", "path", "header", "cookie")
        ]
        message = str(error.get("msg", "Invalid value"))
        summaries.append(f"{'.'.join(location)}: {message}" if location else message)
    if len(exc.errors()) > max_errors:
        summaries.append("...")
    return "; ".join(summaries)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError) -> Response:
    """Handle request validation errors (e.g. missing form fields) by rendering an error page for browsers.
    Other clients get the default JSON response."""
    if is_htmx_request(request):
        return htmx_error_response(
            f"Invalid request: {_summarize_validation_errors(exc)}",
            status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
        )
    if not _accepts_html(request):
        return await request_validation_exception_handler(request, exc)
    return await _render_error_page(
        request,
        error_detail=f"Invalid request: {_summarize_validation_errors(exc)}",
        status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
    )


@app.exception_handler(NotAuthenticatedException)
async def not_authenticated_exception_handler(request: Request, exc: NotAuthenticatedException) -> Response:
    """Redirect browsers that open a page requiring a login to the login page. After logging in, they
    are redirected back to the requested page."""
    if is_htmx_request(request):
        # E.g. the session expired while the page was open: load the login page, then come back to that page.
        current_page = urlsplit(request.headers.get("HX-Current-URL", ""))
        back_to = (current_page.path or "/") + (f"?{current_page.query}" if current_page.query else "")
        response = Response(status_code=HTTPStatus.NO_CONTENT)
        response.headers[HX_REDIRECT_HEADER] = f"{request.app.url_path_for('login')}?{urlencode({'next': back_to})}"
        return response
    is_page_request: Final = request.method == "GET" and "text/html" in request.headers.get("accept", "")
    if not is_page_request:
        # E.g. `fetch()` calls, which expect the error status instead of the login page.
        return await http_exception_handler(request, exc)
    requested_page: Final = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    return RedirectResponse(
        f"{request.app.url_path_for('login')}?{urlencode({'next': requested_page})}",
        status_code=HTTPStatus.SEE_OTHER,
    )


app.include_router(health.router)
app.include_router(commands.router)
app.include_router(legal_notice.router)
app.include_router(live_badge.router)
app.include_router(login.router)
app.include_router(moderation.router)
app.include_router(overlay.router)
app.include_router(auth.router)
app.include_router(auth_discord.router)
app.include_router(admin.router)
app.include_router(viewer.router)
# The endpoints of the scripting language's block editor and script editors (#491).
admin_visual_scripts.include_scripting_v3_routes(app)
app.mount(
    "/static",
    StaticFiles(directory="static"),
    name="static",
)

if __name__ == "__main__":
    uvicorn.run(app)
