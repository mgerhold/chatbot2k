"""Every script example the project has must compile: the starting points of new scripts in the editors and the
templates of event scripts in the new language (#491), and, in the old language until they are rewritten (PR 26 and
the removal of the old engine, PR 25), the code blocks of the README's section "Scripting Language" and the old
scenarios of the script benchmark."""

import importlib.util
import re
from pathlib import Path
from typing import Final

import pytest

from chatbot2k.event_script_editing import NEW_V3_EVENT_SCRIPT_SOURCE
from chatbot2k.event_script_templates import EVENT_SCRIPT_TEMPLATES
from chatbot2k.routes.admin_reward_scripts import NEW_V3_REWARD_SCRIPT_SOURCE
from chatbot2k.routes.admin_scripts import NEW_V3_COMMAND_SCRIPT_SOURCE
from chatbot2k.scripting.catalogue.triggers import TriggerKind as V3TriggerKind
from chatbot2k.scripting.compiled_scripts import ScriptSettings
from chatbot2k.scripting.compiled_scripts import compile_v3
from chatbot2k.scripting_engine.compiler import CompileError
from chatbot2k.scripting_engine.compiler import compile_script
from chatbot2k.scripting_engine.triggers import TriggerKind
from test.test_execution import _app_state  # type: ignore[reportPrivateUsage]

_ROOT: Final = Path(__file__).resolve().parents[2]
# Code blocks that show the syntax with placeholders (e.g. `<expression>`), or that aren't scripts.
_PLACEHOLDER: Final = re.compile(r"(?<!\w)<\w+>")
_NOT_SCRIPTS: Final = ("!command ", "and ", "split(", "join(", "sort(")


def _readme_examples() -> list[str]:
    readme: Final = (_ROOT / "README.md").read_text(encoding="utf-8")
    section: Final = readme.split("\n## Scripting Language\n", 1)[1].split("\n## ", 1)[0]
    blocks: Final = re.findall(r"^```[a-z]*\n(.*?)^```", section, flags=re.DOTALL | re.MULTILINE)
    return [block for block in blocks if not _PLACEHOLDER.search(block) and not block.lstrip().startswith(_NOT_SCRIPTS)]


def _benchmark_scenarios() -> list[str]:
    spec: Final = importlib.util.spec_from_file_location("script_bench", _ROOT / "tools" / "script-bench" / "bench.py")
    assert spec is not None and spec.loader is not None
    module: Final = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return [scenario.old for scenario in module.SCENARIOS.values()]  # The new-language ones: `test_script_bench.py`.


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


_EXAMPLES: Final = [*_readme_examples(), *_benchmark_scenarios()]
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


def test_the_readme_has_examples_of_every_kind() -> None:
    kinds: Final = {_trigger(example) for example in _readme_examples()}
    # "Called by scripts" exists only for new-language scripts (#491), which the README doesn't show yet.
    assert kinds == set(TriggerKind) - {TriggerKind.CALLED}
    assert len(_readme_examples()) >= 25


@pytest.mark.asyncio
@pytest.mark.parametrize("source_code", _EXAMPLES)
async def test_every_example_compiles(source_code: str) -> None:
    compiled: Final = await compile_script("example", source_code, _trigger(source_code), _app_state())
    assert not isinstance(compiled, CompileError), f"{compiled}\n\n{source_code}"


@pytest.mark.parametrize(("source_code", "kinds"), _V3_EXAMPLES)
def test_every_new_language_example_compiles(source_code: str, kinds: tuple[V3TriggerKind, ...]) -> None:
    compiled: Final = compile_v3("example", source_code, ScriptSettings.of(kinds))
    assert not isinstance(compiled, tuple), f"{compiled}\n\n{source_code}"
