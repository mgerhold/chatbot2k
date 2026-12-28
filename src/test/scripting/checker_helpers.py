"""Helpers shared by the checker tests."""

from collections.abc import Mapping
from typing import Final
from typing import Optional

from chatbot2k.scripting import ast
from chatbot2k.scripting.builtins import natives
from chatbot2k.scripting.catalogue.triggers import TriggerKind
from chatbot2k.scripting.catalogue.triggers import trigger_enum as synthesize_trigger_enum
from chatbot2k.scripting.checker.declarations import CheckContext
from chatbot2k.scripting.checker.declarations import DeclarationCheck
from chatbot2k.scripting.checker.declarations import check_declarations
from chatbot2k.scripting.checker.scopes import Symbol
from chatbot2k.scripting.checker.script import check_script
from chatbot2k.scripting.checker.types import EnumType
from chatbot2k.scripting.diagnostics import Diagnostic
from chatbot2k.scripting.diagnostics import DiagnosticCode
from chatbot2k.scripting.libraries import LibraryCache
from chatbot2k.scripting.parser import parse
from chatbot2k.scripting.runtime.run import Native


def trigger_enum() -> EnumType:
    """The `Trigger` enum of a script with a chat command trigger."""
    trigger: Final = synthesize_trigger_enum([TriggerKind.COMMAND])
    if trigger is None:
        raise AssertionError("a script with a trigger has a `Trigger` enum")
    return trigger


SCRIPT: Final = CheckContext(trigger=trigger_enum())  # A script with triggers.
LIBRARY: Final = CheckContext()  # A script without triggers.


def _no_signal(_run: object, _signal: object) -> None:
    pass


# Built-ins that come with later PRs, so the spec's libraries compile (`signal.send`: PR 18).
# Stand-ins for built-ins of later PRs that the tests of libraries need.
STAND_INS: Final[dict[str, Native]] = {"signal.send": _no_signal}


def with_libraries(
    source: str, libraries: Mapping[str, str], kinds: Optional[list[TriggerKind]] = None
) -> CheckContext:
    """The context of `source` (by default a command script) with the libraries it imports, compiled from `libraries`
    (sources by name)."""
    parsed: Final = parse(source)
    session: Final = LibraryCache(natives(STAND_INS)).session(libraries.get)
    return session.imports(parsed.script).context([TriggerKind.COMMAND] if kinds is None else kinds)


def check(source: str, context: Optional[CheckContext] = None) -> DeclarationCheck:
    """Parses (which must succeed) and checks the declarations of `source`, by default as a script with triggers."""
    parsed: Final = parse(source)
    if parsed.diagnostics:
        raise AssertionError(parsed.diagnostics)
    return check_declarations(parsed.script, SCRIPT if context is None else context)


def diagnostics(source: str, context: Optional[CheckContext] = None) -> tuple[Diagnostic, ...]:
    return check(source, context).diagnostics


def single_diagnostic(source: str, context: Optional[CheckContext] = None) -> Diagnostic:
    found: Final = diagnostics(source, context)
    if len(found) != 1:
        raise AssertionError(found)
    return found[0]


def clean(source: str, context: Optional[CheckContext] = None) -> DeclarationCheck:
    result: Final = check(source, context)
    if result.diagnostics:
        raise AssertionError(result.diagnostics)
    return result


def checked_with(code: DiagnosticCode, source: str, context: Optional[CheckContext] = None) -> DeclarationCheck:
    """The check of `source`, which must report exactly one diagnostic, with `code`."""
    result: Final = check(source, context)
    if [d.code for d in result.diagnostics] != [code]:
        raise AssertionError(result.diagnostics)
    return result


def references(result: DeclarationCheck, text: str) -> list[Symbol]:
    """The symbols that the names spelled `text` refer to, in source order."""
    found: Final[list[tuple[ast.Name, Symbol]]] = [
        (name, symbol) for name, symbol in result.references.items() if name.text == text
    ]
    return [symbol for _, symbol in sorted(found, key=lambda pair: pair[0].span.start_offset)]


# The unused-name diagnostics (§4.12): the snippets of most tests declare more than they use, so `script_errors()`
# leaves these out unless asked for them.
UNUSED_NAME_CODES: Final = frozenset({DiagnosticCode.UNUSED_NAME, DiagnosticCode.NEVER_CHANGED})


def script_errors(
    source: str,
    kinds: Optional[list[TriggerKind]] = None,
    context: Optional[CheckContext] = None,
    *,
    unused: bool = False,
) -> list[tuple[DiagnosticCode, str]]:
    """All checker diagnostics of `source` (which must parse) as (code, message), by default as a command script;
    the unused-name diagnostics only with `unused`."""
    parsed: Final = parse(source)
    if parsed.diagnostics:
        raise AssertionError(parsed.diagnostics)
    if context is None:
        context = CheckContext.for_triggers([TriggerKind.COMMAND] if kinds is None else kinds)
    return [
        (d.code, d.message)
        for d in check_script(parsed.script, context).diagnostics
        if unused or d.code not in UNUSED_NAME_CODES
    ]


def script_error(
    source: str,
    kinds: Optional[list[TriggerKind]] = None,
    context: Optional[CheckContext] = None,
    *,
    unused: bool = False,
) -> tuple[DiagnosticCode, str]:
    found: Final = script_errors(source, kinds, context, unused=unused)
    if len(found) != 1:
        raise AssertionError(found)
    return found[0]
