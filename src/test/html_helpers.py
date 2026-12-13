"""Helpers for finding elements in rendered pages by `data-testid`, so tests don't depend on classes or markup
details that change with the design."""

from html.parser import HTMLParser
from typing import Final
from typing import Optional
from typing import override

import pytest


class _TestIdFinder(HTMLParser):
    def __init__(self, test_id: str) -> None:
        super().__init__()
        self._test_id: Final = test_id
        self.matches: list[dict[str, Optional[str]]] = []

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        attributes = dict(attrs)
        if attributes.get("data-testid") == self._test_id:
            self.matches.append(attributes)


def find_all_by_test_id(html: str, test_id: str) -> list[dict[str, Optional[str]]]:
    """The attributes of every element with `data-testid="<test_id>"`, in document order."""
    finder: Final = _TestIdFinder(test_id)
    finder.feed(html)
    finder.close()
    return finder.matches


def find_by_test_id(html: str, test_id: str) -> dict[str, Optional[str]]:
    """The attributes of the only element with `data-testid="<test_id>"`. Fails if there is none or more than one."""
    matches: Final = find_all_by_test_id(html, test_id)
    if len(matches) != 1:
        pytest.fail(f'expected one element with data-testid="{test_id}", found {len(matches)}')
    return matches[0]
