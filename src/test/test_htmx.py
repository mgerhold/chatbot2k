"""Tests for the htmx helpers (chatbot2k.utils.htmx): toasts and other events for the page via the HX-Trigger
header, and the response for failed htmx requests."""

import json

from starlette.requests import Request
from starlette.responses import Response

from chatbot2k.utils.htmx import Toast
from chatbot2k.utils.htmx import ToastKind
from chatbot2k.utils.htmx import close_dialogs
from chatbot2k.utils.htmx import htmx_error_response
from chatbot2k.utils.htmx import is_htmx_request
from chatbot2k.utils.htmx import trigger_event
from chatbot2k.utils.htmx import trigger_toast


def _request(headers: dict[str, str]) -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "headers": [(name.lower().encode(), value.encode()) for name, value in headers.items()],
        }
    )


def test_requests_sent_by_htmx_are_detected() -> None:
    assert is_htmx_request(_request({"HX-Request": "true"}))
    assert not is_htmx_request(_request({}))
    assert not is_htmx_request(_request({"HX-Request": "false"}))


def test_toast_is_sent_as_trigger_event() -> None:
    response = trigger_toast(Response(), Toast(kind=ToastKind.SUCCESS, message="!bonk approved."))

    assert json.loads(response.headers["HX-Trigger"]) == {"toast": {"kind": "success", "message": "!bonk approved."}}


def test_events_are_combined_instead_of_replaced() -> None:
    response = Response()
    trigger_toast(response, Toast(kind=ToastKind.INFO, message="Saved", title="Settings"))
    close_dialogs(response)

    assert json.loads(response.headers["HX-Trigger"]) == {
        "toast": {"kind": "info", "message": "Saved", "title": "Settings"},
        "closeDialogs": None,
    }


def test_events_are_added_to_a_list_of_event_names() -> None:
    response = Response(headers={"HX-Trigger": "first, second"})

    trigger_event(response, "third", {"count": 3})

    assert json.loads(response.headers["HX-Trigger"]) == {"first": None, "second": None, "third": {"count": 3}}


def test_non_ascii_messages_are_valid_header_values() -> None:
    response = trigger_toast(Response(), Toast(kind=ToastKind.SUCCESS, message="Größe geändert – „!bonk“"))

    assert response.headers["HX-Trigger"].isascii()
    assert json.loads(response.headers["HX-Trigger"])["toast"]["message"] == "Größe geändert – „!bonk“"


def test_error_response_swaps_nothing_and_shows_an_error_toast() -> None:
    response = htmx_error_response("This clip was already reviewed.", status_code=409)

    assert response.status_code == 409
    assert response.headers["HX-Reswap"] == "none"
    assert json.loads(response.headers["HX-Trigger"]) == {
        "toast": {"kind": "error", "message": "This clip was already reviewed."}
    }
