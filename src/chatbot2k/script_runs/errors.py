"""The error that fails a script run (e.g. an exceeded budget or an effect that isn't available)."""


class ExecutionError(RuntimeError):
    """Subclassed where a run must tell an error apart (e.g. `ChatMessageLimitError`)."""
