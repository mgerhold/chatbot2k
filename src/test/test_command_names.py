import pytest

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
