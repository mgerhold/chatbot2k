"""Tests of the lexer: every rule of spec §2 ("Lexical structure"), its examples and its errors."""

from typing import Final

import pytest

from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.diagnostics import DiagnosticCode
from chatbot2k.scripting.lexer import CONTEXTUAL_KEYWORDS
from chatbot2k.scripting.lexer import RESERVED_KEYWORDS
from chatbot2k.scripting.lexer import DurationValue
from chatbot2k.scripting.lexer import Token
from chatbot2k.scripting.lexer import TokenKind
from chatbot2k.scripting.lexer import TriviaKind
from chatbot2k.scripting.lexer import tokenize
from chatbot2k.scripting.source import Position
from chatbot2k.scripting.source import Source
from test.scripting.spec_examples import TOUR_EXAMPLES

K = TokenKind


def _tokens(source: str) -> list[Token]:
    """The tokens without `END_OF_INPUT`; fails if there are diagnostics."""
    result: Final = tokenize(source)
    assert result.diagnostics == ()
    assert result.tokens[-1].kind is K.END_OF_INPUT
    return list(result.tokens[:-1])


def _kinds(source: str) -> list[TokenKind]:
    return [token.kind for token in _tokens(source)]


def _single_diagnostic(source: str) -> Diagnostic:
    diagnostics: Final = tokenize(source).diagnostics
    assert len(diagnostics) == 1, diagnostics
    return diagnostics[0]


def _string_parts(source: str) -> list[tuple[TokenKind, object]]:
    return [(token.kind, token.value) for token in _tokens(source)]


# §2.1 Source text and positions.


def test_positions_start_at_one_and_count_code_points() -> None:
    tokens: Final = _tokens('"🐍 ü" x\n  y')
    x, y = tokens[-2], tokens[-1]
    assert x.lexeme == "x"
    assert x.span.start == Position(line=1, column=7)
    assert x.span.end == Position(line=1, column=8)
    assert x.span.start_offset == 6
    assert y.span.start == Position(line=2, column=3)


@pytest.mark.parametrize("line_break", ["\n", "\r\n", "\r"])
def test_every_kind_of_line_break_starts_a_new_line(line_break: str) -> None:
    tokens: Final = _tokens(f"a{line_break}b{line_break}{line_break}c")
    assert [token.span.start for token in tokens] == [Position(1, 1), Position(2, 1), Position(4, 1)]


def test_source_maps_offsets_and_lines() -> None:
    source: Final = Source("ab\r\ncd\n")
    assert source.position(0) == Position(1, 1)
    assert source.position(4) == Position(2, 1)
    assert source.position(len(source)) == Position(3, 1)
    assert source.line_count == 3
    assert source.line_text(1) == "ab"
    assert source.line_text(2) == "cd"
    assert source.line_text(3) == ""
    assert source.text_of(source.span(1, 5)) == "b\r\nc"
    with pytest.raises(ValueError, match="outside"):
        source.position(8)
    with pytest.raises(ValueError, match="outside"):
        source.line_text(4)


def test_whitespace_separates_tokens_and_is_otherwise_insignificant() -> None:
    assert _kinds("let\tx =\r\n 1 ;") == [K.LET, K.IDENTIFIER, K.EQUALS, K.INT, K.SEMICOLON]
    assert _kinds("let x=1;") == [K.LET, K.IDENTIFIER, K.EQUALS, K.INT, K.SEMICOLON]


def test_empty_source_has_only_the_end_token() -> None:
    result: Final = tokenize("")
    assert [token.kind for token in result.tokens] == [K.END_OF_INPUT]
    assert result.tokens[0].span.start == Position(1, 1)
    assert result.diagnostics == ()


@pytest.mark.parametrize("char", ["\u00a0", "\f", "\v", "\u2003"])
def test_other_whitespace_is_an_error(char: str) -> None:
    diagnostic: Final = _single_diagnostic(f"a{char}b")
    assert diagnostic.code is DiagnosticCode.INVALID_CHARACTER
    assert diagnostic.message.startswith(f"unexpected character U+{ord(char):04X}")
    assert (diagnostic.line, diagnostic.column, diagnostic.end) == (1, 2, Position(1, 3))


def test_non_ascii_outside_strings_and_comments_is_an_error() -> None:
    diagnostic: Final = _single_diagnostic("x = 1 → 2;")
    assert diagnostic.code is DiagnosticCode.INVALID_CHARACTER
    assert diagnostic.message == "unexpected character `→` (outside of strings and comments, scripts are ASCII)"
    assert diagnostic.column == 7


def test_strings_and_comments_may_contain_any_unicode_text() -> None:
    tokens: Final = _tokens("// ünïcödé 🐍\n\"Grüße 🐍\" 'raw ✓' /* ∀ */")
    assert [(token.kind, token.value) for token in tokens] == [
        (K.STRING_START, None),
        (K.STRING_TEXT, "Grüße 🐍"),
        (K.STRING_END, None),
        (K.RAW_STRING, "raw ✓"),
    ]


# §2.2 Comments.


def test_line_comment_runs_to_the_end_of_the_line_and_is_kept_as_trivia() -> None:
    tokens: Final = _tokens("a // first\n// second\nb")
    assert [token.lexeme for token in tokens] == ["a", "b"]
    assert tokens[0].leading_trivia == ()
    trivia: Final = tokens[1].leading_trivia
    assert [(t.kind, t.text) for t in trivia] == [
        (TriviaKind.LINE_COMMENT, "// first"),
        (TriviaKind.LINE_COMMENT, "// second"),
    ]
    assert trivia[0].span.start == Position(1, 3)
    assert trivia[0].span.end == Position(1, 11)


def test_block_comments_nest() -> None:
    tokens: Final = _tokens("x /* a /* b */ c */ y")
    assert [token.lexeme for token in tokens] == ["x", "y"]
    assert [(t.kind, t.text) for t in tokens[1].leading_trivia] == [(TriviaKind.BLOCK_COMMENT, "/* a /* b */ c */")]


def test_block_comment_may_span_lines() -> None:
    tokens: Final = _tokens("/* one\n   two */ x")
    assert tokens[0].span.start == Position(2, 11)
    assert tokens[0].leading_trivia[0].span.end == Position(2, 10)


def test_comments_at_the_end_belong_to_the_end_token() -> None:
    result: Final = tokenize("x; // trailing\n/* last */")
    end: Final = result.tokens[-1]
    assert end.kind is K.END_OF_INPUT
    assert [t.text for t in end.leading_trivia] == ["// trailing", "/* last */"]


def test_unterminated_block_comment_is_an_error_that_points_to_its_start() -> None:
    result: Final = tokenize("x\n  /* a /* b */ c\nd")
    assert len(result.diagnostics) == 1
    diagnostic: Final = result.diagnostics[0]
    assert diagnostic.code is DiagnosticCode.UNTERMINATED_BLOCK_COMMENT
    assert diagnostic.message == "unterminated block comment: add a closing `*/` (block comments nest)"
    assert (diagnostic.line, diagnostic.column, diagnostic.end) == (2, 3, Position(2, 5))
    assert [token.kind for token in result.tokens] == [K.IDENTIFIER, K.END_OF_INPUT]
    assert result.tokens[-1].leading_trivia[0].text == "/* a /* b */ c\nd"


def test_comment_markers_inside_strings_are_text() -> None:
    assert _string_parts('"a // b /* c"') == [
        (K.STRING_START, None),
        (K.STRING_TEXT, "a // b /* c"),
        (K.STRING_END, None),
    ]
    assert _string_parts("'// /*'") == [(K.RAW_STRING, "// /*")]


def test_comment_tokens_end_a_division_ambiguity() -> None:
    assert _kinds("a / b /= c") == [K.IDENTIFIER, K.SLASH, K.IDENTIFIER, K.SLASH_EQUALS, K.IDENTIFIER]


# §2.3 Identifiers.


@pytest.mark.parametrize(
    "name",
    ["x", "_", "_unused", "show_card", "a1_b2", "QuestionEntry", "MAX_LEN", "TTSResult", "Int", "__x"],
)
def test_identifiers(name: str) -> None:
    tokens: Final = _tokens(name)
    assert [(token.kind, token.lexeme) for token in tokens] == [(K.IDENTIFIER, name)]


def test_identifier_cannot_start_with_a_digit() -> None:
    diagnostic: Final = _single_diagnostic("1abc")
    assert diagnostic.code is DiagnosticCode.INVALID_DURATION


def test_identifiers_are_ascii() -> None:
    result: Final = tokenize("let café = 1;")
    assert len(result.diagnostics) == 1
    diagnostic: Final = result.diagnostics[0]
    assert diagnostic.code is DiagnosticCode.INVALID_CHARACTER
    assert diagnostic.message == "identifiers are ASCII: `café` contains other letters"
    assert (diagnostic.column, diagnostic.end) == (5, Position(1, 9))
    assert [token.kind for token in result.tokens] == [
        K.LET,
        K.IDENTIFIER,
        K.EQUALS,
        K.INT,
        K.SEMICOLON,
        K.END_OF_INPUT,
    ]


# §2.4 Keywords.

_SPEC_RESERVED_KEYWORDS: Final = """
and       break     const     continue  else      enum      export    false
for       function  if        import    in        let       match     mutable
none      not       or        record    return    spawn     true      while
"""


def test_reserved_keywords_are_exactly_the_spec_list() -> None:
    words: Final = _SPEC_RESERVED_KEYWORDS.split()
    assert sorted(RESERVED_KEYWORDS) == sorted(words)
    tokens: Final = _tokens(_SPEC_RESERVED_KEYWORDS)
    assert [token.kind for token in tokens] == [RESERVED_KEYWORDS[word] for word in words]
    assert all(token.kind is not K.IDENTIFIER for token in tokens)


def test_keywords_are_lowercase_only() -> None:
    assert _kinds("If LET True None") == [K.IDENTIFIER] * 4


def test_keyword_prefixes_and_suffixes_are_identifiers() -> None:
    assert _kinds("iffy letter in_place forx") == [K.IDENTIFIER] * 4


def test_contextual_keywords_are_identifiers() -> None:
    assert sorted(CONTEXTUAL_KEYWORDS) == ["as", "parse", "per", "signal", "store"]
    tokens: Final = _tokens("import x as y; as<Int>(n) parse<Int>(s) store points: per User Int signal done")
    contextual: Final = [token for token in tokens if token.lexeme in CONTEXTUAL_KEYWORDS]
    assert [token.lexeme for token in contextual] == ["as", "as", "parse", "store", "per", "signal"]
    assert all(token.kind is K.IDENTIFIER for token in contextual)
    assert contextual[0].is_contextual_keyword("as")
    assert not contextual[0].is_contextual_keyword("parse")


def test_booleans_and_none() -> None:
    assert _kinds("true false none") == [K.TRUE, K.FALSE, K.NONE]


# §2.5 Punctuation and operators.

_SPEC_PUNCTUATION: Final = """
{  }  (  )  [  ]  ,  ;  :  ::  .  =  ~>  =>  |  ..  ..<  ..=
+  -  *  /  %  ==  !=  <  <=  >  >=  ??  ?.  ?  +=  -=  *=  /=  %=
"""


def test_every_punctuation_token_of_the_spec() -> None:
    expected: Final = [
        K.LEFT_BRACE,
        K.RIGHT_BRACE,
        K.LEFT_PARENTHESIS,
        K.RIGHT_PARENTHESIS,
        K.LEFT_BRACKET,
        K.RIGHT_BRACKET,
        K.COMMA,
        K.SEMICOLON,
        K.COLON,
        K.COLON_COLON,
        K.DOT,
        K.EQUALS,
        K.TILDE_ARROW,
        K.FAT_ARROW,
        K.PIPE,
        K.DOT_DOT,
        K.DOT_DOT_LESS,
        K.DOT_DOT_EQUALS,
        K.PLUS,
        K.MINUS,
        K.STAR,
        K.SLASH,
        K.PERCENT,
        K.EQUALS_EQUALS,
        K.BANG_EQUALS,
        K.LESS,
        K.LESS_EQUALS,
        K.GREATER,
        K.GREATER_EQUALS,
        K.QUESTION_QUESTION,
        K.QUESTION_DOT,
        K.QUESTION,
        K.PLUS_EQUALS,
        K.MINUS_EQUALS,
        K.STAR_EQUALS,
        K.SLASH_EQUALS,
        K.PERCENT_EQUALS,
    ]
    tokens: Final = _tokens(_SPEC_PUNCTUATION)
    assert [token.kind for token in tokens] == expected
    assert [token.lexeme for token in tokens] == _SPEC_PUNCTUATION.split()


def test_longest_match_without_spaces() -> None:
    assert _kinds("a::b~>c=>d..<e..=f..g") == [
        K.IDENTIFIER,
        K.COLON_COLON,
        K.IDENTIFIER,
        K.TILDE_ARROW,
        K.IDENTIFIER,
        K.FAT_ARROW,
        K.IDENTIFIER,
        K.DOT_DOT_LESS,
        K.IDENTIFIER,
        K.DOT_DOT_EQUALS,
        K.IDENTIFIER,
        K.DOT_DOT,
        K.IDENTIFIER,
    ]
    assert _kinds("x?.y??z") == [K.IDENTIFIER, K.QUESTION_DOT, K.IDENTIFIER, K.QUESTION_QUESTION, K.IDENTIFIER]


def test_variant_paths() -> None:
    assert _kinds("Decision::Fulfill history.Kind::Follow") == [
        K.IDENTIFIER,
        K.COLON_COLON,
        K.IDENTIFIER,
        K.IDENTIFIER,
        K.DOT,
        K.IDENTIFIER,
        K.COLON_COLON,
        K.IDENTIFIER,
    ]


def test_closing_generics_are_never_a_shift_operator() -> None:
    assert _kinds("List<List<Int>>") == [
        K.IDENTIFIER,
        K.LESS,
        K.IDENTIFIER,
        K.LESS,
        K.IDENTIFIER,
        K.GREATER,
        K.GREATER,
    ]


def test_optional_types_and_lambdas() -> None:
    assert _kinds("Int? T??") == [K.IDENTIFIER, K.QUESTION, K.IDENTIFIER, K.QUESTION_QUESTION]
    assert _kinds("|x| x + 1") == [K.PIPE, K.IDENTIFIER, K.PIPE, K.IDENTIFIER, K.PLUS, K.INT]
    assert _kinds("|| 1") == [K.PIPE, K.PIPE, K.INT]


def test_negative_numbers_are_a_minus_and_a_literal() -> None:
    assert _kinds("-1 -2.5") == [K.MINUS, K.INT, K.MINUS, K.FLOAT]


def test_bang_does_not_exist() -> None:
    result: Final = tokenize("!ready")
    assert len(result.diagnostics) == 1
    diagnostic: Final = result.diagnostics[0]
    assert diagnostic.code is DiagnosticCode.UNKNOWN_OPERATOR
    assert diagnostic.message == "there is no `!` operator: write `not`"
    assert diagnostic.suggestion == "not"
    assert [token.kind for token in result.tokens] == [K.NOT, K.IDENTIFIER, K.END_OF_INPUT]


def test_double_ampersand_does_not_exist() -> None:
    diagnostic: Final = _single_diagnostic("a && b")
    assert diagnostic.code is DiagnosticCode.UNKNOWN_OPERATOR
    assert diagnostic.message == "there is no `&&` operator: write `and`"
    assert diagnostic.suggestion == "and"
    assert (diagnostic.column, diagnostic.end) == (3, Position(1, 5))


@pytest.mark.parametrize("char", ["$", "#", "@", "^", "&", "`", "\\"])
def test_v1_and_unknown_operators_are_errors(char: str) -> None:
    diagnostic: Final = _single_diagnostic(f"a {char} b")
    assert diagnostic.code is DiagnosticCode.INVALID_CHARACTER
    assert diagnostic.message == f"unexpected character `{char}`"
    assert (diagnostic.column, diagnostic.end) == (3, Position(1, 4))


def test_lone_tilde_is_an_error() -> None:
    diagnostic: Final = _single_diagnostic("f() ~ Int")
    assert diagnostic.code is DiagnosticCode.INVALID_CHARACTER
    assert diagnostic.message == "`~` only appears in the return type arrow `~>`"


def test_ternary_is_not_an_operator() -> None:
    # `?:` lexes as `?` and `:`; the parser rejects it.
    assert _kinds("a ? b : c") == [K.IDENTIFIER, K.QUESTION, K.IDENTIFIER, K.COLON, K.IDENTIFIER]


# §2.6 Numbers.


@pytest.mark.parametrize(("lexeme", "value"), [("0", 0), ("42", 42), ("1_000_000", 1_000_000), ("1_2_3", 123)])
def test_int_literals(lexeme: str, value: int) -> None:
    tokens: Final = _tokens(lexeme)
    assert [(token.kind, token.lexeme, token.value) for token in tokens] == [(K.INT, lexeme, value)]


@pytest.mark.parametrize(
    ("lexeme", "value"),
    [("3.14", 3.14), ("0.5", 0.5), ("1_000.25", 1000.25), ("10.25", 10.25), ("1.000_5", 1.0005), ("0.0", 0.0)],
)
def test_float_literals(lexeme: str, value: float) -> None:
    tokens: Final = _tokens(lexeme)
    assert [(token.kind, token.lexeme, token.value) for token in tokens] == [(K.FLOAT, lexeme, value)]


def test_big_int_literal_keeps_its_value() -> None:
    # The Int limit is checked later (by the checker and the runtime), not by the lexer.
    assert _tokens("123456789012345678901234567890")[0].value == 123456789012345678901234567890


def test_range_after_an_int_is_not_a_float() -> None:
    tokens: Final = _tokens("1..=3 0..<n 1..x")
    assert [(token.kind, token.lexeme) for token in tokens] == [
        (K.INT, "1"),
        (K.DOT_DOT_EQUALS, "..="),
        (K.INT, "3"),
        (K.INT, "0"),
        (K.DOT_DOT_LESS, "..<"),
        (K.IDENTIFIER, "n"),
        (K.INT, "1"),
        (K.DOT_DOT, ".."),
        (K.IDENTIFIER, "x"),
    ]


@pytest.mark.parametrize("source", ["1.max(2)", "1.abs()", "42._x", "1.e5"])
def test_dot_and_a_letter_after_an_int_is_a_method_call(source: str) -> None:
    tokens: Final = _tokens(source)
    assert [token.kind for token in tokens[:3]] == [K.INT, K.DOT, K.IDENTIFIER]
    assert tokens[0].value == int(source.split(".")[0])


@pytest.mark.parametrize("source", ["1.", "1. ", "1.;", "1.)", "1.+2"])
def test_dot_and_anything_else_after_an_int_is_an_error(source: str) -> None:
    diagnostic: Final = tokenize(source).diagnostics[0]
    assert diagnostic.code is DiagnosticCode.INVALID_NUMBER
    assert diagnostic.message == "`1.` needs digits after the `.`: write `1.0`"
    assert diagnostic.suggestion == "1.0"
    assert (diagnostic.column, diagnostic.end) == (1, Position(1, 3))


def test_float_without_digits_after_the_dot_is_an_error() -> None:
    result: Final = tokenize("let x = 1.;")
    assert len(result.diagnostics) == 1
    diagnostic: Final = result.diagnostics[0]
    assert diagnostic.code is DiagnosticCode.INVALID_NUMBER
    assert diagnostic.message == "`1.` needs digits after the `.`: write `1.0`"
    assert diagnostic.suggestion == "1.0"
    assert (diagnostic.column, diagnostic.end) == (9, Position(1, 11))
    assert [(token.kind, token.value) for token in result.tokens[3:5]] == [(K.FLOAT, 1.0), (K.SEMICOLON, None)]


def test_float_without_digits_before_the_dot_is_an_error() -> None:
    result: Final = tokenize("x = .5;")
    assert len(result.diagnostics) == 1
    diagnostic: Final = result.diagnostics[0]
    assert diagnostic.code is DiagnosticCode.INVALID_NUMBER
    assert diagnostic.message == "`.5` needs digits before the `.`: write `0.5`"
    assert diagnostic.suggestion == "0.5"
    assert (diagnostic.column, diagnostic.end) == (5, Position(1, 7))
    assert [(token.kind, token.value) for token in result.tokens[2:4]] == [(K.FLOAT, 0.5), (K.SEMICOLON, None)]


@pytest.mark.parametrize(
    ("source", "message"),
    [
        ("007", "numbers can't have leading zeros: write `7`"),
        ("00", "numbers can't have leading zeros: write `0`"),
        ("0_1", "numbers can't have leading zeros: write `1`"),
        ("01.5", "numbers can't have leading zeros: write `1.5`"),
    ],
)
def test_leading_zeros_are_errors(source: str, message: str) -> None:
    diagnostic: Final = _single_diagnostic(source)
    assert diagnostic.code is DiagnosticCode.INVALID_NUMBER
    assert diagnostic.message == message


def test_suggestions_for_numbers_keep_the_duration_unit() -> None:
    assert _single_diagnostic("05s").suggestion == "5s"
    assert _single_diagnostic("1__500ms").suggestion == "1500ms"


@pytest.mark.parametrize("source", ["1__000", "1_", "1_000_"])
def test_misplaced_separators_are_errors(source: str) -> None:
    diagnostic: Final = _single_diagnostic(source)
    assert diagnostic.code is DiagnosticCode.INVALID_NUMBER
    assert diagnostic.message == "`_` may only separate digits: one `_` between two digits"
    assert diagnostic.suggestion == source.replace("_", "")


@pytest.mark.parametrize(
    ("source", "suggestion"), [("1__000.5", "1000.5"), ("1_.5", "1.5"), ("1.5_", "1.5"), ("1.5__5", "1.55")]
)
def test_misplaced_separators_in_floats_are_errors(source: str, suggestion: str) -> None:
    diagnostic: Final = _single_diagnostic(source)
    assert diagnostic.code is DiagnosticCode.INVALID_NUMBER
    assert diagnostic.message == "`_` may only separate digits: one `_` between two digits"
    assert diagnostic.suggestion == suggestion


@pytest.mark.parametrize("source", ["0x1F", "0b101", "0o17"])
def test_no_hex_binary_or_octal(source: str) -> None:
    diagnostic: Final = _single_diagnostic(source)
    assert diagnostic.code is DiagnosticCode.INVALID_NUMBER
    assert diagnostic.message == "there are no hexadecimal, binary or octal literals: write a decimal number"


@pytest.mark.parametrize(
    ("source", "kind", "plain"),
    [
        ("1.0e-3", K.FLOAT, "0.001"),
        ("2.5E6", K.FLOAT, "2500000.0"),
        ("1.0e+2", K.FLOAT, "100.0"),
        ("1e3", K.INT, "1000"),
        ("1e-3", K.FLOAT, "0.001"),
    ],
)
def test_there_is_no_exponent_notation(source: str, kind: TokenKind, plain: str) -> None:
    result: Final = tokenize(source)
    assert len(result.diagnostics) == 1
    diagnostic: Final = result.diagnostics[0]
    assert diagnostic.code is DiagnosticCode.INVALID_NUMBER
    assert diagnostic.message == f"there is no exponent notation: write `{plain}`"
    assert diagnostic.suggestion == plain
    assert (diagnostic.column, diagnostic.end) == (1, Position(1, len(source) + 1))
    assert [token.kind for token in result.tokens] == [kind, K.END_OF_INPUT]


def test_exponent_followed_by_letters_has_no_suggestion() -> None:
    diagnostic: Final = _single_diagnostic("1.5e3x")
    assert diagnostic.message == "there is no exponent notation"
    assert diagnostic.suggestion is None


def test_letters_after_a_float_are_an_error() -> None:
    diagnostic: Final = _single_diagnostic("1.5x")
    assert diagnostic.code is DiagnosticCode.INVALID_NUMBER
    assert diagnostic.message == "unexpected `x` after the number `1.5`"


def test_incomplete_exponent_is_an_error() -> None:
    diagnostic: Final = _single_diagnostic("1.0e")
    assert diagnostic.code is DiagnosticCode.INVALID_NUMBER
    assert diagnostic.message == "unexpected `e` after the number `1.0`"


# §2.6 Durations.


@pytest.mark.parametrize(
    ("lexeme", "amount", "unit", "milliseconds"),
    [
        ("500ms", 500, "ms", 500),
        ("5s", 5, "s", 5_000),
        ("2m", 2, "m", 120_000),
        ("1h", 1, "h", 3_600_000),
        ("90s", 90, "s", 90_000),
        ("1_500ms", 1_500, "ms", 1_500),
        ("0s", 0, "s", 0),
    ],
)
def test_duration_literals(lexeme: str, amount: int, unit: str, milliseconds: int) -> None:
    tokens: Final = _tokens(lexeme)
    assert [(token.kind, token.lexeme, token.value) for token in tokens] == [
        (K.DURATION, lexeme, DurationValue(amount, unit))
    ]
    value: Final = tokens[0].value
    assert isinstance(value, DurationValue)
    assert value.milliseconds == milliseconds


def test_spec_duration_examples() -> None:
    assert _kinds("500ms   5s   2m   1h   90s   1_500ms") == [K.DURATION] * 6


def test_duration_sum() -> None:
    assert _kinds("1m + 30s") == [K.DURATION, K.PLUS, K.DURATION]


def test_duration_needs_the_unit_directly_after_the_number() -> None:
    assert _kinds("5 s") == [K.INT, K.IDENTIFIER]


def test_durations_are_whole_numbers() -> None:
    diagnostic: Final = _single_diagnostic("1.5s")
    assert diagnostic.code is DiagnosticCode.INVALID_DURATION
    assert diagnostic.message == "durations are whole numbers: write `1500ms`"
    assert diagnostic.suggestion == "1500ms"
    assert (diagnostic.column, diagnostic.end) == (1, Position(1, 5))


def test_fractional_milliseconds_have_no_suggestion() -> None:
    diagnostic: Final = _single_diagnostic("0.5ms")
    assert diagnostic.code is DiagnosticCode.INVALID_DURATION
    assert diagnostic.message == "durations are whole numbers of `ms`, `s`, `m` or `h`"
    assert diagnostic.suggestion is None


@pytest.mark.parametrize("unit", ["d", "sec", "min", "us", "H", "Ms"])
def test_unknown_duration_units_are_errors(unit: str) -> None:
    diagnostic: Final = _single_diagnostic(f"1{unit}")
    assert diagnostic.code is DiagnosticCode.INVALID_DURATION
    assert diagnostic.message == f"unknown duration unit `{unit}`: the units are `ms`, `s`, `m` and `h`"
    assert (diagnostic.column, diagnostic.end) == (1, Position(1, 2 + len(unit)))


# §2.6 Strings.


def test_spec_normal_string_example() -> None:
    tokens: Final = _tokens('"Hi {user}!\\n"')
    assert [(token.kind, token.lexeme, token.value) for token in tokens] == [
        (K.STRING_START, '"', None),
        (K.STRING_TEXT, "Hi ", "Hi "),
        (K.INTERPOLATION_START, "{", None),
        (K.IDENTIFIER, "user", None),
        (K.INTERPOLATION_END, "}", None),
        (K.STRING_TEXT, "!\\n", "!\n"),
        (K.STRING_END, '"', None),
    ]


def test_spec_raw_string_example() -> None:
    tokens: Final = _tokens("'C:\\path\\{not interpolated}'")
    assert [(token.kind, token.value) for token in tokens] == [(K.RAW_STRING, "C:\\path\\{not interpolated}")]
    assert tokens[0].lexeme == "'C:\\path\\{not interpolated}'"


def test_empty_strings() -> None:
    assert _string_parts('""') == [(K.STRING_START, None), (K.STRING_END, None)]
    assert _string_parts("''") == [(K.RAW_STRING, "")]


@pytest.mark.parametrize(
    ("escape", "text"),
    [
        ("\\n", "\n"),
        ("\\t", "\t"),
        ("\\r", "\r"),
        ("\\0", "\0"),
        ("\\\\", "\\"),
        ('\\"', '"'),
        ("\\'", "'"),
        ("\\u{1F600}", "😀"),
        ("\\u{41}", "A"),
        ("\\u{e9}", "é"),
        ("\\u{0}", "\0"),
        ("\\u{10FFFF}", "\U0010ffff"),
        ("\\u{00004A}", "J"),
    ],
)
def test_escapes(escape: str, text: str) -> None:
    assert _string_parts(f'"<{escape}>"') == [
        (K.STRING_START, None),
        (K.STRING_TEXT, f"<{text}>"),
        (K.STRING_END, None),
    ]


@pytest.mark.parametrize("char", ["x", "q", "a", "U", " "])
def test_unknown_escapes_are_errors(char: str) -> None:
    diagnostic: Final = _single_diagnostic(f'"a\\{char}b"')
    assert diagnostic.code is DiagnosticCode.INVALID_ESCAPE
    assert diagnostic.message == (
        f"unknown escape `\\{char}`: the escapes are `\\n`, `\\t`, `\\r`, `\\0`, `\\\\`, `\\\"`, `\\'` and `\\u{{…}}`"
    )
    assert (diagnostic.column, diagnostic.end) == (3, Position(1, 5))


@pytest.mark.parametrize("brace", ["{", "}"])
def test_escaped_braces_suggest_doubling(brace: str) -> None:
    diagnostic: Final = _single_diagnostic(f'"\\{brace}"')
    assert diagnostic.code is DiagnosticCode.INVALID_ESCAPE
    assert diagnostic.message == f"`\\{brace}` isn't an escape: write `{brace}{brace}` for a literal `{brace}`"
    assert diagnostic.suggestion == brace * 2


@pytest.mark.parametrize("escape", ["\\u", "\\u41", "\\u{}", "\\u{1234567}", "\\u{12G}", "\\u{41"])
def test_malformed_unicode_escapes_are_errors(escape: str) -> None:
    diagnostic: Final = _single_diagnostic(f'"{escape} "')
    assert diagnostic.code is DiagnosticCode.INVALID_ESCAPE
    assert diagnostic.message == "a Unicode escape is written `\\u{…}` with 1 to 6 hex digits, e.g. `\\u{1F600}`"


@pytest.mark.parametrize("digits", ["D800", "DFFF", "110000"])
def test_unicode_escapes_must_be_scalar_values(digits: str) -> None:
    diagnostic: Final = _single_diagnostic(f'"\\u{{{digits}}}"')
    assert diagnostic.code is DiagnosticCode.INVALID_ESCAPE
    assert diagnostic.message == (
        f"`\\u{{{digits}}}` isn't a Unicode scalar value (U+0000 to U+D7FF or U+E000 to U+10FFFF)"
    )
    assert (diagnostic.column, diagnostic.end) == (2, Position(1, 6 + len(digits)))


def test_backslash_at_the_end_of_a_line_is_an_error() -> None:
    diagnostics: Final = tokenize('"abc\\\n"').diagnostics
    assert [d.code for d in diagnostics][:2] == [DiagnosticCode.INVALID_ESCAPE, DiagnosticCode.LINE_BREAK_IN_STRING]
    assert diagnostics[0].message == "`\\` must be followed by an escape character"


def test_doubled_braces_are_literal_braces() -> None:
    assert _string_parts('"{{x}} and }}{{"') == [
        (K.STRING_START, None),
        (K.STRING_TEXT, "{x} and }{"),
        (K.STRING_END, None),
    ]


def test_stray_closing_brace_is_an_error() -> None:
    result: Final = tokenize('"a } b"')
    assert len(result.diagnostics) == 1
    diagnostic: Final = result.diagnostics[0]
    assert diagnostic.code is DiagnosticCode.STRAY_CLOSING_BRACE
    assert diagnostic.message == "a single `}` in a string must close an interpolation: write `}}` for a literal `}`"
    assert diagnostic.suggestion == "}}"
    assert (diagnostic.column, diagnostic.end) == (4, Position(1, 5))
    assert [token.value for token in result.tokens if token.kind is K.STRING_TEXT] == ["a } b"]


def test_stray_closing_brace_after_an_interpolation() -> None:
    diagnostic: Final = _single_diagnostic('"{x}}"')
    assert diagnostic.code is DiagnosticCode.STRAY_CLOSING_BRACE
    assert diagnostic.column == 5


def test_closing_brace_outside_strings_is_a_token() -> None:
    assert _kinds("}") == [K.RIGHT_BRACE]


@pytest.mark.parametrize("line_break", ["\n", "\r\n", "\r"])
def test_line_break_in_a_string_is_an_error(line_break: str) -> None:
    result: Final = tokenize(f'let s = "one{line_break}two";')
    diagnostic: Final = result.diagnostics[0]
    assert diagnostic.code is DiagnosticCode.LINE_BREAK_IN_STRING
    assert (
        diagnostic.message == "a string can't contain a line break: write `\\n` instead, or close the string with `\"`"
    )
    assert diagnostic.suggestion == "\\n"
    assert (diagnostic.line, diagnostic.column, diagnostic.end) == (1, 13, Position(2, 1))
    # The string ends at the line break, so the rest of the source is lexed as code.
    assert [token.kind for token in result.tokens[3:7]] == [K.STRING_START, K.STRING_TEXT, K.STRING_END, K.IDENTIFIER]


def test_forgotten_closing_quote_is_reported_once_per_line() -> None:
    result: Final = tokenize('chat.send("hi);\nlet x = 1;')
    assert [d.code for d in result.diagnostics] == [DiagnosticCode.LINE_BREAK_IN_STRING]
    assert [token.lexeme for token in result.tokens[-6:-1]] == ["let", "x", "=", "1", ";"]


def test_unterminated_string_is_an_error_that_points_to_its_start() -> None:
    result: Final = tokenize('x = "abc')
    assert len(result.diagnostics) == 1
    diagnostic: Final = result.diagnostics[0]
    assert diagnostic.code is DiagnosticCode.UNTERMINATED_STRING
    assert diagnostic.message == 'unterminated string: add a closing `"`'
    assert (diagnostic.column, diagnostic.end) == (5, Position(1, 6))
    assert [token.kind for token in result.tokens[2:]] == [K.STRING_START, K.STRING_TEXT, K.STRING_END, K.END_OF_INPUT]


def test_raw_string_takes_everything_literally() -> None:
    assert _string_parts("'a\\nb {x} }} \"q\" \\'") == [(K.RAW_STRING, 'a\\nb {x} }} "q" \\')]


def test_raw_string_cannot_contain_a_quote() -> None:
    # `'it's'` is the raw string `'it'`, the identifier `s` and an unterminated raw string.
    result: Final = tokenize("'it's'")
    assert [token.kind for token in result.tokens] == [K.RAW_STRING, K.IDENTIFIER, K.RAW_STRING, K.END_OF_INPUT]
    assert [d.code for d in result.diagnostics] == [DiagnosticCode.UNTERMINATED_STRING]


def test_line_break_in_a_raw_string_is_an_error() -> None:
    result: Final = tokenize("'one\ntwo'")
    diagnostic: Final = result.diagnostics[0]
    assert diagnostic.code is DiagnosticCode.LINE_BREAK_IN_STRING
    assert diagnostic.message == (
        "a raw string can't contain a line break: close it with `'`, or use a normal string with `\\n`"
    )
    assert diagnostic.suggestion is None
    assert (diagnostic.line, diagnostic.column) == (1, 5)
    assert result.tokens[0].value == "one"


def test_unterminated_raw_string_is_an_error_that_points_to_its_start() -> None:
    diagnostic: Final = _single_diagnostic("x = 'abc")
    assert diagnostic.code is DiagnosticCode.UNTERMINATED_STRING
    assert diagnostic.message == "unterminated raw string: add a closing `'`"
    assert (diagnostic.column, diagnostic.end) == (5, Position(1, 6))


# §2.7 Interpolation.


def test_spec_interpolation_examples() -> None:
    assert _string_parts('"Hello {user}!"') == [
        (K.STRING_START, None),
        (K.STRING_TEXT, "Hello "),
        (K.INTERPOLATION_START, None),
        (K.IDENTIFIER, None),
        (K.INTERPOLATION_END, None),
        (K.STRING_TEXT, "!"),
        (K.STRING_END, None),
    ]
    assert _kinds('"{count} {if count == 1 { "sub" } else { "subs" }}"') == [
        K.STRING_START,
        K.INTERPOLATION_START,
        K.IDENTIFIER,
        K.INTERPOLATION_END,
        K.STRING_TEXT,
        K.INTERPOLATION_START,
        K.IF,
        K.IDENTIFIER,
        K.EQUALS_EQUALS,
        K.INT,
        K.LEFT_BRACE,
        K.STRING_START,
        K.STRING_TEXT,
        K.STRING_END,
        K.RIGHT_BRACE,
        K.ELSE,
        K.LEFT_BRACE,
        K.STRING_START,
        K.STRING_TEXT,
        K.STRING_END,
        K.RIGHT_BRACE,
        K.INTERPOLATION_END,
        K.STRING_END,
    ]
    assert _kinds('"Total: {xs.map(|x| x * 2).sum()}"') == [
        K.STRING_START,
        K.STRING_TEXT,
        K.INTERPOLATION_START,
        K.IDENTIFIER,
        K.DOT,
        K.IDENTIFIER,
        K.LEFT_PARENTHESIS,
        K.PIPE,
        K.IDENTIFIER,
        K.PIPE,
        K.IDENTIFIER,
        K.STAR,
        K.INT,
        K.RIGHT_PARENTHESIS,
        K.DOT,
        K.IDENTIFIER,
        K.LEFT_PARENTHESIS,
        K.RIGHT_PARENTHESIS,
        K.INTERPOLATION_END,
        K.STRING_END,
    ]
    assert _kinds('"Debug: {entry:?}"') == [
        K.STRING_START,
        K.STRING_TEXT,
        K.INTERPOLATION_START,
        K.IDENTIFIER,
        K.DEBUG_FORMAT,
        K.INTERPOLATION_END,
        K.STRING_END,
    ]


def test_debug_format_token() -> None:
    tokens: Final = _tokens('"{x:?}"')
    debug: Final = tokens[3]
    assert (debug.kind, debug.lexeme) == (K.DEBUG_FORMAT, ":?")
    assert (debug.span.start, debug.span.end) == (Position(1, 4), Position(1, 6))


def test_variant_paths_in_interpolations() -> None:
    inner: Final = [K.IDENTIFIER, K.COLON_COLON, K.IDENTIFIER]
    assert _kinds('"{Kind::Follow}"') == [
        K.STRING_START,
        K.INTERPOLATION_START,
        *inner,
        K.INTERPOLATION_END,
        K.STRING_END,
    ]
    assert _kinds('"{Kind::Follow:?}"') == [
        K.STRING_START,
        K.INTERPOLATION_START,
        *inner,
        K.DEBUG_FORMAT,
        K.INTERPOLATION_END,
        K.STRING_END,
    ]


def test_colons_inside_brackets_are_ordinary_tokens() -> None:
    assert _kinds('"{[a: 1]}"') == [
        K.STRING_START,
        K.INTERPOLATION_START,
        K.LEFT_BRACKET,
        K.IDENTIFIER,
        K.COLON,
        K.INT,
        K.RIGHT_BRACKET,
        K.INTERPOLATION_END,
        K.STRING_END,
    ]


def test_debug_format_only_right_before_the_closing_brace() -> None:
    # `:?` not followed by `}` is an ordinary `:` and `?` (the parser rejects it).
    assert _kinds('"{x :? y}"')[2:6] == [K.IDENTIFIER, K.COLON, K.QUESTION, K.IDENTIFIER]
    # Inside nested braces it isn't the debug format either.
    assert K.DEBUG_FORMAT not in _kinds('"{ { x:?} }"')


def test_braces_inside_an_interpolation_are_counted() -> None:
    tokens: Final = _tokens('"{ { a } } b"')
    assert [token.kind for token in tokens] == [
        K.STRING_START,
        K.INTERPOLATION_START,
        K.LEFT_BRACE,
        K.IDENTIFIER,
        K.RIGHT_BRACE,
        K.INTERPOLATION_END,
        K.STRING_TEXT,
        K.STRING_END,
    ]
    assert tokens[6].value == " b"


def test_nested_strings_with_their_own_interpolations() -> None:
    tokens: Final = _tokens('"a {"b {"c {d}"}"} e"')
    assert [token.kind for token in tokens] == [
        K.STRING_START,
        K.STRING_TEXT,
        K.INTERPOLATION_START,
        K.STRING_START,
        K.STRING_TEXT,
        K.INTERPOLATION_START,
        K.STRING_START,
        K.STRING_TEXT,
        K.INTERPOLATION_START,
        K.IDENTIFIER,
        K.INTERPOLATION_END,
        K.STRING_END,
        K.INTERPOLATION_END,
        K.STRING_END,
        K.INTERPOLATION_END,
        K.STRING_TEXT,
        K.STRING_END,
    ]
    assert [token.value for token in tokens if token.kind is K.STRING_TEXT] == ["a ", "b ", "c ", " e"]


def test_raw_strings_and_lambdas_inside_interpolations() -> None:
    assert _kinds("\"{text.matches('^{a}$')}\"") == [
        K.STRING_START,
        K.INTERPOLATION_START,
        K.IDENTIFIER,
        K.DOT,
        K.IDENTIFIER,
        K.LEFT_PARENTHESIS,
        K.RAW_STRING,
        K.RIGHT_PARENTHESIS,
        K.INTERPOLATION_END,
        K.STRING_END,
    ]


def test_interpolations_are_lexed_like_ordinary_code() -> None:
    # Whitespace, line breaks and comments between the tokens of an interpolation are ordinary code; only the text
    # parts of a string can't contain a line break.
    tokens: Final = _tokens('"{\n  a /* c */ +\n  b\n}"')
    assert [token.kind for token in tokens] == [
        K.STRING_START,
        K.INTERPOLATION_START,
        K.IDENTIFIER,
        K.PLUS,
        K.IDENTIFIER,
        K.INTERPOLATION_END,
        K.STRING_END,
    ]
    assert [t.text for t in tokens[3].leading_trivia] == ["/* c */"]
    assert tokens[4].span.start == Position(3, 3)


def test_interpolation_ends_after_the_text_part_resumes_on_the_same_line() -> None:
    result: Final = tokenize('"{a}\nb"')
    assert result.diagnostics[0].code is DiagnosticCode.LINE_BREAK_IN_STRING


@pytest.mark.parametrize("source", ['"{}"', '"{ }"', '"{:?}"', '"{ /* c */ }"'])
def test_empty_interpolation_is_an_error(source: str) -> None:
    diagnostic: Final = _single_diagnostic(source)
    assert diagnostic.code is DiagnosticCode.EMPTY_INTERPOLATION
    assert diagnostic.message == (
        "empty interpolation: put an expression between `{` and `}`, or write `{{` for a literal `{`"
    )
    assert (diagnostic.column, diagnostic.end) == (2, Position(1, len(source)))


def test_unterminated_interpolation_is_an_unterminated_string() -> None:
    result: Final = tokenize('x = "a {b')
    assert len(result.diagnostics) == 1
    diagnostic: Final = result.diagnostics[0]
    assert diagnostic.code is DiagnosticCode.UNTERMINATED_STRING
    assert diagnostic.column == 5
    assert [token.kind for token in result.tokens[2:]] == [
        K.STRING_START,
        K.STRING_TEXT,
        K.INTERPOLATION_START,
        K.IDENTIFIER,
        K.INTERPOLATION_END,
        K.STRING_END,
        K.END_OF_INPUT,
    ]


def test_escapes_and_doubled_braces_next_to_interpolations() -> None:
    assert _string_parts('"{{{a}}}\\t"') == [
        (K.STRING_START, None),
        (K.STRING_TEXT, "{"),
        (K.INTERPOLATION_START, None),
        (K.IDENTIFIER, None),
        (K.INTERPOLATION_END, None),
        (K.STRING_TEXT, "}\t"),
        (K.STRING_END, None),
    ]


def test_string_text_lexeme_and_span_cover_the_raw_text() -> None:
    tokens: Final = _tokens('"a\\tb{x}"')
    text: Final = tokens[1]
    assert (text.lexeme, text.value) == ("a\\tb", "a\tb")
    assert (text.span.start, text.span.end) == (Position(1, 2), Position(1, 6))


# Recovery and the spec's examples.


def test_several_errors_are_reported() -> None:
    result: Final = tokenize('let a = 1.;\nlet b = "x \\q";\nlet c = 5d;\n/* open')
    assert [(d.code, d.line) for d in result.diagnostics] == [
        (DiagnosticCode.INVALID_NUMBER, 1),
        (DiagnosticCode.INVALID_ESCAPE, 2),
        (DiagnosticCode.INVALID_DURATION, 3),
        (DiagnosticCode.UNTERMINATED_BLOCK_COMMENT, 4),
    ]
    assert result.tokens[-1].kind is K.END_OF_INPUT


def test_trailing_comment_on_a_statement() -> None:
    tokens: Final = _tokens("let x = 1;   // why\nlet y = 2;")
    second_let: Final = tokens[5]
    assert second_let.kind is K.LET
    comment: Final = second_let.leading_trivia[0]
    assert comment.span.start.line == tokens[4].span.end.line


@pytest.mark.parametrize("example", TOUR_EXAMPLES)
def test_tour_examples_lex_without_errors(example: str) -> None:
    tokens: Final = _tokens(example)
    assert tokens[0].leading_trivia[0].text.startswith("// ")
    assert all(token.kind is not K.END_OF_INPUT for token in tokens)
