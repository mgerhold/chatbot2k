"""Tests for `strip_discord_hidden_text` (#503): spoilers and code on Discord are left out, following how Discord
renders them (unclosed markers stay literal text, escaped markers are no markers)."""

import pytest

from chatbot2k.utils.discord_markup import strip_discord_hidden_text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Plain text stays as it is.
        ("what does FOO mean?", "what does FOO mean?"),
        ("", ""),
        # Spoilers.
        ("a ||FOO|| b", "a   b"),
        ("||FOO||", " "),
        ("||a|| FOO ||b||", "  FOO  "),
        ("||multi\nline FOO||", " "),
        # Inline code, with one or more backticks.
        ("a `FOO` b", "a   b"),
        ("a ``FOO`` b", "a   b"),
        ("a ``x ` FOO`` b", "a   b"),
        ("a `x``FOO` b", "a   b"),
        # A shorter run of backticks opens inline code that contains the rest (as on Discord).
        ("``FOO`", " "),
        # Fenced code blocks, with or without a language tag.
        ("```FOO```", " "),
        ("before\n```\nFOO\n```\nafter", "before\n \nafter"),
        ("```python\nFOO = 1\n```", " "),
        ("```c++\nFOO();\n``` BAR", "  BAR"),
        # Inside code, `||` and backslashes are literal: the code ends at its closing backticks.
        ("`||` FOO `||`", "  FOO  "),
        ("`\\` FOO", "  FOO"),
        # Unclosed markers are literal text.
        ("a || FOO", "a || FOO"),
        ("a `FOO", "a `FOO"),
        ("```FOO", "```FOO"),
        ("||||", "||||"),
        ("``", "``"),
        ("a | FOO | b", "a | FOO | b"),
        # Escaped markers are literal text (without the backslash).
        ("\\|\\|FOO\\|\\|", "||FOO||"),
        ("\\`FOO\\`", "`FOO`"),
        # Only the first `|` is escaped; the second one alone opens no spoiler.
        ("\\||FOO||", "||FOO||"),
        ("\\\\`FOO`", "\\ "),
        ("\\a", "\\a"),
        # An escaped `|` inside a spoiler doesn't close it.
        ("||a \\|| FOO|| b", "  b"),
        # A spoiler containing code: `||` inside the code doesn't close the spoiler.
        ("||see `a||b` FOO|| BAR", "  BAR"),
        ("||`FOO`|| BAR", "  BAR"),
        # Code containing `||`: the spoiler markers are part of the code.
        ("`||FOO||` BAR", "  BAR"),
        # A spoiler's content isn't empty: `|||x||` hides `|x`.
        ("|||x|| FOO", "  FOO"),
        # A word that spans a marker doesn't join up across the hidden part.
        ("FO||x||O", "FO O"),
        ("F`OO`", "F "),
        ("||FO||O", " O"),
    ],
)
def test_strip_discord_hidden_text(text: str, expected: str) -> None:
    assert strip_discord_hidden_text(text) == expected
