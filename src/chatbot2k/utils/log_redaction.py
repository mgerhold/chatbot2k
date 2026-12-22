"""Keeps the overlay's secret key out of the logs (#345/#346).

The key is part of the overlay's URLs (`/overlay?key=...`, also its event stream and level meters), and uvicorn logs
the URL of every request (`uvicorn.access`) and of every WebSocket (`uvicorn.error`). The filter replaces the value of
every `key` query parameter in those records before they're written.
"""

import logging
import re
from typing import Final
from typing import final
from typing import override

REDACTED: Final = "<redacted>"
# `key=<value>` as a query parameter: after `?` or `&`, up to the next `&`, `#`, whitespace or quote.
_KEY_PARAMETER: Final = re.compile(r"(?<=[?&])key=[^&#\s\"']*")
# The loggers that log request URLs.
_URL_LOGGERS: Final = ("uvicorn.access", "uvicorn.error")


def redact(text: str) -> str:
    """`text` with the value of every `key` query parameter replaced."""
    return _KEY_PARAMETER.sub(f"key={REDACTED}", text)


def _redact_value(value: object) -> object:
    return redact(value) if isinstance(value, str) else value


@final
class SecretQueryParameterFilter(logging.Filter):
    """Redacts the overlay key in a log record's message and arguments (the record is kept)."""

    @override
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(_redact_value(argument) for argument in record.args)
        elif isinstance(record.args, dict):
            record.args = {name: _redact_value(value) for name, value in record.args.items()}
        return True


_FILTER: Final = SecretQueryParameterFilter()


def install_log_redaction() -> None:
    """Adds the filter to the loggers that log URLs (once; calling it again changes nothing). Logging configuration
    done later (e.g. by uvicorn) keeps the filters of existing loggers."""
    for name in _URL_LOGGERS:
        logger = logging.getLogger(name)
        if _FILTER not in logger.filters:
            logger.addFilter(_FILTER)
