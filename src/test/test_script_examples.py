"""Every script example the project has must compile: the code blocks of the README's section "Scripting Language",
the starting points of new scripts in the editors, and the scenarios of the script benchmark. Changes of the language
must keep existing scripts working (language v2, #327); these examples stand in for the scripts in use."""

import importlib.util
import re
from pathlib import Path
from typing import Final
from typing import Optional

import pytest

from chatbot2k.event_script_editing import NEW_EVENT_SCRIPT_SOURCE
from chatbot2k.event_script_templates import EVENT_SCRIPT_TEMPLATES
from chatbot2k.routes.admin_reward_scripts import NEW_REWARD_SCRIPT_SOURCE
from chatbot2k.routes.admin_scripts import NEW_COMMAND_SCRIPT_SOURCE
from chatbot2k.scripting_engine.compiler import CompileError
from chatbot2k.scripting_engine.compiler import compile_script
from chatbot2k.scripting_engine.lexer import Lexer
from chatbot2k.scripting_engine.parser import Parser
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.scripting_engine.types.ast import Script
from test.test_execution import _app_state  # type: ignore[reportPrivateUsage]

_ROOT: Final = Path(__file__).resolve().parents[2]
# Code blocks that show the syntax with placeholders (e.g. `<expression>`), or that aren't scripts.
_PLACEHOLDER: Final = re.compile(r"(?<!\w)<\w+>")
_NOT_SCRIPTS: Final = ("!command ", "and ", "split(", "join(", "sort(")
# A README example of a library script (#331) starts with this comment; the other examples may import it.
_LIBRARY_HEADER: Final = re.compile(r"\A// The library script '([a-z][a-z0-9_]*)':\n")


def _readme_examples() -> list[str]:
    readme: Final = (_ROOT / "README.md").read_text(encoding="utf-8")
    section: Final = readme.split("\n## Scripting Language\n", 1)[1].split("\n## ", 1)[0]
    blocks: Final = re.findall(r"^```[a-z]*\n(.*?)^```", section, flags=re.DOTALL | re.MULTILINE)
    return [block for block in blocks if not _PLACEHOLDER.search(block) and not block.lstrip().startswith(_NOT_SCRIPTS)]


def library_name(source_code: str) -> Optional[str]:
    """The name of the library script an example is (`None` if it isn't one)."""
    match: Final = _LIBRARY_HEADER.match(source_code)
    return match.group(1) if match else None


def _example_libraries() -> dict[str, Script]:
    return {
        name: Parser(name, Lexer(example).tokenize(), libraries=lambda _: None, is_library=True).parse()
        for example in _readme_examples()
        if (name := library_name(example)) is not None
    }


# The library scripts of the README's examples, by name.
EXAMPLE_LIBRARIES: Final = _example_libraries()


def _benchmark_scenarios() -> list[str]:
    spec: Final = importlib.util.spec_from_file_location("script_bench", _ROOT / "tools" / "script-bench" / "bench.py")
    assert spec is not None and spec.loader is not None
    module: Final = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return list(module.SCENARIOS.values())


def _trigger(source_code: str) -> TriggerKind:
    """The kind of trigger an example is written for."""
    if "redeem_" in source_code or "redeem." in source_code:
        return TriggerKind.REWARD
    # Posting to Discord isn't allowed in chat command scripts (#367).
    if (
        "event_" in source_code
        or "event()" in source_code
        or "discord." in source_code
        or "discord_send" in source_code
    ):
        return TriggerKind.EVENT
    return TriggerKind.COMMAND


_EXAMPLES: Final = [
    *_readme_examples(),
    NEW_COMMAND_SCRIPT_SOURCE,
    NEW_REWARD_SCRIPT_SOURCE,
    NEW_EVENT_SCRIPT_SOURCE,
    *(template.source_code for template in EVENT_SCRIPT_TEMPLATES),
    *_benchmark_scenarios(),
]


def test_the_readme_has_examples_of_every_kind() -> None:
    kinds: Final = {_trigger(example) for example in _readme_examples()}
    assert kinds == set(TriggerKind)
    assert len(_readme_examples()) >= 25


@pytest.mark.asyncio
@pytest.mark.parametrize("source_code", _EXAMPLES)
async def test_every_example_compiles(source_code: str) -> None:
    name: Final = library_name(source_code)
    compiled: Final = await compile_script(
        name or "example",
        source_code,
        _trigger(source_code),
        _app_state(),
        is_library=name is not None,
        libraries=EXAMPLE_LIBRARIES.get,
    )
    assert not isinstance(compiled, CompileError), f"{compiled}\n\n{source_code}"
