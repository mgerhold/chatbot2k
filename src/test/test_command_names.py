import pytest

from chatbot2k.utils.command_names import command_name_pattern_error
from chatbot2k.utils.command_names import next_free_command_name
from chatbot2k.utils.command_names import normalize_command_name


@pytest.mark.parametrize(
    ("name", "taken", "expected"),
    [
        ("bonk", {"bonk"}, "bonk2"),
        ("bonk", {"bonk", "bonk2", "BONK3"}, "bonk4"),
        ("bonk2", {"bonk2"}, "bonk3"),
        ("Bonk", {"bonk", "bonk2"}, "Bonk3"),
        ("123", {"123"}, "1232"),
    ],
)
def test_next_free_command_name(name: str, taken: set[str], expected: str) -> None:
    assert next_free_command_name(name, taken) == expected


@pytest.mark.parametrize(("name", "expected"), [("!bonk", "bonk"), ("  !Bonk ", "Bonk"), ("bonk", "bonk"), ("!", "")])
def test_normalize_command_name(name: str, expected: str) -> None:
    assert normalize_command_name(name) == expected


@pytest.mark.parametrize("name", ["bonk", "bonk(s|ed)?", "a+", "bonk\\(", "Bonk"])
def test_valid_command_name_patterns(name: str) -> None:
    assert command_name_pattern_error(name) is None


@pytest.mark.parametrize("name", ["bonk(", "bonk[", "(?i)bonk", ")"])
def test_invalid_command_name_patterns(name: str) -> None:
    error = command_name_pattern_error(name)
    assert error is not None
    assert error.startswith(f"!{name} isn't a valid regular expression.")
