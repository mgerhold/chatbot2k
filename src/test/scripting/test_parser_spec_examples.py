"""Every code example of the spec parses without diagnostics (§11: "all examples of this document parse")."""

from typing import Final

import pytest

from chatbot2k.scripting.parser import parse
from test.scripting.spec_examples import ALL_EXAMPLES


@pytest.mark.parametrize("example", ALL_EXAMPLES)
def test_spec_example_parses(example: str) -> None:
    result: Final = parse(example)
    assert result.diagnostics == ()
    assert result.script.items
