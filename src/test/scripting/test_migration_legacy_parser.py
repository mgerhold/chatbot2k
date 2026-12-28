"""The frozen copy of the old parser (`chatbot2k.scripting.migration.legacy`) parses exactly like the old engine.

Every string constant of the old engine's tests that looks like a script (it contains a `;`) is lexed and parsed by
both: they must give the same AST, or fail with the same error. This test goes when the old engine is removed (PR 25).
"""

import ast
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest

from chatbot2k.scripting.migration.legacy.lexer import Lexer as LegacyLexer
from chatbot2k.scripting.migration.legacy.parser import Parser as LegacyParser
from chatbot2k.scripting_engine.lexer import Lexer
from chatbot2k.scripting_engine.parser import Parser

_TESTS: Final = Path(__file__).parent.parent


def _sources() -> Iterator[str]:
    seen: set[str] = set()
    for path in sorted(_TESTS.glob("test_*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and ";" in node.value:
                if node.value not in seen:
                    seen.add(node.value)
                    yield node.value


def _old(source: str) -> object:
    try:
        return Parser("!test", Lexer(source).tokenize()).parse().model_dump(mode="json")
    except Exception as e:  # noqa: BLE001 (every failure must be the same)
        return (type(e).__name__, str(e))


def _legacy(source: str) -> object:
    try:
        return LegacyParser("!test", LegacyLexer(source).tokenize()).parse().model_dump(mode="json")
    except Exception as e:  # noqa: BLE001
        return (type(e).__name__, str(e))


_SOURCES: Final = list(_sources())


def test_the_corpus_has_scripts() -> None:
    parsed: Final = [source for source in _SOURCES if isinstance(_old(source), dict)]
    assert len(parsed) > 300


@pytest.mark.parametrize("source", _SOURCES)
def test_the_legacy_parser_parses_like_the_old_one(source: str) -> None:
    assert _legacy(source) == _old(source)
