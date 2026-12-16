from typing import TYPE_CHECKING
from typing import Protocol
from typing import runtime_checkable

if TYPE_CHECKING:
    from chatbot2k.scripting_engine.environment import ExecutionEnvironment


@runtime_checkable
class ScriptCaller(Protocol):
    async def __call__(self, script_name: str, *args: str, environment: "ExecutionEnvironment") -> str: ...
