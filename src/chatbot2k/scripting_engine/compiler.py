"""Compiling a script for saving: parsing, the static checks and the initial values of its stores."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Final
from typing import final

from chatbot2k.app_state import AppState
from chatbot2k.database.engine import ScriptStoreData
from chatbot2k.scripting_engine.analysis import ScriptKind
from chatbot2k.scripting_engine.analysis import check_script
from chatbot2k.scripting_engine.environment import ExecutionBudget
from chatbot2k.scripting_engine.environment import ExecutionEnvironment
from chatbot2k.scripting_engine.environment import UnavailableEffects
from chatbot2k.scripting_engine.lexer import Lexer
from chatbot2k.scripting_engine.parser import Parser
from chatbot2k.scripting_engine.stores import AlwaysEmptyPersistentStore
from chatbot2k.scripting_engine.stores import StoreKey
from chatbot2k.scripting_engine.types.ast import Script
from chatbot2k.scripting_engine.types.execution_context import ExecutionContext


@final
@dataclass(frozen=True)
class CompiledScript:
    script: Script
    # The stores with their initial values.
    stores: list[ScriptStoreData]

    @property
    def script_json(self) -> str:
        return self.script.model_dump_json()


@final
class CompileErrorKind(StrEnum):
    SYNTAX = "syntax"
    CHECK = "check"
    STORE = "store"


@final
@dataclass(frozen=True)
class CompileError:
    kind: CompileErrorKind
    # One message per problem (the static check can find several).
    messages: list[str]

    def __str__(self) -> str:
        """All problems in one line, e.g. for a chat message."""
        details: Final = " ".join(self.messages)
        match self.kind:
            case CompileErrorKind.SYNTAX:
                return f"Script parsing error: {details}"
            case CompileErrorKind.CHECK:
                return f"Script check failed: {details}"
            case CompileErrorKind.STORE:
                return details


async def compile_script(
    name: str, source_code: str, kind: ScriptKind, app_state: AppState
) -> CompiledScript | CompileError:
    """Parses and checks the script, and evaluates the initial values of its stores."""
    try:
        script: Final = Parser(name, Lexer(source_code).tokenize()).parse()
    except Exception as e:
        return CompileError(CompileErrorKind.SYNTAX, [str(e)])

    problems: Final = check_script(script, kind)
    if problems:
        return CompileError(CompileErrorKind.CHECK, problems)

    async def _script_caller(script_name: str, *args: str, environment: ExecutionEnvironment) -> str:
        raise NotImplementedError

    context: Final = ExecutionContext(
        app_state=app_state,
        call_stack=[script.name],
        stores={},
        parameters={},  # Parameter definitions don't access values.
        variables={},  # Variables can't be defined before stores.
        call_script=_script_caller,
        environment=ExecutionEnvironment(
            persistent_store=AlwaysEmptyPersistentStore(),
            effects=UnavailableEffects(),
            budget=ExecutionBudget(),
        ),
    )
    stores: Final[list[ScriptStoreData]] = []
    for store in script.stores:
        try:
            value = await store.value.evaluate(context)
        except Exception as e:
            return CompileError(CompileErrorKind.STORE, [f"Error evaluating store '{store.name}': {e}"])
        context.stores[StoreKey(script_name=script.name, store_name=store.name)] = value
        stores.append(
            ScriptStoreData(
                store_name=store.name, store_json=store.model_dump_json(), value_json=value.model_dump_json()
            )
        )
    return CompiledScript(script=script, stores=stores)
