"""Every script example the project has must compile: the starting points of new scripts in the editors, the templates
of event scripts and the examples in the README's "Scripting Language" section (#491). The scenarios of the script
benchmark: `test_script_bench.py`.

**The README's convention.** In the section `## Scripting Language`, a fenced code block is a complete script if the
line right before its opening fence is a marker comment (invisible on GitHub):

- `<!-- script: command -->`, `<!-- script: follow, cheer -->`, …: a script with these trigger kinds (the values of
  `TriggerKind`, comma-separated);
- `<!-- library: event_history -->`: a library (a script without triggers) with this name, which the other examples
  may import.

Every other code block is a snippet (a sketch of a construct, the forms of `main`, …) and isn't compiled.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from typing import Optional
from typing import final

import pytest

from chatbot2k.event_script_editing import NEW_V3_EVENT_SCRIPT_SOURCE
from chatbot2k.event_script_templates import EVENT_SCRIPT_TEMPLATES
from chatbot2k.routes.admin_reward_scripts import NEW_V3_REWARD_SCRIPT_SOURCE
from chatbot2k.routes.admin_scripts import NEW_V3_COMMAND_SCRIPT_SOURCE
from chatbot2k.scripting.catalogue.triggers import TriggerClass
from chatbot2k.scripting.catalogue.triggers import TriggerKind as V3TriggerKind
from chatbot2k.scripting.compiled_scripts import ScriptSettings
from chatbot2k.scripting.compiled_scripts import compile_v3
from chatbot2k.scripting.libraries import Library
from chatbot2k.scripting.libraries import LibraryCache

# The new-language examples with their trigger kinds.
_V3_EXAMPLES: Final = [
    (NEW_V3_COMMAND_SCRIPT_SOURCE, (V3TriggerKind.COMMAND,)),
    (NEW_V3_REWARD_SCRIPT_SOURCE, (V3TriggerKind.REWARD,)),
    (NEW_V3_EVENT_SCRIPT_SOURCE, (V3TriggerKind.FOLLOW, V3TriggerKind.RAID)),
    *(
        (template.source_code, tuple(V3TriggerKind(kind.value) for kind in template.event_kinds))
        for template in EVENT_SCRIPT_TEMPLATES
    ),
]


@pytest.mark.parametrize(("source_code", "kinds"), _V3_EXAMPLES)
def test_every_new_language_example_compiles(source_code: str, kinds: tuple[V3TriggerKind, ...]) -> None:
    compiled: Final = compile_v3("example", source_code, ScriptSettings.of(kinds))
    assert not isinstance(compiled, tuple), f"{compiled}\n\n{source_code}"


# --- The README ---

_README: Final = Path(__file__).resolve().parents[2] / "README.md"
_SECTION_HEADING: Final = "## Scripting Language"
_FENCE: Final = "```"
_MARKER: Final = re.compile(r"<!-- (script|library): (.+?) -->")


@final
@dataclass(frozen=True)
class _ReadmeExample:
    line: int  # The README line of the opening fence (1-based).
    source: str
    kinds: tuple[V3TriggerKind, ...]  # Empty for a library.
    library: Optional[str] = None  # The name of a library.

    @property
    def id(self) -> str:
        return f"line {self.line}: {self.library or ', '.join(self.kinds)}"


def _section_lines() -> tuple[int, list[str]]:
    """The README's `## Scripting Language` section (up to the next `## ` heading), and the number of its first line."""
    lines: Final = _README.read_text(encoding="utf-8").splitlines()
    start: Final = lines.index(_SECTION_HEADING)
    end: Final = next((index for index in range(start + 1, len(lines)) if lines[index].startswith("## ")), len(lines))
    return start + 1, lines[start:end]


def _readme_examples() -> list[_ReadmeExample]:
    """The complete scripts of the section: the code blocks right after a marker comment."""
    first_line, lines = _section_lines()
    examples: Final[list[_ReadmeExample]] = []
    in_block = False
    for index, line in enumerate(lines):
        if line.startswith(_FENCE):
            in_block = not in_block
            continue
        marker = None if in_block else _MARKER.fullmatch(line.strip())
        if marker is None:
            continue
        fence = index + 1
        assert fence < len(lines) and lines[fence] == _FENCE, (
            f"README line {first_line + index}: a marker must be followed directly by a code fence"
        )
        closing = lines.index(_FENCE, fence + 1)
        source = "\n".join(lines[fence + 1 : closing]) + "\n"
        kind, value = marker.groups()
        if kind == "library":
            examples.append(_ReadmeExample(first_line + fence, source, (), value.strip()))
        else:
            kinds = tuple(V3TriggerKind(name.strip()) for name in value.split(","))
            examples.append(_ReadmeExample(first_line + fence, source, kinds))
    return examples


_README_EXAMPLES: Final = _readme_examples()
_README_LIBRARIES: Final[Mapping[str, str]] = {
    example.library: example.source for example in _README_EXAMPLES if example.library is not None
}


@pytest.mark.parametrize("example", _README_EXAMPLES, ids=lambda example: example.id)
def test_every_readme_example_compiles(example: _ReadmeExample) -> None:
    session: Final = LibraryCache().session(_README_LIBRARIES.get)
    if example.library is not None:
        library: Final = session.check_library(example.library, example.source)
        assert isinstance(library, Library), f"README line {example.line}: {library.message}\n\n{example.source}"
        return
    compiled: Final = compile_v3("example", example.source, ScriptSettings.of(example.kinds), session=session)
    assert not isinstance(compiled, tuple), f"README line {example.line}: {compiled}\n\n{example.source}"


def test_the_readme_shows_every_kind_of_script() -> None:
    classes: Final = {kind.trigger_class for example in _README_EXAMPLES for kind in example.kinds}
    assert {TriggerClass.COMMAND, TriggerClass.REWARD, TriggerClass.EVENT, TriggerClass.CALLED} <= classes
    assert _README_LIBRARIES, "the README shows no library"
    assert any("\nimport " in f"\n{example.source}" for example in _README_EXAMPLES if example.library is None)


def test_every_readme_marker_belongs_to_an_example() -> None:
    """No marker comment is misspelled and silently skipped."""
    _, lines = _section_lines()
    # (The generated tables of built-ins have markers of their own, #663.)
    markers: Final = sum(
        1
        for line in lines
        if line.strip().startswith("<!--") and not line.strip().startswith(("<!-- catalogue:", "<!-- /catalogue"))
    )
    assert markers == len(_README_EXAMPLES)
