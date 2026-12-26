"""Source text and positions.

Positions count code points (Python `str` indices), not bytes or UTF-16 units. Lines and columns start at 1. A line
ends at LF, CR LF or a lone CR.
"""

from bisect import bisect_right
from typing import Final
from typing import NamedTuple
from typing import final


@final
class Position(NamedTuple):
    """A line and column, both starting at 1; the column counts code points."""

    line: int
    column: int


@final
class Span(NamedTuple):
    """A half-open range of the source: `start_offset` is included, `end_offset` is not.

    `end` is the position just after the last code point, so an empty span has `start == end`.
    """

    start_offset: int
    end_offset: int
    start: Position
    end: Position

    @property
    def length(self) -> int:
        return self.end_offset - self.start_offset


@final
class Source:
    """A script's source text with a line index for turning offsets into positions."""

    def __init__(self, text: str) -> None:
        self.text: Final = text
        line_starts: Final = [0]
        offset = 0
        length: Final = len(text)
        while offset < length:
            char = text[offset]
            if char == "\n" or (char == "\r" and (offset + 1 >= length or text[offset + 1] != "\n")):
                line_starts.append(offset + 1)
            offset += 1
        self._line_starts: Final = tuple(line_starts)

    def __len__(self) -> int:
        return len(self.text)

    @property
    def line_count(self) -> int:
        return len(self._line_starts)

    def position(self, offset: int) -> Position:
        """The position of the code point at `offset` (or of the end of the text for `offset == len(text)`)."""
        if offset < 0 or offset > len(self.text):
            msg = f"Offset {offset} is outside the source (length {len(self.text)})."
            raise ValueError(msg)
        line_index: Final = bisect_right(self._line_starts, offset) - 1
        return Position(line=line_index + 1, column=offset - self._line_starts[line_index] + 1)

    def span(self, start_offset: int, end_offset: int) -> Span:
        return Span(
            start_offset=start_offset,
            end_offset=end_offset,
            start=self.position(start_offset),
            end=self.position(end_offset),
        )

    def text_of(self, span: Span) -> str:
        return self.text[span.start_offset : span.end_offset]

    def line_text(self, line: int) -> str:
        """The text of `line` (starting at 1), without its line break."""
        if line < 1 or line > len(self._line_starts):
            msg = f"Line {line} is outside the source ({len(self._line_starts)} lines)."
            raise ValueError(msg)
        start: Final = self._line_starts[line - 1]
        end: Final = self._line_starts[line] if line < len(self._line_starts) else len(self.text)
        return self.text[start:end].rstrip("\r\n")
