"""Every script example the project has must compile: the starting points of new scripts in the editors and the
templates of event scripts (#491). The scenarios of the script benchmark: `test_script_bench.py`."""

from typing import Final

import pytest

from chatbot2k.event_script_editing import NEW_V3_EVENT_SCRIPT_SOURCE
from chatbot2k.event_script_templates import EVENT_SCRIPT_TEMPLATES
from chatbot2k.routes.admin_reward_scripts import NEW_V3_REWARD_SCRIPT_SOURCE
from chatbot2k.routes.admin_scripts import NEW_V3_COMMAND_SCRIPT_SOURCE
from chatbot2k.scripting.catalogue.triggers import TriggerKind as V3TriggerKind
from chatbot2k.scripting.compiled_scripts import ScriptSettings
from chatbot2k.scripting.compiled_scripts import compile_v3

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
