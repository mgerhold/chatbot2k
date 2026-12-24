import logging
from enum import StrEnum
from typing import Annotated
from typing import Final
from typing import Optional
from typing import final

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field

from chatbot2k.app_state import AppState
from chatbot2k.scripting_engine.environment import ExecutionEnvironment
from chatbot2k.scripting_engine.stores import StoreKey
from chatbot2k.scripting_engine.types.data_types import DataType
from chatbot2k.scripting_engine.types.data_types import RecordType
from chatbot2k.scripting_engine.types.execution_context import ExecutionContext
from chatbot2k.scripting_engine.types.execution_context import ScriptModule
from chatbot2k.scripting_engine.types.execution_error import ExecutionError
from chatbot2k.scripting_engine.types.expressions import Expression
from chatbot2k.scripting_engine.types.script_caller import ScriptCaller
from chatbot2k.scripting_engine.types.statements import FunctionDefinition
from chatbot2k.scripting_engine.types.statements import Statement
from chatbot2k.scripting_engine.types.statements import execute_statements
from chatbot2k.scripting_engine.types.value import StringValue
from chatbot2k.scripting_engine.types.value import Value

logger: Final = logging.getLogger(__name__)

# The version of the language that the parser writes into every AST (`Script.language_version`). It goes up whenever the
# AST changes; saved scripts with an older version are compiled again from their source code at startup (see
# `chatbot2k.script_versions`). The source code is the truth, the saved AST only a cache.
# 1: before language v2. 2: call statements, bare and namespaced calls of built-in functions (#329). 3: IF, WHILE,
# BREAK and CONTINUE (#330). 4: TYPE declarations, records, maps and assignments to fields and entries (#332).
# 5: FUNCTION, RETURN, IMPORT and library scripts (#331).
CURRENT_LANGUAGE_VERSION: Final = 5


@final
class ScriptPermission(StrEnum):
    """Who may run a script from chat (`PERMISSION moderator;`). Only runs from chat check it: scripts called by other
    scripts, and scripts started by other triggers (e.g. a reward), ignore it."""

    VIEWER = "viewer"
    MODERATOR = "moderator"
    BROADCASTER = "broadcaster"


@final
class Store(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    value: Expression

    @property
    def data_type(self) -> DataType:
        return self.value.get_data_type()


@final
class Parameter(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str


@final
class Import(BaseModel):
    """`IMPORT name;` or `IMPORT name AS alias;` (#331)."""

    model_config = ConfigDict(frozen=True)

    name: str
    # The name the script uses for the library: the alias, or the library's name.
    alias: str


@final
class Script(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str  # Usually the name of the command, e.g. "!run".
    # The language version of the parser that wrote this AST (`CURRENT_LANGUAGE_VERSION`). Saved scripts from before the
    # version existed have none: they are version 1.
    language_version: int = 1
    # Saved scripts from before the declaration existed have none: they are viewer scripts.
    permission: ScriptPermission = ScriptPermission.VIEWER
    # Whether this is a library script (#331): a script without triggers that only declares imports, types, stores and
    # functions, for other scripts to import. Libraries have no statements; every other script has at least one.
    is_library: bool = False
    imports: Annotated[list[Import], Field(default_factory=list)]
    # The record types the script declares (`TYPE Entry = {...};`, #332), in the order of their declarations.
    types: Annotated[list[RecordType], Field(default_factory=list)]
    stores: Annotated[list[Store], Field(default_factory=list)]  # Maybe empty.
    parameters: Annotated[list[Parameter], Field(default_factory=list)]  # Maybe empty.
    functions: Annotated[list[FunctionDefinition], Field(default_factory=list)]
    # Never empty, except in libraries (checked by the parser).
    statements: list[Statement]

    @property
    def module(self) -> ScriptModule:
        """The functions of the script, for running its code."""
        return ScriptModule(
            name=self.name,
            functions={function.name: function for function in self.functions},
            store_names=frozenset(store.name for store in self.stores),
        )

    async def execute(
        self,
        arguments: list[str],
        *,
        environment: ExecutionEnvironment,
        call_script: ScriptCaller,
        app_state: AppState,
    ) -> Optional[str]:
        """
        Runs the script. Prefer `chatbot2k.scripting_engine.runner.run_script()`, which also enforces
        the time limits and the concurrency cap. The steps, the call depth and the waiting time count against
        `environment.budget`.
        """
        arity: Final = len(self.parameters)
        if len(arguments) != arity:
            msg: Final = f"Script '{self.name}' expects {arity} arguments, but got {len(arguments)}."
            raise ExecutionError(msg)
        parameters: Final[dict[str, Value]] = {
            parameter.name: StringValue(value=argument_value)
            for parameter, argument_value in zip(self.parameters, arguments, strict=True)
        }

        execution_context: Final = ExecutionContext(
            app_state=app_state,
            call_stack=[self.name],
            stores=environment.persistent_store.read_values(self._collect_required_stores()),
            parameters=parameters,
            variables={},
            call_script=call_script,
            environment=environment,
            printed=[],
            module=self.module,
        )
        with environment.budget.call():
            output = await execute_statements(self.statements, execution_context)
        environment.persistent_store.store_values(execution_context.stores)
        return output

    def _collect_required_stores(self) -> set[StoreKey]:
        required_stores: Final[set[StoreKey]] = set()
        for store in self.stores:
            required_stores.add(StoreKey(script_name=self.name, store_name=store.name))
        # TODO: As soon as we support fetching stored values from other scripts, we need to
        #       iterate over all statements and collect the store identifiers used there as well.
        return required_stores
