"""Compiling a script for saving: parsing, the static checks and the initial values of its stores."""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Final
from typing import Optional
from typing import Protocol
from typing import final

from chatbot2k.app_state import AppState
from chatbot2k.database.engine import ScriptStoreData
from chatbot2k.scripting_engine.analysis import check_script
from chatbot2k.scripting_engine.environment import ExecutionBudget
from chatbot2k.scripting_engine.environment import ExecutionEnvironment
from chatbot2k.scripting_engine.environment import UnavailableEffects
from chatbot2k.scripting_engine.lexer import Lexer
from chatbot2k.scripting_engine.libraries import LibraryResolver
from chatbot2k.scripting_engine.libraries import database_library_resolver
from chatbot2k.scripting_engine.parser import Parser
from chatbot2k.scripting_engine.stores import AlwaysEmptyPersistentStore
from chatbot2k.scripting_engine.stores import StoreKey
from chatbot2k.scripting_engine.triggers import TriggerKind
from chatbot2k.scripting_engine.types.ast import Script
from chatbot2k.scripting_engine.types.ast import Store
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


class SavedStore(Protocol):
    """A store as saved (e.g. `ScriptStore`)."""

    @property
    def store_name(self) -> str: ...

    @property
    def store_json(self) -> str: ...

    @property
    def value_json(self) -> str: ...


def carry_over_store_values(old_stores: Iterable[SavedStore], compiled: CompiledScript) -> list[ScriptStoreData]:
    """The stores of the compiled script, with the values the script's stores have now if their types didn't change
    (so that saving a script doesn't reset e.g. a counter), and the initial values otherwise."""
    old_by_name: Final = {store.store_name: store for store in old_stores}
    result: Final[list[ScriptStoreData]] = []
    for store in compiled.stores:
        old = old_by_name.get(store.store_name)
        same_type = (
            old is not None
            and Store.model_validate_json(old.store_json).data_type
            == Store.model_validate_json(store.store_json).data_type
        )
        result.append(store._replace(value_json=old.value_json) if same_type and old is not None else store)
    return result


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
    name: str,
    source_code: str,
    triggers: TriggerKind | Iterable[TriggerKind],
    app_state: AppState,
    *,
    is_library: bool = False,
    libraries: Optional[LibraryResolver] = None,
) -> CompiledScript | CompileError:
    """Parses and checks the script for the kinds of its triggers, and evaluates the initial values of its stores.
    A library script (#331) has no triggers. `libraries` finds the libraries the script imports (by default, those
    saved in the database)."""
    resolver: Final = libraries if libraries is not None else database_library_resolver(app_state.database)
    try:
        script: Final = Parser(name, Lexer(source_code).tokenize(), libraries=resolver, is_library=is_library).parse()
    except Exception as e:
        return CompileError(CompileErrorKind.SYNTAX, [str(e)])

    problems: Final = check_script(script, () if is_library else triggers, resolver)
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
        printed=[],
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
