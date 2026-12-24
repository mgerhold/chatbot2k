from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING
from typing import NamedTuple
from typing import final

from chatbot2k.app_state import AppState
from chatbot2k.scripting_engine.environment import ExecutionEnvironment
from chatbot2k.scripting_engine.stores import StoreKey
from chatbot2k.scripting_engine.types.script_caller import ScriptCaller
from chatbot2k.scripting_engine.types.value import Value

if TYPE_CHECKING:
    from chatbot2k.scripting_engine.types.statements import FunctionDefinition


@final
@dataclass(frozen=True)
class ScriptModule:
    """The script (or library, #331) whose code runs: its functions, and the name its stores belong to."""

    name: str
    functions: "Mapping[str, FunctionDefinition]"
    store_names: frozenset[str] = frozenset()


@final
class ExecutionContext(NamedTuple):
    app_state: AppState
    call_stack: list[str]
    stores: dict[StoreKey, Value]
    parameters: dict[str, Value]
    variables: dict[str, Value]
    call_script: ScriptCaller
    environment: ExecutionEnvironment
    # What functions called by the statement that runs now have printed (#331): it belongs to the output of the
    # statement, before what the statement prints itself (see `execute_statements`).
    printed: list[str]
    # The functions the code can call. `None` where there are none (e.g. the initial values of stores).
    module: "ScriptModule | None" = None
