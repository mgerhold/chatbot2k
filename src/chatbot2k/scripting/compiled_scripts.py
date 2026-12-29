"""The compiled forms of saved new-language scripts, cached in memory (spec §7.1, §7.2 "Cache").

The source is the truth: the database keeps the source, the settings and the language version, never a compiled
form. A script is compiled when it is saved, at startup and when its cache entry no longer fits. An entry is keyed
by the hash of the source, the language version, the versions of the libraries the script imports
(`chatbot2k.scripting.libraries`: a library's version changes with it and with the libraries it imports), the roles
version (#505: the generated `Role` enum changes when a role key is added, renamed or removed;
`chatbot2k.scripting.checker.role_enum`) and the settings that the checker or a run depends on (the trigger kinds, the
permission setting, "may control OBS"). A script whose source doesn't compile is cached with its diagnostics, so it
isn't compiled again for every trigger. The compiled libraries are cached too (`CompiledScripts.libraries`).
"""

from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256
from typing import Final
from typing import Optional
from typing import final

from chatbot2k.roles.audiences import NO_RESTRICTION
from chatbot2k.roles.audiences import Audience
from chatbot2k.scripting import LANGUAGE_VERSION
from chatbot2k.scripting import ast
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.checker.declarations import ScriptInterface
from chatbot2k.scripting.checker.role_enum import NO_ROLES
from chatbot2k.scripting.checker.role_enum import Roles
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.libraries import Imports
from chatbot2k.scripting.libraries import LibraryCache
from chatbot2k.scripting.libraries import LibrarySession
from chatbot2k.scripting.libraries import Lookup
from chatbot2k.scripting.libraries import imported_names
from chatbot2k.scripting.libraries import no_libraries
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.runtime.run import Natives
from chatbot2k.scripting.runtime.runs import V3Script
from chatbot2k.scripting.runtime.runs import prepare_v3_script

type Compiled = V3Script | tuple[Diagnostic, ...]


@final
@dataclass(frozen=True, kw_only=True)
class ScriptSettings:
    """What a script is compiled with besides its source."""

    kinds: tuple[TriggerKind, ...]  # The kinds of its triggers, in `TriggerKind` order, each once.
    permission: Audience = NO_RESTRICTION
    may_control_obs: bool = False

    @staticmethod
    def of(
        kinds: Iterable[TriggerKind], *, permission: Audience = NO_RESTRICTION, may_control_obs: bool = False
    ) -> "ScriptSettings":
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
    roles_version: str = NO_ROLES.version


def cache_key(
    source: str,
    settings: ScriptSettings,
    library_versions: Sequence[tuple[str, str]] = (),
    roles_version: str = NO_ROLES.version,
) -> CacheKey:
    return CacheKey(
        source_hash=sha256(source.encode()).hexdigest(),
        language_version=LANGUAGE_VERSION,
        library_versions=tuple(sorted(library_versions)),
        settings=settings,
        roles_version=roles_version,
    )


@final
@dataclass(frozen=True, kw_only=True)
class CompiledEntry:
    """A compiled script with its cache key and the libraries it imports."""

    key: CacheKey
    imports: tuple[str, ...]
    compiled: Compiled


def compile_v3(
    name: str,
    source: str,
    settings: ScriptSettings,
    *,
    managed_names: Optional[Mapping[str, frozenset[str]]] = None,
    natives_: Optional[Natives] = None,
    session: Optional[LibrarySession] = None,
) -> Compiled:
    """Parses, checks and compiles the script against its libraries (from `session`; none without it); its diagnostics
    if it has errors. It must have a trigger (libraries are compiled by `chatbot2k.scripting.libraries`).
    `managed_names`: the names that exist per name type (when saving; `None`: name literals aren't checked)."""
    return compile_entry(
        name, source, settings, managed_names=managed_names, natives_=natives_, session=session
    ).compiled


def compile_entry(
    name: str,
    source: str,
    settings: ScriptSettings,
    *,
    managed_names: Optional[Mapping[str, frozenset[str]]] = None,
    natives_: Optional[Natives] = None,
    session: Optional[LibrarySession] = None,
    scripts: Optional[Mapping[str, Optional[ScriptInterface]]] = None,
) -> CompiledEntry:
    """`compile_v3`, with the cache key and the imports. `scripts`: the scripts it can call, to check its
    `scripts.<name>(…)` calls (when saving; not part of the key: the cache doesn't check them)."""
    if not settings.kinds:
        raise ValueError("only scripts with triggers can be compiled to run")
    session_: Final = session or LibraryCache(natives_).session(no_libraries)
    resolved: Final[list[Imports]] = []

    def imports(script: ast.Script) -> Imports:
        found = session_.imports(script)
        resolved.append(found)
        return found

    compiled: Final = prepare_v3_script(
        name,
        source,
        settings.kinds,
        permission=settings.permission,
        may_control_obs=settings.may_control_obs,
        managed_names=managed_names,
        natives_=natives_,
        imports=imports,
        scripts=scripts,
    )
    # A source that doesn't parse has no resolved imports: its key holds what it imports as far as it parses.
    versions: Final = resolved[0].versions if resolved else session_.versions(_imports_of(source))
    names: Final = tuple(library for library, _ in versions)
    return CompiledEntry(
        key=cache_key(source, settings, versions, session_.roles.version), imports=names, compiled=compiled
    )


def _imports_of(source: str) -> tuple[str, ...]:
    """The libraries a source imports (also when it doesn't parse cleanly: as far as it parses)."""
    return imported_names(parse(source).script)


@final
class CompiledScripts:
    """The cache: one entry per script (its latest compiled form), by the script's name (`AppState.v3_scripts`)."""

    def __init__(self, natives_: Optional[Natives] = None, roles: Callable[[], Roles] = lambda: NO_ROLES) -> None:
        """`roles`: the current roles (`RoleService.roles`). When their keys change, scripts and libraries are compiled
        again when they're next needed (the roles version is part of their cache keys)."""
        self._natives: Final = natives_
        self._entries: Final[dict[str, CompiledEntry]] = {}
        self.libraries: Final = LibraryCache(natives_, roles)

    @property
    def roles(self) -> Roles:
        """The roles scripts are checked against (their `Role` enum)."""
        return self.libraries.roles

    def session(self, lookup: Lookup = no_libraries) -> LibrarySession:
        return self.libraries.session(lookup)

    def get(self, name: str, source: str, settings: ScriptSettings, lookup: Lookup = no_libraries) -> Compiled:
        """The compiled script, from the cache if its entry fits (the same source and settings, and the libraries it
        imports, found with `lookup`, have the same versions); otherwise compiled now and cached."""
        session: Final = self.session(lookup)
        entry: Final = self._entries.get(name)
        if entry is not None:
            key = cache_key(source, settings, session.versions(entry.imports), session.roles.version)
            if entry.key == key:
                return entry.compiled
        compiled: Final = compile_entry(name, source, settings, natives_=self._natives, session=session)
        session.commit()
        self._entries[name] = compiled
        return compiled.compiled

    def put(self, name: str, entry: CompiledEntry) -> None:
        """Caches a script compiled elsewhere (e.g. when it was saved)."""
        self._entries[name] = entry

    def cached(self, name: str) -> Optional[Compiled]:
        entry: Final = self._entries.get(name)
        return None if entry is None else entry.compiled

    def forget_entry(self, name: str) -> None:
        """Only the compiled form of the script with triggers called `name` (it became a library)."""
        self._entries.pop(name, None)

    def forget(self, name: str) -> None:
        """The script was deleted (a library also leaves the library cache)."""
        self._entries.pop(name, None)
        self.libraries.forget(name)
