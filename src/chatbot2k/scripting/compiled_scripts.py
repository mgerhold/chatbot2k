"""The compiled forms of saved new-language scripts, cached in memory (spec §7.1, §7.2 "Cache").

The source is the truth: the database keeps the source, the settings and the language version, never a compiled
form. A script is compiled when it is saved, at startup and when its cache entry no longer fits. An entry is keyed
by the hash of the source, the language version, the versions of the libraries the script imports (always none until
libraries come, PR 17) and the settings that the checker or a run depends on (the trigger kinds, the permission
setting, "may control OBS"). A script whose source doesn't compile is cached with its diagnostics, so it isn't
compiled again for every trigger.
"""

from collections.abc import Iterable
from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.scripting import LANGUAGE_VERSION
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.runtime.run import Natives
from chatbot2k.scripting.runtime.runs import Permission
from chatbot2k.scripting.runtime.runs import V3Script
from chatbot2k.scripting.runtime.runs import prepare_v3_script

type Compiled = V3Script | tuple[Diagnostic, ...]


@final
@dataclass(frozen=True, kw_only=True)
class ScriptSettings:
    """What a script is compiled with besides its source."""

    kinds: tuple[TriggerKind, ...]  # The kinds of its triggers, in `TriggerKind` order, each once.
    permission: Permission = Permission.VIEWER
    may_control_obs: bool = False

    @staticmethod
    def of(kinds: Iterable[TriggerKind], *, permission: Permission, may_control_obs: bool) -> "ScriptSettings":
        order: Final = list(TriggerKind)
        return ScriptSettings(
            kinds=tuple(sorted(set(kinds), key=order.index)), permission=permission, may_control_obs=may_control_obs
        )


@final
@dataclass(frozen=True, kw_only=True)
class CacheKey:
    source_hash: str
    language_version: int
    library_versions: tuple[tuple[str, str], ...]  # (library name, its version), by name.
    settings: ScriptSettings


def cache_key(source: str, settings: ScriptSettings, library_versions: Sequence[tuple[str, str]] = ()) -> CacheKey:
    return CacheKey(
        source_hash=sha256(source.encode()).hexdigest(),
        language_version=LANGUAGE_VERSION,
        library_versions=tuple(sorted(library_versions)),
        settings=settings,
    )


def compile_v3(name: str, source: str, settings: ScriptSettings, *, natives_: Optional[Natives] = None) -> Compiled:
    """Parses, checks and compiles the script; its diagnostics if it has errors. It must have a trigger."""
    if not settings.kinds:
        raise ValueError("only scripts with triggers can be compiled to run (libraries come with PR 17)")
    return prepare_v3_script(
        name,
        source,
        settings.kinds,
        permission=settings.permission,
        may_control_obs=settings.may_control_obs,
        natives_=natives_,
    )


@final
class CompiledScripts:
    """The cache: one entry per script (its latest compiled form), by the script's name (`AppState.v3_scripts`)."""

    def __init__(self, natives_: Optional[Natives] = None) -> None:
        self._natives: Final = natives_
        self._entries: Final[dict[str, tuple[CacheKey, Compiled]]] = {}

    def get(
        self, name: str, source: str, settings: ScriptSettings, library_versions: Sequence[tuple[str, str]] = ()
    ) -> Compiled:
        """The compiled script, from the cache if its entry fits; otherwise compiled now and cached."""
        key: Final = cache_key(source, settings, library_versions)
        entry: Final = self._entries.get(name)
        if entry is not None and entry[0] == key:
            return entry[1]
        compiled: Final = compile_v3(name, source, settings, natives_=self._natives)
        self._entries[name] = (key, compiled)
        return compiled

    def put(self, name: str, key: CacheKey, compiled: Compiled) -> None:
        """Caches a script compiled elsewhere (e.g. when it was saved)."""
        self._entries[name] = (key, compiled)

    def cached(self, name: str) -> Optional[Compiled]:
        entry: Final = self._entries.get(name)
        return None if entry is None else entry[1]

    def forget(self, name: str) -> None:
        """The script was deleted (or a library it imports changed)."""
        self._entries.pop(name, None)
