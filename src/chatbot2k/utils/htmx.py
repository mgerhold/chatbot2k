"""Helpers for requests sent by htmx (https://htmx.org).

Conventions of the web interface (the client side is in frontend/app.js):

- A form sent with htmx gets the updated fragment back (a row, a form, a list) instead of a redirect, plus a
  toast via `trigger_toast()`.
- A validation error comes back as the form again, with inline errors and the user's input, and status 422.
  htmx swaps 422 responses; other 4xx/5xx responses are not swapped and show an error toast instead.
- Without htmx (e.g. JavaScript disabled), the same routes keep answering with a redirect, so every page still
  works as a plain HTML form.
"""

import json
from enum import StrEnum
from typing import Any
from typing import Final
from typing import Optional
from typing import final

from pydantic import BaseModel
from pydantic import ConfigDict
from starlette.requests import Request
from starlette.responses import Response

HX_REQUEST_HEADER: Final = "HX-Request"
HX_TRIGGER_HEADER: Final = "HX-Trigger"
HX_RESWAP_HEADER: Final = "HX-Reswap"
HX_REDIRECT_HEADER: Final = "HX-Redirect"
HX_RETARGET_HEADER: Final = "HX-Retarget"

# Event that closes all open dialogs and sheets (handled in frontend/components/dialog.js).
CLOSE_DIALOGS_EVENT: Final = "closeDialogs"
# Event with the new number of pending clips ({"count": 3}); updates the badges
# and the review queue (frontend/components/review-queue.js).
PENDING_CLIPS_CHANGED_EVENT: Final = "pendingClipsChanged"
# Event with command names that were added or removed ({"added": ["bonk2"], "removed": ["bonk"]}, lowercase); keeps the
# live duplicate-name checks up to date (frontend/components/command-name.js).
COMMAND_NAMES_CHANGED_EVENT: Final = "commandNamesChanged"
# Event after a form's changes were saved: the page stops warning about unsaved changes and clears the form's old
# errors (frontend/components/unsaved-changes.js).
CHANGES_SAVED_EVENT: Final = "changesSaved"
# Event with a toast to show on the next page, after `HX-Redirect` (frontend/components/toast.js).
TOAST_AFTER_REDIRECT_EVENT: Final = "toastAfterRedirect"


class ToastKind(StrEnum):
    SUCCESS = "success"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


@final
class Toast(BaseModel):
    """A short message shown over the page (frontend/components/toast.js)."""

    model_config = ConfigDict(frozen=True)

    kind: ToastKind
    message: str
    title: Optional[str] = None


def is_htmx_request(request: Request) -> bool:
    """Whether the request was sent by htmx (as opposed to a regular page load or form submission)."""
    return request.headers.get(HX_REQUEST_HEADER) == "true"


def _parse_trigger_header(value: Optional[str]) -> dict[str, Any]:
    if not value:
        return {}
    try:
        parsed: Final = json.loads(value)
    except json.JSONDecodeError:
        # The header can also be a comma-separated list of event names.
        return {name.strip(): None for name in value.split(",") if name.strip()}
    if isinstance(parsed, dict):
        return {str(key): item for key, item in parsed.items()}  # type: ignore[reportUnknownVariableType]
    return {}


def trigger_event(response: Response, event: str, detail: object = None) -> Response:
    """Makes htmx dispatch `event` (with `detail`) on the page once the response arrives. Keeps events that were
    already added to the response."""
    events: Final = _parse_trigger_header(response.headers.get(HX_TRIGGER_HEADER))
    events[event] = detail
    response.headers[HX_TRIGGER_HEADER] = json.dumps(events)
    return response


def trigger_toast(response: Response, toast: Toast) -> Response:
    """Shows `toast` once the response arrives."""
    return trigger_event(response, "toast", toast.model_dump(mode="json", exclude_none=True))


def redirect_with_toast(response: Response, url: str, toast: Toast) -> Response:
    """Makes htmx load `url` as a new page once the response arrives, and shows `toast` there."""
    response.headers[HX_REDIRECT_HEADER] = url
    return trigger_event(response, TOAST_AFTER_REDIRECT_EVENT, toast.model_dump(mode="json", exclude_none=True))


def close_dialogs(response: Response) -> Response:
    """Closes all open dialogs and sheets once the response arrives (e.g. after a successful save)."""
    return trigger_event(response, CLOSE_DIALOGS_EVENT)


def htmx_error_response(message: str, *, status_code: int) -> Response:
    """The answer to a failed htmx request: nothing is swapped, an error toast explains what went wrong."""
    response: Final = Response(status_code=status_code, headers={HX_RESWAP_HEADER: "none"})
    return trigger_toast(response, Toast(kind=ToastKind.ERROR, message=message))
