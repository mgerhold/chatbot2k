import logging
from enum import StrEnum
from typing import Annotated
from typing import Final
from typing import final

from pydantic import AfterValidator
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field

from chatbot2k.scripting.migration.legacy.data_types import DataType
from chatbot2k.scripting.migration.legacy.expressions import Expression
from chatbot2k.scripting.migration.legacy.statements import Statement
from chatbot2k.scripting.migration.legacy.statements import is_not_empty

logger: Final = logging.getLogger(__name__)

# The version of the language that the parser writes into every AST (`Script.language_version`). It goes up whenever the
# AST changes; saved scripts with an older version are compiled again from their source code at startup (see
# `chatbot2k.script_versions`). The source code is the truth, the saved AST only a cache.
# 1: before language v2. 2: call statements, bare and namespaced calls of built-in functions (#329). 3: IF, WHILE,
# BREAK and CONTINUE (#330).
CURRENT_LANGUAGE_VERSION: Final = 3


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
class Script(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str  # Usually the name of the command, e.g. "!run".
    # The language version of the parser that wrote this AST (`CURRENT_LANGUAGE_VERSION`). Saved scripts from before the
    # version existed have none: they are version 1.
    language_version: int = 1
    # Saved scripts from before the declaration existed have none: they are viewer scripts.
    permission: ScriptPermission = ScriptPermission.VIEWER
    stores: Annotated[list[Store], Field(default_factory=list)]  # Maybe empty.
    parameters: Annotated[list[Parameter], Field(default_factory=list)]  # Maybe empty.
    statements: Annotated[list[Statement], AfterValidator(is_not_empty)]
