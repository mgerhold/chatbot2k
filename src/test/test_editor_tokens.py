"""The code editor's generated token definitions (#634) match the lexer's."""

from pathlib import Path
from typing import Final

from chatbot2k.scripting.editor_tokens import MODULE_PATH
from chatbot2k.scripting.editor_tokens import editor_tokens
from chatbot2k.scripting.editor_tokens import editor_tokens_module
from chatbot2k.scripting.lexer import RESERVED_KEYWORDS
from chatbot2k.scripting.lexer import TokenKind
from chatbot2k.scripting.lexer import tokenize

_ROOT: Final = Path(__file__).resolve().parents[2]


def test_the_generated_module_is_up_to_date() -> None:
    written: Final = (_ROOT / MODULE_PATH).read_text(encoding="utf-8")
    assert written == editor_tokens_module(), (
        "frontend/code-editor/v3-tokens.js is out of date: run `uv run python -m chatbot2k.scripting.editor_tokens`"
    )


def test_every_reserved_keyword_is_highlighted() -> None:
    tokens: Final = editor_tokens()
    highlighted: Final = {*tokens["keywords"], *tokens["operatorKeywords"], *tokens["literalKeywords"]}
    assert highlighted == set(RESERVED_KEYWORDS)


def test_every_punctuation_lexes_as_one_token() -> None:
    for lexeme in editor_tokens()["punctuation"]:
        result = tokenize(lexeme)
        assert not result.diagnostics, lexeme
        assert [token.kind for token in result.tokens][-1] is TokenKind.END_OF_INPUT
        assert len(result.tokens) == 2, lexeme  # noqa: PLR2004 (the operator and the end)


def test_every_duration_unit_makes_a_duration() -> None:
    for unit in editor_tokens()["durationUnits"]:
        result = tokenize(f"5{unit}")
        assert not result.diagnostics, unit
        assert result.tokens[0].kind is TokenKind.DURATION, unit
