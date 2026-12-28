"""Rules for the end-to-end tests (`src/e2e/`): they open and fetch the overlay only through `e2e/overlay.py`, which
keeps the overlay's key out of failure output (#582)."""

import ast
from pathlib import Path
from typing import Final

_E2E: Final = Path(__file__).resolve().parents[1] / "e2e"
# `server.py` defines `overlay_url()`; `overlay.py` is the one place that uses it.
_ALLOWED: Final = frozenset({"overlay.py", "server.py"})
# Calls that navigate to or request a URL.
_URL_CALLS: Final = frozenset({"goto", "get", "post", "fetch"})


def _sources() -> list[Path]:
    sources: Final = sorted(path for path in _E2E.glob("*.py") if path.name not in _ALLOWED)
    assert sources
    return sources


def _calls(path: Path) -> list[ast.Call]:
    return [node for node in ast.walk(ast.parse(path.read_text(), filename=str(path))) if isinstance(node, ast.Call)]


def _called_name(call: ast.Call) -> str:
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    if isinstance(call.func, ast.Name):
        return call.func.id
    return ""


def test_e2e_tests_dont_build_the_overlay_url_themselves() -> None:
    """`page.goto(state.overlay_url())` leaks the key: in the `repr` of the page (pytest prints it as an argument) and
    in Playwright's message of a failed navigation. Use `OverlayPage` (or the `overlay` fixture) and `fetch_overlay`."""
    offenders: Final = [
        f"{path.name}:{call.lineno}"
        for path in _sources()
        for call in _calls(path)
        if _called_name(call) == "overlay_url"
    ]
    assert offenders == []


def test_e2e_tests_dont_navigate_to_a_literal_overlay_url() -> None:
    offenders: Final[list[str]] = []
    for path in _sources():
        for call in _calls(path):
            if _called_name(call) not in _URL_CALLS:
                continue
            for argument in [*call.args, *(keyword.value for keyword in call.keywords)]:
                strings = [
                    node.value
                    for node in ast.walk(argument)
                    if isinstance(node, ast.Constant) and isinstance(node.value, str)
                ]
                if any("overlay?key" in string for string in strings):
                    offenders.append(f"{path.name}:{call.lineno}")
    assert offenders == []
