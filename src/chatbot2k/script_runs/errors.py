"""The error that fails a script run (e.g. an exceeded budget or an effect that isn't available)."""

from typing import final


@final
class ExecutionError(RuntimeError):
    pass
